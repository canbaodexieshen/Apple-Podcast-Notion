"""Public Xiaoyuzhou webpage fallback (Plan B) when primary audio download fails.

Uses only unauthenticated public podcast pages (no Xiaoyuzhou account/login/cookies).
"""
import json
import re
from urllib.parse import urlsplit

import requests

PUBLIC_WEB_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
}
XYZ_PID_RE = re.compile(r'^[0-9a-f]{24}$')
NEXT_DATA_RE = re.compile(r'<script\s+id="__NEXT_DATA__"\s+type="application/json">(.*?)</script>', re.S)


def normalize_title(text):
    return re.sub(r'[\s\W_]+', '', str(text or '').lower())


def podcast_page_pids(notion):
    """Map Notion Podcast page ID -> Pid text (cached per Notion instance)."""
    if notion is None or not hasattr(notion, 'dbs') or 'Podcast' not in getattr(notion, 'dbs', {}):
        return {}
    cache = getattr(notion, '_podcast_pids', None)
    if cache is not None:
        return cache
    from sync import text_value
    mapping = {}
    for page in notion.paginate('databases/' + notion.dbs['Podcast'] + '/query', {}):
        mapping[page['id'].replace('-', '')] = text_value(page, 'Pid').strip()
    notion._podcast_pids = mapping
    return mapping


def xiaoyuzhou_pid_for_episode(notion, page, row):
    """Resolve a 24-hex Xiaoyuzhou podcast ID from Notion Podcast.Pid or config aliases."""
    from sync import podcast_aliases
    aliases = podcast_aliases()
    # 1. Check Apple show relationship if present in row (from live Apple fetch).
    shows = row.get('relationships', {}).get('podcast', {}).get('data', [])
    for show in shows:
        sid = str(show.get('id', '')).strip()
        if sid in aliases and XYZ_PID_RE.fullmatch(str(aliases[sid])):
            return str(aliases[sid])
    # 2. Check Notion Episode -> Podcast relation.
    relations = page.get('properties', {}).get('Podcast', {}).get('relation', [])
    if not relations:
        return ''
    pids = podcast_page_pids(notion)
    for rel in relations:
        pid = pids.get(rel.get('id', '').replace('-', ''), '')
        if XYZ_PID_RE.fullmatch(pid):
            return pid
        if pid.startswith('apple:'):
            mapped = str(aliases.get(pid.removeprefix('apple:'), ''))
            if XYZ_PID_RE.fullmatch(mapped):
                return mapped
    return ''


def fetch_xiaoyuzhou_episodes(xyz_pid, cache=None):
    """Fetch recent public episodes from a Xiaoyuzhou podcast page without login."""
    if cache is not None and xyz_pid in cache:
        return cache[xyz_pid]
    url = f'https://www.xiaoyuzhoufm.com/podcast/{xyz_pid}'
    response = requests.get(url, headers=PUBLIC_WEB_HEADERS, timeout=(15, 30))
    if not response.ok:
        raise RuntimeError(f'xiaoyuzhou_page: HTTP {response.status_code}')
    match = NEXT_DATA_RE.search(response.text)
    if not match:
        raise RuntimeError('xiaoyuzhou_page: __NEXT_DATA__ missing')
    data = json.loads(match.group(1))
    episodes = data.get('props', {}).get('pageProps', {}).get('podcast', {}).get('episodes')
    if not isinstance(episodes, list):
        episodes = []
    if cache is not None:
        cache[xyz_pid] = episodes
    return episodes


def episode_audio_url(item):
    url = (item.get('enclosure') or {}).get('url') or (item.get('media') or {}).get('source', {}).get('url') or ''
    parts = urlsplit(url)
    return url if parts.scheme == 'https' and parts.hostname else ''


def match_episode(title, duration_seconds, candidates):
    """Match an episode by normalized title and optional duration sanity check."""
    target = normalize_title(title)
    if not target:
        return None
    best = None
    best_rank = 0
    for item in candidates:
        cand_title = normalize_title(item.get('title', ''))
        if not cand_title:
            continue
        if cand_title == target:
            rank = 3
        elif len(target) >= 6 and len(cand_title) >= 6 and (target in cand_title or cand_title in target):
            rank = 2
        else:
            continue
        audio_url = episode_audio_url(item)
        if not audio_url:
            continue
        cand_dur = item.get('duration')
        if (isinstance(duration_seconds, (int, float)) and duration_seconds > 0 and
                isinstance(cand_dur, (int, float)) and cand_dur > 0):
            tolerance = max(60.0, duration_seconds * 0.1)
            if abs(cand_dur - duration_seconds) > tolerance:
                continue
        if rank > best_rank:
            best = audio_url
            best_rank = rank
            if rank == 3:
                break
    return best


def resolve_xiaoyuzhou_audio(notion, page, row):
    """Return (audio_url, reason). On failure audio_url is None and reason explains why."""
    xyz_pid = xiaoyuzhou_pid_for_episode(notion, page, row)
    if not xyz_pid:
        return None, '未配置小宇宙节目映射'
    cache = getattr(notion, '_xyz_episode_cache', None)
    if cache is None and notion is not None:
        cache = {}
        try:
            notion._xyz_episode_cache = cache
        except AttributeError:
            cache = {}
    try:
        candidates = fetch_xiaoyuzhou_episodes(xyz_pid, cache)
    except Exception as error:
        from sync import safe_error
        return None, '小宇宙页面抓取失败(' + safe_error(error) + ')'
    title = row.get('attributes', {}).get('name', '')
    duration = page.get('properties', {}).get('时长', {}).get('number')
    if duration is None:
        ms = row.get('attributes', {}).get('durationInMilliseconds')
        if isinstance(ms, (int, float)):
            duration = ms / 1000.0
    matched = match_episode(title, duration, candidates)
    if not matched:
        return None, '小宇宙公开页未匹配到该单集'
    return matched, ''
