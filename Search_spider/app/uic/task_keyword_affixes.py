"""Module-wide keyword affixes and the legacy custom-rule snapshot."""

from __future__ import annotations

from .collection_info_parser import digest
from .configuration_mutation_service import live_actor, require_write
from .module_keyword_affix_schema import STATE_TABLE
from .repository import utc_now_text
from .service import UICError

AFFIX_MODULES = {'counterfeit_app', 'asset_leak_source_code'}
COUNTERFEIT_SUFFIXES = (' 下载', ' download')
SITES = ('github.com', 'gitee.com', 'gitlab.com', 'gitcode.com', 'csdn.com')
MAX_RULES = 64
TABLE = 'uic_task_keyword_affix_rules'


def normalize_affix(rule):
    if not isinstance(rule, dict) or set(rule) != {'prefix', 'suffix'}:
        raise UICError(status=400, code='KEYWORD_AFFIX_INVALID', message='请填写规则的前缀或后缀')
    if any(not isinstance(value, str) or len(value) > 120 or
           any(ord(char) < 32 or ord(char) == 127 for char in value) for value in rule.values()):
        raise UICError(status=400, code='KEYWORD_AFFIX_INVALID', message='前缀和后缀各限 120 个字符，不能含换行或控制字符')
    normalized = {field: rule[field].strip() for field in ('prefix', 'suffix')}
    if not any(normalized.values()):
        raise UICError(status=400, code='KEYWORD_AFFIX_INVALID', message='请至少填写前缀或后缀之一')
    return normalized


def format_keyword_affix(prefix, core, suffix):
    prefix, suffix = prefix.strip(), suffix.strip()
    if prefix[-1:] in ('"', "'") and prefix[-1] == suffix[:1]:
        return prefix + core + suffix
    return (prefix + ' ' if prefix else '') + core + (' ' + suffix if suffix else '')


def _signature(rule):
    return tuple(rule[field].strip().casefold() for field in ('prefix', 'suffix'))


class TaskKeywordAffixes:
    def __init__(self, repository):
        self.repository = repository

    def _ready(self, table=TABLE):
        if self._is_mariadb():
            sql = 'SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=?'
        else:
            sql = "SELECT name FROM sqlite_master WHERE type='table' AND name=?"
        return bool(self.repository.fetch_one(sql, (table,)))

    def _is_mariadb(self):
        return getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb'

    def _lock_clause(self, locked):
        return ' FOR UPDATE' if locked and self._is_mariadb() else ''

    def _rows(self, module, *, locked=False):
        return self.repository.fetch_all(
            f'SELECT rule_key,prefix_text,suffix_text FROM {TABLE} WHERE module_code=? ORDER BY rule_key'
            + self._lock_clause(locked), (module,))

    def _live_ready(self):
        return self._ready() and self._ready(STATE_TABLE)

    def _require_live_schema(self):
        if not self._live_ready():
            raise UICError(status=503, code='KEYWORD_AFFIX_SCHEMA_REQUIRED', message='自动适配规则存储尚未初始化')

    def _states(self, module, *, locked=False):
        return {row['rule_key']: row for row in self.repository.fetch_all(
            f'SELECT rule_key,revision,deleted FROM {STATE_TABLE} WHERE module_code=? ORDER BY rule_key'
            + self._lock_clause(locked), (module,))}

    @staticmethod
    def _defaults(module):
        if module == 'counterfeit_app':
            return [('', suffix.strip()) for suffix in COUNTERFEIT_SUFFIXES]
        return [('"', '" site:' + site) for site in SITES]

    @staticmethod
    def _entry(key, kind, prefix, suffix, states):
        state = states.get(key)
        return {
            'rule_key': key, 'kind': kind, 'revision': state['revision'] if state else 1,
            'prefix': prefix, 'suffix': suffix, 'example': format_keyword_affix(prefix, 'app', suffix),
        }

    def _project(self, module, states, custom, *, ready=True):
        groups = {}
        for prefix, suffix in self._defaults(module):
            key = 'default-' + digest([module, prefix, suffix])
            if not states.get(key, {}).get('deleted'):
                entry = self._entry(key, 'default', prefix, suffix, states)
                groups.setdefault(_signature(entry), []).append(entry)
        for row in custom:
            entry = self._entry(row['rule_key'], 'custom', row['prefix_text'], row['suffix_text'], states)
            groups.setdefault(_signature(entry), []).append(entry)

        # In a live rule group each stored member contributes its revision.
        # Creation rejects another equivalent member, and deletion removes the group atomically.
        effective = []
        backing = {}
        for members in groups.values():
            visible = members[0]
            effective.append({**visible, 'revision': sum(member['revision'] for member in members)})
            backing[visible['rule_key']] = members
        return ({
            'items': [rule for rule in effective if rule['kind'] == 'custom'],
            'defaults': [rule for rule in effective if rule['kind'] == 'default'],
            'effective': effective, 'storage_ready': ready, 'initialized': bool(states), 'can_write': True,
        }, backing)

    def snapshot(self, module):
        if module not in AFFIX_MODULES or not self._ready():
            return []
        return [{'prefix': row['prefix_text'], 'suffix': row['suffix_text']} for row in self._rows(module)]

    def effective(self, module):
        if module not in AFFIX_MODULES:
            return []
        with self.repository.preview_read_transaction():
            self._require_live_schema()
            payload, _ = self._project(module, self._states(module), self._rows(module))
            return payload['effective']

    def list(self, actor, module):
        self._require_module(module)
        with self.repository.preview_read_transaction():
            require_write(self.repository, live_actor(self.repository, actor), module)
            base_ready = self._ready()
            ready = base_ready and self._ready(STATE_TABLE)
            payload, _ = self._project(module, self._states(module) if ready else {},
                                       self._rows(module) if base_ready else [], ready=ready)
            return payload

    def _lock_module(self, module):
        if self._is_mariadb():
            self.repository.fetch_one('SELECT module_code FROM uic_service_modules WHERE module_code=? FOR UPDATE', (module,))

    def _advance_state(self, module, key, states, *, deleted):
        old = states.get(key)
        if old is None:
            revision = 2 if deleted else 1
            self.repository.execute(
                f'INSERT INTO {STATE_TABLE}(module_code,rule_key,revision,deleted) VALUES(?,?,?,?)',
                (module, key, revision, int(deleted)))
        else:
            revision = old['revision'] + 1
            self.repository.execute(
                f'UPDATE {STATE_TABLE} SET revision=?,deleted=? WHERE module_code=? AND rule_key=?',
                (revision, int(deleted), module, key))
        states[key] = {'rule_key': key, 'revision': revision, 'deleted': int(deleted)}

    def create(self, actor, module, rule):
        self._require_module(module)
        rule = normalize_affix(rule)
        signature = _signature(rule)
        key = digest(list(signature))
        with self.repository.transaction(immediate=True):
            actor = live_actor(self.repository, actor, locked=True)
            require_write(self.repository, actor, module)
            self._require_live_schema()
            self._lock_module(module)
            states = self._states(module, locked=True)
            current = self._rows(module, locked=True)
            payload, _ = self._project(module, states, current)
            if any(_signature(row) == signature for row in payload['effective']):
                return {**payload, 'created': False}
            if len(current) >= MAX_RULES:
                raise UICError(status=409, code='KEYWORD_AFFIX_LIMIT', message=f'每个模块最多保存 {MAX_RULES} 条自定义规则')
            self.repository.execute(
                f'INSERT INTO {TABLE}(module_code,rule_key,prefix_text,suffix_text,created_by,created_at) VALUES(?,?,?,?,?,?)',
                (module, key, rule['prefix'], rule['suffix'], actor['user_id'], utc_now_text()))
            self._advance_state(module, key, states, deleted=False)
            self.repository.add_audit(actor_user_id=actor['user_id'], action='task.keyword_affix.create',
                target_type='service_module', target_id=module, detail={**rule, 'rule_key': key})
            payload, _ = self._project(module, states, self._rows(module, locked=True))
            return {**payload, 'created': True}

    def delete(self, actor, module, key, revision):
        self._require_module(module)
        if not isinstance(key, str) or not 1 <= len(key) <= 80 or type(revision) is not int or revision < 1:
            raise UICError(status=400, code='KEYWORD_AFFIX_INVALID', message='自动适配规则或版本无效')
        with self.repository.transaction(immediate=True):
            actor = live_actor(self.repository, actor, locked=True)
            require_write(self.repository, actor, module)
            self._require_live_schema()
            self._lock_module(module)
            states = self._states(module, locked=True)
            current = self._rows(module, locked=True)
            payload, backing = self._project(module, states, current)
            rule = next((row for row in payload['effective'] if row['rule_key'] == key), None)
            if rule is None:
                raise UICError(status=404, code='KEYWORD_AFFIX_NOT_FOUND', message='自动适配规则不存在或已删除')
            if rule['revision'] != revision:
                raise UICError(status=409, code='KEYWORD_AFFIX_CONFLICT', message='自动适配规则已变更，请刷新后重试')
            deleted_keys = []
            for member in backing[key]:
                member_key = member['rule_key']
                if member['kind'] == 'custom':
                    self.repository.execute(f'DELETE FROM {TABLE} WHERE module_code=? AND rule_key=?', (module, member_key))
                self._advance_state(module, member_key, states, deleted=True)
                deleted_keys.append(member_key)
            audit = {field: rule[field] for field in ('rule_key', 'kind', 'revision', 'prefix', 'suffix')}
            self.repository.add_audit(actor_user_id=actor['user_id'], action='task.keyword_affix.delete',
                target_type='service_module', target_id=module,
                detail={**audit, 'backing_rule_keys': deleted_keys})
            remaining = [row for row in current if row['rule_key'] not in deleted_keys]
            payload, _ = self._project(module, states, remaining)
            return {**payload, 'deleted': True}

    @staticmethod
    def _require_module(module):
        if not isinstance(module, str) or module not in AFFIX_MODULES:
            raise UICError(status=400, code='KEYWORD_AFFIX_MODULE_INVALID', message='该模块不支持自动适配规则')
