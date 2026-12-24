"""Page overview detail groups and their records in a consistent read snapshot."""

from collections import OrderedDict
from concurrent.futures import Future
from threading import Lock
import json


class OverviewGroupCache:
    """Share compact platform buckets across readers of the same database snapshot."""
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = Lock()

    def read(self, key, load):
        with self.lock:
            future = self.entries.get(key)
            owner = future is None
            if owner:
                future = self.entries[key] = Future()
                if len(self.entries) > 16:
                    self.entries.popitem(last=False)
            else:
                self.entries.move_to_end(key)
        if owner:
            try:
                future.set_result(load())
            except Exception as error:
                future.set_exception(error)
                with self.lock:
                    if self.entries.get(key) is future:
                        del self.entries[key]
        return future.result()


def _pagination(total, page, page_size):
    pages = max(1, (total + page_size - 1) // page_size)
    return {"page": min(max(1, page), pages), "pages": pages, "page_size": page_size, "total": total}


def _group_page(buckets, page, page_size, waiting, q, platform):
    # Each bucket is one (institution, platform), independent of statement volume.
    groups, platforms = {}, set()
    query = q.lower()
    for bucket in buckets:
        source = bucket["platform"]
        if source:
            platforms.add(source)
        if (platform and platform != source) or query not in bucket["institution_name"].lower():
            continue
        identifier = bucket["institution_id"]
        group = groups.get(identifier)
        if group is None:
            groups[identifier] = {key: bucket[key] for key in ("institution_id", "institution_name", "count", "display_at")}
        else:
            group["count"] += bucket["count"]
            group["display_at"] = (min if waiting else max)(group["display_at"], bucket["display_at"])

    ordered = sorted(groups.values(), key=lambda group: group["institution_id"])
    ordered.sort(key=lambda group: group["display_at"], reverse=not waiting)
    pagination = _pagination(len(ordered), page, page_size)
    offset = (pagination["page"] - 1) * page_size
    return {"items": ordered[offset:offset + page_size], "pagination": pagination,
            "record_total": sum(group["count"] for group in ordered), "platforms": sorted(platforms)}


def group_projected_details(repo, table, chart, day, categories, *, page, page_size, waiting, q, platform,
                            institution_id, cache=None, version=None, unknown_reason=""):
    marks = ",".join("?" for _ in categories)
    where = f"FROM {table} WHERE chart=? AND day=? AND category IN ({marks})"
    args = (chart, day, *categories)
    if unknown_reason:
        where += " AND json_extract(payload,'$.unknown_reason')=?"
        args += (unknown_reason,)
    # The MariaDB adapter unquotes these JSON scalars. JSON null is "null"
    # there and SQL NULL on SQLite. Times are normalized Beijing ISO strings.
    source = "json_extract(payload,'$.platform')"
    name = "json_extract(payload,'$.institution_name')"
    clock = "planned_at" if waiting else "COALESCE(NULLIF(json_extract(payload,'$.started_at'),'null'),planned_at)"
    if not institution_id:
        leading = "MIN" if waiting else "MAX"
        def load():
            return repo.fetch_all(
                f"SELECT institution_id,MIN({name}) AS institution_name,{source} AS platform,"
                f"COUNT(*) AS count,{leading}({clock}) AS display_at {where} GROUP BY institution_id,platform", args,
            )

        rows = cache.read((version, chart, day, categories, unknown_reason), load) if cache is not None else load()
        return _group_page(rows, page, page_size, waiting, q, platform)

    where += " AND institution_id=?"
    args += (institution_id,)
    if q:
        row = repo.fetch_one(f"SELECT {name} AS institution_name {where} LIMIT 1", args)
        if not row or q.lower() not in row["institution_name"].lower():
            return {"items": [], "pagination": _pagination(0, page, page_size)}
    if platform:
        where += f" AND HEX({source})=HEX(?)"
        args += (platform,)
    total = repo.fetch_one(f"SELECT COUNT(*) AS n {where}", args)["n"]
    pagination = _pagination(int(total), page, page_size)
    offset = (pagination["page"] - 1) * page_size
    order = "planned_at" if waiting else f"{clock} DESC,planned_at"
    rows = repo.fetch_all(
        f"SELECT payload {where} ORDER BY {order},schedule_id,ordinal,category LIMIT ? OFFSET ?",
        (*args, page_size, offset),
    )
    return {"items": [json.loads(row["payload"]) for row in rows], "pagination": pagination}


def group_live_details(rows, categories, *, page, page_size, waiting, q, platform, institution_id, unknown_reason=""):
    buckets, records = {}, []
    for _, task, category, ordinal, item in rows:
        if category not in categories or (unknown_reason and item.get("unknown_reason") != unknown_reason):
            continue
        identifier = task["institution_id"]
        name, source = task["institution_name"], item["platform"]
        display_at = item["planned_at"] if waiting else item.get("started_at") or item["planned_at"]
        if institution_id:
            if identifier != institution_id or (platform and source != platform) or q.lower() not in name.lower():
                continue
            tie = (item["planned_at"], item["schedule_id"], ordinal, category)
            records.append((display_at, tie, item))
        else:
            key = identifier, source
            bucket = buckets.get(key)
            if bucket is None:
                buckets[key] = {"institution_id": identifier, "institution_name": name, "platform": source,
                                "count": 1, "display_at": display_at}
            else:
                bucket["count"] += 1
                bucket["display_at"] = (min if waiting else max)(bucket["display_at"], display_at)

    if not institution_id:
        return _group_page(buckets.values(), page, page_size, waiting, q, platform)
    records.sort(key=lambda row: row[1])
    records.sort(key=lambda row: row[0], reverse=not waiting)
    pagination = _pagination(len(records), page, page_size)
    offset = (pagination["page"] - 1) * page_size
    return {"items": [item for _, _, item in records[offset:offset + page_size]], "pagination": pagination}
