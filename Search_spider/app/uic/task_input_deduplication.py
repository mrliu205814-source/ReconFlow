"""Remove repeated execution inputs from a freshly constructed organization request."""
from .scheduled_survey_window import COMPLETED_CALENDAR_DAYS, survey_datetime


def input_text(item):
    if isinstance(item,dict):
        item = item.get('value') or item.get('keyword') or item.get('query')
    return str(item or '').strip()


def input_moment(value, *, date_only=False):
    if not value:
        return ''
    try:
        moment = survey_datetime(value)
        return (moment.date() if date_only else moment).isoformat()
    except (TypeError, ValueError):
        return str(value)


def window_bounds(window, platform):
    return tuple(input_moment((window or {}).get(key),date_only=platform=='hunter')
                 for key in ('start_time','end_time'))


def unique_inputs(organization):
    """Keep the first identity for each selected source, value and first window."""
    seen = {}
    def retain(items, scope):
        kept = []
        for item in items or ():
            text = input_text(item)
            option = item.get('es_query_param') if isinstance(item,dict) and scope[:2]==('survey','es') else None
            key = (*scope,option,text)
            if text and key in seen:
                first = seen[key]
                if isinstance(item,dict) and isinstance(first,dict) and item.get('_uic_keyword_origins'):
                    origins = first.setdefault('_uic_keyword_origins',[])
                    origins.extend(origin for origin in item['_uic_keyword_origins'] if origin not in origins)
                continue
            kept.append(item)
            seen[key] = item
        return kept

    for source in organization.get('search_tasks') or []:
        engine = str(source.get('engine') or '').strip().lower()
        engine = {'cloud_google':'google','so':'so360','360':'so360'}.get(engine,engine)
        for group in [*(source.get('keyword_groups') or []),source]:
            if 'keywords' in group:
                group['keywords'] = retain(group['keywords'],('search',engine,group.get('keyword_type') or ''))
    for source in organization.get('survey_tasks') or []:
        platform = str(source.get('platform') or '').strip().lower()
        if platform == 'kafka_consumer':
            platform = 'es'
        for batch in [*(source.get('query_batches') or []),source]:
            if 'queries' in batch:
                window = batch.get('time') or {}
                bounds = ((COMPLETED_CALENDAR_DAYS,) if window.get('time_mode') == COMPLETED_CALENDAR_DAYS
                          else window_bounds(window,platform))
                batch['queries'] = retain(batch['queries'],('survey',platform,*bounds))
    return organization
