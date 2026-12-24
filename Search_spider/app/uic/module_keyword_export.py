"""Read-only institution exports. Each content class owns its selection state."""
from __future__ import annotations

import io
import json
import re
from collections import defaultdict
from dataclasses import dataclass

from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText

from .collection_info_parser import SEARCH_PLATFORMS, digest, normalized
from .module_keyword_service import KeywordSourcePage, SOURCES, invalid, page_of, query_text, saved_survey_source_label

KEYWORD_FIELDS = ('机构名称','机构ID','ID说明','所属模块','关键词','来源')
SURVEY_FIELDS = ('机构名称','机构ID','ID说明','所属模块','测绘平台','完整测绘语句','来源')
PLATFORM_LABELS = {'fofa':'FOFA','hunter':'Hunter','quake':'Quake','shodan':'Shodan',
                   'urlscan':'URLScan','es':'ES','community_search':'社区检索'}
PREVIEW_FIELDS = {'query','module_code','survey_query','platform','page','survey_page','page_size'}


@dataclass(frozen=True)
class Download:
    filename: str
    content_type: str
    content: bytes


def _selected(items, key, options):
    if options is None:
        return items
    if not isinstance(options,dict) or type(options.get('all')) is not bool:
        invalid('导出选择无效')
    all_rows = options['all']
    field = 'excluded' if all_rows else 'included'
    if set(options) - {'all',field}:
        invalid('导出选择含不支持的字段')
    ids = options.get(field,[])
    if not isinstance(ids,list) or any(not isinstance(value,str) or not value or len(value)>128 for value in ids):
        invalid('请选择有效的记录')
    chosen = set(ids)
    return [row for row in items if (row[key] in chosen) != all_rows]


def _xlsx_parts(value):
    # Excel limits each cell to 32,767 UTF-16 units. Continue long statements
    # in adjacent cells on the same record, preserving surrogate pairs.
    if len(value.encode('utf-16-le')) <= 65534:
        return [value]
    parts = []
    start = units = 0
    for index, char in enumerate(value):
        size = 2 if ord(char)>65535 else 1
        if units+size>32767:
            parts.append(value[start:index])
            start, units = index, 0
        units += size
    return [*parts,value[start:]]


# ST_Xstring escapes XML-forbidden characters, carriage returns and the
# initial underscore of a literal escape sequence. Decode is a single pass.
_OOXML_ESCAPE = re.compile(r'_(?=[xX][0-9a-fA-F]{4}_)|[\x00-\x08\x0b-\x1f\ufffe\uffff]')


def _workbook(records):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title,fields in (('关键词',KEYWORD_FIELDS),('测绘语句',SURVEY_FIELDS)):
        if title == '测绘语句' and any('ds_input_type' in row for row in records[title]):
            fields = (*fields, 'ds_input_type', 'source', 'id', 'revision')
        sheet = workbook.create_sheet(title)
        text_field = '关键词' if title=='关键词' else '完整测绘语句'
        arranged = [(row,_xlsx_parts(row[text_field])) for row in records[title]]
        extra = max((len(parts)-1 for _,parts in arranged),default=0)
        sheet.append([*fields,*(f'{text_field}（续{i+1}）' for i in range(extra))])
        for number,(row,parts) in enumerate(arranged,start=2):
            values = [parts[0] if field==text_field else row.get(field, "") for field in fields]
            for column,value in enumerate([*values,*parts[1:]],start=1):
                encoded = _OOXML_ESCAPE.sub(lambda m:f'_x{ord(m[0]):04X}_',value)
                # The cell limit applies to decoded text. A rich-text run avoids
                # openpyxl truncating a valid cell's longer XML representation.
                cell = sheet.cell(number,column)
                cell.value = CellRichText(encoded) if len(encoded)>32767 else encoded
                cell.data_type = 's'
    try:
        with io.BytesIO() as output:
            workbook.save(output)
            return output.getvalue()
    finally:
        workbook.close()


def _text(records, identity):
    lines = [identity['institution_name'], '机构ID '+identity['export_id'], identity['id_note']]
    words, surveys = defaultdict(list), defaultdict(lambda:defaultdict(list))
    for row in records['关键词']:
        words[row['所属模块']].append(row)
    for row in records['测绘语句']:
        surveys[row['所属模块']][row['测绘平台']].append(row)
    for module in sorted(set(words)|set(surveys)):
        lines.extend(['',f'【{module}】'])
        if words[module]:
            lines.append('关键词')
            lines.extend(f"{row['关键词']}\t{row['来源']}" for row in words[module])
        if surveys[module]:
            lines.append('测绘语句')
            for platform,rows in sorted(surveys[module].items()):
                lines.append(platform)
                lines.extend(f"{row['完整测绘语句']}\t{row['来源']}" for row in rows)
    return ('\n'.join(lines)+'\n').encode('utf-8-sig')


def encode_keyword_records(records, file_format):
    if file_format == 'json':
        return 'application/json', json.dumps(records, ensure_ascii=False, indent=2).encode('utf-8')
    return 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', _workbook(records)


def _records(identity, words, surveys):
    common = (identity['institution_name'], identity['export_id'], identity['id_note'])
    return {
        '关键词': [dict(zip(KEYWORD_FIELDS, (*common, row['module_name'], row['core_text'], row['source_label'])))
                   for row in words],
        '测绘语句': [dict(zip(SURVEY_FIELDS, (*common, row['module_name'], row['platform_label'], row['query_text'], row['source_label'])))
                     for row in surveys],
    }


class ModuleKeywordExport:
    def __init__(self, service):
        self.service = service
        self.repository = service.repository

    def _surveys(self, institution_id, page=None):
        page = page or KeywordSourcePage(self.repository, [institution_id])
        native = page.rows(institution_id,
            'survey_query_id,platform,query,source_code,source_type,created_by FROM uic_survey_queries '
            'WHERE institution_id{scope} ORDER BY survey_query_id')
        imported = page.rows(institution_id,
            'statement_key,platform,platform_label,query_text FROM uic_institution_imported_statements '
            'WHERE institution_id{scope} AND deleted_at IS NULL ORDER BY statement_key')
        groups = {}
        def add(platform, label, text, origin, source):
            if platform in SEARCH_PLATFORMS:
                return
            identity = (platform,text)
            if identity not in groups:
                groups[identity] = {'statement_key':digest([institution_id,platform,text]),'platform':platform,
                                    'platform_label':label,'query_text':text,'module_code':'phishing_website',
                                    'module_name':'钓鱼网站','origins':[],'source_labels':[]}
            row=groups[identity]
            row['origins'].append(origin)
            if source not in row['source_labels']:
                row['source_labels'].append(source)
        for row in native:
            add(row['platform'],PLATFORM_LABELS.get(row['platform'],row['platform']),row['query'],
                {'kind':'survey_query','id':str(row['survey_query_id'])},saved_survey_source_label(row))
        for row in imported:
            add(row['platform'],row['platform_label'] or PLATFORM_LABELS.get(row['platform'],row['platform']),
                row['query_text'],{'kind':'imported','id':row['statement_key']},SOURCES['collection_import'])
        return [dict(r,source_label='、'.join(r['source_labels'])) for _,r in sorted(groups.items())]

    def _scope_rows(self, org, options, *, page=None, modules=None):
        institution_id = org['institution_id']
        word_query = query_text(options.get('query',''))
        survey_query = query_text(options.get('survey_query',''))
        module = options.get('module_code')
        platform = options.get('platform','')
        if not isinstance(platform,str) or len(platform)>128:
            invalid('测绘平台无效')
        identity = {'institution_name':org['name'],'institution_id':institution_id,
                    'export_id':str(org.get('ops_tenant_id') or institution_id),
                    'id_note':'OPS ID' if org.get('ops_tenant_id') else '内部机构 ID（无OPS ID）'}
        catalog = (self.service._catalog(institution_id,module) if page is None else
                   self.service.catalog_from_page(institution_id, module, page, modules))
        words = [dict(row,**identity) for row in catalog
                 if word_query in normalized(row['core_text'])]
        surveys = self._surveys(institution_id, page) if module in (None,'','all','phishing_website') else []
        platforms = sorted({row['platform'] for row in surveys})
        surveys = [dict(row,**identity) for row in surveys if platform in ('','all',row['platform'])
                   and survey_query in normalized(row['query_text'])]
        return identity, words, surveys, platforms

    def preview(self, actor, institution_id, options):
        if not isinstance(options,dict) or set(options)-PREVIEW_FIELDS:
            invalid('导出预览参数无效')
        with self.repository.preview_read_transaction():
            _, org = self.service._scope(actor, institution_id)
            identity, words, surveys, platforms = self._scope_rows(org, options)
            size = options.get('page_size',20)
            return {**identity,'keywords':page_of(words,options.get('page',1),size),
                    'surveys':page_of(surveys,options.get('survey_page',1),size),'platforms':platforms}

    def download(self, actor, institution_id, options):
        if not isinstance(options,dict) or set(options)-(PREVIEW_FIELDS|{'format','keywords','surveys'}):
            invalid('导出请求含不支持的字段')
        fmt = options.get('format')
        if fmt not in ('json','txt','xlsx'):
            invalid('请选择 Excel、TXT 或 JSON 格式')
        with self.repository.preview_read_transaction():
            _, org = self.service._scope(actor, institution_id)
            identity, words, surveys, _ = self._scope_rows(org, options)
            words = _selected(words,'keyword_key',options.get('keywords'))
            surveys = _selected(surveys,'statement_key',options.get('surveys'))
        records = _records(identity, words, surveys)
        if fmt == 'txt':
            mime, body = 'text/plain', _text(records, identity)
        else:
            mime, body = encode_keyword_records(records, fmt)
        return Download(f"{identity['institution_name']}_机构关键词.{fmt}",mime,body)

    def records_for_institutions(self, institutions, module_code, *, ds_type=None):
        records = {'关键词': [], '测绘语句': []}
        modules = self.service.modules()
        for offset in range(0, len(institutions), 128):
            batch = institutions[offset:offset + 128]
            page = KeywordSourcePage(self.repository, [row['institution_id'] for row in batch])
            for institution in batch:
                identity, words, surveys, _ = self._scope_rows(
                    institution, {'module_code': module_code}, page=page, modules=modules)
                surveys = [row for row in surveys if row['platform'] != 'ds']
                for category, rows in _records(identity, words, surveys).items():
                    records[category].extend(rows)
        if ds_type and module_code == 'phishing_website':
            from .ds_survey import export_inputs
            lookup = {row['institution_id']: row for row in institutions}
            for iid, item in export_inputs(self.repository, list(lookup), ds_type):
                org = lookup[iid]
                ops = org.get('ops_tenant_id')
                row = dict(zip(SURVEY_FIELDS, (org['name'], str(ops or iid),
                    'OPS ID' if ops else '内部机构 ID（无OPS ID）', '钓鱼网站', 'ds', item.pop('query'),
                    '官方域名' if item['source'] == 'official_domain' else '搜索语句')))
                records['测绘语句'].append({**row, **item})
        return records
