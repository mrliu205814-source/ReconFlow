"""Explicit, fingerprinted backfill of previously applied OPS phishing words."""
import hashlib
import json
import os
from pathlib import Path

from .ops_phishing_keyword_sync import body_identity, sync_phishing_body_keyword
from .repository import utc_now_text
from .service import UICError


class OpsPhishingBodyBackfill:
    def __init__(self, ops_service):
        self.ops = ops_service
        self.repository = ops_service.repository

    def plan(self):
        evidence = {}
        reviews = self.repository.fetch_all(
            'SELECT r.review_id,r.institution_id,r.ops_tenant_id,r.payload_json,r.draft_payload_json '
            'FROM uic_ops_sync_reviews r JOIN uic_institutions i ON i.institution_id=r.institution_id '
            "WHERE r.review_status='approved' AND r.apply_status IN ('applied_auto','applied_manual') "
            'AND r.deleted_at IS NULL AND i.ops_tenant_id=r.ops_tenant_id ORDER BY r.review_id'
        )
        for review in reviews:
            payload = self.ops._effective_payload(review)
            for item in (payload.get('update') or {}).get('keywords', []):
                if (item.get('keyword_type') == '关注词'
                        and 'phishing_website' in self.ops._keyword_module_codes(item)):
                    value = str(item.get('keyword') or '').strip()
                    if value:
                        evidence.setdefault((review['institution_id'], value), []).append(review['review_id'])
        raw = self.repository.fetch_all(
            'SELECT k.*,i.name AS institution_name,i.ops_tenant_id FROM uic_keyword_configs k '
            'JOIN uic_institutions i ON i.institution_id=k.institution_id '
            "WHERE k.module_code='phishing_website' AND k.keyword_kind='monitor' AND k.deleted_at IS NULL "
            "AND (k.source_code IS NULL OR k.source_code IN ('','ops_sync')) ORDER BY k.keyword_id"
        )
        grouped = {}
        for row in raw:
            proofs = evidence.get((row['institution_id'], row['keyword']))
            if proofs:
                key = (row['institution_id'], body_identity(row['keyword']))
                group = grouped.setdefault(key, {'institution_id':row['institution_id'],
                    'institution_name':row['institution_name'],'ops_tenant_id':row['ops_tenant_id'],
                    'keyword':row['keyword'],'normalized_value':key[1],'enabled':False,'rows':[],'review_ids':[]})
                group['enabled'] = group['enabled'] or bool(row['enabled'])
                group['rows'].append(row)
                group['review_ids'].extend(proofs)
        typed = self.repository.fetch_all('SELECT * FROM uic_survey_keywords ORDER BY survey_keyword_id')
        typed_keys = {(row['institution_id'],body_identity(row['keyword'])) for row in typed}
        targets = []
        for key,group in sorted(grouped.items()):
            if key not in typed_keys:
                group['review_ids'] = sorted(set(group['review_ids']))
                targets.append(group)
        digest = hashlib.sha256(json.dumps(targets,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()
        return {'create_count':len(targets),'enabled_count':sum(r['enabled'] for r in targets),
                'disabled_count':sum(not r['enabled'] for r in targets),'targets':targets,'fingerprint':digest}

    def apply(self, *, actor, expected_fingerprint, backup_path):
        self.ops._require_superadmin(actor)
        initial = self.plan()
        if initial['fingerprint'] != expected_fingerprint:
            raise UICError(status=409,code='OPS_BODY_PLAN_CHANGED',message='OPS Body 补齐范围已变化，请重新预览')
        with self.repository.transaction() as connection:
            # Lock parent identity and both keyword sets before validating again.
            for institution_id in sorted({r['institution_id'] for r in initial['targets']}):
                for sql in ('SELECT institution_id FROM uic_institutions WHERE institution_id=?',
                            'SELECT keyword_id FROM uic_keyword_configs WHERE institution_id=?',
                            'SELECT survey_keyword_id FROM uic_survey_keywords WHERE institution_id=?'):
                    connection.execute(self.ops._for_update(sql),(institution_id,)).fetchall()
            current = self.plan()
            if current['fingerprint'] != expected_fingerprint:
                raise UICError(status=409,code='OPS_BODY_PLAN_CHANGED',message='OPS Body 补齐范围已变化，请重新预览')
            backup_path = Path(backup_path)
            raw = json.dumps({'created_at':utc_now_text(),'plan':current},ensure_ascii=False,indent=2,default=str).encode()
            with os.fdopen(os.open(backup_path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as stream:
                stream.write(raw);stream.flush();os.fsync(stream.fileno())
            created = []
            for target in current['targets']:
                institution = {'institution_id':target['institution_id'],'name':target['institution_name']}
                outcome = sync_phishing_body_keyword(connection,institution,target['keyword'],actor_user_id=actor['user_id'])
                if outcome != 'created':
                    raise UICError(status=409,code='OPS_BODY_PLAN_CHANGED',message='测绘关键词已变化，请重新预览')
                row = connection.execute("SELECT survey_keyword_id,enabled FROM uic_survey_keywords WHERE institution_id=? AND field_type='body' AND normalized_value=?",(target['institution_id'],target['normalized_value'])).fetchone()
                if row is None or bool(row['enabled']) != target['enabled']:
                    raise UICError(status=409,code='OPS_BODY_STATE_CHANGED',message='关键词启停状态已变化，请重新预览')
                created.append(int(row['survey_keyword_id']))
            self.repository.add_audit_in_transaction(connection,actor_user_id=actor['user_id'],
                action='ops_sync.phishing_body_backfill',target_type='maintenance',target_id=expected_fingerprint,
                detail={'created_count':len(created),'created_ids':created,'backup_path':str(backup_path),
                        'backup_sha256':hashlib.sha256(raw).hexdigest()})
        return {'created_count':len(created),'created_ids':created,'fingerprint':expected_fingerprint,
                'backup_path':str(backup_path),'backup_sha256':hashlib.sha256(raw).hexdigest()}
