"""External candidates derived from the scheduled collection volume chart."""

import base64
import binascii
import hashlib
import hmac
import io
import json
from functools import lru_cache
from itertools import islice
from datetime import date, datetime, timedelta

from openpyxl import Workbook

from .collection_info_parser import digest, task_content_entry_id
from .collection_volume import QUANTITY_BAND_MINIMUMS, UNKNOWN_REASONS, CollectionVolume
from .cursor_progress_chart import _query_text, overview_receipt_fields
from .task_parameters import read_task_parameters
from .ds_survey import DS_PLATFORM, normalized_official_domains, official_domain_values, normalize_official_domain
from .external_data_service import Download, _xlsx_cell, _xlsx_parts
from .institution_core_keyword_service import STATEMENT_TABLE
from .institution_task_library import library_target
from .schedule_expression import SHANGHAI_TZ
from .scheduled_history_retention import QUERY_HISTORY_DAYS
from .service import UICError
from .survey_condition_builder import SURVEY_PLATFORMS


PLATFORMS = SURVEY_PLATFORMS | {DS_PLATFORM}
DATE_PLATFORMS = {DS_PLATFORM, "hunter"}
RESULT_LABELS = {"succeeded": "采集完成", "partial": "部分完成", "failed": "采集失败"}


def invalid(message):
    return UICError(status=400, code="COLLECTION_OPTIMIZATION_INVALID", message=message)


def _date(value):
    try:
        parsed = date.fromisoformat(value)
        if value == parsed.isoformat():
            return parsed
    except (ValueError, TypeError):
        pass
    raise invalid("请按 YYYY-MM-DD 提供日期")


def _local_timestamp(value, *, date_only=False, minutes=False):
    if value is None:
        return None
    if len(value) == 10:
        return value
    parsed = datetime.fromisoformat(value).astimezone(SHANGHAI_TZ)
    if date_only:
        return parsed.date().isoformat()
    return parsed.isoformat(sep=" ", timespec="minutes" if minutes else "seconds")[:16 if minutes else 19]


def _match_formatter():
    # Request-local, bounded timestamp reuse. No candidate or credential
    # data is shared between export snapshots.
    stamp = lru_cache(maxsize=4096)(_local_timestamp)

    @lru_cache(maxsize=2048)
    def single(start, left, right):
        return overview_receipt_fields([{"started_at": start, "window_start": left, "window_end": right}])

    def format_match(item):
        receipts = item["receipts"]
        if len(receipts) == 1:
            receipt = receipts[0]
            times = tuple(receipt.get(key) for key in ("started_at", "window_start", "window_end"))
            if all(value is None or isinstance(value, str) and len(value) <= 80 for value in times):
                fields = single(*times)
            else:
                fields = overview_receipt_fields([receipt])
        else:
            fields = overview_receipt_fields(receipts)
        return match_record({**item, **fields}, stamp)
    return format_match


def match_record(item, stamp=_local_timestamp):
    dates = item["platform"] in DATE_PLATFORMS
    windows = list(dict.fromkeys((stamp(window["start"], date_only=dates),
                                 stamp(window["end"], date_only=dates))
                                for window in item["windows"]))
    return {"run_id": item["run_id"], "schedule_id": item["schedule_id"], "quantity": item["quantity"],
            "windows": [{"start": start, "end": end} for start, end in windows],
            "started_at": stamp(item["started_at"], minutes=True),
            "planned_at": stamp(item["planned_at"]),
            "status": item["status"], "execution_result": RESULT_LABELS[item["status"]],
            **({"unknown_reason": item["unknown_reason"], "unknown_reason_label": UNKNOWN_REASONS[item["unknown_reason"]]}
               if item.get("unknown_reason") else {})}


class _MatchBuffer:
    """Store retained matches once as UTF-8, without retaining receipt trees."""

    def __init__(self):
        self.data = io.BytesIO()

    def append(self, match):
        self.data.write(json.dumps(match, ensure_ascii=False).encode())
        self.data.write(b"\n")

    def __iter__(self):
        self.data.seek(0)
        for line in self.data:
            yield json.loads(line)

    def write_json(self, output):
        # Newlines inside strings are escaped by json.dumps.
        output.write(self.data.getvalue().rstrip(b"\n").replace(b"\n", b", "))
        self.data.close()


def _json_download(data):
    # Preserve key order, spacing and UTF-8 bytes of the original protocol,
    # including optional DS metadata after the matches array.
    output = io.BytesIO()
    header = {key: value for key, value in data.items() if key != "items"}
    output.write(json.dumps(header, ensure_ascii=False).encode()[:-1])
    output.write(b', "items": [')
    for index, item in enumerate(data["items"]):
        if index:
            output.write(b", ")
        matches = item["matches"]
        encoded = json.dumps({**item, "matches": []}, ensure_ascii=False).encode()
        left, right = encoded.split(b'"matches": []', 1)
        output.write(left + b'"matches": [')
        matches.write_json(output)
        output.write(b"]" + right)
    output.write(b"]}")
    return Download("collection-volume.json", "application/json", output.getvalue())


class CollectionOptimization:
    def __init__(self, repository, signing_key, *, now=None):
        self.repository = repository
        self.signing_key = signing_key.encode()
        self.chart = CollectionVolume(repository, now=now)

    def _signed_candidate(self, institution, platform, source, identifier, version, query, *, phrase=False):
        data = json.dumps([institution, platform, source, identifier, version, digest(query), phrase], separators=(",", ":")).encode()
        encoded = base64.urlsafe_b64encode(data).decode().rstrip("=")
        return f"{encoded}.{self._signature(encoded)}"

    def _signature(self, encoded):
        return hmac.new(self.signing_key, b"uic-collection-optimization:" + encoded.encode(), hashlib.sha256).hexdigest()

    def candidate(self, value, expected_version):
        if not isinstance(value, str) or len(value) > 2048 or "." not in value:
            raise invalid("请提供拉取结果中的候选标识")
        encoded, signature = value.split(".", 1)
        if not signature.isascii() or not hmac.compare_digest(signature, self._signature(encoded)):
            raise invalid("候选标识无效，请重新拉取")
        try:
            institution, platform, source, identifier, version, query_digest, phrase = json.loads(
                base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        except (ValueError, TypeError, binascii.Error) as error:
            raise invalid("候选标识无效，请重新拉取") from error
        if not isinstance(expected_version, str) or expected_version != version:
            raise invalid("请提供与候选标识对应的配置版本")
        return institution, platform, source, identifier, query_digest, phrase

    def _filters(self, filters):
        fields = {"min_quantity", "max_quantity", "start_date", "end_date", "institution_name", "platform", "format", "ds_input_type", "unknown_reason"}
        if filters.get("ds_input_type", "official_domain") not in ("official_domain", "expression", "all"):
            raise invalid("DS 输入类型无效")
        if set(filters) - fields:
            raise invalid("包含不支持的筛选字段")
        today = self.chart.today
        yesterday = today - timedelta(days=1)
        start = _date(filters["start_date"]) if "start_date" in filters else None
        end = _date(filters["end_date"]) if "end_date" in filters else None
        start, end = start or end or yesterday, end or start or yesterday
        if not today - timedelta(days=QUERY_HISTORY_DAYS - 1) <= start <= end <= today:
            raise invalid(f"请选择近 {QUERY_HISTORY_DAYS} 天内有效的起止日期")
        minimums = {str(value): value for value in QUANTITY_BAND_MINIMUMS}
        maximums = {str(value - 1): value - 1 for value in QUANTITY_BAND_MINIMUMS[1:]}
        minimum, maximum = filters.get("min_quantity"), filters.get("max_quantity")
        if (minimum is not None and minimum not in minimums) or (maximum is not None and maximum not in maximums):
            raise invalid("数量上下限须对应采集数量图的档位边界")
        lower = minimums[minimum] if minimum is not None else (200 if maximum is not None else None)
        upper = maximums[maximum] if maximum is not None else None
        if upper is not None and lower > upper:
            raise invalid("数量下限不能大于上限，查询 0–199 请指定 min_quantity=0")
        if "unknown_reason" in filters and (lower is not None or filters["unknown_reason"] not in UNKNOWN_REASONS
                                             or filters["unknown_reason"] == "platform_only"):
            raise invalid("未知原因仅适用于不传数量上下限的逐语句查询，请检查原因代码")
        platform = filters.get("platform")
        if platform is not None and platform not in PLATFORMS:
            raise invalid("平台无效")
        name = filters["institution_name"].strip() if "institution_name" in filters else None
        if name == "":
            raise invalid("机构名称不能为空")
        file_format = filters.get("format", "json")
        if file_format not in {"xlsx", "json"}:
            raise invalid("请选择 xlsx 或 json")
        return start, end, lower, upper, platform, name, file_format

    def _records(self, start, end, name, platform):
        scopes = [None]
        if name is not None:
            rows = self.repository.fetch_all(
                "SELECT institution_id,name FROM uic_institutions WHERE name=?", (name,))
            scopes = [("institution", row["institution_id"]) for row in rows if row["name"] == name]
        # The chart loads all raw receipts for its range. Keep each read at
        # most a week, merging matching runs across chunks by configuration ID.
        while start <= end:
            last = min(end, start + timedelta(days=6))
            for scope in scopes:
                yield from self.chart._records(start, last, scope, queries_only=True, platform=platform)
            start = last + timedelta(days=1)

    def _load_catalogs(self, ids, catalogs, institutions, platform):
        marks = ",".join("?" for _ in ids)
        catalogs.update((iid, {}) for iid in ids)
        for row in self.repository.fetch_all(
                f"SELECT institution_id,ops_tenant_id FROM uic_institutions WHERE institution_id IN ({marks})", ids):
            institutions[row["institution_id"]] = row
        selected = " AND platform=?" if platform else ""
        params = ids + ((platform,) if platform else ())
        for row in self.repository.fetch_all(
                f"SELECT * FROM uic_survey_queries WHERE institution_id IN ({marks}) AND enabled=1" + selected, params):
            catalog = catalogs[row["institution_id"]]
            target = library_target("survey_query", row)
            metadata = self.repository.decode_json(row.get("generated_from"), {}) or {}
            phrase = row["platform"] == "es" and isinstance(metadata, dict) and metadata.get("es_query_param") == "phrase"
            catalog[row["platform"], target["id"]] = (row["query"], target, phrase)
        for row in self.repository.fetch_all(
                f"SELECT * FROM {STATEMENT_TABLE} WHERE institution_id IN ({marks}) AND deleted_at IS NULL" + selected, params):
            institution = row["institution_id"]
            catalog = catalogs[institution]
            target = library_target("imported", row)
            identity = task_content_entry_id(institution, "survey", row["platform"], ["import", target["id"]])
            catalog[row["platform"], f"binding:{identity}"] = (row["query_text"], target, False)
        if platform is None or platform == DS_PLATFORM:
            for row in self.repository.fetch_all(
                    f"SELECT institution_id,profile_json FROM uic_institution_profiles WHERE institution_id IN ({marks})", ids):
                institution = row["institution_id"]
                profile = self.repository.decode_json(row["profile_json"], {})
                for domain in normalized_official_domains(official_domain_values(profile)):
                    identity = task_content_entry_id(institution, "survey", DS_PLATFORM, ["official_domain", domain])
                    target = {"source": "official_domain", "id": domain, "revision": digest([institution, DS_PLATFORM, domain])}
                    catalogs[institution][DS_PLATFORM, f"binding:{identity}"] = (domain, target, False)

    def _matches(self, start, end, name, platform, lower, upper, unknown_reason=None):
        for _, item in self._records(start, end, name, platform):
            if unknown_reason and item["unknown_reason"] != unknown_reason:
                continue
            quantity = item["quantity"]
            if platform is not None and item["platform"] != platform:
                continue
            if (quantity is None) != (lower is None):
                continue
            if quantity is not None and (quantity < lower or (upper is not None and quantity > upper)):
                continue
            item["query"] = next((value for unit in item.pop("slices")
                                  if (value := _query_text(read_task_parameters(unit["query_json"])))), None)
            if item["query"]:
                yield item

    def _prefetch(self, matches, catalogs, institutions, platform):
        while batch := list(islice(matches, 1024)):
            missing = tuple(dict.fromkeys(item["institution_id"] for item in batch if item["institution_id"] not in catalogs))
            for offset in range(0, len(missing), 128):
                self._load_catalogs(missing[offset:offset + 128], catalogs, institutions, platform)
            yield from batch

    def download(self, filters):
        data, file_format = self._collect(filters, _MatchBuffer)
        if file_format == "json":
            return _json_download(data)
        return encode_collection_export(data, file_format)

    def export(self, filters):
        return self._collect(filters, list)

    def _collect(self, filters, match_factory):
        start, end, lower, upper, platform, name, file_format = self._filters(filters)
        candidates, catalogs, institutions = {}, {}, {}
        format_match = _match_formatter()
        with self.repository.preview_read_transaction():
            matches = self._matches(start, end, name, platform, lower, upper, filters.get("unknown_reason"))
            for item in self._prefetch(matches, catalogs, institutions, platform):
                iid, engine = item["institution_id"], item["platform"]
                query_id = str(item["query_id"])
                if engine == DS_PLATFORM:
                    domain = normalize_official_domain(item["query"])
                    kind = "official_domain" if domain else "expression"
                    if filters.get("ds_input_type", "official_domain") not in ("all", kind):
                        continue
                    if domain:
                        query_id = "binding:" + task_content_entry_id(iid, "survey", DS_PLATFORM, ["official_domain", domain])
                current = catalogs[iid].get((engine, query_id))
                if not current:
                    continue
                query, target, phrase = current
                if query != item["query"]:
                    continue
                key = (iid, engine, query_id)
                if key not in candidates:
                    version = target["revision"]
                    candidates[key] = {"candidate_id": self._signed_candidate(iid, engine, target["source"], target["id"], version, query, phrase=phrase),
                                       "expected_version": version, "institution_id": iid, "institution_name": item["institution_name"],
                                       "opsid": institutions[iid]["ops_tenant_id"], "platform": engine, "original_query": query, "matches": match_factory()}
                    if engine == DS_PLATFORM and "ds_input_type" in filters:
                        candidates[key]["ds_input_type"] = kind
                candidates[key]["matches"].append(format_match(item))
        items = sorted(candidates.values(), key=lambda row: (row["institution_name"], row["institution_id"], row["platform"], row["original_query"]))
        return {"timezone": "Asia/Shanghai", "start_date": start.isoformat(), "end_date": end.isoformat(),
                "min_quantity": lower, "max_quantity": upper, "total": len(items), "items": items}, file_format


def encode_collection_export(data, file_format):
    if file_format == "json":
        body = json.dumps(data, ensure_ascii=False).encode()
        return Download("collection-volume.json", "application/json", body)
    book = Workbook(write_only=True)
    statements = book.create_sheet("语句")
    matches = book.create_sheet("命中记录")
    fields = ("candidate_id", "expected_version", "institution_name", "institution_id", "opsid", "platform")
    typed = any("ds_input_type" in item for item in data["items"])
    statement_rows = [(item, _xlsx_parts(item["original_query"])) for item in data["items"]]
    parts = max((len(query_parts) for _, query_parts in statement_rows), default=1)
    statements.append(["候选标识", "配置版本", "所属机构", "ReconFlow 机构 ID", "机构 OPS ID", "所属平台", "原语句",
                       *(f"原语句（续{i}）" for i in range(2, parts + 1)), *(["DS 输入类型"] if typed else [])])
    matches.append(["候选标识", "任务 ID", "执行 ID", "采集数量", "采集范围", "采集时间", "计划触发时间", "执行结果", "数量未知原因"])
    for item, query_parts in statement_rows:
        statements.append([_xlsx_cell(statements, value) for value in [*(item[k] for k in fields), *query_parts, *([""] * (parts - len(query_parts)) + [item.get("ds_input_type", "")] if typed else [])]])
        for match in item["matches"]:
            windows = "\n".join(f"{window['start']} 至 {window['end']}" for window in match["windows"])
            values = (item["candidate_id"], match["schedule_id"], match["run_id"], match["quantity"], windows,
                      match["started_at"], match["planned_at"], match["execution_result"], match.get("unknown_reason_label"))
            matches.append([_xlsx_cell(matches, value) for value in values])
    with io.BytesIO() as output:
        book.save(output)
        return Download("collection-volume.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", output.getvalue())
