import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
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
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith('LEGADO_CLI_CRED_') and k not in ('DISPLAY', 'WAYLAND_DISPLAY', 'LEGADO_TEST_DESKTOP_DISPLAY')}
        self.env['LEGADO_CLI_LOCK_DIR'] = str(self.root / 'locks')
        self.env['LEGADO_TEST_ALLOW_NO_SANDBOX'] = '1'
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

    def _start_test_xvfb(self):
        for num in range(60, 96):
            sock = f'/tmp/.X11-unix/X{num}'
            if os.path.exists(sock):
                continue
            proc = subprocess.Popen(['Xvfb', f':{num}', '-screen', '0', '800x1000x24', '-ac', '-nolisten', 'tcp'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(lambda p=proc: (p.kill(), p.wait()))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if os.path.exists(sock):
                    return f':{num}'
                time.sleep(0.05)
            proc.kill()
            proc.wait()
        self.fail('no free Xvfb display')

    def _drive_x11(self, display, mode):
        xenv = dict(os.environ, DISPLAY=display)
        deadline = time.monotonic() + 15
        wid = None
        while time.monotonic() < deadline and not wid:
            r = subprocess.run(['xdotool', 'search', '--onlyvisible', '--name', ''], env=xenv,
                               capture_output=True, text=True)
            lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
            if lines:
                wid = lines[-1]
                break
            time.sleep(0.15)
        if not wid:
            return
        time.sleep(0.5)
        if mode == 'close':
            subprocess.run(['xdotool', 'windowfocus', wid], env=xenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(['xdotool', 'key', '--window', wid, 'ctrl+w'], env=xenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.4)
            subprocess.run(['xdotool', 'windowkill', wid], env=xenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.run(['xdotool', 'windowfocus', wid], env=xenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.2)
            subprocess.run(['xdotool', 'mousemove', '--window', wid, '200', '300', 'click', '1'], env=xenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.2)
            subprocess.run(['xdotool', 'type', '--delay', '25', 'SOLVE'], env=xenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(['xdotool', 'key', 'Return'], env=xenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def test_interactive_disabled_and_no_desktop(self):
        captcha = '<html><body><p>请输入图片中的验证码</p><form action="/verify"><input name="code"></form></body></html>'
        self.server.pages['/start'] = (200, captcha, {})
        doc = self.search(code=4)
        self.assertEqual(doc['diagnostics'][0]['code'], 'CHALLENGE_REQUIRED')
        doc = self.search('--interactive-browser', code=6)
        self.assertEqual(doc['diagnostics'][0]['code'], 'NO_DESKTOP_DISPLAY')
        self.server.pages['/start'] = (200, '<a href="/b">Seed</a>', {})
        self.source['ruleSearch']['name'] = "@js:java.startBrowserAwait('" + self.url + "/captcha','Verify').body()"
        doc = self.search(code=6)
        self.assertEqual(doc['capabilities']['unsupported'], ['interactiveVerification'])
        doc = self.search('--interactive-browser', code=6)
        self.assertEqual(doc['diagnostics'][0]['code'], 'NO_DESKTOP_DISPLAY')

    def test_interactive_cancel_and_timeout_preserve_session_state(self):
        display = self._start_test_xvfb()
        self.env['LEGADO_TEST_DESKTOP_DISPLAY'] = display
        captcha = ('<html><body><p>请输入图片中的验证码</p>'
                   '<form action="/verify"><input style="position:fixed;left:0;top:0;width:100vw;height:100vh" name="code"></form></body></html>')
        arrived = threading.Event()
        class WatchPages(dict):
            def get(self, key, default=None):
                if key == '/start':
                    arrived.set()
                return super().get(key, default)
        self.server.pages = WatchPages({'/start': (200, captcha, {})})
        session = self.root / 'keep.session.json'
        initial = json.dumps({'sentinel': 'PRESERVED'})
        session.write_text(initial)
        os.chmod(session, 0o600)
        ino = session.stat().st_ino
        self.env['LEGADO_INTERACTIVE_TIMEOUT_MS'] = '2200'
        doc = self.search('--interactive-browser', '--session-state', session, code=5)
        self.assertEqual(doc['diagnostics'][0]['code'], 'TIMEOUT')
        self.assertEqual(session.read_text(), initial)
        self.assertEqual(session.stat().st_ino, ino)
        self.env.pop('LEGADO_INTERACTIVE_TIMEOUT_MS', None)
        arrived.clear()
        def closer():
            if arrived.wait(10):
                self._drive_x11(display, 'close')
        t = threading.Thread(target=closer, daemon=True)
        t.start()
        # Indefinite interactive wait (default timeoutMs=0) still exits cleanly on window close.
        doc = self.search('--interactive-browser', '--session-state', session, code=4)
        t.join(timeout=5)
        self.assertEqual(doc['diagnostics'][0]['code'], 'CHALLENGE_REQUIRED')
        self.assertEqual(session.read_text(), initial)
        self.assertEqual(session.stat().st_ino, ino)

    def test_interactive_human_solve_persists_0600_and_reuses(self):
        display = self._start_test_xvfb()
        self.env['LEGADO_TEST_DESKTOP_DISPLAY'] = display
        arrived = threading.Event()
        captcha = ('<html><body><p>请输入图片中的验证码</p>'
                   '<form action="/verify" method="get">'
                   '<input id="code" name="code" autofocus style="position:fixed;left:0;top:0;width:100vw;height:100vh">'
                   '<button type="submit">Go</button></form></body></html>')
        server = self.server
        class ProtectedHandler(Pages):
            def do_GET(self):
                self.server.seen.append((self.path, self.headers))
                cookie = self.headers.get('Cookie', '')
                ua = self.headers.get('User-Agent', '')
                if self.path == '/start':
                    if 'clearance=PRIVATE123' in cookie and 'wv)' in ua:
                        body = '<a href="/book">VerifiedBook</a>'
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/html; charset=utf-8')
                        self.send_header('Content-Length', str(len(body.encode())))
                        self.end_headers()
                        self.wfile.write(body.encode())
                        return
                    if 'wv)' in ua:
                        arrived.set()
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(captcha.encode())))
                    self.end_headers()
                    self.wfile.write(captcha.encode())
                    return
                if self.path.startswith('/verify') and 'code=SOLVE' in self.path:
                    self.send_response(302)
                    self.send_header('Set-Cookie', 'clearance=PRIVATE123; HttpOnly; Path=/')
                    self.send_header('Location', '/start')
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()
        server.RequestHandlerClass = ProtectedHandler
        session = self.root / 'verified.session.json'
        def human():
            if arrived.wait(10):
                self._drive_x11(display, 'solve')
        t = threading.Thread(target=human, daemon=True)
        t.start()
        doc1 = self.search('--interactive-browser', '--session-state', session, '--timeout-ms', '20000')
        t.join(timeout=5)
        self.assertEqual(doc1['data']['search'][0]['name'], 'VerifiedBook')
        self.assertEqual(session.stat().st_mode & 0o777, 0o600)
        saved = json.loads(session.read_text())
        entry = next(iter(saved.values()))
        self.assertIn('wv)', entry['userAgent'])
        self.env.pop('LEGADO_TEST_DESKTOP_DISPLAY', None)
        self.server.seen.clear()
        doc2 = self.search('--session-state', session)
        self.assertEqual(doc2['data']['search'][0]['name'], 'VerifiedBook')
        self.assertEqual(doc2['budget']['usedRequests'], 1)
        self.assertEqual(self.paths(), ['/start'])
        self.assertIn('clearance=PRIVATE123', self.server.seen[0][1].get('Cookie', ''))
        self.assertIn('wv)', self.server.seen[0][1].get('User-Agent', ''))

    def test_interactive_start_browser_await(self):
        display = self._start_test_xvfb()
        self.env['LEGADO_TEST_DESKTOP_DISPLAY'] = display
        arrived = threading.Event()
        captcha = ('<html><body><p>请输入图片中的验证码</p>'
                   '<form action="/verify" method="get">'
                   '<input id="code" name="code" autofocus style="position:fixed;left:0;top:0;width:100vw;height:100vh">'
                   '<button type="submit">Go</button></form></body></html>')
        class AwaitHandler(Pages):
            def do_GET(self):
                self.server.seen.append((self.path, self.headers))
                if self.path == '/start':
                    body = '<a href="/book">Seed</a>'
                elif self.path == '/gate':
                    arrived.set()
                    body = captcha
                elif self.path.startswith('/verify') and 'code=SOLVE' in self.path:
                    self.send_response(302)
                    self.send_header('Set-Cookie', 'await_ok=PRIVATE123; Path=/')
                    self.send_header('Location', '/unlocked')
                    self.end_headers()
                    return
                elif self.path == '/unlocked':
                    body = '<div id="u">AWAIT_PASS</div>'
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body.encode())))
                self.end_headers()
                self.wfile.write(body.encode())
        self.server.RequestHandlerClass = AwaitHandler
        self.source['ruleSearch']['name'] = ("@js:var r=java.startBrowserAwait('" + self.url +
            "/gate','Verify');org.jsoup.Jsoup.parse(r.body()).select('#u').text()")
        session = self.root / 'await.session.json'
        def human():
            if arrived.wait(10):
                self._drive_x11(display, 'solve')
        t = threading.Thread(target=human, daemon=True)
        t.start()
        doc = self.search('--interactive-browser', '--session-state', session, '--timeout-ms', '20000')
        t.join(timeout=5)
        self.assertEqual(doc['data']['search'][0]['name'], 'AWAIT_PASS')
        self.assertEqual(session.stat().st_mode & 0o777, 0o600)

    def test_interactive_with_empty_cookie_and_ua_placeholders(self):
        display = self._start_test_xvfb()
        self.env['LEGADO_TEST_DESKTOP_DISPLAY'] = display
        arrived = threading.Event()
        captcha = ('<html><body><p>请输入图片中的验证码</p>'
                   '<form action="/verify" method="get">'
                   '<input id="code" name="code" autofocus style="position:fixed;left:0;top:0;width:100vw;height:100vh">'
                   '<button type="submit">Go</button></form></body></html>')
        class PlaceholderHandler(Pages):
            def do_GET(self):
                self.server.seen.append((self.path, self.headers))
                cookie = self.headers.get('Cookie', '')
                ua = self.headers.get('User-Agent', '')
                if self.path == '/start':
                    if 'clearance=PRIVATE123' in cookie and 'wv)' in ua:
                        body = '<a href="/book">PlaceholderOk</a>'
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/html; charset=utf-8')
                        self.send_header('Content-Length', str(len(body.encode())))
                        self.end_headers()
                        self.wfile.write(body.encode())
                        return
                    if 'wv)' in ua:
                        arrived.set()
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(captcha.encode())))
                    self.end_headers()
                    self.wfile.write(captcha.encode())
                    return
                if self.path.startswith('/verify') and 'code=SOLVE' in self.path:
                    self.send_response(302)
                    self.send_header('Set-Cookie', 'clearance=PRIVATE123; HttpOnly; Path=/')
                    self.send_header('Location', '/start')
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()
        self.server.RequestHandlerClass = PlaceholderHandler
        self.source['header'] = json.dumps({'Referer': self.url + '/', 'User-Agent': '', 'Cookie': ''})
        session = self.root / 'placeholder.session.json'
        def human():
            if arrived.wait(10):
                self._drive_x11(display, 'solve')
        t = threading.Thread(target=human, daemon=True)
        t.start()
        doc1 = self.search('--interactive-browser', '--session-state', session, '--timeout-ms', '20000')
        t.join(timeout=5)
        self.assertEqual(doc1['data']['search'][0]['name'], 'PlaceholderOk')
        self.assertEqual(session.stat().st_mode & 0o777, 0o600)
        self.env.pop('LEGADO_TEST_DESKTOP_DISPLAY', None)
        self.server.seen.clear()
        doc2 = self.search('--session-state', session)
        self.assertEqual(doc2['data']['search'][0]['name'], 'PlaceholderOk')
        self.assertIn('clearance=PRIVATE123', self.server.seen[0][1].get('Cookie', ''))
        self.assertIn('wv)', self.server.seen[0][1].get('User-Agent', ''))

    def test_interactive_admits_challenge_assets_while_noninteractive_rejects(self):
        # 1. Non-interactive mode must still reject URLs matching challenges.cloudflare.com / captcha
        self.source['searchUrl'] = '/start,{"webView":true}'
        self.server.pages = {
            '/start': (200, '<script src="/challenges.cloudflare.com/turnstile.js"></script><a href="/b">Nope</a>', {}),
            '/challenges.cloudflare.com/turnstile.js': (200, 'window.cfLoaded=true;', {}),
        }
        blocked = self.search(code=4)
        self.assertEqual(blocked['diagnostics'][0]['code'], 'CHALLENGE_REQUIRED')
        self.assertNotIn('/challenges.cloudflare.com/turnstile.js', self.paths())

        # 2. Interactive mode must admit challenge/captcha widget assets without blocking or serial stall
        display = self._start_test_xvfb()
        self.env['LEGADO_TEST_DESKTOP_DISPLAY'] = display
        self.server.seen.clear()
        arrived = threading.Event()
        captcha = ('<html><body><p>请输入图片中的验证码</p>'
                   '<script src="/challenges.cloudflare.com/turnstile.js"></script>'
                   '<img src="/captcha/widget.png">'
                   '<form action="/verify" method="get">'
                   '<input id="code" name="code" autofocus style="position:fixed;left:0;top:0;width:100vw;height:100vh">'
                   '<button type="submit">Go</button></form></body></html>')
        class AssetHandler(Pages):
            def do_GET(self):
                self.server.seen.append((self.path, self.headers))
                cookie = self.headers.get('Cookie', '')
                if self.path == '/start':
                    if 'clearance=PRIVATE123' in cookie:
                        body = '<a href="/book">AssetOk</a>'
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/html; charset=utf-8')
                        self.send_header('Content-Length', str(len(body.encode())))
                        self.end_headers()
                        self.wfile.write(body.encode())
                        return
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(captcha.encode())))
                    self.end_headers()
                    self.wfile.write(captcha.encode())
                    return
                if self.path == '/challenges.cloudflare.com/turnstile.js':
                    body = 'window.turnstileReady=true;'
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/javascript')
                    self.send_header('Content-Length', str(len(body.encode())))
                    self.end_headers()
                    self.wfile.write(body.encode())
                    return
                if self.path == '/captcha/widget.png':
                    arrived.set()
                    png = b'\x89PNG\r\n\x1a\n'
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/png')
                    self.send_header('Content-Length', str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return
                if self.path.startswith('/verify') and 'code=SOLVE' in self.path:
                    self.send_response(302)
                    self.send_header('Set-Cookie', 'clearance=PRIVATE123; HttpOnly; Path=/')
                    self.send_header('Location', '/start')
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()
        self.source['searchUrl'] = '/start'
        self.server.RequestHandlerClass = AssetHandler
        session = self.root / 'challenge-assets.session.json'
        def human():
            if arrived.wait(10):
                self._drive_x11(display, 'solve')
        t = threading.Thread(target=human, daemon=True)
        t.start()
        doc = self.search('--interactive-browser', '--session-state', session, '--max-requests', '15', '--timeout-ms', '20000')
        t.join(timeout=5)
        self.assertEqual(doc['data']['search'][0]['name'], 'AssetOk')
        self.assertIn('/challenges.cloudflare.com/turnstile.js', self.paths())
        self.assertIn('/captcha/widget.png', self.paths())
        self.assertEqual(session.stat().st_mode & 0o777, 0o600)

    def test_interactive_preserves_explicit_source_ua(self):
        display = self._start_test_xvfb()
        self.env['LEGADO_TEST_DESKTOP_DISPLAY'] = display
        arrived = threading.Event()
        edg_ua = ('Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) '
                  'Chrome/135.0.0.0 Mobile Safari/537.36 EdgA/135.0.0.0')
        captcha = ('<html><body><p>请输入图片中的验证码</p>'
                   '<form action="/verify" method="get">'
                   '<input id="code" name="code" autofocus style="position:fixed;left:0;top:0;width:100vw;height:100vh">'
                   '<button type="submit">Go</button></form></body></html>')
        class ExplicitUaHandler(Pages):
            def do_GET(self):
                self.server.seen.append((self.path, self.headers))
                cookie = self.headers.get('Cookie', '')
                ua = self.headers.get('User-Agent', '')
                if self.path == '/start':
                    if 'clearance=PRIVATE123' in cookie and ua == edg_ua:
                        body = '<a href="/book">ExplicitUaOk</a>'
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/html; charset=utf-8')
                        self.send_header('Content-Length', str(len(body.encode())))
                        self.end_headers()
                        self.wfile.write(body.encode())
                        return
                    if ua == edg_ua:
                        arrived.set()
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(captcha.encode())))
                    self.end_headers()
                    self.wfile.write(captcha.encode())
                    return
                if self.path.startswith('/verify') and 'code=SOLVE' in self.path:
                    self.send_response(302)
                    self.send_header('Set-Cookie', 'clearance=PRIVATE123; HttpOnly; Path=/')
                    self.send_header('Location', '/start')
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()
        self.server.RequestHandlerClass = ExplicitUaHandler
        self.source['header'] = json.dumps({'Referer': self.url + '/', 'User-Agent': edg_ua, 'Cookie': ''})
        session = self.root / 'explicit-ua.session.json'
        def human():
            if arrived.wait(10):
                self._drive_x11(display, 'solve')
        t = threading.Thread(target=human, daemon=True)
        t.start()
        doc1 = self.search('--interactive-browser', '--session-state', session, '--timeout-ms', '20000')
        t.join(timeout=5)
        self.assertEqual(doc1['data']['search'][0]['name'], 'ExplicitUaOk')
        self.assertEqual(session.stat().st_mode & 0o777, 0o600)
        self.env.pop('LEGADO_TEST_DESKTOP_DISPLAY', None)
        self.server.seen.clear()
        doc2 = self.search('--session-state', session)
        self.assertEqual(doc2['data']['search'][0]['name'], 'ExplicitUaOk')
        self.assertEqual(self.server.seen[0][1].get('User-Agent'), edg_ua)
        self.assertIn('clearance=PRIVATE123', self.server.seen[0][1].get('Cookie', ''))

    def test_interactive_indefinite_event_log_and_immediate_session_save(self):
        display = self._start_test_xvfb()
        self.env['LEGADO_TEST_DESKTOP_DISPLAY'] = display
        event_log = self.root / 'events.jsonl'
        self.env['LEGADO_EVENT_LOG'] = str(event_log)
        arrived = threading.Event()
        captcha = ('<html><body><p>请输入图片中的验证码</p>'
                   '<form action="/verify" method="get">'
                   '<input id="code" name="code" autofocus style="position:fixed;left:0;top:0;width:100vw;height:100vh">'
                   '<button type="submit">Go</button></form></body></html>')
        class ImmediateSaveHandler(Pages):
            def do_GET(self):
                self.server.seen.append((self.path, self.headers))
                cookie = self.headers.get('Cookie', '')
                if self.path == '/start':
                    if 'cf_clearance=PRIVATE123' in cookie:
                        # Deliberately return a page with no <a> book card so search fails with NO_BOOK AFTER verification.
                        body = '<html><head><title>Empty Results</title></head><body><p>No books</p></body></html>'
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/html; charset=utf-8')
                        self.send_header('Content-Length', str(len(body.encode())))
                        self.end_headers()
                        self.wfile.write(body.encode())
                        return
                    if 'wv)' in self.headers.get('User-Agent', ''):
                        arrived.set()
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(captcha.encode())))
                    self.end_headers()
                    self.wfile.write(captcha.encode())
                    return
                if self.path.startswith('/verify') and 'code=SOLVE' in self.path:
                    self.send_response(302)
                    self.send_header('Set-Cookie', 'cf_clearance=PRIVATE123; HttpOnly; Path=/')
                    self.send_header('Location', '/start')
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()
        self.server.RequestHandlerClass = ImmediateSaveHandler
        session = self.root / 'immediate.session.json'
        def human():
            if arrived.wait(10):
                self._drive_x11(display, 'solve')
        t = threading.Thread(target=human, daemon=True)
        t.start()
        # Default indefinite interactive wait (timeoutMs=0); search fails downstream with NO_BOOK (exit 5)
        # yet session MUST already be persisted immediately upon verification pass!
        doc = self.search('--interactive-browser', '--session-state', session, code=5)
        t.join(timeout=5)
        self.assertEqual(doc['diagnostics'][0]['code'], 'NO_BOOK')
        self.assertTrue(session.is_file())
        self.assertEqual(session.stat().st_mode & 0o777, 0o600)
        saved = json.loads(session.read_text())
        entry = next(iter(saved.values()))
        self.assertTrue(any(c.get('name') == 'cf_clearance' for c in entry['cookies'].values()))
        self.assertTrue(event_log.is_file())
        self.assertEqual(event_log.stat().st_mode & 0o777, 0o600)
        raw_log = event_log.read_text()
        self.assertNotIn('PRIVATE123', raw_log)
        events = [json.loads(line) for line in raw_log.splitlines() if line.strip()]
        names = [e['event'] for e in events]
        for req_ev in ('browser_launched', 'nav_state', 'verification_passed', 'session_saved', 'interactive_exit'):
            self.assertIn(req_ev, names)
        launched = next(e for e in events if e['event'] == 'browser_launched')
        self.assertEqual(launched['timeoutMs'], 0)
        saved_ev = next(e for e in events if e['event'] == 'session_saved')
        self.assertTrue(saved_ev['saved'])
        self.assertTrue(saved_ev['hasCfClearance'])
