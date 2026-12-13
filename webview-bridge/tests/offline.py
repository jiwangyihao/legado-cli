# SPDX-License-Identifier: GPL-3.0-only
"""End-to-end acceptance. No browser downloads, external servers or page traces."""
import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading
import time
import unittest
from urllib.parse import urlsplit


BRIDGE = Path(__file__).resolve().parents[1] / 'bin/legado-webview-bridge'
sys.path.insert(0, str(BRIDGE.parents[1] / 'src'))
from webview import RequestPairing

META = '<meta name="viewport" content="width=device-width,initial-scale=1">'
PROBE = '''({ua:navigator.userAgent, width:innerWidth,height:innerHeight,dpr:devicePixelRatio,
 touch:navigator.maxTouchPoints,lang:navigator.language,tz:Intl.DateTimeFormat().resolvedOptions().timeZone,
 brands:navigator.userAgentData.brands, mobile:navigator.userAgentData.mobile,
 platform:navigator.userAgentData.platform})'''
TRIPWIRE = '<button onclick="fetch(\'/clicked\')">continue</button><script>fetch("/after")</script>'
WEB_JS = 'fetch("/webjs").then(()=>"executed")'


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


def processes():
    result = {}
    for stat in Path('/proc').glob('[0-9]*/stat'):
        try:
            fields = stat.read_text().rsplit(')', 1)[1].split()
            result[int(stat.parent.name)] = (int(fields[1]), int(fields[2]), fields[0])
        except (OSError, IndexError):
            continue
    return result


def descendants(root):
    table = processes()
    owned = {root}
    while True:
        children = {pid for pid, (parent, group, _) in table.items() if parent in owned or group == root}
        if children <= owned:
            return owned - {root}
        owned.update(children)


class Local(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body='', code=200, content='text/html; charset=utf-8', **headers):
        self.send_response(code)
        self.send_header('Content-Type', content)
        for name, value in headers.items():
            self.send_header(name.replace('_', '-'), value)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self):
        data = self.rfile.read(int(self.headers['Content-Length']))
        if self.server is self.server.case.arbiter:
            self.arbitrate(json.loads(data))
        else:
            self.server.case.posted = data
            self.do_GET()

    def arbitrate(self, payload):
        case = self.server.case
        if self.path != '/admit' or self.headers.get('Authorization') != 'Bearer ' + case.token:
            return self.send('{}', 401)
        if payload['op'] == 'release':
            case.events.append(('release', payload['requestId'], payload['status'], payload['challenge']))
            case.active = None
            return self.send('{"ok":true}')
        case.events.append(('admit', urlsplit(payload['url']).path, payload['resourceType'], payload['redirect']))
        if case.active is not None or case.quota == 0:
            return self.send('{"ok":false,"allowed":false,"status":"BUDGET_EXCEEDED"}', 403)
        case.quota -= 1
        case.active = case.quota
        self.send(json.dumps(dict(ok=True, allowed=True, requestId=case.active, remainingRequests=case.quota)))

    def do_GET(self):
        case = self.server.case
        path = self.path
        case.events.append(('wire', path))
        case.times.append(time.monotonic())
        case.requests.append((path, self.headers))
        if path == '/device':
            case.inspect_processes()
            return self.send(META + '<title>ready</title>')
        if path == '/cookie':
            return self.send('<script>document.cookie="js=' + case.secret + '; path=/"</script>',
                             Set_Cookie='server=' + case.secret + '; Path=/; HttpOnly')
        if path == '/start':
            return self.send('', 302, Location='/again')
        if path == '/again':
            return self.send('', 307, Location='/main')
        if path == '/main':
            return self.send('<script src="/app.js"></script><img src="/blocked-image">')
        if path == '/app.js':
            return self.send('''let xhr=new XMLHttpRequest(); xhr.open('GET','/xhr');
              xhr.onload=()=>fetch('/fetch',{method:'POST',body:'posted'}).then(r=>r.text()).then(t=>window.done=t);
              xhr.send();''', content='text/javascript')
        if path in ('/xhr', '/fetch'):
            return self.send('ok', content='text/plain')
        if path == '/relative/script':
            return self.send('window.loaded="资源"', content='text/javascript; charset=utf-8')
        if path == '/external':
            return self.send('<script src="http://forbidden.invalid/script"></script>')
        if path == '/redirect-out':
            return self.send('', 302, Location=case.other + '/not-allowed')
        if path == '/redir':
            return self.send('', 302, Location='/captured')
        if path == '/dynamic':
            return self.send('''<script>setTimeout(()=>{document.body.innerHTML='<p>请输入图片中的验证码</p>'},15)</script>''')
        if path == '/stream':
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            for chunk in ('<div class="cf-'.encode(), 'turnstile">Verify you are human</div>'.encode()):
                self.wfile.write(b'%x\r\n%s\r\n' % (len(chunk), chunk))
            # Never send the terminal chunk: a buffering bridge will time out.
            self.connection.settimeout(5)
            self.connection.recv(1)
            return
        if path == '/passive-cf':
            return self.send('<title>Just a moment...</title><link href="challenges.css">'
                             '<script>window._cf_chl_opt={};</script>'
                             '<script src="/cdn-cgi/challenge-platform/ch.js"></script>'
                             '<button onclick="fetch(\'/clicked\')">click</button>')
        if path == '/cdn-cgi/challenge-platform/ch.js':
            return self.send('setTimeout(()=>{document.cookie="cf_pass=' + case.secret + '; path=/";'
                             'location.replace("/passive-real");},80);', content='text/javascript')
        if path == '/passive-nojs':
            return self.send('<html class="no-js"><head><title>checking</title></head><body>'
                             '<script src="/somework.js"></script>'
                             '<button onclick="fetch(\'/clicked\')">click</button></body></html>')
        if path == '/somework.js':
            return self.send('setTimeout(()=>{document.cookie="js_pass=' + case.secret + '; path=/";'
                             'location.replace("/passive-real");},80);', content='text/javascript')
        if path == '/passive-real':
            if case.secret in (self.headers.get('Cookie') or ''):
                return self.send('<title>real page</title><div id="ok">passed</div>')
            return self.send('<title>missing cookie</title>', 403)
        if path == '/passive-stuck':
            return self.send('<title>Just a moment...</title><script>window._cf_chl_opt={};</script>'
                             '<button onclick="fetch(\'/clicked\')">click</button>')
        if path == '/human':
            return self.send('<title>Just a moment...</title><div class="cf-turnstile"></div>'
                             '<link href="challenges.css"><script>window._cf_chl_opt={}</script>' + TRIPWIRE)
        if path in ('/403', '/429'):
            return self.send(TRIPWIRE, int(path[1:]))
        if path == '/child':
            return self.send('<script src="/429"></script><script src="/after"></script>')
        if path == '/wait':
            case.inspect_processes()
            case.arrived.set()
            return self.send('<title>waiting</title>')
        return self.send('<title>fixture</title>')


class Offline(unittest.TestCase):
    def setUp(self):
        self.token, self.secret = secrets.token_hex(16), secrets.token_hex(16)
        self.requests, self.times, self.events = [], [], []
        self.owned = set()
        self.active = self.posted = None
        self.quota = 6
        self.arrived = threading.Event()
        self.site, self.arbiter, self.denied = (self.start() for _ in range(3))
        self.url = f'http://127.0.0.1:{self.site.server_port}'
        self.other = f'http://127.0.0.1:{self.denied.server_port}'
        self.callback = dict(admissionUrl=f'http://127.0.0.1:{self.arbiter.server_port}/admit',
                             admissionToken=self.token, remainingRequests=6, minIntervalMs=1)

    def start(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), Local)
        server.case = self
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def inspect_processes(self):
        self.owned.update(descendants(self.root))
        self.evidence = []
        for pid in self.owned:
            proc = Path('/proc') / str(pid)
            try:
                args = proc.joinpath('cmdline').read_bytes().split(b'\0')
                if args[0] in (b'Xvfb', b'/chromium/chrome') and not any(a.startswith(b'--type=') for a in args):
                    uid = int(proc.joinpath('status').read_text().split('Uid:')[1].split()[0])
                    self.evidence.append((args, uid, os.stat(proc / 'ns/net').st_ino))
            except OSError:
                continue

    def clean(self):
        table = processes()
        self.assertFalse(self.owned.intersection(table), 'owned process still present (including zombies)')
        self.assertFalse([pid for pid, (_, group, _) in table.items() if group == self.root])

    def request(self, path, **options):
        request = dict(op='load', url=self.url + path, mode='offline', allowedOrigins=[self.url],
                       budget=dict(remainingRequests=10, minIntervalMs=0), timeoutMs=5500)
        request.update(options)
        return json.dumps(request).encode()

    def call(self, path='/', status='OK', **options):
        with subprocess.Popen([BRIDGE], stdin=-1, stdout=-1, stderr=-1) as child:
            self.root = child.pid
            out, err = child.communicate(self.request(path, **options), timeout=9)
            self.assertEqual(child.returncode, 0)
        self.clean()
        self.assertFalse(err, 'unexpected stderr')
        self.assertEqual(len(out.splitlines()), 1)
        reply = json.loads(out)
        diag = reply['diagnostics']
        self.assertFalse(any(secret in json.dumps(diag) for secret in (self.secret, self.token)))
        self.assertEqual(reply['status'], status, str(diag))
        self.assertEqual(reply['ok'], status == 'OK')
        return reply

    def wire(self):
        return [path for path, _ in self.requests]

    def test_device_and_user_agent(self):
        health = self.call(op='health')
        self.assertEqual(health['diagnostics']['admittedRequests'], 0)
        for custom in (False, True):
            opts = (dict(headers={'uSeR-aGeNt': 'LocalFixture/42'}, deviceProfile={'chromeVersion': '131.0.0.0'})
                    if custom else {})
            ua = self.call(op='getWebViewUA', **opts)
            page = self.call('/device', javaScript=PROBE, **opts)
            diag, probe = page['diagnostics'], json.loads(page['jsResult'])
            self.assertIs(diag['headless'], False)
            self.assertEqual({args[0] for args, _, _ in self.evidence}, {b'Xvfb', b'/chromium/chrome'})
            for args, uid, network in self.evidence:
                self.assertNotEqual(uid, 0)
                self.assertNotEqual(network, os.stat('/proc/self/ns/net').st_ino)
                self.assertFalse(any(b'--headless' in a or b'headless_shell' in a for a in args))
                if args[0] == b'Xvfb':
                    self.assertIn(diag['display'].encode(), args)
                else:
                    self.assertIn(b'--ozone-platform=x11', args)
            headers = self.requests[-1][1]
            expected = ua['effectiveUserAgent']
            if custom:
                self.assertEqual(expected, 'LocalFixture/42')
            else:
                self.assertIn('; wv)', expected)
                self.assertIn(diag['browser'], expected)
            self.assertEqual({page['effectiveUserAgent'], headers['User-Agent'], probe.pop('ua')}, {expected})
            self.assertEqual(ua['clientHints'], page['clientHints'])
            for name, value in ua['clientHints'].items():
                self.assertEqual(headers[name], value)
            self.assertEqual(headers['Sec-CH-UA-Mobile'], '?1')
            self.assertEqual(headers['Sec-CH-UA-Platform'], '"Android"')
            brands = ', '.join('"{brand}";v="{version}"'.format(**item) for item in probe.pop('brands'))
            self.assertEqual(headers['Sec-CH-UA'], brands)
            self.assertGreater(probe['touch'], 0)
            self.assertEqual(probe, dict(width=412, height=915, dpr=2.625, touch=probe['touch'],
                                         lang='zh-CN', tz='Asia/Shanghai', mobile=True, platform='Android'))
            print('device', diag, probe, 'customUA' if custom else 'wv', 'UA+CH=equal', flush=True)

    def test_cookie_headers_and_private_ipc(self):
        c = dict(name='input', value=self.secret, domain='127.0.0.1', path='/', secure=False, httpOnly=False)
        reply = self.call('/cookie', cookies=[c], headers={'X-Fixture': 'present', 'Cookie': 'extra=' + self.secret,
                          'Referer': self.url + '/ref', 'Authorization': 'Bearer ' + self.token},
                          javaScript='document.cookie.includes("input=") && !document.cookie.includes("server=")')
        headers = self.requests[0][1]
        self.assertEqual(headers['X-Fixture'], 'present')
        self.assertEqual(headers['Referer'], self.url + '/ref')
        self.assertTrue('input=' + self.secret in headers['Cookie'] and 'extra=' + self.secret in headers['Cookie'])
        self.assertEqual(reply['jsResult'], 'true')
        cookies = {item['name']: item for item in reply['cookies']}
        self.assertEqual(set(cookies), {'input', 'extra', 'server', 'js'})
        self.assertTrue(cookies['server']['httpOnly'] and all(c['value'] == self.secret for c in cookies.values()))

    def test_inline_base_delay_retry_and_default_html(self):
        reply = self.call(html='<script src="script"></script><script>setTimeout(()=>window.done=loaded,155)</script>',
                          baseUrl=self.url + '/relative/page', delayTimeMs=100, javaScript='window.done')
        self.assertEqual(reply['jsResult'], '资源')
        self.assertEqual(self.wire(), ['/relative/script'])
        self.assertEqual(reply['diagnostics']['admittedRequests'], 1)
        self.assertGreaterEqual(time.monotonic() - self.times[0], .19)
        reply = self.call(html='<p>inline</p>', javaScript='window.n=(window.n||0)+1;window.n>1?window.n:null')
        self.assertEqual(reply['jsResult'], '2')
        result = self.call(html='<script>setTimeout(()=>document.title="ready",650)</script>')
        self.assertIn('<title>ready</title>', result['body'])
        self.assertEqual(result['diagnostics']['admittedRequests'], 0)

    def test_sniff_and_navigation(self):
        source = self.call(sourceRegex=r'.*/media\.m3u8\?part=2', javaScript="fetch('/media.m3u8?part=2')")
        self.assertEqual(source['matchedSourceUrl'], self.url + '/media.m3u8?part=2')
        target = self.call('/redir', overrideUrlRegex=r'.*/captured')
        self.assertEqual(target['matchedOverrideUrl'], self.url + '/captured')
        target = self.call(overrideUrlRegex=r'.*/next', javaScript="location.href='/next'")
        self.assertEqual(target['matchedOverrideUrl'], self.url + '/next')
        self.assertEqual(self.wire(), ['/', '/redir', '/'])

    def test_single_flight_callback_every_hop(self):
        reply = self.call('/start', budget=self.callback, javaScript='window.done')
        self.assertEqual(reply['jsResult'], 'ok')
        self.assertEqual(reply['finalUrl'], self.url + '/main')
        expected = []
        for i, (path, kind, code) in enumerate([('/start', 'Document', 302), ('/again', 'Document', 307),
                ('/main', 'Document', 200), ('/app.js', 'Script', 200), ('/xhr', 'XHR', 200), ('/fetch', 'Fetch', 200)]):
            expected.extend([('admit', path, kind, i in (1, 2)), ('wire', path), ('release', 5-i, code, False)])
        self.assertEqual(self.events, expected)
        self.assertIsNone(self.active)
        self.assertEqual(self.posted, b'posted')
        self.assertEqual(reply['diagnostics']['admittedRequests'], 6)
        self.assertEqual(reply['diagnostics']['redirectHops'], 2)
        self.assertTrue(all(h.get('Authorization') is None for _, h in self.requests))
        print('ordered events', self.events, flush=True)

    def test_quotas_and_spacing(self):
        reply = self.call('/start', status='BUDGET_EXCEEDED', budget=dict(remainingRequests=2, minIntervalMs=90))
        self.assertEqual(self.wire(), ['/start', '/again'])
        self.assertGreaterEqual(self.times[1] - self.times[0], .08)
        self.assertEqual(reply['diagnostics']['admittedRequests'], 2)
        self.assertEqual(reply['diagnostics']['blockedRequests'], 1)
        self.quota = 1
        self.call('/start', status='BUDGET_EXCEEDED', budget=self.callback)
        self.assertEqual(self.wire(), ['/start', '/again', '/start'])
        self.call(status='BUDGET_EXCEEDED', budget={'remainingRequests': 0})
        self.assertEqual(len(self.requests), 3)

    def test_offline_fail_closed(self):
        self.call('/external', status='OFFLINE_BLOCKED', budget=self.callback,
                  allowedOrigins=[self.url, 'http://forbidden.invalid'])
        self.call('/redirect-out', status='OFFLINE_BLOCKED')
        self.call(status='OFFLINE_BLOCKED', allowedOrigins=[])
        self.call(status='OFFLINE_BLOCKED', html='<img src="http://forbidden.invalid/image">')
        self.assertEqual(self.wire(), ['/external', '/redirect-out'])
        self.assertEqual(sum(e[0] == 'admit' for e in self.events), 1)

    def test_challenge_immediate_no_click_or_js(self):
        for path in ('/human', '/403', '/429', '/child', '/dynamic'):
            challenged = path in ('/human', '/dynamic')
            reply = self.call(path, status='CHALLENGE_REQUIRED' if challenged else 'RESTRICTED_RESPONSE',
                              javaScript=WEB_JS, delayTimeMs=8000, timeoutMs=3500, budget=self.callback)
            self.assertIsNone(reply['jsResult'])
            self.assertTrue(reply['challenge']['detected'])
            self.assertTrue(reply['challenge']['signals'])
            if path == '/human':
                self.assertEqual(set(reply['challenge']['signals']),
                                 {'turnstile', '_cf_chl_opt', 'just_a_moment', 'challenges.css'})
            if path != '/dynamic':
                self.assertEqual(self.events[-1][0], 'release')
                self.assertIs(self.events[-1][-1], True)
            self.assertLess(reply['diagnostics']['durationMs'], 3500)
            print(path, reply['status'], reply['challenge']['signals'], reply['diagnostics']['durationMs'], 'ms', flush=True)
        self.assertEqual(self.wire(), ['/human', '/403', '/429', '/child', '/429', '/dynamic'])
        print('clicks=0, after=0, webJs=0', flush=True)

    def test_streaming_challenge_without_eof(self):
        reply = self.call('/stream', status='CHALLENGE_REQUIRED', javaScript=WEB_JS,
                          timeoutMs=3500, budget=self.callback)
        self.assertEqual(set(reply['challenge']['signals']), {'turnstile', 'captcha'})
        self.assertEqual(self.wire(), ['/stream'])
        self.assertEqual(self.events[-1], ('release', 5, 200, True))
        print('stream interrupted before EOF', reply['diagnostics']['durationMs'], 'ms', flush=True)

    def test_passive_wait_passes_offline_and_live(self):
        for mode in ('offline', 'live'):
            for start_path, script_path, cookie_name in [
                ('/passive-cf', '/cdn-cgi/challenge-platform/ch.js', 'cf_pass'),
                ('/passive-nojs', '/somework.js', 'js_pass'),
            ]:
                with self.subTest(mode=mode, path=start_path):
                    self.requests.clear()
                    self.events.clear()
                    self.quota = 6
                    reply = self.call(start_path, mode=mode, budget=self.callback,
                                      javaScript='document.getElementById("ok").textContent',
                                      timeoutMs=6000)
                    self.assertEqual(reply['jsResult'], 'passed')
                    self.assertEqual(reply['finalUrl'], self.url + '/passive-real')
                    self.assertEqual(self.wire(), [start_path, script_path, '/passive-real'])
                    self.assertNotIn('/clicked', self.wire())
                    self.assertEqual(reply['diagnostics']['admittedRequests'], 3)
                    cookies = {c['name']: c['value'] for c in reply['cookies']}
                    self.assertEqual(cookies.get(cookie_name), self.secret)
                    admitted = [e[1] for e in self.events if e[0] == 'admit']
                    released = [e[3] for e in self.events if e[0] == 'release']
                    self.assertEqual(admitted, [start_path, script_path, '/passive-real'])
                    self.assertEqual(released, [False, False, False])

    def test_passive_wait_stuck_stops_without_webjs(self):
        reply = self.call('/passive-stuck', status='CHALLENGE_REQUIRED', javaScript=WEB_JS,
                          delayTimeMs=100, timeoutMs=1800, budget=self.callback)
        self.assertIsNone(reply['jsResult'])
        self.assertTrue(reply['challenge']['detected'])
        self.assertIn('_cf_chl_opt', reply['challenge']['signals'])
        self.assertEqual(self.wire(), ['/passive-stuck'])
        self.assertNotIn('/webjs', self.wire())
        self.assertNotIn('/clicked', self.wire())
    def test_timeout_and_empty_eof(self):
        self.call('/wait', status='TIMEOUT', timeoutMs=1500, javaScript='new Promise(()=>{})')
        self.assertTrue(self.arrived.is_set() and self.owned)
        proc = subprocess.run([BRIDGE], capture_output=True, input=b'', timeout=3)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b'', b''))

    def test_parent_death_and_bridge_kill(self):
        self.assertEqual(ctypes.CDLL(None).prctl(36, 1, 0, 0, 0), 0)
        helper = '''import subprocess,sys
p=subprocess.Popen([sys.argv[1]], stdin=-1, stdout=-1, stderr=-1)
print(p.pid, flush=True)
p.communicate(sys.stdin.buffer.readline())
'''
        for kill_parent in (True, False):
            self.arrived.clear()
            with subprocess.Popen([sys.executable, '-c', helper, BRIDGE], stdin=-1, stdout=-1) as parent:
                self.root = int(parent.stdout.readline())
                parent.stdin.write(self.request('/wait', delayTimeMs=30000, timeoutMs=45000) + b'\n')
                parent.stdin.flush()
                self.assertTrue(self.arrived.wait(5) and self.owned)
                os.kill(parent.pid if kill_parent else self.root, signal.SIGKILL)
                parent.wait(timeout=4)
                signal.alarm(5)
                try:
                    while True:
                        os.waitpid(-1, 0)
                except ChildProcessError:
                    pass
                finally:
                    signal.alarm(0)
                self.clean()
                print('killed', 'parent' if kill_parent else 'bridge', 'owned survivors=0', flush=True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
