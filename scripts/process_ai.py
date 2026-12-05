"""Process saved Apple episodes without fetching Apple account data."""
import argparse
import os
import re
from sync import Notion, required, text_value, run_ai, safe_error


def episode_date(page):
    """Prefer 最近收听时间; fall back to 发布时间 when empty."""
    props = page.get('properties', {})
    listened = (props.get('最近收听时间', {}).get('date') or {}).get('start') or ''
    if listened:
        return listened
    return (props.get('发布时间', {}).get('date') or {}).get('start') or ''


def filter_pages_by_since(pages, since_date):
    since = (since_date or '').strip()
    if not since:
        return pages
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', since):
        raise ValueError('AI_SINCE_DATE must be YYYY-MM-DD')
    matched = [p for p in pages if episode_date(p)[:10] >= since]
    print(f'AI filter: since_date={since}, matched {len(matched)} episodes (from {len(pages)})', flush=True)
    return matched


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    required('SILICONFLOW_API_KEY');required('DEEPSEEK_API_KEY')
    notion=Notion();notion.prepare()
    pages=list(notion.index('Episode','Eid').values())
    pages=filter_pages_by_since(pages,os.getenv('AI_SINCE_DATE',''))
    pages.sort(key=episode_date,reverse=True)
    synced=[(page,{'id':text_value(page,'Eid').removeprefix('apple:'),
        'attributes':{'assetUrl':text_value(page,'音频'),'name':text_value(page,'标题'),
                      'url':(page['properties'].get('链接',{}).get('url') or '')}}) for page in pages]
    failures=run_ai(notion,synced)
    blocked=getattr(notion,'_last_ai_stats',{}).get('blocked',0)
    if failures and blocked:
        raise RuntimeError(f'{failures} AI tasks failed and {blocked} audio unavailable after Plan A & B; see AI状态 in Notion')
    if failures:
        raise RuntimeError(f'{failures} AI tasks failed; saved transcripts can resume')
    if blocked:
        raise RuntimeError(f'{blocked} audio unavailable after Plan A & B; see AI状态 in Notion')


if __name__=='__main__':
    try:main()
    except Exception as error:
        print('AI processing failed: '+safe_error(error));raise SystemExit(1)
