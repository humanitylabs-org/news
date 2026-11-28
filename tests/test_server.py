"""News app: report sections match the report's old lines, no-repeat memory, retire, box-only writes, MCP."""
import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(data_dir):
    os.environ['DATA_DIR'] = data_dir
    os.environ['PORT'] = '8846'
    spec = importlib.util.spec_from_file_location('news_server', ROOT / 'app' / 'server.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PIETER = ('My vlog today was fully edited by Claude Code with Opus 5.5! I copied the video clips from my DJI to a folder, '
          'then opened Claude Code in it and asked it to edit it into a 10 minute vlog')
WATCH = [
    {'source': 'Pieter Levels', 'url': 'https://x.com/levelsio/status/2116959423117857026', 'verbatim': True,
     'text': PIETER, 'why': 'Claude Code doing full video edits mirrors your Defleur Video app workflow.'},
    {'source': 'Derek Sivers', 'url': 'https://sive.rs/plain', 'verbatim': False,
     'text': 'Derek Sivers argues plain text files outlast every note app he has tried over twenty years.', 'why': ''},
]
NEWS = [
    {'source': 'X/Polymarket', 'url': 'https://x.com/Polymarket/status/2116912435281949001', 'bold': 'banned Claude Code',
     'summary': 'Polymarket reports Anthropic has banned Claude Code from recreating existing video games after a viral reverse-engineering trend.'},
    {'source': 'Hacker News', 'url': 'https://jetstream.security/insights/brazilian-court/', 'bold': 'sanctioned lawyers',
     'summary': 'A Brazilian court sanctioned lawyers for hiding a prompt injection in a court filing.'},
]
EXPECTED_WATCH = [
    f'- **Pieter Levels:** “{PIETER}” [source](https://x.com/levelsio/status/2116959423117857026)',
    '  _Why it matters: Claude Code doing full video edits mirrors your Defleur Video app workflow._',
    '- **Derek Sivers:** Derek Sivers argues plain text files outlast every note app he has tried over twenty years. [source](https://sive.rs/plain)',
]
EXPECTED_NEWS = [
    '- Polymarket reports Anthropic has **banned Claude Code** from recreating existing video games after a viral reverse-engineering trend. (X/Polymarket) [source](https://x.com/Polymarket/status/2116912435281949001)',
    '- A Brazilian court **sanctioned lawyers** for hiding a prompt injection in a court filing. (Hacker News) [source](https://jetstream.security/insights/brazilian-court/)',
    '',
    '_Scan gaps: UnHerd did not respond._',
]


class NewsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.m = load(cls.tmp.name)
        cls.srv = ThreadingHTTPServer(('127.0.0.1', 0), cls.m.Handler)
        cls.port = cls.srv.server_address[1]
        cls.m.TRUSTED_HOSTS.add(f'127.0.0.1:{cls.port}')
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def setUp(self):
        import shutil
        for p in Path(self.tmp.name).rglob('*.json'):
            p.unlink()
        shutil.rmtree(Path(self.tmp.name) / 'media', ignore_errors=True)
        later = self.m.fetch_media_later
        self.addCleanup(setattr, self.m, 'fetch_media_later', later)

    def call(self, path, body=None, headers=None):
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', method='GET' if body is None else 'POST',
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'{}')

    def ingest(self, day='2026-11-02', watch=WATCH, news=NEWS, status=None):
        return self.call('/api/ingest', {'date': day, 'watch': watch, 'news': news,
                                         'news_status': status if status is not None else {'X': 'ok', 'UnHerd': 'failed'},
                                         'sources': {'watch': [{'name': 'Pieter Levels', 'kind': 'x', 'url': 'https://x.com/levelsio'}],
                                                     'news': [{'name': 'Hacker News', 'kind': 'feed', 'url': 'https://hnrss.org/frontpage'}]}})

    def test_quiet_day_is_empty(self):
        code, d = self.call('/api/report?date=2026-11-02&tz=Asia/Bangkok')
        self.assertEqual((code, d['report'], d['sections']), (200, 1, []))

    def test_sections_match_the_reports_old_lines(self):
        self.assertEqual(self.ingest()[0], 200)
        code, d = self.call('/news/api/report?date=2026-11-02&tz=Asia/Bangkok')
        self.assertEqual(code, 200)
        w, n = d['sections']
        self.assertEqual((w['id'], w['title'], w['order'], n['id'], n['title'], n['order']),
                         ('news.watch', 'Watch list', 30, 'news.headlines', 'News', 31))
        self.assertEqual(w['lines'], EXPECTED_WATCH)
        self.assertEqual(n['lines'], EXPECTED_NEWS)
        self.assertTrue(w['final'] and not w['wait'] and w['link'] == '/news/')

    def test_empty_lanes_say_so(self):
        self.ingest(watch=[], news=[], status={'X': 'ok'})
        _, d = self.call('/api/report?date=2026-11-02')
        self.assertEqual([s['lines'] for s in d['sections']], [['Nothing new from your sources.'], ['Nothing notable today.']])
        self.ingest(watch=[], news=[], status={'X': 'no-allowance'})
        _, d = self.call('/api/report?date=2026-11-02')
        self.assertIn('X is off', d['sections'][1]['lines'][-1])

    def test_no_repeat_across_days_and_freshness(self):
        self.ingest('2026-11-01')
        repeat = dict(NEWS[0], url='https://x.com/Polymarket/status/2116912435281949001?s=20')
        code, out = self.ingest('2026-11-02', watch=[], news=[repeat, dict(NEWS[1], url='https://example.org/other',
                                                                            summary='A totally different story about a ferry rescue near Bergen today.', bold='')])
        self.assertEqual((out['news'], out['dropped']), (1, 1))
        _, f = self.call('/api/freshness?exclude=2026-11-02')
        self.assertIn('https://x.com/i/status/2116912435281949001', f['urls'])
        self.assertNotIn('https://example.org/other', f['urls'])
        _, f = self.call('/api/freshness?exclude=2026-11-01')
        self.assertNotIn('https://x.com/i/status/2116912435281949001', f['urls'])
        # Re-sending the same day replaces it (the report may render twice); it does not count as a repeat.
        self.assertEqual(self.ingest('2026-11-01')[1]['dropped'], 0)

    def test_history_import_counts_as_shown(self):
        code, out = self.call('/api/history', {'days': {'2026-10-20': ['- **Tim Ferriss:** Tim Ferriss published a new episode [source](https://tim.blog/2026/10/20/ep)', 'not a story']}})
        self.assertEqual((code, out['days']), (200, 1))
        _, f = self.call('/api/freshness')
        self.assertIn('https://tim.blog/2026/10/20/ep', f['urls'])

    def test_retire_url_and_topic_hide_served_items(self):
        self.ingest()
        self.call('/api/retire', {'url': 'https://sive.rs/plain?utm_source=x'})
        self.call('/api/retire', {'source': 'Hacker News', 'terms': ['Brazilian', 'court', 'lawyers']})
        _, d = self.call('/api/report?date=2026-11-02')
        text = '\n'.join(d['sections'][0]['lines'] + d['sections'][1]['lines'])
        self.assertNotIn('Derek Sivers', text)
        self.assertNotIn('Brazilian', text)
        self.assertIn('Pieter Levels', text)
        _, f = self.call('/api/freshness')
        self.assertIn({'source': 'Hacker News', 'all_terms': ['brazilian', 'court', 'lawyers']}, f['retired_topics'])

    def test_writes_are_box_only_and_checked(self):
        self.assertEqual(self.call('/api/ingest', {'date': '2026-11-02', 'watch': [], 'news': []},
                                   {'Origin': f'http://127.0.0.1:{self.port}'})[0], 403)
        self.assertEqual(self.call('/api/retire', {'url': 'https://a.example/'}, {'X-Forwarded-For': '100.1.2.3'})[0], 403)
        self.assertEqual(self.call('/api/ingest', {'date': 'bad', 'watch': [], 'news': []})[0], 400)
        self.assertEqual(self.call('/api/ingest', {'date': '2026-11-02', 'watch': [{'source': 'x', 'url': 'javascript:1', 'verbatim': False, 'text': 't'}], 'news': []})[0], 400)
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}/api/report', headers={'Host': 'evil.example'})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 403)

    def test_view_api_sources_and_mcp(self):
        self.ingest()
        _, day = self.call('/api/day')
        self.assertEqual((day['date'], day['found'], len(day['watch']), day['gap']), ('2026-11-02', True, 2, 'Scan gaps: UnHerd did not respond.'))
        _, src = self.call('/api/sources')
        self.assertEqual(src['watch'][0]['name'], 'Pieter Levels')
        _, tools = self.call('/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        self.assertEqual({t['name'] for t in tools['result']['tools']}, {'news_today', 'news_sources', 'news_retire', 'news_status'})
        _, r = self.call('/mcp', {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'news_today', 'arguments': {'date': '2026-11-02'}}})
        self.assertEqual(r['result']['structuredContent']['news'][0]['source'], 'X/Polymarket')
        _, r = self.call('/mcp', {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'news_retire', 'arguments': {}}})
        self.assertTrue(r['result']['isError'])
        self.assertEqual(self.call('/mcp', {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/list'}, {'Tailscale-User-Login': 'x'})[0], 403)
        code, h = self.call('/healthz')
        self.assertEqual((code, h['app']), (200, 'news'))

    def test_reply_context_rides_with_each_story(self):
        """Reply on the screen opens a Chats draft synchronously, so /api/day carries each story's draft payload."""
        import re
        self.ingest()
        _, day = self.call('/api/day?date=2026-11-02')
        w, n = day['watch'][0]['reply'], day['news'][0]['reply']
        for r in (w, n, day['watch'][1]['reply'], day['news'][1]['reply']):
            self.assertRegex(r['id'], r'^[A-Za-z0-9_-]{1,128}$')
            self.assertLessEqual(len(r['title']), 1000)
            self.assertLessEqual(len(r['message']), 32000)
            self.assertTrue(r['title'].startswith('News: '))
            self.assertNotIn('news:', r['id'])  # the shell adds the app prefix itself
        self.assertTrue(w['id'].startswith('2026-11-02-watch-') and n['id'].startswith('2026-11-02-news-'))
        self.assertIn('Watch list item from Mon 2 Nov 2026', w['message'])
        self.assertIn('Source: Pieter Levels', w['message'])
        self.assertIn('Their words: “My vlog today', w['message'])
        self.assertIn('Why it matters (from the morning report): Claude Code doing full video edits', w['message'])
        self.assertIn('Link: https://x.com/levelsio/status/2116959423117857026', w['message'])
        self.assertIn('News headline from Mon 2 Nov 2026', n['message'])
        self.assertIn('Key point: banned Claude Code', n['message'])
        self.assertIn('Summary: Derek Sivers argues', day['watch'][1]['reply']['message'])
        self.assertEqual(len({w['id'], n['id'], day['watch'][1]['reply']['id'], day['news'][1]['reply']['id']}), 4)
        # Same story, same id on every read; the agent's MCP read and the report stay unchanged.
        self.assertEqual(self.call('/api/day?date=2026-11-02')[1]['watch'][0]['reply'], w)
        _, r = self.call('/mcp', {'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call', 'params': {'name': 'news_today', 'arguments': {'date': '2026-11-02'}}})
        self.assertNotIn('reply', r['result']['structuredContent']['watch'][0])
        self.assertTrue(re.fullmatch(r'News: .{1,80}', w['title']))

    # ---- X posts as cards (switch x-cards, news#5)
    POST = {'name': 'Teknium', 'handle': 'Teknium', 'avatar': 'https://pbs.twimg.com/profile_images/1/a_200x200.jpg',
            'url': 'https://x.com/Teknium/status/2116959423117857026', 'date': '2026-11-27T18:10:06Z',
            'text': 'First line\n\nSecond line https://example.org/x', 'extra': 'dropped',
            'photos': [{'url': 'https://pbs.twimg.com/media/AAA.jpg?name=orig', 'w': 1179, 'h': 1967},
                       {'url': 'https://evil.example/b.jpg', 'w': 1, 'h': 1}] + [{'url': f'https://pbs.twimg.com/media/P{i}?format=png&name=orig'} for i in range(6)],
            'videos': [{'thumb': 'https://pbs.twimg.com/ext_tw_video_thumb/1/pu/img/v.jpg', 'w': 0, 'h': 0}, {'thumb': 'https://pbs.twimg.com/x/2.jpg'}],
            'quote': {'name': 'Alex C.', 'handle': '@alexc', 'avatar': 'http://pbs.twimg.com/insecure.jpg', 'text': 'quoted\ntext',
                      'url': 'https://x.com/alexc/status/1', 'photos': [], 'quote': {'name': 'deeper', 'handle': 'd', 'text': 'no'}}}

    def x_watch(self, post=None):
        return [dict(WATCH[0], text='First line Second line ↳ Alex C. (@alexc): quoted text', post=post or self.POST), WATCH[1]]

    def switch(self, on):
        (Path(self.tmp.name) / 'switches.json').write_text(json.dumps({'x-cards': on}))

    def test_post_is_kept_checked_and_capped(self):
        self.assertEqual(self.ingest(watch=self.x_watch())[0], 200)
        rec = json.loads((Path(self.tmp.name) / 'days' / '2026-11-02.json').read_text())
        post = rec['watch'][0]['post']
        self.assertNotIn('extra', post)
        self.assertEqual(post['text'], 'First line\n\nSecond line https://example.org/x')
        self.assertEqual(len(post['photos']), 4)
        self.assertTrue(all(x['url'].startswith('https://pbs.twimg.com/') for x in post['photos']))
        self.assertEqual(len(post['videos']), 1)
        self.assertEqual((post['quote']['handle'], post['quote']['avatar'], post['quote']['text']), ('alexc', '', 'quoted\ntext'))
        self.assertNotIn('quote', post['quote'])
        self.assertNotIn('post', rec['watch'][1])
        # A broken post never breaks the day: it is dropped, the item stays.
        code, out = self.ingest(watch=[dict(WATCH[0], post={'name': 5, 'photos': 'x'}), dict(WATCH[1], post='nope')])
        self.assertEqual((code, out['watch']), (200, 2))
        rec = json.loads((Path(self.tmp.name) / 'days' / '2026-11-02.json').read_text())
        self.assertFalse(any('post' in w for w in rec['watch']))

    def test_switch_off_changes_nothing(self):
        self.ingest()
        _, before = self.call('/api/report?date=2026-11-02')
        _, day_before = self.call('/api/day?date=2026-11-02')
        self.ingest(watch=[dict(w, post=self.POST) if i == 0 else w for i, w in enumerate(WATCH)])
        _, after = self.call('/api/report?date=2026-11-02')
        _, day = self.call('/api/day?date=2026-11-02')
        self.assertEqual([{k: v for k, v in s.items() if k != 'updated'} for s in after['sections']],
                         [{k: v for k, v in s.items() if k != 'updated'} for s in before['sections']])
        self.assertNotIn('card', after['sections'][0])
        self.assertNotIn('post', day['watch'][0])
        self.assertNotIn('x_cards', day)
        self.assertEqual(day['watch'], day_before['watch'])
        sha = self.m.media_sha(self.POST['avatar'])
        self.assertEqual(self.call('/api/media/' + sha)[0], 404)
        self.assertFalse(list((Path(self.tmp.name) / 'media').glob('*.type')))

    def test_switch_on_sends_card_with_local_images_and_same_lines(self):
        self.ingest()
        _, plain = self.call('/api/report?date=2026-11-02')
        self.switch(True)
        self.m.fetch_media_later = lambda srcs: None  # no network in tests
        self.ingest(watch=self.x_watch())
        _, rep = self.call('/news/api/report?date=2026-11-02')
        w = rep['sections'][0]
        self.assertEqual(w['lines'][1:], plain['sections'][0]['lines'][1:])
        self.assertEqual(w['lines'][0], '- **Pieter Levels:** “First line Second line ↳ Alex C. (@alexc): quoted text” [source](https://x.com/levelsio/status/2116959423117857026)')
        card = w['card']
        self.assertEqual((card['kind'], card['v'], [i['type'] for i in card['items']]), ('xposts', 1, ['x', 'text']))
        x, t = card['items']
        self.assertEqual((x['source'], x['url'], x['why']), ('Pieter Levels', WATCH[0]['url'], WATCH[0]['why']))
        self.assertEqual((t['source'], t['text'], t['why']), ('Derek Sivers', WATCH[1]['text'], ''))
        blob = json.dumps(card)
        self.assertNotIn('twimg.com', blob)
        self.assertRegex(x['post']['avatar'], r'^/news/api/media/[0-9a-f]{64}$')
        self.assertEqual(len(x['post']['photos']), 4)
        self.assertEqual(x['post']['quote']['text'], 'quoted\ntext')
        self.assertNotIn('card', rep['sections'][1])
        _, day = self.call('/api/day?date=2026-11-02')
        self.assertTrue(day['x_cards'])
        self.assertEqual(day['watch'][0]['post'], x['post'])

    def test_media_is_fetched_once_kept_and_served_locally(self):
        self.switch(True)
        self.m.fetch_media_later = lambda srcs: None
        self.ingest(watch=self.x_watch())
        asked = []
        jpeg = b'\xff\xd8\xff\xe0' + b'0' * 100

        class Resp:
            def __init__(self, url): self.url = url
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def geturl(self): return self.url
            def read(self, n): return jpeg if 'media/AAA' in self.url or 'profile_images' in self.url else b'<html>'

        class Opener:
            def open(self, req, timeout=0):
                asked.append(req.full_url)
                return Resp(req.full_url)
        real = self.m.urllib.request.build_opener
        self.m.urllib.request.build_opener = lambda *a: Opener()
        try:
            photo = self.m.MEDIA_PATH + self.m.media_sha(self.POST['photos'][0]['url'])
            for _ in range(2):
                req = urllib.request.Request(f'http://127.0.0.1:{self.port}{photo}')
                with urllib.request.urlopen(req, timeout=10) as r:
                    self.assertEqual((r.status, r.headers['Content-Type'], r.read()), (200, 'image/jpeg', jpeg))
            self.assertEqual(asked, ['https://pbs.twimg.com/media/AAA?format=jpg&name=medium'])  # once, <=1200px JPEG
            not_image = self.m.MEDIA_PATH + self.m.media_sha('https://pbs.twimg.com/media/P0?format=png&name=orig')
            self.assertEqual(self.call(not_image.removeprefix('/news'))[0], 404)
            self.assertEqual(self.call('/api/media/' + 'a' * 64)[0], 404)  # unknown: never fetched
            self.assertEqual(len(asked), 3)
        finally:
            self.m.urllib.request.build_opener = real

    def test_screen_draws_x_card(self):
        js = (ROOT / 'web' / 'app.js').read_text()
        css = (ROOT / 'web' / 'styles.css').read_text()
        for needle in ('function xCard(', "postHead(p, 28)", "postHead(q, 20)", '/^\\/news\\/api\\/media\\/[0-9a-f]{64}$/'):
            self.assertIn(needle, js)
        self.assertIn('white-space: pre-wrap', css)
        self.assertIn('max-height: 260px', css)
        import re
        block = css[css.index('/* X posts as cards'):css.index('.nw-link {')]
        self.assertFalse(re.search(r'#[0-9a-fA-F]{3,8}\b|rgba?\(', block), 'kit variables only')


if __name__ == '__main__':
    unittest.main()
