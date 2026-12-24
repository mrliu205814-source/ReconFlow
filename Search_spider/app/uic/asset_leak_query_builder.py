"""Google query expansion matching the legacy asset-leak collector."""
from __future__ import annotations

from urllib.parse import urlsplit

DEFAULT_ASSET_LEAK_SITE_DOMAINS = ('github', 'gitee', 'gitlab', 'gitcode', 'csdn')


def expand_asset_search_tasks(repository, search_tasks: list[dict], *, source_buckets: dict | None = None) -> list[dict]:
    """Expand only Google source-code groups, retaining original keyword IDs."""
    for task in search_tasks:
        if task.get('engine') not in {'google', 'cloud_google'}:
            continue
        task['engine'] = 'google'
        for group in task.get('keyword_groups') or []:
            if group.get('keyword_type') != 'asset_leak_source_code':
                continue
            rows = []
            for keyword in group.get('keywords') or []:
                if source_buckets is not None and 'keyword_id' not in keyword:
                    rows.append((keyword, None))
                    continue
                row = {'source_keyword_bucket': source_buckets.get(int(keyword['keyword_id']))} if source_buckets is not None else repository.fetch_one(
                    'SELECT source_keyword_bucket FROM uic_keyword_configs WHERE keyword_id=?',
                    (keyword['keyword_id'],),
                ) or {}
                rows.append((keyword, row.get('source_keyword_bucket')))
            domains = [item['value'] for item, bucket in rows if bucket == 'asset_leak_site_domain']
            expanded = []
            seen = set()
            for keyword, bucket in rows:
                if bucket == 'asset_leak_site_domain':
                    continue
                queries = [keyword['value']] if 'keyword_id' not in keyword else build_asset_leak_queries([keyword['value']], domains)
                for query in queries:
                    if query not in seen:
                        seen.add(query)
                        expanded.append({**keyword, 'value': query})
            group['keywords'] = expanded
        task['keyword_groups'] = [group for group in task.get('keyword_groups') or [] if group.get('keywords')]
    return [task for task in search_tasks if task.get('keyword_groups')]


def normalize_site_domain(value: str) -> str:
    domain = str(value or '').strip().lower()
    if domain.startswith('site:'):
        domain = domain[5:].strip()
    if '://' in domain:
        domain = (urlsplit(domain).hostname or '').strip().lower()
    domain = domain.strip().strip('/').rstrip('.')
    return f'{domain}.com' if domain and '.' not in domain else domain


def build_asset_leak_queries(keywords: list[str], site_domains: list[str] | None = None) -> list[str]:
    domains = list(dict.fromkeys(normalize_site_domain(value) for value in (
        site_domains or DEFAULT_ASSET_LEAK_SITE_DOMAINS
    )))
    queries = []
    seen = set()
    for keyword in keywords:
        clean = str(keyword or '').strip()
        if not clean:
            continue
        safe = clean.replace('"', '\\"')
        for domain in domains:
            if not domain:
                continue
            query = f'"{safe}" site:{domain}'
            if query not in seen:
                seen.add(query)
                queries.append(query)
    return queries
