"""Parse DS expressions without expanding boolean paths or issuing upstream queries."""
import re
from collections import Counter

LABELS = {f'label{i}' for i in range(1, 7)}
FIELDS = LABELS | {'domain', 'domain_body', 'tld', 'label_other'}
_TOKEN = re.compile(r'\s+|"(?:\\.|[^"\\])*"|\*=|\*:|!=|>=|<=|&&|\|\||[=():<>]|(?:\*(?![=:])|[^*"\s():=<>!&|])+')
_WORDS = {'AND', 'OR', 'NOT'}


class Parser:
    def __init__(self, text):
        self.text = text
        self.tokens = []
        self.index = self.nodes = 0
        self.fields = {}
        self.counts = Counter()

    def peek(self):
        return self.tokens[self.index][0] if self.index < len(self.tokens) else ''

    def fail(self, message):
        pos = self.tokens[self.index][1] if self.peek() else len(self.text)
        raise ValueError(f'DS 第 {pos + 1} 个字符附近，{message}')

    def take(self):
        token = self.peek()
        if not token:
            self.fail('缺少条件或值')
        self.index += 1
        return token

    def expect(self, text):
        if self.peek().upper() != text:
            self.fail(f'缺少 {text}')
        self.take()

    def parse(self):
        end = 0
        for match in _TOKEN.finditer(self.text):
            if match.start() != end:
                raise ValueError(f'DS 第 {end + 1} 个字符附近，检查引号或操作符')
            end = match.end()
            if not match[0].isspace():
                self.tokens.append((match[0], match.start(), end))
        if end != len(self.text):
            self.fail('不支持的字符或引号未闭合')
        if not self.disjunction(0):
            self.fail('每个或分支都需要包含至少 3 个连续有效字符的正向正文条件')
        if self.peek():
            self.fail('多余的右括号')

    def disjunction(self, depth):
        anchored = self.conjunction(depth)
        while self.peek().upper() in ('OR', '||'):
            self.counts[self.take().upper()] += 1
            self.nodes += 1
            anchored = self.conjunction(depth) and anchored
        return anchored

    def conjunction(self, depth):
        anchored = self.atom(depth)
        while self.peek().upper() not in ('', ')', 'OR', '||'):
            if self.peek().upper() in ('AND', '&&'):
                connector = self.take().upper()
            elif self.tokens[self.index][1] > self.tokens[self.index - 1][2]:
                connector = 'AND'
            else:
                self.fail('条件之间需要连接符')
            self.counts[connector] += 1
            self.nodes += 1
            anchored = self.atom(depth) or anchored
        return anchored

    def atom(self, depth):
        if depth > 16:
            self.fail('嵌套超过 16 层')
        if self.peek().upper() in ('NOT', '!='):
            self.take()
            self.counts['NOT'] += 1
            self.nodes += 1
            self.atom(depth + 1)
            return False
        if self.peek() == '(':
            self.take()
            result = self.disjunction(depth + 1)
            self.expect(')')
            return result
        self.nodes += 1
        token = self.take()
        if token.lower() in ('len', 'length') and self.peek() == '(':
            self.take()
            field = self.take()
            self.expect(')')
            if field not in LABELS or self.take() not in ('=', '!=', '<', '>', '<=', '>='):
                self.fail('长度比较仅支持 label1 到 label6 和有效比较符')
            value = self.take()
            if not re.fullmatch('[0-9]+', value) or int(value) > 2147483647:
                self.fail('长度须为 0 到 2147483647 的整数')
            self.fields.setdefault(field, [])
            self.budget()
            return False
        if self.peek().upper() == 'IS':
            self.take()
            if self.peek().upper() == 'NOT':
                self.take()
                self.counts['NOT'] += 1
            self.expect('NULL')
            if token not in LABELS | {'label_other'}:
                self.fail('空值判断仅适用于标签字段')
            self.fields.setdefault(token, []).append('')
            self.budget()
            return False
        negated_group = (self.peek() == '!=' and self.index + 1 < len(self.tokens)
                         and self.tokens[self.index + 1][0] == '(')
        if not negated_group and self.peek() in ('=', ':', '*=', '*:', '!='):
            field, op, raw = token, self.take(), self.take()
            if field not in FIELDS:
                self.fail('请使用小写的 DS 字段名')
        else:
            field, op, raw = 'domain', '=', token
        if raw.upper() in _WORDS or raw in ('(', ')', '&&', '||', '=', ':', '!=', '*=', '*:'):
            self.fail('缺少有效关键词，保留字作为关键词时请加双引号')
        quoted = raw.startswith('"')
        value = raw[1:-1] if quoted else raw
        mode = op.startswith('*')
        if op == '!=':
            self.counts['NOT'] += 1
        if not value and quoted and not mode and field in LABELS | {'label_other'}:
            self.fields.setdefault(field, []).append('')
            self.budget()
            return False
        if not value.strip() or any(c.isspace() for c in value):
            self.fail('请输入非空关键词')
        if mode:
            if field == 'tld' or '^' in value[1:] or '$' in value[:-1]:
                self.fail('公共后缀不支持模式，^ 和 $ 只能放在首尾')
        elif '*' in value or (not quoted and ('^' in value or '$' in value)):
            self.fail('带边界或通配符时请使用 *= 或 *:')
        clean = value.lower().translate(str.maketrans('。．｡', '...'))
        self.fields.setdefault(field, []).append(value)
        if field == 'tld':
            if not re.fullmatch(r'[\w-]+(?:\.[\w-]+)*', clean):
                self.fail('请输入完整公共后缀')
            self.budget()
            return False
        if field != 'domain_body':
            if '.' in clean:
                self.fail('单标签不可含点，完整域名请切换到官方域名录入，跨标签请使用 domain_body')
            clean = clean.replace('-', '')
        if mode:
            clean = clean.removeprefix('^').removesuffix('$')
            self.nodes += sum(bool(p) for p in clean.split('*'))
        self.budget()
        if len(clean.replace('*', '')) < 3:
            self.fail('正文至少需要 3 个非通配字符')
        return op != '!=' and any(len(p.replace('-', '')) >= 3 for p in re.split(r'[.*]', clean))

    def budget(self):
        if self.nodes > 128:
            self.fail('表达式超过 128 个节点')


def analyze_ds(query):
    parser = Parser(query)
    try:
        parser.parse()
    except ValueError as error:
        return parser.fields, parser.counts, str(error)
    return parser.fields, parser.counts, None
