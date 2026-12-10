"""News: the owner's Watch list and News, stored and served in the Morning Report's section format.

Stdlib only. The morning collector (the owner's report job, which already pays for the X/Bright Data calls and the
one summarising model run) pushes the day's chosen, summarised items here once; this app keeps every day it was
given, owns the no-repeat ledger and the retired stories, and serves:

  GET  /api/report?date=&tz=   two sections, news.watch ('Watch list') and news.headlines ('News'),
                               format wizard.report-section/1 (Morning Report docs/report-section.md)
  GET  /api/day?date=          one day's items for the screen (latest day when no date)
  GET  /api/sources            the sources the collector watches
  GET  /api/freshness?exclude= every story already shown (URLs + topic word sets) and the retired rules, so the
                               collector can drop repeats before it summarises
  POST /api/ingest             box-only: the collector's day (watch, news, news_status, sources)
  POST /api/history            box-only: earlier editions' story lines (one-time import of the old archive)
  POST /api/retire             box-only: retire one story (URL) or a topic (source + words) without untracking anyone
  POST /mcp                    the same jobs for the agent

This app never calls a paid service and never runs a model. The host gateway owns authentication; the direct port
stays loopback.
"""
import datetime as dt
import hashlib
import json
import os
import re
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent if '__file__' in globals() else Path(os.environ.get('APP_ROOT', '.')).resolve()
DATA = Path(os.environ.get('DATA_DIR', ROOT / '.data'))
APP_ID = 'news'
VERSION = '0.1.8'
PORT = int(os.environ.get('PORT', '8846'))
PREFIX = '/' + APP_ID
LINK = PREFIX + '/'
DEFAULT_TZ = os.environ.get('NEWS_TZ', 'UTC')
MAX_WATCH, MAX_NEWS = 5, 5
STATIC = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
          '.svg': 'image/svg+xml', '.png': 'image/png'}
LOCK = threading.Lock()


class Problem(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


# ---------------------------------------------------------------- storage (JSON files, atomic writes)

def _read(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(path)


def iso_day(value, field='date'):
    try:
        return dt.date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise Problem(400, f'{field} must be YYYY-MM-DD.') from None


def zone(name):
    try:
        return ZoneInfo(str(name or DEFAULT_TZ))
    except Exception:
        raise Problem(400, 'tz must be an IANA zone such as Asia/Bangkok.') from None


def day_file(day):
    return DATA / 'days' / f'{iso_day(day)}.json'


def stored_days():
    return sorted((p.stem for p in (DATA / 'days').glob('????-??-??.json')), reverse=True)


def freshness_cfg():
    d = _read(DATA / 'freshness.json', {})
    return {'blocked_urls': [u for u in d.get('blocked_urls') or [] if isinstance(u, str)],
            'retired_topics': [r for r in d.get('retired_topics') or []
                               if isinstance(r, dict) and isinstance(r.get('source'), str) and isinstance(r.get('all_terms'), list)]}


# ---------------------------------------------------------------- story identity and no-repeat (same rules as the
# report generator's freshness check, so a story never shows twice and a retired one never comes back)

def clean_spaces(text):
    return re.sub(r'\s+', ' ', text or '').strip()


def canonical_url(url):
    url = (url or '').strip().rstrip(').,;]*_')
    if not url:
        return ''
    p = urlsplit(url)
    host = p.netloc.lower().split(':', 1)[0]
    nitter = re.fullmatch(r'/([^/]+)/status/(\d+)(?:/m)?', p.path.rstrip('/'))
    if host in {'nitter.net', 'www.nitter.net'} and nitter:
        return f'https://x.com/{nitter[1]}/status/{nitter[2]}'
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith('utm_')]
    return urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip('/'), urlencode(query), ''))


def story_url(url):
    """Article identity, not tracking parameters, mirrors or transcript variants."""
    p = urlsplit(canonical_url(url))
    host = (p.hostname or '').lower().removeprefix('www.')
    path = p.path.rstrip('/')
    if host in {'x.com', 'twitter.com', 'mobile.twitter.com', 'nitter.net'}:
        m = re.search(r'/status/(\d+)', path)
        if m:
            return 'https://x.com/i/status/' + m[1]
    if host == 'tim.blog':
        path = re.sub(r'-transcript$', '', path)
    query = [(k, v) for k, v in parse_qsl(p.query)
             if not k.lower().startswith('utm_') and k.lower() not in {'ref', 's', 't', 'fbclid', 'gclid'}]
    return urlunsplit(('https', host, path, urlencode(sorted(query)), ''))


STOP = set('the a an and or to of in on for with from by is are was has have now new source announced published says said '
           'this that it its his her more'.split())


def topic_words(text):
    text = re.sub(r'https?://\S+', '', text.lower())
    return {w for w in re.findall(r'[a-z0-9]+', text) if w not in STOP}


def fresh_items(items, urls, topics, cfg):
    """Drop repeated stories, not tracked people. State is shared across both lanes."""
    out = []
    for item in items:
        url = story_url(str(item.get('url') or ''))
        text = ' '.join(str(item.get(k) or '') for k in ('source', 'topic_hint', 'source_text', 'summary', 'text'))
        words = topic_words(text)
        retired = any(str(rule['source']).casefold() == str(item.get('source') or '').casefold()
                      and set(rule['all_terms']) <= words for rule in cfg.get('retired_topics', []))
        repeated = any(len(words & old) >= 6 and len(words & old) / min(len(words), len(old)) >= .8
                       for old in topics) if words else False
        if not url or url in urls or retired or repeated:
            continue
        out.append(item)
        urls.add(url)
        if len(words) >= 5:
            topics.append(words)
    return out


def story_lines_ledger(lines, urls, topics):
    for line in lines:
        if line.startswith('- '):
            urls.update(story_url(u) for u in re.findall(r'https?://[^\s)]+', line))
            words = topic_words(line)
            if len(words) >= 5:
                topics.append(words)


def ledger(exclude=''):
    """Every story already shown on another day (this app's days + the imported archive) and the retired rules."""
    cfg = freshness_cfg()
    urls = {story_url(u) for u in cfg['blocked_urls']}
    topics = []
    hist = _read(DATA / 'history.json', {}).get('days') or {}
    for day in sorted(set(hist) | set(stored_days())):
        if day == exclude:
            continue
        rec = _read(DATA / 'days' / f'{day}.json', None)
        lines = (watch_lines(rec['watch']) + news_lines(rec['news'], {})) if rec else hist.get(day) or []
        story_lines_ledger(lines, urls, topics)
    return urls, topics, cfg


# ---------------------------------------------------------------- the two sections (exactly the report's old lines)

def link_md(url, label='source'):
    return f'[{label}]({url})' if url else ''


def watch_lines(watch):
    out = []
    for w in watch:
        body = f"“{w['text']}”" if w['verbatim'] else w['text']
        out.append(f"- **{w['source']}:** {body} {link_md(w['url'])}".rstrip())
        if w.get('why'):
            out.append(f"  _Why it matters: {w['why'].rstrip('.')}._")
    return out or ['Nothing new from your sources.']


def gap_line(status):
    parts = []
    if status.get('X') == 'no-allowance':
        parts.append('X is off: the xAI account has no API allowance left, so X posts are missing.')
    bad = [k for k, v in status.items() if v in ('failed', 'rate-limited')]
    if bad:
        parts.append(f"Scan gaps: {', '.join(bad)} did not respond.")
    return ' '.join(parts)


def bolded(summary, bold):
    if not bold:
        return summary
    i = summary.lower().find(bold.lower())
    if i < 0:
        return summary
    return summary[:i] + '**' + summary[i:i + len(bold)] + '**' + summary[i + len(bold):]


def news_lines(news, status):
    out = [f"- {bolded(n['summary'], n.get('bold') or '')} ({n['source']}) {link_md(n['url'])}".rstrip() for n in news]
    out = out or ['Nothing notable today.']
    gap = gap_line(status or {})
    return out + (['', f'_{gap}_'] if gap else [])


def served(rec):
    """A stored day as served now: stories retired after it was stored are left out."""
    cfg = freshness_cfg()
    urls, topics = {story_url(u) for u in cfg['blocked_urls']}, []
    watch = fresh_items(list(rec.get('watch') or []), urls, topics, cfg)
    news = fresh_items(list(rec.get('news') or []), urls, topics, cfg)
    return watch, news


def report(args):
    tz = zone(args.get('tz'))
    day = iso_day(args['date']) if args.get('date') else dt.datetime.now(tz).date().isoformat()
    out = {'report': 1, 'app': APP_ID, 'date': day, 'sections': []}
    rec = _read(day_file(day), None)
    if not rec:
        return out  # nothing collected for that day: the report falls back to its own copy
    watch, news = served(rec)
    common = {'link': LINK, 'final': bool(rec.get('final', True)), 'wait': False, 'updated': int(rec.get('updated') or 0)}
    cards = any(w.get('post') for w in watch)
    out['sections'] = [
        {'id': 'news.watch', 'title': 'Watch list', 'lines': watch_lines(watch), 'order': 30, **common},
        {'id': 'news.headlines', 'title': 'News', 'lines': news_lines(news, rec.get('news_status') or {}), 'order': 31, **common},
    ]
    if cards:  # lines stay as they are, for readers without cards (chats, PDF fallback, older Morning Report)
        out['sections'][0]['card'] = xposts_card(watch)
    return out


def _clip(text, limit):
    text = clean_spaces(text)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def reply_context(day, kind, item):
    """One story as reference data for a Chats draft (Reply on the screen). Nothing is sent by the app."""
    sid = hashlib.sha1(story_url(item.get('url') or '').encode()).hexdigest()[:10]
    d = dt.date.fromisoformat(day)
    when = f"{d:%a} {d.day} {d:%b %Y}"
    if kind == 'watch':
        body = item.get('text') or ''
        lines = [f"News app, Watch list item from {when} (id {day}-watch-{sid}).",
                 f"Source: {item.get('source')}",
                 ('Their words: “' + _clip(body, 3000) + '”') if item.get('verbatim') else 'Summary: ' + _clip(body, 3000)]
        if item.get('why'):
            lines.append('Why it matters (from the morning report): ' + _clip(item['why'], 400))
    else:
        body = item.get('summary') or ''
        lines = [f"News app, News headline from {when} (id {day}-news-{sid}).",
                 f"Source: {item.get('source')}", 'Summary: ' + _clip(body, 1000)]
        if item.get('bold'):
            lines.append('Key point: ' + item['bold'])
    lines.append('Link: ' + (item.get('url') or ''))
    short = _clip(f"{item.get('source')}: {body}", 80)
    return {'id': f'{day}-{kind}-{sid}', 'title': f'News: {short}'[:200], 'message': '\n'.join(lines)[:32000]}


def day_view(args, reply=False):
    days = stored_days()
    day = iso_day(args['date']) if args.get('date') else (days[0] if days else '')
    rec = _read(day_file(day), None) if day else None
    if not rec:
        return {'date': day, 'days': days, 'found': False, 'watch': [], 'news': [], 'gap': '', 'updated': None}
    watch, news = served(rec)
    watch = [{**x, 'post': local_post(x['post'])} if x.get('post') else x for x in watch]
    if reply:  # the screen's Reply button needs each story's draft ready before the tap (no fetch in the click)
        watch = [{**x, 'reply': reply_context(day, 'watch', x)} for x in watch]
        news = [{**x, 'reply': reply_context(day, 'news', x)} for x in news]
    return {'date': day, 'days': days, 'found': True, 'watch': watch, 'news': news,
            'gap': gap_line(rec.get('news_status') or {}), 'news_status': rec.get('news_status') or {},
            'candidates': rec.get('candidates') or {}, 'updated': rec.get('updated'), 'final': bool(rec.get('final', True))}


def sources():
    d = _read(DATA / 'sources.json', {})
    return {'updated': d.get('updated'), 'watch': d.get('watch') or [], 'news': d.get('news') or []}


def status():
    days = stored_days()
    cfg = freshness_cfg()
    return {'app': APP_ID, 'version': VERSION, 'days': len(days), 'latest': days[0] if days else None,
            'history_days': len(_read(DATA / 'history.json', {}).get('days') or {}),
            'retired': {'urls': len(cfg['blocked_urls']), 'topics': len(cfg['retired_topics'])},
            'paid_calls': False, 'model_calls': False}


# ---------------------------------------------------------------- writes (box-only)

def _s(value, limit, field, required=True):
    if value is None and not required:
        return ''
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise Problem(400, f'{field} must be text of at most {limit} characters.')
    return value  # kept exactly as sent: the report's lines must not change on the way through


def _url(value, field='url'):
    v = _s(value, 2000, field)
    if not re.fullmatch(r'https?://[^\s<>"]+', v):
        raise Problem(400, f'{field} must be an http(s) URL.')
    return v


def _watch(x):
    if not isinstance(x, dict) or not isinstance(x.get('verbatim'), bool):
        raise Problem(400, 'Each watch item needs source, url, verbatim, text and why.')
    out = {'source': _s(x.get('source'), 120, 'source'), 'url': _url(x.get('url')), 'verbatim': x['verbatim'],
           'text': _s(x.get('text'), 6000, 'text'), 'why': _s(x.get('why') or '', 400, 'why', required=False)}
    post = clean_post(x.get('post'))
    if post:
        out['post'] = post
    return out


# ---------------------------------------------------------------- X posts as cards (news#5)
# The collector may send the X post behind a watch item as `post`. It is always stored (checked, bad parts dropped,
# never a 400) and drawn (screen card, report `xposts` card).
# Images are fetched by the box once and served from /api/media/<sha>, so reading never contacts X.

MEDIA_HOSTS = {'pbs.twimg.com', 'video.twimg.com'}
POST_HOSTS = {'x.com', 'twitter.com', 'mobile.twitter.com', 'www.x.com', 'www.twitter.com'}
MEDIA_PATH = PREFIX + '/api/media/'
MAX_PHOTOS, MAX_VIDEOS, MAX_IMAGE = 4, 1, 8_000_000
IMAGE_KINDS = {b'\xff\xd8\xff': 'image/jpeg', b'\x89PNG\r\n\x1a\n': 'image/png', b'GIF87a': 'image/gif', b'GIF89a': 'image/gif'}


def _text(value, limit):
    return value[:limit] if isinstance(value, str) else ''


def _media_url(value):
    if not isinstance(value, str) or len(value) > 1000 or not re.fullmatch(r'https://[^\s<>"\\]+', value):
        return ''
    p = urlsplit(value)
    return value if p.hostname in MEDIA_HOSTS and not p.port and not p.username else ''


def _dim(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 20000 else 0


def clean_post(p, depth=0):
    """Keep only what the X card draws, capped; drop anything else (wrong hosts, extra keys, deeper quotes)."""
    if not isinstance(p, dict):
        return None
    url = p.get('url') if isinstance(p.get('url'), str) and len(p['url']) <= 2000 else ''
    if url and not (re.fullmatch(r'https://[^\s<>"\\]+', url) and urlsplit(url).hostname in POST_HOSTS):
        url = ''
    handle = p.get('handle') if isinstance(p.get('handle'), str) else ''
    handle = handle.lstrip('@') if re.fullmatch(r'@?[A-Za-z0-9_]{1,50}', handle) else ''
    date = p.get('date') if isinstance(p.get('date'), str) else ''
    try:
        dt.datetime.fromisoformat(date.replace('Z', '+00:00'))
    except ValueError:
        date = ''
    out = {'name': clean_spaces(_text(p.get('name'), 120)), 'handle': handle, 'avatar': _media_url(p.get('avatar')),
           'url': url, 'date': date[:40], 'text': _text(p.get('text'), 25000).replace('\r\n', '\n'),
           'photos': [{'url': _media_url(x['url']), 'w': _dim(x.get('w')), 'h': _dim(x.get('h'))}
                      for x in (p.get('photos') if isinstance(p.get('photos'), list) else [])[:20]
                      if isinstance(x, dict) and _media_url(x.get('url'))][:MAX_PHOTOS],
           'videos': [{'thumb': _media_url(x['thumb']), 'w': _dim(x.get('w')), 'h': _dim(x.get('h'))}
                      for x in (p.get('videos') if isinstance(p.get('videos'), list) else [])[:20]
                      if isinstance(x, dict) and _media_url(x.get('thumb'))][:MAX_VIDEOS]}
    if not (out['name'] or out['handle']) or not (out['text'].strip() or out['photos'] or out['videos']):
        return None
    if depth == 0:
        quote = clean_post(p.get('quote'), 1)
        if quote:
            out['quote'] = quote
    return out


def fetch_urls(src):
    """What the box downloads: X photos as twimg's own JPEG rendition at most 1200 px wide (name=medium; small,
    at most 680 px, if medium is missing). Avatars are already small and are fetched as sent."""
    p = urlsplit(src)
    if p.hostname == 'pbs.twimg.com' and (p.path.startswith('/media/') or '_thumb/' in p.path):
        path = re.sub(r'\.(jpe?g|png|webp|gif)$', '', p.path, flags=re.I)
        sized = [urlunsplit(('https', p.netloc, path, f'format=jpg&name={n}', '')) for n in ('medium', 'small')]
        return sized + ([src] if '_thumb/' in p.path else [])  # a video still is never larger than the video
    return [src]


class _MediaRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # follow only to X's own media hosts
        return super().redirect_request(req, fp, code, msg, headers, newurl) if _media_url(newurl) else None


def media_sha(src):
    return hashlib.sha256(src.encode()).hexdigest()


def post_images(post):
    for p in (post, post.get('quote')):
        if p:
            yield from [p['avatar']] if p.get('avatar') else []
            yield from (x['url'] for x in p.get('photos') or [])
            yield from (x['thumb'] for x in p.get('videos') or [])


def media_index():
    return _read(DATA / 'media' / 'index.json', {})


def remember_media(items):
    """Record which image URLs stored posts use (no network): only these can ever be fetched by /api/media."""
    srcs = {src for x in items if x.get('post') for src in post_images(x['post'])}
    if not srcs:
        return []
    idx = media_index()
    new = {media_sha(s): s for s in srcs if media_sha(s) not in idx}
    if new:
        _write(DATA / 'media' / 'index.json', {**idx, **new})
    return sorted(srcs)


def fetch_media(sha):
    """Download one known image once (a real JPEG/PNG/GIF, size-capped). Returns (bytes, type) or None."""
    src = media_index().get(sha)
    if not src:
        return None
    path, meta = DATA / 'media' / sha, DATA / 'media' / (sha + '.type')
    if path.is_file() and meta.is_file():
        return path.read_bytes(), meta.read_text()
    opener = urllib.request.build_opener(_MediaRedirects)
    for url in fetch_urls(src):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'WizardNews/' + VERSION, 'Accept': 'image/*'})
            with opener.open(req, timeout=15) as r:
                if urlsplit(r.geturl()).hostname not in MEDIA_HOSTS:
                    continue
                data = r.read(MAX_IMAGE + 1)
        except (OSError, ValueError):
            continue
        kind = next((k for magic, k in IMAGE_KINDS.items() if data.startswith(magic)), '')
        if not kind or len(data) > MAX_IMAGE:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'{sha}.{threading.get_ident()}.tmp')
        tmp.write_bytes(data); tmp.replace(path)
        meta.write_text(kind)  # written last: a file counts as stored only once its type is
        return data, kind
    return None


def fetch_media_later(srcs):
    def run():
        for s in srcs:
            fetch_media(media_sha(s))
    if srcs:
        threading.Thread(target=run, daemon=True, name='news-media').start()


def local_post(post):
    """The post as the screen and the report get it: image URLs point at this box only."""
    def one(p):
        out = {k: p.get(k, '') for k in ('name', 'handle', 'url', 'date', 'text')}
        out['avatar'] = MEDIA_PATH + media_sha(p['avatar']) if p.get('avatar') else ''
        out['photos'] = [{'url': MEDIA_PATH + media_sha(x['url']), 'w': x.get('w', 0), 'h': x.get('h', 0)} for x in p.get('photos') or []]
        out['videos'] = [{'thumb': MEDIA_PATH + media_sha(x['thumb']), 'w': x.get('w', 0), 'h': x.get('h', 0)} for x in p.get('videos') or []]
        return out
    out = one(post)
    if post.get('quote'):
        out['quote'] = one(post['quote'])
    return out


def xposts_card(watch):
    items = []
    for w in watch:
        base = {'source': w['source'], 'url': w['url'], 'why': w.get('why') or ''}
        if w.get('post'):
            items.append({'type': 'x', **base, 'post': local_post(w['post'])})
        else:
            items.append({'type': 'text', **base, 'text': w['text'], 'verbatim': bool(w.get('verbatim'))})
    return {'kind': 'xposts', 'v': 1, 'items': items}


def _news(x):
    if not isinstance(x, dict):
        raise Problem(400, 'Each news item needs source, url, summary and bold.')
    return {'source': _s(x.get('source'), 120, 'source'), 'url': _url(x.get('url')),
            'summary': _s(x.get('summary'), 1000, 'summary'), 'bold': _s(x.get('bold') or '', 200, 'bold', required=False)}


def _source(x):
    if not isinstance(x, dict):
        raise Problem(400, 'Each source needs a name.')
    out = {'name': _s(x.get('name'), 120, 'name'), 'kind': _s(x.get('kind') or 'feed', 40, 'kind')}
    if x.get('url'):
        out['url'] = _url(x['url'])
    if x.get('note'):
        out['note'] = _s(x['note'], 300, 'note')
    return out


def ingest(body):
    day = iso_day(body.get('date'))
    for k in ('watch', 'news'):
        if not isinstance(body.get(k), list):
            raise Problem(400, f'{k} must be a list.')
    watch = [_watch(x) for x in body['watch'][:MAX_WATCH]]
    news = [_news(x) for x in body['news'][:MAX_NEWS]]
    st = body.get('news_status') or {}
    if not isinstance(st, dict) or len(st) > 30:
        raise Problem(400, 'news_status must be an object.')
    st = {_s(k, 80, 'news_status key'): _s(str(v), 80, 'news_status value') for k, v in st.items()}
    cand = body.get('candidates') or {}
    cand = {k: int(cand[k]) for k in ('watch', 'news') if isinstance(cand.get(k), int) and not isinstance(cand.get(k), bool)}
    with LOCK:
        urls, topics, cfg = ledger(exclude=day)
        kept_w = fresh_items(watch, urls, topics, cfg)
        kept_n = fresh_items(news, urls, topics, cfg)
        rec = {'date': day, 'watch': kept_w, 'news': kept_n, 'news_status': st, 'candidates': cand,
               'dropped': (len(watch) - len(kept_w)) + (len(news) - len(kept_n)),
               'final': body.get('final', True) is not False, 'updated': int(time.time())}
        _write(day_file(day), rec)
        images = remember_media(kept_w)
        if isinstance(body.get('sources'), dict):
            src = {k: [_source(x) for x in (body['sources'].get(k) or [])[:200]] for k in ('watch', 'news')}
            _write(DATA / 'sources.json', {'updated': int(time.time()), **src})
    fetch_media_later(images)  # once, in the background; /api/media fetches any still missing on first read
    return {'ok': True, 'date': day, 'watch': len(kept_w), 'news': len(kept_n), 'dropped': rec['dropped']}


def import_history(body):
    days = body.get('days')
    if not isinstance(days, dict) or len(days) > 2000:
        raise Problem(400, 'days must be an object {YYYY-MM-DD: [story lines]}.')
    clean = {}
    for k, lines in days.items():
        if not isinstance(lines, list):
            raise Problem(400, 'Each day must be a list of lines.')
        clean[iso_day(k, 'day')] = [ln[:6000] for ln in lines[:200] if isinstance(ln, str) and ln.startswith('- ')]
    with LOCK:
        hist = _read(DATA / 'history.json', {}).get('days') or {}
        hist.update(clean)
        _write(DATA / 'history.json', {'updated': int(time.time()), 'days': hist})
    return {'ok': True, 'days': len(hist)}


def retire(body):
    """Retire a story: by URL (that story only) or by topic (source + words that must all appear). The person stays tracked."""
    with LOCK:
        d = _read(DATA / 'freshness.json', {})
        d.setdefault('blocked_urls', []); d.setdefault('retired_topics', [])
        if body.get('url'):
            url = _url(body['url'])
            if story_url(url) not in {story_url(u) for u in d['blocked_urls']}:
                d['blocked_urls'].append(url)
        elif body.get('source') and isinstance(body.get('terms'), list) and body['terms']:
            terms = sorted({t for x in body['terms'][:12] for t in topic_words(str(x))})
            if not terms:
                raise Problem(400, 'terms must contain words.')
            rule = {'source': _s(body['source'], 120, 'source'), 'all_terms': terms}
            if rule not in d['retired_topics']:
                d['retired_topics'].append(rule)
        else:
            raise Problem(400, 'Send url, or source plus terms.')
        _write(DATA / 'freshness.json', d)
    cfg = freshness_cfg()
    return {'ok': True, 'blocked_urls': cfg['blocked_urls'], 'retired_topics': cfg['retired_topics']}


def freshness(args):
    exclude = iso_day(args['exclude'], 'exclude') if args.get('exclude') else ''
    urls, topics, cfg = ledger(exclude)
    return {'exclude': exclude, 'urls': sorted(urls), 'topics': [sorted(t) for t in topics], **cfg}


# ---------------------------------------------------------------- MCP

DAY_ARG = {'type': 'string', 'description': "Report day, YYYY-MM-DD (owner's local date). Omit for the latest day."}
TOOLS = [
    {'name': 'news_today', 'description': "The owner's Watch list and News for a day: the stories the morning report chose, with source links, "
     "the 'why it matters' notes and any scan gaps. Read-only.", 'inputSchema': {'type': 'object', 'properties': {'date': DAY_ARG}}},
    {'name': 'news_sources', 'description': 'The people, feeds and X searches the morning collector watches for the Watch list and News. Read-only.',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'news_retire', 'description': 'Stop a story from coming back (only when the owner says it keeps showing up). Give url to retire that one '
     'story, or source plus terms (words that must all appear) to retire a topic from that source. The source stays watched. '
     'Takes effect in the next report and in any section the report re-reads today.',
     'inputSchema': {'type': 'object', 'properties': {'url': {'type': 'string'}, 'source': {'type': 'string'},
                                                      'terms': {'type': 'array', 'items': {'type': 'string'}}}}},
    {'name': 'news_status', 'description': 'How many days are stored, the latest day, retired stories. This app makes no paid or model calls.',
     'inputSchema': {'type': 'object', 'properties': {}}},
]


def rpc(msg):
    if not isinstance(msg, dict):
        return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Expected a JSON-RPC object.'}}
    m, i, p = msg.get('method'), msg.get('id'), msg.get('params') or {}
    if 'id' not in msg:
        return None
    try:
        if m == 'initialize':
            r = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}}, 'serverInfo': {'name': APP_ID, 'version': VERSION}}
        elif m == 'tools/list':
            r = {'tools': TOOLS}
        elif m == 'tools/call':
            a = p.get('arguments') or {}
            n = p.get('name')
            if n == 'news_today':
                value = day_view(a)
            elif n == 'news_sources':
                value = sources()
            elif n == 'news_retire':
                value = retire(a)
            elif n == 'news_status':
                value = status()
            else:
                return {'jsonrpc': '2.0', 'id': i, 'error': {'code': -32602, 'message': 'Unknown tool.'}}
            r = {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False)}], 'structuredContent': value, 'isError': False}
        elif m == 'ping':
            r = {}
        else:
            return {'jsonrpc': '2.0', 'id': i, 'error': {'code': -32601, 'message': 'Unknown method.'}}
    except Problem as e:
        r = {'content': [{'type': 'text', 'text': e.message}], 'isError': True}
    return {'jsonrpc': '2.0', 'id': i, 'result': r}


# ---------------------------------------------------------------- HTTP

def _csv(name):
    return {x.strip().lower() for x in os.environ.get(name, '').split(',') if x.strip()}


FORWARDED = ('tailscale-user-login', 'x-forwarded-for', 'forwarded', 'x-real-ip', 'cf-connecting-ip')
_LOOPBACK = {f'127.0.0.1:{PORT}', f'localhost:{PORT}', f'{APP_ID}:{PORT}'}
TRUSTED_HOSTS = _csv('WIZARD_TRUSTED_HOSTS') | _LOOPBACK
TRUSTED_ORIGINS = _csv('WIZARD_TRUSTED_ORIGINS') | {'http://' + h for h in _LOOPBACK}
TRUSTED_NAMES = {h.split(':')[0] for h in TRUSTED_HOSTS}
CSP = ("default-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
BIG = {'/api/ingest': 1_000_000, '/api/history': 4_000_000}


def _host_ok(host):
    host = (host or '').lower()
    return host in TRUSTED_HOSTS or host.split(':')[0] in TRUSTED_NAMES


class Handler(BaseHTTPRequestHandler):
    def refused(self, write=False):
        host = (self.headers.get('Host') or '').lower()
        if not _host_ok(host):
            self.send(403, {'error': 'Unknown host.'}); return True
        origin = (self.headers.get('Origin') or '').lower()
        if origin and origin not in TRUSTED_ORIGINS and urlsplit(origin).netloc != host and not (origin == 'null' and self.page_file()):
            self.send(403, {'error': 'Cross-origin request refused.'}); return True
        if write and not origin and (self.headers.get('Sec-Fetch-Site') or '') == 'cross-site':
            self.send(403, {'error': 'Cross-origin request refused.'}); return True
        return False

    def page_file(self):
        """A GET/HEAD of one of the page's own script/style/icon files. Wizard's sealed app windows (browser boundary,
        wizard-os#133) load them from an opaque origin, and Chromium names it `Origin: null` even on a plain script or
        stylesheet load; they hold no data, so that may load them. The page, the API and writes keep the rule."""
        name = self.route()[1:]
        return self.command in ('GET', 'HEAD') and '/' not in name and Path(name).suffix in ('.js', '.css', '.svg')

    def box_only(self):
        """Writes come from scripts and the agent on this box, never from a browser or through the tailnet."""
        return any(self.headers.get(h) for h in FORWARDED) or bool(self.headers.get('Origin'))

    def send(self, code, body=None, kind='application/json'):
        b = body if isinstance(body, bytes) else b'' if body is None else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', CSP)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(b)

    def send_image(self, data, kind):
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'private, max-age=31536000, immutable')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; sandbox")
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def route(self):
        p = urlsplit(self.path).path
        return '/' if p == PREFIX else p[len(PREFIX):] if p.startswith(PREFIX + '/') else p

    def body(self, limit=65536):
        if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            raise Problem(415, 'Use application/json.')
        size = int(self.headers.get('Content-Length', '0') or 0)
        if not 0 <= size <= limit:
            raise Problem(413, 'Request too large.')
        try:
            d = json.loads(self.rfile.read(size) or b'{}')
        except ValueError:
            raise Problem(400, 'Invalid JSON.') from None
        if not isinstance(d, dict):
            raise Problem(400, 'Expected a JSON object.')
        return d

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if self.refused():
            return
        path = self.route()
        query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
        try:
            if path in ('/healthz', '/api/health'):
                return self.send(200, {'ok': True, 'app': APP_ID, 'version': VERSION})
            if path == '/api/report':
                return self.send(200, report(query))
            if path in ('/api/day', '/api/today'):
                return self.send(200, day_view(query, reply=True))
            if path == '/api/sources':
                return self.send(200, sources())
            if path == '/api/status':
                return self.send(200, status())
            if path == '/api/freshness':
                return self.send(200, freshness(query))
            m = re.fullmatch(r'/api/media/([0-9a-f]{64})', path)
            if m:
                got = fetch_media(m[1])
                if not got:
                    return self.send(404, {'error': 'No such image.'})
                return self.send_image(*got)
            if path == '/openapi.json':
                return self.send(200, (ROOT / 'openapi.json').read_bytes())
            name = 'index.html' if path == '/' else path[1:]
            kind = STATIC.get(Path(name).suffix)
            if kind and '/' not in name and not name.startswith('.') and (ROOT / 'web' / name).is_file():
                return self.send(200, (ROOT / 'web' / name).read_bytes(), kind)
            self.send(405 if path == '/mcp' else 404, {'error': 'Use POST /mcp.' if path == '/mcp' else 'Not found.'})
        except Problem as e:
            self.send(e.code, {'error': e.message})
        except (ValueError, TypeError, KeyError):
            self.send(400, {'error': 'Invalid query.'})

    def do_POST(self):
        if self.refused(write=True):
            return
        path = self.route()
        try:
            if path == '/mcp':
                if any(self.headers.get(h) for h in FORWARDED):
                    return self.send(403, {'error': 'MCP is box-only.'})
                out = rpc(self.body())
                return self.send(202 if out is None else 200, out)
            if path in ('/api/ingest', '/api/history', '/api/retire'):
                if self.box_only():
                    return self.send(403, {'error': 'This write is box-only.'})
                b = self.body(BIG.get(path, 65536))
                return self.send(200, {'/api/ingest': ingest, '/api/history': import_history, '/api/retire': retire}[path](b))
            self.send(404, {'error': 'Not found.'})
        except Problem as e:
            self.send(e.code, {'error': e.message})
        except (ValueError, TypeError):
            self.send(400, {'error': 'Invalid request.'})

    def log_message(self, format, *args):  # noqa: A002 (stdlib signature)
        pass

# ---- wizard.app-switches/1 ------------------------------------------------------------------------------------------
# Owner feature switches for the Tracker's Try it (wizard-os docs/APP_SWITCHES.md). Shared block: the same text ships in
# every Wizard app (template: wizard-app-manager templates/hello-wizard). Every new feature ships behind a switch, off by
# default: append it to SWITCHES with the issue it delivers, e.g.
#   {'id': 'compact-header', 'name': 'Compact top bar', 'description': '...', 'default': False,
#    'issues': ['humanitylabs-org/<repo>#20']}
# and gate the feature on switch_on('compact-header'). State lives on the box (DATA_DIR/switches.json), so the app's
# page, the Tracker (through the App Manager) and the agent see one state. GET/POST /api/switches, owner only: the
# box's Tailscale Serve owner login with X-Wizard-Switch: 1; never a bearer, agent grant or box-local host.
import json as _sw_json
import os as _sw_os
import re as _sw_re
import threading as _sw_threading
from pathlib import Path as _SwPath
from urllib.parse import urlsplit as _sw_urlsplit

SWITCHES = []
_SW_CONTRACT = 'wizard.app-switches/1'
_SW_ROUTE = _sw_re.compile(r'(?:/[a-z0-9][a-z0-9-]{0,62})?/api/switches/?')
_SW_LOCAL = {'localhost', '127.0.0.1', '::1', '[::1]', '0.0.0.0'}
_sw_lock = _sw_threading.Lock()


def _sw_file():
    return _SwPath(_sw_os.environ.get('WIZARD_SWITCHES_DIR') or _sw_os.environ.get('DATA_DIR') or '/data') / 'switches.json'


def _sw_saved():
    try:
        saved = _sw_json.loads(_sw_file().read_text())
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def switches_doc():
    saved = _sw_saved()
    return {'contract': _SW_CONTRACT, 'switches': [
        dict(s, on=saved[s['id']] if isinstance(saved.get(s['id']), bool) else bool(s.get('default'))) for s in SWITCHES]}


def switch_on(switch_id):
    return next((s['on'] for s in switches_doc()['switches'] if s['id'] == switch_id), False)


def _sw_set(switch_id, on):
    with _sw_lock:
        ids = {s['id'] for s in SWITCHES}
        saved = {k: v for k, v in _sw_saved().items() if k in ids and isinstance(v, bool)}
        saved[switch_id] = on
        f = _sw_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + '.tmp')
        tmp.write_text(_sw_json.dumps(saved))
        _sw_os.replace(tmp, f)
    return switches_doc()


def _sw_owner(h, write):
    hd = h.headers
    if hd.get('Authorization') or hd.get('X-Wizard-Switch') != '1':
        return False
    if (hd.get('Sec-Fetch-Site') or 'same-origin').lower() not in ('same-origin', 'none'):
        return False
    host = (hd.get('Host') or '').strip().lower()
    name = host.split(']')[0] + ']' if host.startswith('[') else host.rsplit(':', 1)[0]
    if not name or name in _SW_LOCAL or '.' not in name:      # box-local and container hosts never prove the owner
        return False
    origin = hd.get('Origin')
    trusted = {o.strip() for o in (_sw_os.environ.get('WIZARD_TRUSTED_ORIGINS') or '').split(',') if o.strip()}
    if origin and _sw_urlsplit(origin).netloc.lower() != host and origin not in trusted:
        return False
    if write and not origin:
        return False
    logins = [x.strip() for x in (hd.get_all('Tailscale-User-Login') or [])]
    owners = {x.strip().lower() for x in (_sw_os.environ.get('WIZARD_OWNER_LOGINS') or '').split(',') if x.strip()}
    return len(logins) == 1 and '@' in logins[0] and (not owners or logins[0].lower() in owners)


def _sw_send(h, code, doc):
    body = _sw_json.dumps(doc).encode()
    h.send_response(code)
    h.send_header('Content-Type', 'application/json')
    h.send_header('Cache-Control', 'no-store')
    h.send_header('Content-Length', str(len(body)))
    h.end_headers()
    if h.command != 'HEAD':
        h.wfile.write(body)


def _sw_handle(h):
    """Serve /api/switches (or /<app>/api/switches) and return True; False for every other request."""
    if not _SW_ROUTE.fullmatch(_sw_urlsplit(h.path).path):
        return False
    if h.command in ('GET', 'HEAD'):
        if not _sw_owner(h, False):
            _sw_send(h, 403, {'error': "Only this Wizard's owner can see these switches.", 'code': 'owner_only'})
        else:
            _sw_send(h, 200, switches_doc())
        return True
    if not _sw_owner(h, True):
        _sw_send(h, 403, {'error': "Only this Wizard's owner can change these switches.", 'code': 'owner_only'})
        return True
    try:
        if (h.headers.get('Content-Type') or '').split(';')[0].strip() != 'application/json':
            raise ValueError
        size = int(h.headers.get('Content-Length') or '0')
        if size <= 0 or size > 4096:
            raise ValueError
        body = _sw_json.loads(h.rfile.read(size))
        if not isinstance(body, dict) or not isinstance(body.get('id'), str) or not isinstance(body.get('on'), bool) \
                or set(body) - {'id', 'on'}:
            raise ValueError
    except (ValueError, TypeError):
        _sw_send(h, 400, {'error': 'Send JSON {"id": "...", "on": true|false}', 'code': 'invalid_input'})
        return True
    if body['id'] not in {s['id'] for s in SWITCHES}:
        _sw_send(h, 404, {'error': 'No such switch', 'code': 'unknown_switch'})
        return True
    try:
        _sw_send(h, 200, _sw_set(body['id'], body['on']))
    except OSError:
        _sw_send(h, 500, {'error': 'storage_failure'})
    return True


def wizard_switches_install(handler_cls):
    """Route the switch endpoint ahead of the app's own GET/HEAD/POST handlers."""
    for method in ('do_GET', 'do_HEAD', 'do_POST'):
        orig = getattr(handler_cls, method, None)
        if getattr(orig, '_wizard_switches', False):
            continue

        def wrapped(self, _orig=orig):
            if _sw_handle(self):
                return None
            if _orig is None:
                return self.send_error(501)
            return _orig(self)
        wrapped._wizard_switches = True
        setattr(handler_cls, method, wrapped)
    return handler_cls
# ---- end wizard.app-switches/1 ---------------------------------------------------------------------------------------

wizard_switches_install(Handler)


def drop_retired_switches(retired=('x-cards',)):
    """Forget switches that became always on (x-cards, news#5), so no stale value stays in switches.json."""
    saved = _sw_saved()
    if any(k in saved for k in retired):
        with _sw_lock:
            f = _sw_file()
            tmp = f.with_name(f.name + '.tmp')
            tmp.write_text(_sw_json.dumps({k: v for k, v in saved.items() if k not in retired}))
            _sw_os.replace(tmp, f)


if __name__ == '__main__':
    DATA.mkdir(parents=True, exist_ok=True)
    try:
        drop_retired_switches()
    except OSError:
        pass
    ThreadingHTTPServer((os.environ.get('BIND', '0.0.0.0'), PORT), Handler).serve_forever()
