import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLI = Path(__file__).resolve().parents[1] / 'bin/legado-cli'


class Pages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        self.server.seen.append((self.path, self.headers))
        status, body, headers = self.server.pages.get(self.path, (404, 'not found', {}))
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())


class Local(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Pages)
        self.server.seen = []
        self.server.pages = {}
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('LEGADO_CLI_CRED_')}
        self.env['LEGADO_CLI_LOCK_DIR'] = str(self.root / 'locks')
        self.source = dict(bookSourceName='Mock', bookSourceUrl=self.url, enabledCookieJar=True,
                           searchUrl='/start', ruleSearch=dict(bookList='tag.a', name='text', bookUrl='href'))

    def invoke(self, *args, code=0):
        result = subprocess.run([CLI, *args], env=self.env, text=True, capture_output=True, timeout=50)
        self.assertNotIn('PRIVATE123', result.stdout + result.stderr)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        doc = json.loads(result.stdout)
        self.assertEqual(doc['exitCode'], code)
        return doc

    def search(self, *args, code=0, fixture=None):
        path = self.root / 'source.json'
        path.write_text(json.dumps(self.source))
        connection = ['--live']
        if fixture is not None:
            snap = self.root / 'probe.json'
            snap.write_text(json.dumps(fixture))
            connection = ['--fixture', snap]
        return self.invoke('search', path, '--query', 'local', '--min-interval-ms', '500', *args, *connection, code=code)

    def paths(self):
        return [p for p, _ in self.server.seen]


class Bridge(Local):
    def test_round_trip(self):
        self.server.pages = {
            '/start': (200, '<a href="/book">Seed</a>', {'Set-Cookie': 'seed=PRIVATE123; HttpOnly; Path=/'}),
            '/jump': (302, '', {'Location': '/render'}),
            '/render': (200, '<script>document.cookie="seen=PRIVATE123;path=/";</script><script src="/asset"></script>', {}),
            '/asset': (200, 'window.answer="works";', {}),
            '/end': (200, 'done', {})}
        self.source['header'] = '''@js:JSON.stringify({'User-Agent':java.getWebViewUA()})'''
        self.source['ruleSearch']['name'] = ("@js:var w=java.webView(null,'" + self.url + "/jump',"
            "\"window.answer + ':' + navigator.userAgent\");var x=java.ajax('" + self.url + "/end');w+' / '+x")
        doc = self.search()
        name = doc['data']['search'][0]['name']
        self.assertIn('works:Mozilla/', name)
        self.assertIn('wv)', name)
        self.assertIn('done', name)
        self.assertEqual(self.paths(), ['/start','/jump','/render','/asset','/end'])
        self.assertIn('seed=PRIVATE123', self.server.seen[1][1]['Cookie'])
        self.assertIn('seen=PRIVATE123', self.server.seen[-1][1]['Cookie'])
        self.assertIn(self.server.seen[2][1]['User-Agent'], name)
        self.assertEqual(doc['budget']['usedRequests'], 5)
        self.assertEqual(doc['budget']['redirectHops'], 1)
        self.assertIs(doc['stages'][0]['webView'][0]['headless'], False)
        self.assertEqual(doc['stages'][0]['webView'][0]['admittedRequests'], 3)

    def test_challenge_stops_javascript(self):
        self.source['searchUrl'] = '/start,{"webView":true,"webJs":"fetch(\'/must-not-run\')"}'
        self.server.pages['/start'] = (200, '<div class="cf-turnstile">Verify you are human</div><img src="/later">', {})
        doc = self.search(code=4)
        self.assertEqual(doc['diagnostics'][0]['code'], 'CHALLENGE_REQUIRED')
        self.assertEqual(self.paths(), ['/start'])

    def test_passive_wait_passes_and_syncs_cookies_offline_and_live(self):
        self.server.pages = {
            '/start': (200, '<a href="/book">Seed</a>', {}),
            '/cf': (200, '<title>Just a moment...</title><script>window._cf_chl_opt={};</script>'
                         '<script src="/cdn-cgi/challenge-platform/pass.js"></script>'
                         '<button onclick="fetch(\'/clicked\')">click</button>', {}),
            '/cdn-cgi/challenge-platform/pass.js': (200, 'setTimeout(()=>{document.cookie="cf_ok=PRIVATE123;path=/";'
                                                         'location.replace("/real");},60);', {}),
            '/nojs': (200, '<html class="no-js"><script src="/somework.js"></script>'
                           '<button onclick="fetch(\'/clicked\')">click</button></html>', {}),
            '/somework.js': (200, 'setTimeout(()=>{document.cookie="nojs_ok=PRIVATE123;path=/";'
                                  'location.replace("/real");},60);', {}),
            '/real': (200, '<div id="done">PASS_OK</div>', {}),
            '/after': (200, 'COOKIE_SYNCED', {}),
        }
        for entry, cookie_key in [('/cf', 'cf_ok'), ('/nojs', 'nojs_ok')]:
            for offline in (False, True):
                with self.subTest(entry=entry, offline=offline):
                    self.server.seen.clear()
                    self.source['searchUrl'] = '/start'
                    self.source['ruleSearch']['name'] = (
                        "@js:var w=java.webView(null,'" + self.url + entry +
                        "','document.getElementById(\"done\").textContent');"
                        "var a=java.ajax('" + self.url + "/after');w+':'+a")
                    fixture = None
                    if offline:
                        fixture = {
                            'allowedOrigins': [self.url],
                            'responses': {
                                self.url + '/start': '<a href="/book">Seed</a>',
                                self.url + '/after': 'COOKIE_SYNCED',
                            }
                        }
                    doc = self.search('--timeout-ms', '8000', fixture=fixture)
                    self.assertEqual(doc['data']['search'][0]['name'], 'PASS_OK:COOKIE_SYNCED')
                    self.assertNotIn('/clicked', self.paths())
                    if not offline:
                        self.assertIn(cookie_key + '=PRIVATE123', self.server.seen[-1][1].get('Cookie', ''))
                    self.assertEqual(doc['stages'][0]['webView'][0]['admittedRequests'], 3)

    def test_passive_wait_stuck_stops_without_webjs(self):
        self.source['searchUrl'] = '/start,{"webView":true,"webJs":"fetch(\'/must-not-run\')"}'
        self.server.pages['/start'] = (200, '<title>Just a moment...</title><script>window._cf_chl_opt={}</script>', {})
        doc = self.search('--timeout-ms', '2200', code=4)
        self.assertEqual(doc['diagnostics'][0]['code'], 'CHALLENGE_REQUIRED')
        self.assertEqual(self.paths(), ['/start'])

    def test_http_passive_wait_handoff_to_webview(self):
        self.server.pages = {
            '/start': (200, '<html class="no-js"><script src="/somework.js"></script></html>', {}),
            '/somework.js': (200, 'setTimeout(()=>{document.cookie="pass=PRIVATE123;path=/";'
                                  'location.replace("/books");},60);', {}),
            '/books': (200, '<a href="/b1">Unblocked</a>', {}),
        }
        self.source['ruleSearch']['bookList'] = (
            "@js:var h=String(result);if(h.indexOf('no-js')>=0){h=java.webView(null,baseUrl,null);}"
            "org.jsoup.Jsoup.parse(h).select('a')")
        doc = self.search('--timeout-ms', '8000')
        self.assertEqual(doc['data']['search'][0]['name'], 'Unblocked')
        self.assertEqual(self.paths(), ['/start', '/start', '/somework.js', '/books'])
    def test_offline_origin_and_budget(self):
        self.source['searchUrl'] = '/start,{"webView":true}'
        self.server.pages['/start'] = (200, '<script src="/asset"></script>', {})
        doc = self.search('--max-requests','1',fixture={'allowedOrigins':[self.url]},code=4)
        self.assertEqual(doc['diagnostics'][0]['code'], 'BUDGET_EXCEEDED')
        self.assertEqual(self.paths(), ['/start'])
        self.assertFalse((self.root / 'locks').exists())
        doc = self.search(fixture={}, code=4)
        self.assertEqual(doc['diagnostics'][0]['code'], 'OFFLINE_BLOCKED')
        self.assertEqual(self.paths(), ['/start'])

    def test_verification_and_login_block_resources(self):
        self.source['searchUrl'] = '/start,{"webView":true,"webJs":"fetch(\'/must-not-run\')"}'
        for body, expected in [('<html class="no-js">搜索验证', 'CHALLENGE_REQUIRED'),
                               ('<title>请先登录</title>', 'RESTRICTED_RESPONSE')]:
            self.server.pages['/start'] = (200, body + '<script src="/later"></script>', {})
            doc = self.search(code=4)
            self.assertEqual(doc['diagnostics'][0]['code'], expected)
            self.assertEqual(doc['budget']['usedRequests'], 1)
        self.assertEqual(self.paths(), ['/start','/start'])
