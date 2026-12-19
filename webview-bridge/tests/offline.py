# SPDX-License-Identifier: GPL-3.0-only
"""Bridge unit and local IPC checks; no site server or device impersonation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest


BRIDGE = Path(__file__).resolve().parents[1] / 'bin/legado-webview-bridge'
sys.path.insert(0, str(BRIDGE.parents[1] / 'src'))
from webview import RequestPairing

PROBE = '''({ua:navigator.userAgent, width:innerWidth,height:innerHeight,dpr:devicePixelRatio,
 touch:navigator.maxTouchPoints,lang:navigator.language,tz:Intl.DateTimeFormat().resolvedOptions().timeZone,
 brands:navigator.userAgentData.brands, mobile:navigator.userAgentData.mobile,
 platform:navigator.userAgentData.platform})'''
AFRAME = '<iframe src="https://www.google.com/recaptcha/api2/aframe" width="0" height="0"></iframe>'
BOOK_PAGE = '<title>Search results</title><article>Chapter one</article>' + AFRAME


class RequestOrder(unittest.TestCase):
    def test_interleaved_xhr_and_fetch(self):
        pairs = RequestPairing()
        pause = 'Fetch.requestPaused'
        metadata = 'Network.requestWillBeSent'
        for first, second in [('Fetch', 'XHR'), ('XHR', 'Fetch')]:
            # Reuse the same network IDs on subsequent hops, but not the pause IDs.
            a = dict(requestId=first + '-a', networkId='a', resourceType='XHR')
            b = dict(requestId=second + '-b', networkId='b', resourceType='XHR')
            self.assertIsNone(pairs.receive(pause, a))
            self.assertIsNone(pairs.receive(metadata, dict(requestId='b', type=second)))
            ready = pairs.receive(metadata, dict(requestId='a', type=first))
            self.assertEqual((ready['requestId'], ready['resourceType']), (first + '-a', first))
            ready = pairs.receive(pause, b)
            self.assertEqual((ready['requestId'], ready['resourceType']), (second + '-b', second))

    def test_unpaired_and_cancelled_requests(self):
        pairs = RequestPairing()
        pause = 'Fetch.requestPaused'
        event = dict(requestId='unpaired', resourceType='XHR')
        self.assertEqual(pairs.receive(pause, event)['resourceType'], 'XHR')
        self.assertIsNone(pairs.receive(pause, dict(requestId='old', networkId='n', resourceType='XHR')))
        pairs.discard('n')
        self.assertIsNone(pairs.receive('Network.requestWillBeSent', dict(requestId='n', type='Fetch')))
        current = pairs.receive(pause, dict(requestId='new', networkId='n', resourceType='XHR'))
        self.assertEqual((current['requestId'], current['resourceType']), ('new', 'Fetch'))


class Offline(unittest.TestCase):
    url = 'http://127.0.0.1'

    def request(self, **options):
        request = dict(op='load', url=self.url, mode='offline', allowedOrigins=[self.url],
                       budget=dict(remainingRequests=10, minIntervalMs=0), timeoutMs=5500)
        request.update(options)
        return json.dumps(request).encode()

    def _bridge_env(self, allow_no_sandbox=True):
        env = {k: v for k, v in os.environ.items()
               if k not in ('DISPLAY', 'WAYLAND_DISPLAY', 'LEGADO_TEST_DESKTOP_DISPLAY', 'LEGADO_TEST_ALLOW_NO_SANDBOX')}
        if allow_no_sandbox:
            env['LEGADO_TEST_ALLOW_NO_SANDBOX'] = '1'
        return env

    def call(self, status='OK', **options):
        with subprocess.Popen([BRIDGE], stdin=-1, stdout=-1, stderr=-1,
                              env=self._bridge_env()) as child:
            out, err = child.communicate(self.request(**options), timeout=15)
            self.assertEqual(child.returncode, 0)
        self.assertFalse(err, 'unexpected stderr')
        self.assertEqual(len(out.splitlines()), 1)
        reply = json.loads(out)
        diag = reply['diagnostics']
        self.assertEqual(reply['status'], status, str(diag))
        self.assertEqual(reply['ok'], status == 'OK')
        return reply

    def test_device_and_user_agent(self):
        health = self.call(op='health')
        self.assertEqual(health['diagnostics']['admittedRequests'], 0)
        for custom in (False, True):
            opts = (dict(headers={'uSeR-aGeNt': 'LocalFixture/42'}, deviceProfile={'chromeVersion': '131.0.0.0'})
                    if custom else {})
            ua = self.call(op='getWebViewUA', **opts)
            page = self.call(html='<meta name="viewport" content="width=device-width,initial-scale=1">', javaScript=PROBE, **opts)
            diag, probe = page['diagnostics'], json.loads(page['jsResult'])
            self.assertIs(diag['headless'], False)
            self.assertEqual(diag['profileMode'], '0o700')
            self.assertNotEqual(diag['uid'], 0)
            expected = ua['effectiveUserAgent']
            if custom:
                self.assertEqual(expected, 'LocalFixture/42')
            else:
                self.assertIn('; wv)', expected)
                self.assertIn(diag['browser'], expected)
            self.assertEqual({page['effectiveUserAgent'], probe.pop('ua')}, {expected})
            self.assertEqual(ua['clientHints'], page['clientHints'])
            self.assertEqual(ua['clientHints']['Sec-CH-UA-Mobile'], '?1')
            self.assertEqual(ua['clientHints']['Sec-CH-UA-Platform'], '"Android"')
            brands = ', '.join('"{brand}";v="{version}"'.format(**item) for item in probe.pop('brands'))
            self.assertEqual(ua['clientHints']['Sec-CH-UA'], brands)
            self.assertGreater(probe['touch'], 0)
            self.assertEqual(probe, dict(width=412, height=915, dpr=2.75, touch=probe['touch'],
                                         lang='zh-CN', tz='Asia/Shanghai', mobile=True, platform='Android'))

    def test_inline_retry_and_default_html(self):
        reply = self.call(html='<p>inline</p>', javaScript='window.n=(window.n||0)+1;window.n>1?window.n:null')
        self.assertEqual(reply['jsResult'], '2')
        result = self.call(html='<script>setTimeout(()=>document.title="ready",650)</script>')
        self.assertIn('<title>ready</title>', result['body'])
        self.assertEqual(result['diagnostics']['admittedRequests'], 0)

    def test_offline_fail_closed(self):
        import gate
        for allowed, url in [([], self.url), (['http://forbidden.invalid'], 'http://forbidden.invalid'),
                             ([self.url], self.url + ':8000')]:
            with self.assertRaises(gate.Stop) as stopped:
                gate.Gate({'allowedOrigins': allowed}, {}).check(url)
            self.assertEqual(stopped.exception.status, 'OFFLINE_BLOCKED')

    def test_passive_wait_classification(self):
        import gate
        for text, signals in [('<title>Just a moment...</title>window._cf_chl_opt={}', {'just_a_moment', '_cf_chl_opt'}),
                              ('<html class="no-js"><script src="somework.js">', {'no_js', 'somework'})]:
            self.assertEqual(set(gate.detect_passive(text)), signals)
            with self.assertRaises(gate.Stop) as stopped:
                gate.detect(text, 200)
            self.assertEqual(stopped.exception.status, 'CHALLENGE_REQUIRED')
            gate.detect(text, 200, allow_passive=True)
            with self.assertRaises(gate.Stop) as interactive:
                gate.detect(text + '<div class="turnstile">', 200, allow_passive=True)
            self.assertEqual(interactive.exception.status, 'CHALLENGE_REQUIRED')

    def test_timeout_and_empty_eof(self):
        self.call(status='TIMEOUT', html='<p>inline</p>', timeoutMs=1500, javaScript='new Promise(()=>{})')
        proc = subprocess.run([BRIDGE], capture_output=True, input=b'', timeout=3)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b'', b''))

    def test_sandbox_required_fail_closed(self):
        with subprocess.Popen([BRIDGE], stdin=-1, stdout=-1, stderr=-1,
                              env=self._bridge_env(allow_no_sandbox=False)) as child:
            out, err = child.communicate(self.request(op='health'), timeout=12)
            self.assertEqual(child.returncode, 0)
        self.assertFalse(err)
        reply = json.loads(out)
        if reply['ok']:
            self.assertEqual(reply['diagnostics']['sandbox'], 'chromium')
        else:
            self.assertEqual(reply['status'], 'BROWSER_SANDBOX_REQUIRED')

    def test_interactive_no_desktop_display(self):
        reply = self.call(status='NO_DESKTOP_DISPLAY', interactive=True)
        self.assertEqual(reply['diagnostics']['admittedRequests'], 0)

    def test_interactive_waits_on_523_and_error_pages_until_200(self):
        import gate
        import webview

        self.assertTrue(gate.is_transient_error_page('', status=523, url='https://www.bilinovel.com/search.html'))
        self.assertTrue(gate.is_transient_error_page('', status=502, url='https://www.bilinovel.com/search.html'))
        self.assertTrue(gate.is_transient_error_page('', status=200, url='chrome-error://chromewebdata/'))
        self.assertTrue(gate.is_transient_error_page('', status=None, url='about:blank'))
        self.assertTrue(gate.is_transient_error_page('<div id="cf-error-details">Origin is unreachable</div>', status=200, url='https://www.bilinovel.com/search.html'))
        self.assertFalse(gate.is_transient_error_page('<html><body>Normal Search Page</body></html>', status=200, url='https://www.bilinovel.com/search.html'))

        events = []
        state = {'url': 'https://www.bilinovel.com/search.html', 'title': 'www.bilinovel.com', 'html': '<div id="cf-error-details">Error 523</div>'}
        class DummyCdp:
            target_id = 'main-t'
            session = 'main-s'
            def is_alive(self):
                return True
            def call(self, method, **params):
                if method == 'Target.getTargetInfo':
                    return {'targetInfo': {'url': state['url'], 'title': state['title']}}
                if method == 'Network.getAllCookies':
                    return {'cookies': [{'name': 'cf_clearance', 'value': 'tok'}]}
                if method == 'DOM.getDocument':
                    return {'root': {'nodeId': 1}}
                if method == 'DOM.getOuterHTML':
                    return {'outerHTML': state['html']}
                return {}
        req = {'url': 'https://www.bilinovel.com/search.html', 'mode': 'live', 'interactive': True, 'delayTimeMs': 350, 'budget': {'admissionUrl': 'http://127.0.0.1:1/admit', 'admissionToken': 'tok'}}
        resp = {'httpStatus': 523, 'finalUrl': 'https://www.bilinovel.com/search.html', 'diagnostics': {'navigations': 0}}
        wv = webview.WebView(DummyCdp(), req, resp, {}, emit=lambda ev, **kw: events.append((ev, kw)))
        wv.frame = 'f1'
        wv.navigation = 1
        # Repeated evaluate() on 523 with cf_clearance must never return True or set clear_since.
        self.assertFalse(wv.evaluate())
        self.assertIsNone(wv.clear_since)
        self.assertFalse(wv.evaluate())
        self.assertIsNone(wv.clear_since)
        # 429 inside interactive mode must not raise RESTRICTED_RESPONSE.
        self.assertFalse(wv.handle({'method': 'Network.responseReceived', 'params': {'type': 'Document', 'frameId': 'f1', 'response': {'status': 429, 'url': state['url']}}}))
        self.assertEqual(resp['httpStatus'], 429)
        # Once origin recovers to 200 normal page, clear_since starts and then passes after stability window.
        resp['httpStatus'] = 200
        state['title'] = 'Search'
        state['html'] = '<html><body><div class="book">OK</div></body></html>'
        self.assertFalse(wv.evaluate())
        self.assertIsNotNone(wv.clear_since)
        wv.clear_since -= 2.0
        self.assertTrue(wv.evaluate())
        nav_523 = [kw for ev, kw in events if ev == 'nav_state' and kw.get('httpStatus') == 523]
        self.assertEqual(len(nav_523), 1)
        self.assertTrue(nav_523[0].get('transientError'))


class CrossPlatformCompat(unittest.TestCase):
    def test_background_frame_does_not_hide_challenges(self):
        import gate
        self.assertFalse(gate.is_challenged(BOOK_PAGE, 200))
        self.assertFalse(gate.is_challenged("<IFRAME height=0 src='/recaptcha/enterprise/aframe?a=1' width='0'>", 200))
        for status in (401, 403, 407, 429):
            self.assertTrue(gate.is_challenged(BOOK_PAGE, status))
        for marker in ('<div class="g-recaptcha"></div>', AFRAME.replace('aframe', 'anchor'),
                       AFRAME.replace('aframe', 'bframe'), AFRAME.replace('width="0"', 'width="300"'),
                       AFRAME.replace('height=', 'data-height='), AFRAME.replace('<iframe', '<iframe class="g-recaptcha"'),
                       '<div class="h-captcha">', '<div class="cf-turnstile">', '<form action="/captcha">',
                       '搜索验证', '请输入图片中的验证码', '滑块验证', 'geetest'):
            with self.subTest(marker=marker):
                self.assertTrue(gate.is_challenged(BOOK_PAGE + marker, 200))
                with self.assertRaises(gate.Stop) as stopped:
                    gate.detect(BOOK_PAGE + marker, 200, allow_passive=True)
                self.assertEqual(stopped.exception.status, 'CHALLENGE_REQUIRED')

    def test_windows_and_darwin_desktop_and_launch_spec(self):
        import runtime
        import webview
        from unittest import mock
        import tempfile

        with mock.patch.object(runtime.sys, 'platform', 'win32'), \
             mock.patch.object(runtime.shutil, 'which', return_value=None), \
             mock.patch.dict(os.environ, {'PROGRAMFILES': 'C:\\Program Files', 'LOCALAPPDATA': 'C:\\Users\\u\\AppData\\Local',
                                          'SYSTEMROOT': 'C:\\Windows', 'LEGADO_CLI_CRED_COOKIE': 'SECRET'}, clear=True):
            self.assertEqual(runtime.detect_desktop(), {'kind': 'windows', 'display': 'desktop'})
            cands = [str(p) for p in runtime._browser_candidates()]
            self.assertTrue(any('chrome.exe' in c.lower() for c in cands))
            self.assertTrue(any('msedge.exe' in c.lower() for c in cands))
            cmd, env, is_linux = runtime._launch_spec('C:\\Chrome\\chrome.exe', 'C:\\temp\\prof',
                                                      desktop={'kind': 'windows', 'display': 'desktop'})
            self.assertFalse(is_linux)
            self.assertEqual(cmd[0], 'C:\\Chrome\\chrome.exe')
            self.assertNotIn('/bin/sh', cmd)
            self.assertIn('--remote-debugging-port=0', cmd)
            self.assertIn('--do-not-de-elevate', cmd)
            for flag in ('--enable-automation', '--disable-gpu', '--disable-background-networking',
                         '--disable-component-update', '--disable-sync', '--disable-dev-shm-usage', '--disable-extensions'):
                self.assertNotIn(flag, cmd)
            self.assertIn('--window-size=480,920', cmd)
            self.assertEqual(env.get('SYSTEMROOT'), 'C:\\Windows')
            self.assertNotIn('LEGADO_CLI_CRED_COOKIE', env)
            cmd_bg, _, _ = runtime._launch_spec('C:\\Chrome\\chrome.exe', 'C:\\temp\\prof', desktop=None)
            self.assertIn('--do-not-de-elevate', cmd_bg)
            self.assertIn('--enable-automation', cmd_bg)
            self.assertIn('--disable-gpu', cmd_bg)
            self.assertIn('--disable-background-networking', cmd_bg)
        with mock.patch.object(runtime.sys, 'platform', 'darwin'), \
             mock.patch.object(runtime.os, 'name', 'posix'), \
             mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(runtime.detect_desktop(), {'kind': 'darwin', 'display': 'aqua'})

        with mock.patch.dict(os.environ, {'LEGADO_TEST_NO_DESKTOP': '1'}):
            self.assertIsNone(runtime.detect_desktop())

        # Empty User-Agent in source header falls back to default Android WebView UA
        calls = []
        class DummyCdp:
            def call(self, method, **params):
                calls.append((method, params))
                return {}
        resp = {}
        webview.configure(DummyCdp(), {'headers': {'User-Agent': '   '}}, resp, '135.0.0.0')
        self.assertIn('; wv)', resp['effectiveUserAgent'])
        self.assertIn('Chrome/135.0.0.0', resp['effectiveUserAgent'])

        # Windows close() path must not call os.killpg or fail without POSIX signals
        fake_proc = mock.MagicMock()
        fake_proc.pid = 43210
        fake_proc.poll.return_value = None
        fake_proc.stdin = fake_proc.stdout = None
        b = object.__new__(runtime.Browser)
        b.ws = None
        b.proc = fake_proc
        b._stderr_file = None
        b.profile_dir = tempfile.mkdtemp(prefix='legado-win-test-')
        with mock.patch.object(runtime.sys, 'platform', 'win32'), \
             mock.patch.object(runtime.subprocess, 'run') as run_mock:
            b.close()
            self.assertTrue(run_mock.called)
            self.assertEqual(run_mock.call_args[0][0][:3], ['taskkill', '/F', '/T'])
        self.assertFalse(os.path.exists(b.profile_dir))

    def test_local_cdp_websocket_round_trip(self):
        import base64
        import hashlib
        import runtime
        import socketserver
        import struct

        class EchoWs(socketserver.BaseRequestHandler):
            def handle(self):
                req = b''
                while b'\r\n\r\n' not in req:
                    req += self.request.recv(4096)
                lines = req.decode('latin1').split('\r\n')
                hdrs = {k.lower().strip(): v.strip() for ln in lines[1:] if ':' in ln for k, v in [ln.split(':', 1)]}
                accept = base64.b64encode(hashlib.sha1((hdrs['sec-websocket-key'] + runtime._LocalCdpWebSocket.GUID).encode()).digest()).decode()
                self.request.sendall((
                    'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                    f'Sec-WebSocket-Accept: {accept}\r\n\r\n'
                ).encode('ascii'))
                # Read masked client text frame
                hdr = self.request.recv(2)
                length = hdr[1] & 0x7F
                mask = self.request.recv(4)
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(self.request.recv(length)))
                # Send ping then echo response
                self.request.sendall(bytes([0x89, 2]) + b'hi')
                # Drain pong
                ph = self.request.recv(2)
                plen = ph[1] & 0x7F
                self.request.recv(4 + plen)
                msg = json.loads(payload.decode('utf-8'))
                out = json.dumps({'id': msg['id'], 'result': {'product': 'Chrome/135.0.0.0'}}).encode('utf-8')
                self.request.sendall(bytes([0x81, len(out)]) + out)

        class Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
            allow_reuse_address = True
            daemon_threads = True

        srv = Server(('127.0.0.1', 0), EchoWs)
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        ws = runtime._LocalCdpWebSocket(srv.server_address[1], '/devtools/browser/test', timeout=5.0)
        self.addCleanup(ws.close)
        ws.send_text(json.dumps({'id': 1, 'method': 'Browser.getVersion', 'params': {}}))
        reply = json.loads(ws.recv_text(timeout=5.0))
        self.assertEqual(reply['id'], 1)
        self.assertEqual(reply['result']['product'], 'Chrome/135.0.0.0')

    def test_windows_handoff_exit_zero_and_cdp_browser_close(self):
        import runtime
        import shutil
        import tempfile
        from unittest import mock

        # 1. Initial Chrome process exits with rc=0 (handoff) before DevToolsActivePort is written.
        prof = tempfile.mkdtemp(prefix='legado-handoff-')
        self.addCleanup(lambda: shutil.rmtree(prof, ignore_errors=True))
        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = 0
        b = object.__new__(runtime.Browser)
        b.profile_dir = prof
        b.stderr_path = os.path.join(prof, 'stderr.log')
        b.proc = fake_proc
        b.deadline = time.monotonic() + 3.0

        def write_later():
            time.sleep(0.08)
            (Path(prof) / 'DevToolsActivePort').write_text('9222\n/devtools/browser/handoff\n')
        t = threading.Thread(target=write_later, daemon=True)
        t.start()
        port, ws_path = b._wait_ws_endpoint()
        t.join(timeout=2)
        self.assertEqual((port, ws_path), (9222, '/devtools/browser/handoff'))

        # 2. rc=0 with no DevToolsActivePort before deadline raises TimeoutError.
        prof_to = tempfile.mkdtemp(prefix='legado-handoff-to-')
        self.addCleanup(lambda: shutil.rmtree(prof_to, ignore_errors=True))
        b.profile_dir = prof_to
        b.stderr_path = os.path.join(prof_to, 'stderr.log')
        b.deadline = time.monotonic() + 0.15
        with self.assertRaises(TimeoutError):
            b._wait_ws_endpoint()

        # 3. Non-zero exit raises EOFError immediately.
        fake_proc.poll.return_value = 1
        b.deadline = time.monotonic() + 3.0
        with self.assertRaises(EOFError):
            b._wait_ws_endpoint()

        # 4. Browser.close() sends CDP Browser.close before closing ws.
        sent = []
        closed = []
        class DummyWs:
            def send_text(self, text):
                sent.append(json.loads(text))
            def recv_text(self, timeout=None, deadline=None):
                return None
            def close(self):
                closed.append(True)
        b2 = object.__new__(runtime.Browser)
        b2.sequence = 0
        b2.session = 'sess-1'
        b2.ws = DummyWs()
        b2.proc = fake_proc
        b2.proc.poll.return_value = 0
        b2.proc.stdin = b2.proc.stdout = None
        b2._stderr_file = None
        b2.profile_dir = tempfile.mkdtemp(prefix='legado-close-ws-')
        with mock.patch.object(runtime.sys, 'platform', 'win32'):
            b2.close()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['method'], 'Browser.close')
        self.assertNotIn('sessionId', sent[0])
        self.assertEqual(closed, [True])
        self.assertFalse(os.path.exists(b2.profile_dir))

    def test_unknown_content_encoding_and_gate_headers_timeout(self):
        import base64
        import email.message
        import gzip
        import gate
        from unittest import mock

        class DummyResp:
            def __init__(self, payload, encoding_hdr):
                self.status = 200
                self._chunks = [payload]
                self.length = 0
                self.headers = email.message.Message()
                self.headers['Content-Type'] = 'text/plain; charset=utf-8'
                if encoding_hdr:
                    self.headers['Content-Encoding'] = encoding_hdr

            def getheader(self, name, default=None):
                return self.headers.get(name, default)
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getheaders(self):
                return list(self.headers.items())

            def read1(self, _n):
                return self._chunks.pop(0) if self._chunks else b''

        for cut in ('recaptcha', 'api2/af', 'width='):
            split = DummyResp(b'', None)
            split._chunks = [chunk.encode() for chunk in BOOK_PAGE.partition(cut)]
            split._chunks.append(b'<p>Next</p>')
            response = gate._response(split, 'UTF-8')
            self.assertEqual(base64.b64decode(response['body']).decode(), BOOK_PAGE + '<p>Next</p>')

        class StalledFrame(DummyResp):
            def read1(self, n):
                if not self._chunks:
                    raise AssertionError('waiting for EOF after a clear challenge')
                return super().read1(n)

        for tag in ('<iframe src="/recaptcha/api2/anchor"', '<iframe src="/recaptcha/api2/bframe"',
                    '<iframe class="g-recaptcha"', '<iframe src="/recaptcha/api2/aframe" class="cf-turnstile"'):
            with self.subTest(tag=tag), self.assertRaises(gate.Stop) as stopped:
                gate._response(StalledFrame(tag.encode(), None), 'UTF-8')
            self.assertEqual(stopped.exception.status, 'CHALLENGE_REQUIRED')

        for enc in ('br', 'zstd'):
            raw = b'opaque-' + enc.encode()
            out = gate._response(DummyResp(raw, enc), 'UTF-8', interactive=True)
            self.assertEqual(base64.b64decode(out['body']), raw)
            hdr_map = {h['name'].lower(): h['value'] for h in out['responseHeaders']}
            self.assertEqual(hdr_map.get('content-encoding'), enc)

        gz_out = gate._response(DummyResp(gzip.compress(b'hello-gz'), 'gzip'), 'UTF-8', interactive=True)
        self.assertEqual(base64.b64decode(gz_out['body']), b'hello-gz')
        self.assertNotIn('content-encoding', {h['name'].lower() for h in gz_out['responseHeaders']})

        captured = {}
        class DummyConn:
            def request(self, method, path, body, headers):
                captured['headers'] = dict(headers)
            def getresponse(self):
                resp = DummyResp(b'ok', None)
                resp.__enter__ = lambda: resp
                resp.__exit__ = lambda *a: False
                return resp
            def close(self):
                pass

        def fake_conn(url, timeout):
            captured['timeout'] = timeout
            return DummyConn(), '/ping'

        g = gate.Gate({'mode': 'offline', 'allowedOrigins': ['http://127.0.0.1:8000'], 'interactive': True,
                       'budget': {'remainingRequests': 5, 'minIntervalMs': 0}},
                      {'admittedRequests': 0, 'redirectHops': 0})
        with mock.patch.object(gate, '_connection', side_effect=fake_conn):
            res = g.exchange({'url': 'http://127.0.0.1:8000/ping', 'method': 'GET'}, {'user-agent': 'UA'}, 'XHR', False)
        self.assertEqual(res['responseCode'], 200)
        self.assertEqual(captured['timeout'], 25)
        self.assertEqual(captured['headers'].get('accept-encoding'), 'gzip, deflate')

    def test_interactive_subrequest_error_keeps_window_alive(self):
        import http.client
        import runtime
        import webview
        from gate import Stop
        from unittest import mock

        calls = []
        class DummyCdp:
            def call(self, method, **params):
                calls.append((method, params))
                return {'cookies': []}

        def make_wv(interactive, deadline):
            resp = {'effectiveUserAgent': 'UA', 'clientHints': {}, 'finalUrl': None,
                    'diagnostics': {'navigations': 0, 'admittedRequests': 0, 'blockedRequests': 0, 'redirectHops': 0}}
            req = {'url': 'http://127.0.0.1:8000/start', 'mode': 'offline', 'allowedOrigins': ['http://127.0.0.1:8000'],
                   'interactive': interactive, 'budget': {'remainingRequests': 5, 'minIntervalMs': 0}}
            wv = webview.WebView(DummyCdp(), req, resp, {}, deadline=deadline)
            wv.frame = 'frame-1'
            wv.first = False
            return wv

        event = {'requestId': 'req-1', 'frameId': 'frame-1', 'resourceType': 'Fetch',
                 'request': {'url': 'http://127.0.0.1:8000/cdn-cgi/challenge-platform/h/b/fo/1', 'method': 'POST', 'headers': {}}}

        # 1. Interactive mode turns transient OSError/HTTPException/subrequest TimeoutError into Fetch.failRequest.
        for exc in (OSError('reset'), http.client.RemoteDisconnected('closed'), TimeoutError('socket timeout')):
            calls.clear()
            wv = make_wv(True, time.monotonic() + 30.0)
            with mock.patch.object(wv.gate, 'exchange', side_effect=exc):
                finished = wv.paused(event)
            self.assertFalse(finished)
            self.assertIn(('Fetch.failRequest', {'requestId': 'req-1', 'errorReason': 'Failed'}), calls)

        # 2. Interactive mode still propagates TimeoutError once overall session deadline has expired.
        wv_expired = make_wv(True, time.monotonic() - 1.0)
        with mock.patch.object(wv_expired.gate, 'exchange', side_effect=TimeoutError('deadline')), \
             self.assertRaises(TimeoutError):
            wv_expired.paused(event)

        # 3. Interactive mode still propagates Stop (e.g. BUDGET_EXCEEDED).
        wv_stop = make_wv(True, time.monotonic() + 30.0)
        with mock.patch.object(wv_stop.gate, 'exchange', side_effect=Stop('BUDGET_EXCEEDED')), \
             self.assertRaises(Stop):
            wv_stop.paused(event)

        # 4. Non-interactive mode keeps propagating OSError unchanged.
        wv_nonint = make_wv(False, time.monotonic() + 30.0)
        with mock.patch.object(wv_nonint.gate, 'exchange', side_effect=OSError('reset')), \
             self.assertRaises(OSError):
            wv_nonint.paused(event)

        # 5. _focus_windows_browser is a safe no-op outside Windows and swallows ctypes errors.
        b = object.__new__(runtime.Browser)
        b.proc = mock.MagicMock(pid=12345)
        b._focus_windows_browser()
        with mock.patch.object(runtime.os, 'name', 'nt'):
            b._focus_windows_browser()

    def test_mobile_ua_metadata_and_live_interactive_no_fetch(self):
        import webview
        from gate import Stop

        # 1. Explicit EdgA/135 UA is preserved verbatim with self-consistent Android metadata.
        calls = []
        class DummyCdp:
            def __init__(self):
                self.target_id = 't1'
                self.events = []
            def call(self, method, **params):
                calls.append((method, params))
                if method == 'Page.getFrameTree':
                    return {'frameTree': {'frame': {'id': 'f1'}}}
                if method == 'Target.getTargetInfo':
                    return {'targetInfo': {'url': 'http://127.0.0.1:8000/ok', 'title': 'Books'}}
                if method == 'DOM.getDocument':
                    return {'root': {'nodeId': 7}}
                if method == 'DOM.getOuterHTML':
                    return {'outerHTML': '<html><body><a href="/book">Done</a></body></html>'}
                if method == 'Network.getAllCookies':
                    return {'cookies': [{'name': 'cf_clearance', 'value': 'tok', 'domain': '127.0.0.1', 'path': '/'}]}
                return {}
            def send(self, method, **params):
                calls.append(('send:' + method, params))
                return 1
            def event(self, timeout):
                if self.events:
                    return self.events.pop(0)
                if timeout:
                    time.sleep(min(timeout, 0.4))
                return None
        edg_ua = ('Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) '
                  'Chrome/135.0.0.0 Mobile Safari/537.36 EdgA/135.0.0.0')
        resp = {}
        webview.configure(DummyCdp(), {'headers': {'User-Agent': edg_ua}}, resp, '158.0.8127.108')
        self.assertEqual(resp['effectiveUserAgent'], edg_ua)
        ua_call = dict(calls)['Emulation.setUserAgentOverride']
        self.assertEqual(ua_call['platform'], 'Linux armv8l')
        meta = ua_call['userAgentMetadata']
        self.assertEqual(meta['platform'], 'Android')
        self.assertEqual(meta['platformVersion'], '10.0.0')
        self.assertEqual(meta['fullVersion'], '135.0.0.0')
        self.assertEqual(meta['mobile'], True)
        self.assertEqual(meta['wow64'], False)
        self.assertIn({'brand': 'Microsoft Edge', 'version': '135'}, meta['brands'])
        self.assertIn({'brand': 'Chromium', 'version': '135'}, meta['brands'])
        self.assertIn({'brand': 'Not-A.Brand', 'version': '99'}, meta['brands'])
        metrics_call = dict(calls)['Emulation.setDeviceMetricsOverride']
        self.assertEqual(metrics_call['deviceScaleFactor'], 2.75)
        self.assertEqual(metrics_call['mobile'], True)

        # 2. Missing UA aligns to real running Chrome kernel version.
        calls.clear()
        resp2 = {}
        webview.configure(DummyCdp(), {'headers': {}}, resp2, '158.0.8127.108')
        self.assertIn('Chrome/158.0.8127.108', resp2['effectiveUserAgent'])
        self.assertIn('; wv)', resp2['effectiveUserAgent'])
        meta2 = dict(calls)['Emulation.setUserAgentOverride']['userAgentMetadata']
        self.assertEqual(meta2['fullVersion'], '158.0.8127.108')
        self.assertEqual(meta2['platformVersion'], '14.0.0')
        self.assertIn({'brand': 'Android WebView', 'version': '158'}, meta2['brands'])

        # 3. Live interactive load() uses zero Runtime.enable/evaluate, zero Fetch.enable, zero CacheDisabled.
        calls.clear()
        cdp = DummyCdp()
        cdp.events = [
            {'method': 'Network.responseReceived',
             'params': {'type': 'Document', 'frameId': 'f1', 'response': {'status': 200, 'url': 'http://127.0.0.1:8000/ok'}}},
            {'method': 'Page.frameNavigated',
             'params': {'frame': {'id': 'f1', 'loaderId': 'L1', 'url': 'http://127.0.0.1:8000/ok'}}},
            {'method': 'Page.lifecycleEvent',
             'params': {'name': 'load', 'loaderId': 'L1'}},
        ]
        r_live = {'effectiveUserAgent': edg_ua, 'clientHints': {}, 'finalUrl': None,
                  'diagnostics': {'navigations': 0, 'admittedRequests': 0, 'blockedRequests': 0, 'redirectHops': 0}}
        req_live = {'url': 'http://127.0.0.1:8000/start', 'mode': 'live', 'interactive': True, 'delayTimeMs': 100,
                    'budget': {'admissionUrl': 'http://127.0.0.1:9000/admit', 'admissionToken': 'tok'}}
        wv_live = webview.WebView(cdp, req_live, r_live, {'referer': 'http://127.0.0.1:8000/'}, deadline=time.monotonic() + 10)
        self.assertFalse(wv_live.use_fetch)
        wv_live.load()
        methods = [m for m, _ in calls]
        for forbidden in ('Runtime.enable', 'Runtime.evaluate', 'send:Runtime.evaluate',
                          'Fetch.enable', 'Network.setCacheDisabled', 'Network.setBypassServiceWorker'):
            self.assertNotIn(forbidden, methods)
        self.assertIn('Target.getTargetInfo', methods)
        self.assertIn('DOM.getDocument', methods)
        self.assertIn('DOM.getOuterHTML', methods)
        self.assertEqual(r_live['httpStatus'], 200)
        self.assertEqual(r_live['finalUrl'], 'http://127.0.0.1:8000/ok')
        self.assertIn('Done', r_live['body'])
        self.assertEqual(r_live['cookies'][0]['name'], 'cf_clearance')
        self.assertFalse(wv_live.handle({'method': 'Network.webSocketCreated', 'params': {}}))
        req_off = {'url': 'http://127.0.0.1:8000/start', 'mode': 'offline', 'allowedOrigins': ['http://127.0.0.1:8000'],
                   'interactive': True}
        wv_off = webview.WebView(cdp, req_off, dict(r_live), {}, deadline=time.monotonic() + 10)
        wv_off.navigation = 1
        self.assertTrue(wv_off.use_fetch)
        with self.assertRaises(Stop):
            wv_off.handle({'method': 'Network.webSocketCreated', 'params': {}})

    def test_indefinite_interactive_timeout_zero_and_event_log(self):
        import bridge
        import tempfile
        import webview
        from gate import Stop
        from unittest import mock

        log_file = Path(tempfile.mkdtemp(prefix='legado-ev-')) / 'events.jsonl'
        self.addCleanup(lambda: os.path.exists(log_file.parent) and __import__('shutil').rmtree(log_file.parent, ignore_errors=True))
        with mock.patch.dict(os.environ, {'LEGADO_EVENT_LOG': str(log_file)}):
            emit = bridge._make_emitter(True, 'offline')
            emit('browser_launched', pid=123, display='desktop', useFetch=False, timeoutMs=0)
            emit('nav_state', httpStatus=200, url='https://example.invalid/search?secret=PRIVATE123', title='Books\nLine2', hasCfClearance=True)
        self.assertEqual(log_file.stat().st_mode & 0o777, 0o600)
        raw = log_file.read_text()
        self.assertNotIn('PRIVATE123', raw)
        lines = [json.loads(ln) for ln in raw.splitlines() if ln.strip()]
        self.assertEqual([ln['event'] for ln in lines], ['browser_launched', 'nav_state'])
        self.assertEqual(lines[1]['url'], 'https://example.invalid/search')
        self.assertEqual(lines[1]['title'], 'Books Line2')

        # interactive=True + timeoutMs=0 produces deadline=None and exits cleanly when browser dies.
        class DeadCdp:
            target_id = 't1'
            def call(self, method, **params):
                if method == 'Page.getFrameTree':
                    return {'frameTree': {'frame': {'id': 'f1'}}}
                return {}
            def send(self, method, **params):
                return 1
            def event(self, timeout):
                return None
            def is_alive(self):
                return False

        emitted = []
        resp = {'effectiveUserAgent': 'UA', 'clientHints': {}, 'finalUrl': None,
                'diagnostics': {'navigations': 0, 'admittedRequests': 0, 'blockedRequests': 0, 'redirectHops': 0}}
        req = {'url': 'http://127.0.0.1:8000/start', 'mode': 'live', 'interactive': True, 'timeoutMs': 0,
               'budget': {'admissionUrl': 'http://127.0.0.1:9000/admit', 'admissionToken': 'tok'}}
        wv = webview.WebView(DeadCdp(), req, resp, {}, deadline=None, emit=lambda ev, **kw: emitted.append((ev, kw)))
        self.assertIsNone(wv.deadline)
        with self.assertRaises(Stop) as ctx:
            wv.load()
        self.assertEqual(ctx.exception.status, 'CHALLENGE_REQUIRED')
        self.assertEqual(ctx.exception.signals, ['window_closed'])

    def test_launch_user_agent_and_oopif_auto_attach_unit(self):
        import runtime
        import shutil
        import tempfile
        import webview
        from gate import Stop
        from unittest import mock

        edg_ua = ('Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) '
                  'Chrome/135.0.0.0 Mobile Safari/537.36 EdgA/135.0.0.0')

        # 1. _launch_spec includes --user-agent and --disable-blink-features=AutomationControlled
        #    without breaking desktop non-headless / no-disable-gpu guarantees.
        with mock.patch.object(runtime.sys, 'platform', 'win32'), \
             mock.patch.dict(os.environ, {'SYSTEMROOT': 'C:\\Windows'}, clear=True):
            cmd, _, _ = runtime._launch_spec('C:\\Chrome\\chrome.exe', 'C:\\temp\\prof',
                                             desktop={'kind': 'windows', 'display': 'desktop'},
                                             user_agent=edg_ua)
            self.assertIn(f'--user-agent={edg_ua}', cmd)
            self.assertIn('--disable-blink-features=AutomationControlled', cmd)
            self.assertNotIn('--disable-gpu', cmd)
            self.assertNotIn('--enable-automation', cmd)

        # 2. probe_browser_version parses POSIX --version and Windows versioned sibling dirs.
        fake_proc = mock.MagicMock(returncode=0, stdout='Google Chrome for Testing 146.0.7680.178\n')
        with mock.patch.object(runtime, '_is_windows', return_value=False), \
             mock.patch.object(runtime.subprocess, 'run', return_value=fake_proc):
            self.assertEqual(runtime.probe_browser_version('/usr/bin/chrome'), '146.0.7680.178')
        tmp_win = Path(tempfile.mkdtemp(prefix='legado-win-ver-'))
        self.addCleanup(lambda: shutil.rmtree(tmp_win, ignore_errors=True))
        (tmp_win / '134.0.6998.89').mkdir()
        (tmp_win / '146.0.7680.178').mkdir()
        with mock.patch.object(runtime, '_is_windows', return_value=True), \
             mock.patch.object(runtime, '_win_file_version', return_value=None):
            self.assertEqual(runtime.probe_browser_version(tmp_win / 'chrome.exe'), '146.0.7680.178')

        # 3. resolve_user_agent aligns missing UA to real host Chrome version and strips duplicate ;q=.
        default_ua, chrome_v, android_v = webview.resolve_user_agent({'headers': {}}, '146.0.7680.178')
        self.assertIn('; wv)', default_ua)
        self.assertIn('Chrome/146.0.7680.178', default_ua)
        self.assertEqual((chrome_v, android_v), ('146.0.7680.178', '14'))
        self.assertEqual(webview._cdp_accept_language(None, 'zh-CN'), 'zh-CN,zh,en-US,en')
        self.assertEqual(webview._cdp_accept_language('zh-CN,zh;q=0.9,en;q=0.8', 'zh-CN'), 'zh-CN,zh,en')

        # 4. Target.setAutoAttach(flatten=True) syncs OOPIF, nested OOPIF, and worker targets
        #    without Runtime.enable/Runtime.evaluate and isolates child Inspector.detached.
        recorded = []
        class OopifCdp:
            def __init__(self):
                self.target_id = 'main-t'
                self.session = 'main-s'
                self.events = []
            def call(self, method, session_id=None, **params):
                recorded.append(('call', session_id, method, params))
                if method == 'Page.getFrameTree':
                    return {'frameTree': {'frame': {'id': 'f1'}}}
                if method == 'Target.getTargetInfo':
                    return {'targetInfo': {'url': 'http://127.0.0.1:8000/ok', 'title': 'Books'}}
                if method == 'DOM.getDocument':
                    return {'root': {'nodeId': 1}}
                if method == 'DOM.getOuterHTML':
                    return {'outerHTML': '<html><body>OK</body></html>'}
                if method == 'Network.getAllCookies':
                    return {'cookies': [{'name': 'cf_clearance', 'value': 'v', 'domain': '127.0.0.1', 'path': '/'}]}
                return {}
            def send(self, method, session_id=None, **params):
                recorded.append(('send', session_id, method, params))
                return len(recorded)
            def event(self, timeout):
                if self.events:
                    return self.events.pop(0)
                if timeout:
                    time.sleep(min(timeout, 0.4))
                return None

        cdp = OopifCdp()
        resp = {'effectiveUserAgent': None, 'clientHints': {}, 'finalUrl': None,
                'diagnostics': {'navigations': 0, 'admittedRequests': 0, 'blockedRequests': 0, 'redirectHops': 0}}
        req = {'url': 'http://127.0.0.1:8000/start', 'mode': 'live', 'interactive': True, 'delayTimeMs': 100,
               'headers': {'User-Agent': edg_ua},
               'budget': {'admissionUrl': 'http://127.0.0.1:9000/admit', 'admissionToken': 'tok'}}
        headers = webview.configure(cdp, req, resp, '146.0.7680.178')
        cdp.events = [
            {'method': 'Target.attachedToTarget', 'sessionId': 'main-s',
             'params': {'sessionId': 'oopif-1', 'waitingForDebugger': True,
                        'targetInfo': {'targetId': 't-if1', 'type': 'iframe', 'url': 'https://challenges.cloudflare.com/turnstile'}}},
            {'method': 'Target.attachedToTarget', 'sessionId': 'oopif-1',
             'params': {'sessionId': 'oopif-2', 'waitingForDebugger': True,
                        'targetInfo': {'targetId': 't-if2', 'type': 'iframe', 'url': 'https://challenges.cloudflare.com/inner'}}},
            {'method': 'Target.attachedToTarget', 'sessionId': 'oopif-2',
             'params': {'sessionId': 'worker-1', 'waitingForDebugger': True,
                        'targetInfo': {'targetId': 't-w1', 'type': 'worker', 'url': 'https://challenges.cloudflare.com/pow.js'}}},
            {'method': 'Inspector.detached', 'sessionId': 'oopif-1', 'params': {'reason': 'target_closed'}},
            {'method': 'Target.detachedFromTarget', 'sessionId': 'main-s', 'params': {'sessionId': 'oopif-1'}},
            {'method': 'Network.responseReceived', 'sessionId': 'main-s',
             'params': {'type': 'Document', 'frameId': 'f1', 'response': {'status': 200, 'url': 'http://127.0.0.1:8000/ok'}}},
            {'method': 'Page.frameNavigated', 'sessionId': 'main-s',
             'params': {'frame': {'id': 'f1', 'loaderId': 'L1', 'url': 'http://127.0.0.1:8000/ok'}}},
            {'method': 'Page.lifecycleEvent', 'sessionId': 'main-s',
             'params': {'name': 'load', 'loaderId': 'L1'}},
        ]
        wv = webview.WebView(cdp, req, resp, headers, deadline=time.monotonic() + 10)
        wv.load()

        # Main session enabled Target.setAutoAttach(flatten=True, waitForDebuggerOnStart=True)
        self.assertIn(('call', None, 'Target.setAutoAttach',
                       {'autoAttach': True, 'waitForDebuggerOnStart': True, 'flatten': True}), recorded)
        # Both OOPIFs received matching Emulation overrides + recursive Target.setAutoAttach BEFORE resume
        for sid in ('oopif-1', 'oopif-2'):
            sid_seq = [m for kind, s, m, _ in recorded if kind == 'send' and s == sid]
            sid_calls = {m: p for kind, s, m, p in recorded if kind == 'send' and s == sid}
            self.assertEqual(sid_calls['Emulation.setUserAgentOverride']['userAgent'], edg_ua)
            self.assertEqual(sid_calls['Emulation.setUserAgentOverride']['platform'], 'Linux armv8l')
            self.assertEqual(sid_calls['Emulation.setUserAgentOverride']['acceptLanguage'], 'zh-CN,zh,en-US,en')
            self.assertEqual(sid_calls['Emulation.setUserAgentOverride']['userAgentMetadata']['platform'], 'Android')
            self.assertEqual(sid_calls['Emulation.setTouchEmulationEnabled'], {'enabled': True, 'maxTouchPoints': 5})
            self.assertEqual(sid_calls['Emulation.setTimezoneOverride'], {'timezoneId': 'Asia/Shanghai'})
            self.assertEqual(sid_calls['Emulation.setLocaleOverride'], {'locale': 'zh-CN'})
            self.assertEqual(sid_calls['Target.setAutoAttach'],
                             {'autoAttach': True, 'waitForDebuggerOnStart': True, 'flatten': True})
            self.assertNotIn('Emulation.setDeviceMetricsOverride', sid_calls)
            self.assertEqual(sid_seq[-1], 'Runtime.runIfWaitingForDebugger')
        # Worker received UA + timezone overrides BEFORE resume, without page-only calls
        w_seq = [m for kind, s, m, _ in recorded if kind == 'send' and s == 'worker-1']
        w_calls = {m: p for kind, s, m, p in recorded if kind == 'send' and s == 'worker-1'}
        self.assertEqual(w_calls['Emulation.setUserAgentOverride']['userAgent'], edg_ua)
        self.assertEqual(w_calls['Emulation.setTimezoneOverride'], {'timezoneId': 'Asia/Shanghai'})
        self.assertNotIn('Emulation.setDeviceMetricsOverride', w_calls)
        self.assertNotIn('Emulation.setTouchEmulationEnabled', w_calls)
        self.assertEqual(w_seq[-1], 'Runtime.runIfWaitingForDebugger')
        # Zero Runtime.enable / Runtime.evaluate calls in live interactive mode
        self.assertFalse(any(m in ('Runtime.enable', 'Runtime.evaluate') for _, _, m, _ in recorded))
        # Main session Inspector.detached still aborts with window_closed
        with self.assertRaises(Stop) as ctx:
            wv.handle({'method': 'Inspector.detached', 'sessionId': 'main-s', 'params': {}})
        self.assertEqual(ctx.exception.signals, ['window_closed'])

        # 5. Browser.send routes explicit session_id and Browser.call dispatches Target.attachedToTarget immediately.
        from collections import deque
        sent_payloads = []
        class CapWs:
            def send_text(self, text):
                sent_payloads.append(json.loads(text))
        b = object.__new__(runtime.Browser)
        b.sequence = 0
        b.session = 'main-s'
        b.ws = CapWs()
        b.pending = deque()
        b.on_event = None
        b.send('Emulation.setUserAgentOverride', session_id='oopif-1', userAgent=edg_ua)
        b.send('Page.enable')
        b.send('Browser.close', session_id='oopif-1')
        self.assertEqual(sent_payloads[0]['sessionId'], 'oopif-1')
        self.assertEqual(sent_payloads[1]['sessionId'], 'main-s')
        self.assertNotIn('sessionId', sent_payloads[2])

        # Simulate Target.attachedToTarget arriving mid-Browser.call(DOM.getDocument) without deadlocking.
        sent_payloads.clear()
        wv_hook = webview.WebView(b, req, dict(resp), headers, emulation=wv.emulation)
        b.on_event = wv_hook._on_target_event
        incoming = [
            {'method': 'Target.attachedToTarget', 'sessionId': 'main-s',
             'params': {'sessionId': 'oopif-mid', 'waitingForDebugger': True,
                        'targetInfo': {'targetId': 't-mid', 'type': 'iframe', 'url': 'https://challenges.cloudflare.com/'}}},
            {'id': 4, 'result': {'root': {'nodeId': 99}}},
        ]
        b._read = lambda timeout=None: incoming.pop(0)
        doc_res = b.call('DOM.getDocument', depth=0)
        self.assertEqual(doc_res['root']['nodeId'], 99)
        self.assertEqual(len(b.pending), 0)
        mid_methods = [p['method'] for p in sent_payloads if p.get('sessionId') == 'oopif-mid']
        self.assertIn('Emulation.setUserAgentOverride', mid_methods)
        self.assertIn('Target.setAutoAttach', mid_methods)
        self.assertEqual(mid_methods[-1], 'Runtime.runIfWaitingForDebugger')
    def test_dedupe_partitioned_and_duplicate_cookies(self):
        import webview
        now = 1800000000.0
        stale = {'name': 'cf_clearance', 'value': 'OLD_CF', 'domain': '.bilinovel.com', 'path': '/',
                 'expires': now + 86400, 'httpOnly': True, 'secure': True, 'sameSite': 'None'}
        fresh = {'name': 'cf_clearance', 'value': 'NEW_CF', 'domain': '.bilinovel.com', 'path': '/',
                 'expires': now + 172800, 'httpOnly': True, 'secure': True, 'sameSite': 'None',
                 'partitionKey': {'topLevelSite': 'https://bilinovel.com', 'hasCrossSiteAncestor': False}}
        other = {'name': 'sid', 'value': 'S1', 'domain': 'bilinovel.com', 'path': '/', 'expires': -1}

        # Newer partitioned cookie wins regardless of CDP array order, and partitionKey is stripped.
        for raw in ([fresh, stale, other], [stale, fresh, other]):
            deduped = webview._dedupe_cookies(raw, now=now)
            by_name = [c for c in deduped if c['name'] == 'cf_clearance']
            self.assertEqual(len(by_name), 1)
            self.assertEqual(by_name[0]['value'], 'NEW_CF')
            self.assertNotIn('partitionKey', by_name[0])
            self.assertEqual(len(deduped), 2)

        # Equal expires prefers partitioned cookie; leading-dot domain variants also dedupe.
        eq_unpart = dict(stale, domain='bilinovel.com', expires=now + 50000, value='UNPART')
        eq_part = dict(fresh, domain='.bilinovel.com', expires=now + 50000, value='PART')
        deduped_eq = webview._dedupe_cookies([eq_part, eq_unpart], now=now)
        self.assertEqual(len(deduped_eq), 1)
        self.assertEqual(deduped_eq[0]['value'], 'PART')

        # Expired cookie loses to non-expired cookie.
        expired = dict(stale, expires=now - 10, value='EXPIRED')
        session_c = dict(stale, expires=-1, value='LIVE_SESSION')
        deduped_exp = webview._dedupe_cookies([session_c, expired], now=now)
        self.assertEqual(len(deduped_exp), 1)
        self.assertEqual(deduped_exp[0]['value'], 'LIVE_SESSION')

        # WebView.outgoing() and WebView.load() both emit deduplicated cookies.
        class FakeCdp:
            session = 's1'
            def __init__(self):
                self.events = [
                    {'method': 'Network.responseReceived', 'sessionId': 's1',
                     'params': {'type': 'Document', 'frameId': 'f1', 'response': {'status': 200, 'url': 'https://www.bilinovel.com/ok'}}},
                    {'method': 'Page.frameNavigated', 'sessionId': 's1',
                     'params': {'frame': {'id': 'f1', 'loaderId': 'L1', 'url': 'https://www.bilinovel.com/ok'}}},
                    {'method': 'Page.lifecycleEvent', 'sessionId': 's1', 'params': {'name': 'load', 'loaderId': 'L1'}},
                ]
            def call(self, method, **params):
                if method == 'Page.getFrameTree':
                    return {'frameTree': {'frame': {'id': 'f1'}}}
                if method == 'Network.getCookies':
                    return {'cookies': [fresh, stale, other]}
                if method == 'Network.getAllCookies':
                    return {'cookies': [fresh, stale, other]}
                if method == 'DOM.getDocument':
                    return {'root': {'nodeId': 1}}
                if method == 'DOM.getOuterHTML':
                    return {'outerHTML': '<html><title>OK</title><body>hello</body></html>'}
                if method == 'Runtime.evaluate':
                    return {'result': {'value': '<html><title>OK</title><body>hello</body></html>'}}
                return {}
            def send(self, method, **params):
                return 1
            def event(self, timeout=None):
                return self.events.pop(0) if self.events else None
            def is_alive(self):
                return True

        cdp = FakeCdp()
        req = {'url': 'https://www.bilinovel.com/ok', 'interactive': True, 'offline': False, 'allowHighRisk': True}
        resp = {'finalUrl': '', 'diagnostics': {'navigations': 0, 'requests': 0, 'blocked': 0, 'redirects': 0},
                'effectiveUserAgent': 'UA', 'clientHints': {}}
        wv = webview.WebView(cdp, req, resp, {}, deadline=time.monotonic() + 10)
        hdrs = wv.outgoing({'url': 'https://www.bilinovel.com/ok', 'headers': {}}, False)
        self.assertEqual(hdrs['cookie'], 'cf_clearance=NEW_CF; sid=S1')
        wv.load()
        cf_out = [c for c in resp['cookies'] if c['name'] == 'cf_clearance']
        self.assertEqual(len(cf_out), 1)
        self.assertEqual(cf_out[0]['value'], 'NEW_CF')


if __name__ == '__main__':
    unittest.main(verbosity=2)
