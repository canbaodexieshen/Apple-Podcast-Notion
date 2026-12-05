"""Native Notion tabs, self-contained Markmap uploads, and safe legacy migration."""
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit, unquote, parse_qsl, urlencode, urlunsplit
import requests

TAB_NAMES = ('ShowNotes', '脑图', '语音转文字', '音频')
RENDER_VERSION = 'markmap-v4'
LEGACY = {
    'Apple Podcasts · 节目说明': 'ShowNotes',
    'Apple Podcasts · 逐字稿': '语音转文字',
    'Apple Podcasts · 音频播放器': '音频',
    'Apple Podcasts · 思维导图': '脑图',
    'Apple Podcasts · 内容大纲': None,
}


def plain(block):
    return ''.join(x.get('plain_text', x.get('text',{}).get('content',''))
                   for x in block.get(block['type'],{}).get('rich_text',[]))


TIMESTAMP_LINE_RE = re.compile(r'^(\[(?:(\d{1,2}):)?(\d{2}):(\d{2})\])(?:\s+(.*))?$', re.S)


def text_block(text):
    from sync import rich
    return {'object':'block','type':'paragraph','paragraph':{'rich_text':rich(text)}}


def timestamp_url(episode_url, seconds):
    parts = urlsplit(str(episode_url or '').strip())
    if parts.scheme != 'https' or not parts.hostname:
        return ''
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != 'r']
    query.append(('r', str(max(0, int(seconds)))))
    return urlunsplit(parts._replace(query=urlencode(query)))


def transcript_blocks(content, episode_url=''):
    from sync import rich
    paragraphs = [p.strip() for p in str(content or '').split('\n\n') if p.strip()]
    if not paragraphs:
        return [text_block(content)]
    blocks = []
    for paragraph in paragraphs:
        match = TIMESTAMP_LINE_RE.match(paragraph)
        if not match:
            blocks.append(text_block(paragraph))
            continue
        label = match[1]
        hours = int(match[2] or 0)
        minutes = int(match[3])
        secs = int(match[4])
        body = match[5] or ''
        link = timestamp_url(episode_url, hours * 3600 + minutes * 60 + secs)
        if not link:
            blocks.append(text_block(paragraph))
            continue
        runs = [{'type': 'text', 'text': {'content': label, 'link': {'url': link}}}]
        if body:
            runs.append({'type': 'text', 'text': {'content': ' '}})
            runs.extend(rich(body))
        blocks.append({'object': 'block', 'type': 'paragraph', 'paragraph': {'rich_text': runs}})
    return blocks


def restore_utf8_outline(value):
    """Reverse the proven old Latin-1 decoding bug only when lossless Chinese emerges."""
    import re
    if re.search(r'[\u4e00-\u9fff]',value):return value
    try:
        recovered=value.encode('latin1').decode('utf-8')
    except UnicodeError:
        return value
    return recovered if re.search(r'[\u4e00-\u9fff]',recovered) else value


def outline_from_html(content):
    import re
    # Notion/S3 sends text/html without charset. requests.text defaults to
    # ISO-8859-1 for that media type, despite our explicit HTML UTF-8 meta tag.
    html=content.decode('utf-8-sig',errors='strict')
    match=re.search(r'<script\b[^>]*id=[\"\']map-data[\"\'][^>]*>(.*?)</script>',html,re.S)
    if not match:return ''
    value=json.loads(match[1])
    return restore_utf8_outline(value) if isinstance(value,str) else ''


def markup(outline):
    bundle = Path(__file__).resolve().parents[1]/'web/mindmap.bundle.js'
    if not bundle.exists():
        raise ValueError('Markmap bundle missing: run npm ci && npm run build')
    data=json.dumps(outline,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    javascript=bundle.read_text(encoding='utf-8').replace('</script','<\\/script')
    return '''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>播客脑图</title>
<style>*{box-sizing:border-box}html,body{margin:0;width:100%;height:100%;background:#fff;color:#333;font-family:system-ui,sans-serif}
body{min-height:0}header{position:absolute;z-index:2;right:12px;top:12px;display:flex;gap:6px;padding:6px;background:#ffffffdd;border:1px solid #eee;border-radius:12px}
button{border:1px solid #ddd;background:#fff;color:inherit;border-radius:7px;padding:6px 10px;cursor:pointer}svg{width:100%;height:100vh;min-height:0;display:block}
.markmap-foreign div{line-height:1.6}.dark,.dark body{background:#191919;color:#ddd}.dark header{background:#282828dd;border-color:#444}.dark button{background:#333;border-color:#555}
.dark .markmap-foreign{color:#ddd}.markmap-node{cursor:pointer}footer{position:absolute;bottom:8px;left:14px;font-size:11px;color:#999}
svg.markmap{--markmap-font:400 16px/1.6 "Noto Sans CJK SC","Microsoft YaHei","PingFang SC",sans-serif}
</style></head><body><header><button id="out" aria-label="缩小">−</button><button id="in" aria-label="放大">＋</button><button id="fit">适应窗口</button><button id="theme">深浅色</button></header>
<svg id="map"></svg><footer>点击节点可折叠 · 拖动和缩放查看</footer>
<script type="application/json" id="map-data">'''+data+'''</script><script>'''+javascript+'''</script></body></html>'''


def upload_html(notion, outline):
    from sync import check_response
    content=markup(outline).encode('utf-8')
    if len(content)>5*1024*1024:
        raise ValueError('Markmap HTML exceeds 5 MiB safe upload limit')
    headers={**notion.headers,'Notion-Version':'2026-03-11'}
    fingerprint=hashlib.sha256((RENDER_VERSION+'|'+outline).encode()).hexdigest()
    filename='mindmap-'+fingerprint+'.html'
    response=requests.post('https://api.notion.com/v1/file_uploads',headers=headers,
        json={'mode':'single_part','filename':filename,'content_type':'text/html'},timeout=(15,90))
    check_response(response,'notion_html_upload_create')
    upload_id=response.json()['id']
    response=requests.post('https://api.notion.com/v1/file_uploads/'+upload_id+'/send',headers=headers,
        files={'file':(filename,content,'text/html')},timeout=(15,120))
    check_response(response,'notion_html_upload_send')
    return {'object':'block','type':'embed','embed':{'type':'file_upload','file_upload':{'id':upload_id}}}


def children(notion, block):
    return list(notion.paginate('blocks/'+block+'/children'))


def find_tabs(notion, page):
    cache=getattr(notion,'_native_tabs',{})
    if page in cache:
        return cache[page]
    for block in children(notion,page):
        if block['type']=='tab':
            labels=children(notion,block['id'])
            if [plain(b) for b in labels]==list(TAB_NAMES):
                result=(block, {plain(b):b for b in labels})
                notion._native_tabs={**cache,page:result}
                return result
    return None, {}


def ensure_tabs(notion,page):
    block,tabs=find_tabs(notion,page)
    if block:
        return tabs
    from sync import rich
    # Build only two nesting levels per request; fill each tab separately.
    response=notion.call('PATCH','blocks/'+page+'/children',{'children':[{
        'object':'block','type':'tab','tab':{'children':[
            {'object':'block','type':'paragraph','paragraph':{'rich_text':rich(name)}} for name in TAB_NAMES]}}]})
    container=response['results'][0]
    tabs={plain(b):b for b in children(notion,container['id'])}
    if list(tabs)!=list(TAB_NAMES):
        raise ValueError('Unexpected native tab structure; original content is preserved')
    notion._native_tabs={**getattr(notion,'_native_tabs',{}),page:(container,tabs)}
    return tabs


def clone_block(block):
    """Clone only supported managed leaf content, never IDs or user-authored notes."""
    kind=block['type']
    value=block[kind]
    if kind in ('paragraph','code'):
        from sync import rich
        payload={'rich_text':rich(plain(block))}
        if kind=='code':payload['language']=value['language']
        return {'object':'block','type':kind,kind:payload}
    if kind=='audio':
        if value.get('type')=='external':
            return {'object':'block','type':'audio','audio':{'type':'external','external':value['external']}}
    return None


def replace_tab(notion,tab,new_blocks):
    old=children(notion,tab['id'])
    # Same leaf type can be updated without appending. Otherwise create first,
    # then archive the old managed content only after successful attachment.
    if len(old)==len(new_blocks)==1 and old[0]['type']==new_blocks[0]['type']:
        kind=new_blocks[0]['type']
        payload=dict(new_blocks[0][kind])
        if kind in ('audio','embed'):
            payload.pop('type',None)  # Notion update schemas infer the file source type.
        notion.call('PATCH','blocks/'+old[0]['id'],{kind:payload})
    else:
        for offset in range(0, len(new_blocks), 100):
            notion.call('PATCH','blocks/'+tab['id']+'/children',{'children':new_blocks[offset:offset+100]})
        for block in old:
            notion.call('DELETE','blocks/'+block['id'])


def migrate(notion,page):
    if page in getattr(notion,'_migrated_pages',set()):
        return ensure_tabs(notion,page)
    root=children(notion,page)
    tabs=ensure_tabs(notion,page)
    for b in children(notion,tabs['脑图']['id']):
        if b['type']=='embed':
            caption=''.join(x.get('plain_text','') for x in b['embed'].get('caption',[]))
            if len(caption)==64 and all(c in '0123456789abcdef' for c in caption):
                notion.call('PATCH','blocks/'+b['id'],{'embed':{'caption':[]}})
    legacy=[b for b in root if b['type']=='toggle' and plain(b) in LEGACY]
    for b in legacy:
        name=LEGACY[plain(b)]
        if name is None or name=='脑图':
            continue  # Outline is converted first; never discard it prematurely.
        old=children(notion,b['id'])
        if not children(notion,tabs[name]['id']):
            copies=[clone_block(c) for c in old]
            if not all(copies):
                raise ValueError('Unsupported legacy content; migration stopped without deleting original')
            if copies:
                replace_tab(notion,tabs[name],copies)
        # Managed blocks contain only our leaf content; notes/comments must not
        # be silently discarded during a legacy migration.
        for c in old:
            if c.get('has_children'):
                raise ValueError('Legacy block has additional notes; preserve it for review')
        notion.call('DELETE','blocks/'+b['id'])
    notion._migrated_pages=getattr(notion,'_migrated_pages',set())|{page}
    return tabs


def get_transcript(notion,page):
    _,tabs=find_tabs(notion,page)
    if tabs:
        return '\n\n'.join(plain(b) for b in children(notion,tabs['语音转文字']['id']) if b['type']=='paragraph')
    for b in children(notion,page):
        if b['type']=='toggle' and plain(b)=='Apple Podcasts · 逐字稿':
            return '\n\n'.join(plain(c) for c in children(notion,b['id']) if c['type']=='paragraph')
    return ''


def set_content(notion,page,name,content,language=None,episode_url=''):
    tabs=migrate(notion,page)
    if language=='audio':
        blocks=[{'object':'block','type':'audio','audio':{'type':'external','external':{'url':content}}}]
    elif name=='脑图':
        blocks=[upload_html(notion,content)]
    elif name=='语音转文字':
        blocks=transcript_blocks(content,episode_url)
    else:
        blocks=[text_block(content)]
    replace_tab(notion,tabs[name],blocks)


def legacy_outline(notion,page):
    for b in children(notion,page):
        if b['type']=='toggle' and plain(b)=='Apple Podcasts · 内容大纲':
            return '\n\n'.join(plain(c) for c in children(notion,b['id']) if c['type']=='paragraph')
    return ''


def set_mindmap(notion,page,outline):
    outline=restore_utf8_outline(outline)
    fingerprint=hashlib.sha256((RENDER_VERSION+'|'+outline).encode()).hexdigest()
    # The uploaded filename tracks content without a technical caption in the UI.
    _,tabs=find_tabs(notion,page)
    existing=children(notion,tabs['脑图']['id']) if tabs else []
    reuse=any(b['type']=='embed' and fingerprint in unquote(urlsplit(b['embed'].get('url','')).path) for b in existing)
    block=None
    if not reuse:
        tabs=migrate(notion,page)
        block=upload_html(notion,outline)
        replace_brain_embed(notion,tabs['脑图'],block)
    from mindmap_library import publish
    record=publish(notion,page,outline,block)
    tabs=tabs or migrate(notion,page)
    ensure_map_mention(notion,tabs['脑图'],record['id'])
    # Remove only known old generated outline/diagram after the Markmap saved.
    for b in children(notion,page):
        if b['type']=='toggle' and plain(b) in ('Apple Podcasts · 内容大纲','Apple Podcasts · 思维导图'):
            notion.call('DELETE','blocks/'+b['id'])
    return record


def replace_brain_embed(notion,tab,new_block):
    """Update the generated HTML without deleting user notes or native mentions."""
    existing=children(notion,tab['id'])
    embeds=[b for b in existing if b['type']=='embed']
    if embeds:
        payload=dict(new_block['embed']);payload.pop('type',None)
        notion.call('PATCH','blocks/'+embeds[0]['id'],{'embed':payload})
    else:
        notion.call('PATCH','blocks/'+tab['id']+'/children',{'children':[new_block],'position':{'type':'start'}})


def ensure_map_mention(notion,tab,record_id):
    import re
    existing=children(notion,tab['id'])
    identity=record_id.replace('-','')
    mentions=[];bare_urls=[]
    for block in existing:
        if block['type']!='paragraph':continue
        runs=block['paragraph'].get('rich_text',[])
        if len(runs)==1 and runs[0].get('type')=='mention':
            target=runs[0].get('mention',{}).get('page',{}).get('id','')
            if target.replace('-','')==identity:mentions.append(block)
        text=plain(block).strip()
        if re.fullmatch(r'https://(?:app\.)?notion\.(?:com|so)/\S+',text):
            ids=re.findall(r'[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',text)
            if any(i.replace('-','')==identity for i in ids):bare_urls.append(block)
    embed_index=next((i for i,b in enumerate(existing) if b['type']=='embed'),None)
    if embed_index is None:raise ValueError('Cannot place mindmap mention without a saved HTML block')
    keep=next((m for m in mentions if embed_index+1<len(existing) and existing[embed_index+1]['id']==m['id']),None)
    if keep is None:
        keep=notion.call('PATCH','blocks/'+tab['id']+'/children',{'children':[{
            'object':'block','type':'paragraph','paragraph':{'rich_text':[{
                'type':'mention','mention':{'type':'page','page':{'id':record_id}}}]}}],
            'position':{'type':'after_block','after_block':{'id':existing[embed_index]['id']}}})['results'][0]
    for old in mentions+bare_urls:
        if old['id']!=keep['id']:notion.call('DELETE','blocks/'+old['id'])


def read_embed_outline(block):
    if block['type']!='embed':return ''
    url=block['embed'].get('url','')
    if not url:return ''
    host=urlsplit(url).hostname or ''
    if not (host.endswith('.amazonaws.com') or host.endswith('.notion.so') or
            host.endswith('.notion-static.com')):
        return ''
    # No credentials are sent to signed storage URLs; HTML is strictly UTF-8.
    response=requests.get(url,timeout=(15,90))
    response.raise_for_status()
    if len(response.content)>5*1024*1024:raise ValueError('Saved HTML exceeds safe limit')
    return outline_from_html(response.content)


def library_outline(notion,record):
    for block in children(notion,record['id']):
        if block['type']=='heading_2' and plain(block)=='脑图':
            for embed in children(notion,block['id']):
                outline=read_embed_outline(embed)
                if outline:return outline
    return ''


def saved_outline(notion,page):
    """Resume completed AI results without calling the model again."""
    from mindmap_library import lookup
    record=lookup(notion,page,create=False)
    if record:
        outline=library_outline(notion,record)
        if outline:return outline
        # Transitional fallback only; the field is removed after HTML verification.
        from sync import text_value
        outline=text_value(record,'脑图Markdown')
        if outline:return restore_utf8_outline(outline)
    outline=legacy_outline(notion,page)
    if outline:return restore_utf8_outline(outline)
    _,tabs=find_tabs(notion,page)
    if not tabs:return ''
    for block in children(notion,tabs['脑图']['id']):
        outline=read_embed_outline(block)
        if outline:return outline
    return ''
