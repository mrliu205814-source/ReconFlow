from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from .repository import utc_now_text
from .service import UICError

BASIC_FIELDS = 'location sales_region main_industry secondary_industry customer_level sale_tier sales_name pre_sales customer_success service_content remark'.split()
CONTRACT_FIELDS = 'contract_no csp_no contract_name contract_status sign_date amount region sales_form contract_type sign_type customer_level sale_tier sales_name pre_sales customer_success service_content'.split()
PROJECT_FIELDS = 'name region service_start service_end amount project_status project_stage main_industry secondary_industry service_content materials service_letter acceptance_form delivery_ticket history_project_id renewal_project_id delivery_date deadline_date implementation_record related_order_info related_contract_info records'.split()
ORDER_FIELDS = 'order_no name amount order_date quantity service_days service_content contract_info module_codes period_mode service_start service_end'.split()
FIELDS = dict(basic=BASIC_FIELDS, contracts=CONTRACT_FIELDS, projects=PROJECT_FIELDS, orders=ORDER_FIELDS)


def invalid(message, status=400, code='INVALID_ARCHIVE'):
    raise UICError(status=status, code=code, message=message)


class BusinessArchiveService:
    """Separate business records. No scheduler, module or institution writes."""
    def __init__(self, repository):
        self.repository = repository
        self.initialize_schema()

    def initialize_schema(self):
        backend = getattr(self.repository, 'backend_name', '')
        if backend == 'mariadb':
            # Production application accounts have no DDL privilege. The release
            # migration creates these tables; startup only verifies readable columns.
            for table, columns in (
                ('uic_business_archives', 'id,kind,institution_id,contract_id,project_id,unique_no,unique_project_contract,payload_json,row_version,created_at,updated_at'),
                ('uic_business_archive_basic', 'institution_id,payload_json,row_version,updated_at'),
            ):
                self.repository.fetch_all(f'SELECT {columns} FROM {table} LIMIT 0')
            return
        for sql in self.schema_statements(backend):
            self.repository.execute(sql)

    @staticmethod
    def schema_statements(backend):
        """Explicit release DDL; MariaDB never executes it during app startup."""
        blob = 'LONGTEXT' if backend == 'mariadb' else 'TEXT'
        return (f'''CREATE TABLE IF NOT EXISTS uic_business_archives (
            id VARCHAR(36) PRIMARY KEY, kind VARCHAR(16) NOT NULL,
            institution_id VARCHAR(64) NOT NULL, contract_id VARCHAR(36), project_id VARCHAR(36),
            unique_no VARCHAR(104) UNIQUE, unique_project_contract VARCHAR(36) UNIQUE,
            payload_json {blob} NOT NULL, row_version INTEGER NOT NULL,
            created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL)''',
            f'''CREATE TABLE IF NOT EXISTS uic_business_archive_basic (
            institution_id VARCHAR(64) PRIMARY KEY, payload_json {blob} NOT NULL,
            row_version INTEGER NOT NULL, updated_at VARCHAR(40) NOT NULL)''')

    @staticmethod
    def _actor(actor, write=False):
        if not actor or not actor.get('enabled'):
            invalid('请先登录', 403, 'USER_DISABLED')
        if write and not actor.get('is_superadmin'):
            invalid('仅超级管理员可编辑业务档案', 403, 'SUPERADMIN_REQUIRED')

    def _institution(self, institution_id):
        lock = ' FOR UPDATE' if getattr(self.repository, 'backend_name', '') == 'mariadb' and self.repository._transaction_depth else ''
        row = self.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=?' + lock, (str(institution_id),))
        if row is None:
            invalid('机构不存在', 404, 'INSTITUTION_NOT_FOUND')
        return str(row['institution_id'])

    def _normalize(self, kind, values, previous=None):
        if not isinstance(values, dict):
            invalid('档案必须是对象')
        unknown = set(values) - set(FIELDS[kind]) - {'expected_version'}
        if unknown:
            invalid('不支持的字段: ' + ', '.join(sorted(unknown)))
        data = {key: (previous or {}).get(key) for key in FIELDS[kind]}
        if previous is None:
            if kind == 'contracts': data['contract_status'] = '签署中'
            if kind == 'projects': data.update(materials=[], records=[], service_letter=False, acceptance_form=False, delivery_ticket=False)
            if kind == 'orders': data.update(quantity=1, period_mode='project', module_codes=[])
        data.update({k: v for k, v in values.items() if k in FIELDS[kind]})
        for key, value in list(data.items()):
            if key == 'amount':
                if value in (None, ''): data[key] = None; continue
                if isinstance(value, bool): invalid('金额格式错误')
                try: amount = Decimal(str(value))
                except (InvalidOperation, ValueError): invalid('金额格式错误')
                if not amount.is_finite() or amount < 0 or amount >= Decimal('10000000000000000') or amount.as_tuple().exponent < -2:
                    invalid('金额须为非负且最多两位小数，最多18位')
                data[key] = format(amount.quantize(Decimal('.01')), 'f')
            elif key in ('quantity', 'service_days'):
                if value in (None, '') and key == 'service_days': data[key] = None; continue
                if isinstance(value, bool) or not str(value).isdigit() or not 1 <= int(value) <= 1000000:
                    invalid(key + '须为1至1000000整数')
                data[key] = int(value)
            elif key in ('materials', 'records', 'module_codes'):
                if not isinstance(value, list) or len(value) > 100: invalid(key + '须为最多100项列表')
                data[key] = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
            elif key in ('service_letter', 'acceptance_form', 'delivery_ticket'):
                if not isinstance(value, bool): invalid(key + '须为布尔值')
            elif key.endswith('_date') or key in ('service_start', 'service_end'):
                if value in ('', None): data[key] = None; continue
                try:
                    parsed = date.fromisoformat(value)
                    if parsed.isoformat() != value: raise ValueError()
                except (ValueError, TypeError): invalid(key + '须为YYYY-MM-DD日期')
            else:
                if value is None: continue
                if not isinstance(value, str): invalid(key + '须为文本')
                value = value.strip()
                limit = 20000 if key == 'implementation_record' else 10000 if key in ('service_content', 'remark', 'related_order_info', 'related_contract_info', 'contract_info') else 255 if key in ('name', 'contract_name') else 100
                if len(value) > limit: invalid(key + '内容过长')
                data[key] = value or None
        required = {'contracts': ['contract_no', 'csp_no'], 'projects': ['name'], 'orders': ['order_no', 'name', 'amount', 'order_date', 'module_codes']}.get(kind, [])
        for key in required:
            if data[key] is None or data[key] == '' or data[key] == []: invalid(key + '不能为空')
        if data.get('service_start') and data.get('service_end') and data['service_end'] < data['service_start']:
            invalid('服务结束日期不能早于开始日期')
        if kind == 'orders':
            if data['period_mode'] not in ('project', 'custom'): invalid('period_mode仅支持project/custom')
            codes = data['module_codes']
            if any(not isinstance(c, str) or not c.strip() or len(c)>100 for c in codes) or len(set(codes)) != len(codes): invalid('模块代码无效或重复')
            previous_codes = set((previous or {}).get('module_codes') or [])
            for code in codes:
                if code in previous_codes:
                    continue  # Keep historical scope even after a module is disabled.
                if not self.repository.fetch_one('SELECT module_code FROM uic_service_modules WHERE module_code=? AND enabled=1', (code,)):
                    invalid('未知或停用服务模块: '+code)
        if kind == 'projects':
            identities = []
            for material in data['materials']:
                if not isinstance(material, dict) or set(material) - {'material_type_id','material_type_code','material_type','missing','remark'}: invalid('材料字段无效')
                identity = material.get('material_type_id') or material.get('material_type_code') or material.get('material_type')
                if not identity or isinstance(identity, (dict,list)) or material.get('missing') not in (None, True, False): invalid('材料内容无效')
                if material.get('remark') is not None and (not isinstance(material['remark'], str) or len(material['remark'])>2000): invalid('材料备注过长或格式错误')
                identities.append(str(identity))
            if len(set(identities)) != len(identities): invalid('材料类型不能重复')
            for record in data['records']:
                if not isinstance(record, dict): invalid('实施记录须为对象')
                if len(json.dumps(record, ensure_ascii=False)) > 24000: invalid('实施记录过长')
        return data

    @staticmethod
    def _records(data, actor, previous=None):
        if 'records' not in data:
            return
        old = {item.get('id'): item for item in (previous or {}).get('records', [])}
        records = []
        for source in data['records']:
            record_type = source.get('record_type', source.get('type'))
            content = source.get('content', source.get('text'))
            if record_type not in ('报告', '定制化', '丢单原因', '其他'):
                invalid('实施记录类型无效')
            if not isinstance(content, str) or not content.strip() or len(content) > 20000:
                invalid('实施记录内容须为1至20000字')
            existing = old.get(source.get('id'))
            if existing and existing['record_type'] == record_type and existing['content'] == content.strip():
                records.append(existing)
                continue
            now = utc_now_text()
            records.append(dict(id=str(uuid.uuid4()), record_type=record_type, content=content.strip(),
                                actor_user_id=actor.get('user_id'), actor_name=actor.get('display_name') or actor.get('username') or '超级管理员',
                                created_at=now))
        data['records'] = records

    def get_basic(self, *, actor, institution_id):
        self._actor(actor); institution_id = self._institution(institution_id)
        lock = ' FOR UPDATE' if getattr(self.repository, 'backend_name', '') == 'mariadb' and self.repository._transaction_depth else ''
        row = self.repository.fetch_one('SELECT * FROM uic_business_archive_basic WHERE institution_id=?' + lock, (institution_id,))
        data = {key: None for key in BASIC_FIELDS}
        if row: data.update(json.loads(row['payload_json']))
        return dict(data, institution_id=institution_id, row_version=int(row['row_version']) if row else 0, updated_at=row['updated_at'] if row else None)

    def update_basic(self, *, actor, institution_id, values):
        self._actor(actor, True)
        with self.repository.transaction():
            before = self.get_basic(actor=actor, institution_id=institution_id)
            self._version(values, before)
            data = self._normalize('basic', values, before)
            now = utc_now_text()
            self.repository.execute('INSERT INTO uic_business_archive_basic(institution_id,payload_json,row_version,updated_at) VALUES(?,?,?,?) ON CONFLICT(institution_id) DO UPDATE SET payload_json=excluded.payload_json,row_version=excluded.row_version,updated_at=excluded.updated_at', (str(institution_id), json.dumps(data, ensure_ascii=False), before['row_version']+1, now))
            self._audit(actor, 'basic.update', str(institution_id))
        return self.get_basic(actor=actor, institution_id=institution_id)

    @staticmethod
    def _version(values, before):
        if 'expected_version' in values and values['expected_version'] != before['row_version']:
            invalid('档案已被更新，请刷新后重试', 409, 'ARCHIVE_VERSION_CONFLICT')

    def _raw(self, kind, record_id, *, for_update=False):
        if kind not in ('contracts','projects','orders'): invalid('档案类型不存在',404)
        lock = ' FOR UPDATE' if for_update and getattr(self.repository, 'backend_name', '') == 'mariadb' else ''
        row = self.repository.fetch_one('SELECT * FROM uic_business_archives WHERE id=? AND kind=?' + lock, (str(record_id),kind))
        if not row: invalid('档案不存在',404,'ARCHIVE_NOT_FOUND')
        return row

    def _present(self, row):
        data = json.loads(row['payload_json'])
        data.update({k: row[k] for k in ('id','institution_id','contract_id','project_id','created_at','updated_at')})
        data['row_version'] = int(row['row_version'])
        if row['kind'] == 'orders':
            project = json.loads(self._raw('projects', row['project_id'])['payload_json'])
            for field in ('service_start','service_end'):
                data['effective_'+field] = project.get(field) if data['period_mode']=='project' else data.get(field)
        return data

    def get(self, *, actor, kind, record_id):
        self._actor(actor)
        row = self._raw(kind, record_id); self._institution(row['institution_id'])
        return self._present(row)

    def list(self, *, actor):
        self._actor(actor)
        result = dict(contracts=[], projects=[], orders=[])
        for row in self.repository.fetch_all('SELECT a.* FROM uic_business_archives a JOIN uic_institutions i ON i.institution_id=a.institution_id ORDER BY a.created_at,a.id'):
            result[row['kind']].append(self._present(row))
        return result

    def _relations(self, data, institution_id, own_id=None):
        for field in ('history_project_id','renewal_project_id'):
            reference = data.get(field)
            if reference:
                target = self._raw('projects', reference)
                if str(reference)==own_id or target['institution_id']!=institution_id: invalid('项目关联必须指向同机构其他项目')

    def _insert(self, kind, institution_id, data, contract_id=None, project_id=None):
        record_id = str(uuid.uuid4()); now = utc_now_text()
        self._relations(data, institution_id, record_id)
        number = data.get('contract_no') if kind=='contracts' else data.get('order_no') if kind=='orders' else None
        # Scope uniqueness by kind; contracts and orders may share a human number.
        unique_no = kind[0]+':'+number if number else None
        self.repository.execute('INSERT INTO uic_business_archives(id,kind,institution_id,contract_id,project_id,unique_no,unique_project_contract,payload_json,row_version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)', (record_id,kind,institution_id,contract_id,project_id,unique_no,contract_id if kind=='projects' else None,json.dumps(data,ensure_ascii=False),1,now,now))
        return record_id

    def _audit(self, actor, action, target_id):
        self.repository.add_audit(actor_user_id=actor.get('user_id'), action='business_archive.'+action,target_type='business_archive',target_id=target_id)

    def create_bundle(self, *, actor, institution_id, contract, project, orders):
        self._actor(actor, True); institution_id = self._institution(institution_id)
        if not isinstance(orders,list) or not 1 <= len(orders) <= 100: invalid('首批订单须为1至100条')
        try:
            with self.repository.transaction():
                self._institution(institution_id)
                basic = self.get_basic(actor=actor,institution_id=institution_id)
                defaults = {k: basic[k] for k in ('sales_name','pre_sales','customer_success','customer_level','sale_tier')}
                if not isinstance(contract, dict): invalid('Contract must be an object')
                c = self._normalize('contracts',dict(defaults,**contract))
                p = self._normalize('projects',project)
                self._records(p, actor)
                cid=self._insert('contracts',institution_id,c)
                pid=self._insert('projects',institution_id,p,contract_id=cid)
                ids=[self._insert('orders',institution_id,self._normalize('orders',o),contract_id=cid,project_id=pid) for o in orders]
                self._audit(actor,'bundle.create',cid)
        except sqlite3.IntegrityError as exc: invalid('合同或订单编号已存在',409,'ARCHIVE_NUMBER_EXISTS')
        return dict(contract=self.get(actor=actor,kind='contracts',record_id=cid),project=self.get(actor=actor,kind='projects',record_id=pid),orders=[self.get(actor=actor,kind='orders',record_id=i) for i in ids])

    def create_order(self, *, actor, project_id, values):
        self._actor(actor,True)
        try:
            with self.repository.transaction():
                project=self._raw('projects',project_id); self._institution(project['institution_id'])
                record_id=self._insert('orders',project['institution_id'],self._normalize('orders',values),contract_id=project['contract_id'],project_id=str(project_id))
                self._audit(actor,'orders.create',record_id)
        except sqlite3.IntegrityError: invalid('订单编号已存在',409,'ARCHIVE_NUMBER_EXISTS')
        return self.get(actor=actor,kind='orders',record_id=record_id)

    def update(self, *, actor, kind, record_id, values):
        self._actor(actor,True)
        try:
            with self.repository.transaction():
                row=self._raw(kind,record_id); self._institution(row['institution_id'])
                row=self._raw(kind,record_id,for_update=True)
                before=self._present(row); self._version(values,before)
                data=self._normalize(kind,values,before)
                self._records(data, actor, before)
                self._relations(data,row['institution_id'],str(record_id))
                number=data.get('contract_no') if kind=='contracts' else data.get('order_no') if kind=='orders' else None
                self.repository.execute('UPDATE uic_business_archives SET payload_json=?,unique_no=?,row_version=?,updated_at=? WHERE id=?', (json.dumps(data,ensure_ascii=False),kind[0]+':'+number if number else None,before['row_version']+1,utc_now_text(),str(record_id)))
                self._audit(actor,kind+'.update',str(record_id))
        except sqlite3.IntegrityError: invalid('合同或订单编号已存在',409,'ARCHIVE_NUMBER_EXISTS')
        return self.get(actor=actor,kind=kind,record_id=record_id)
