import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import time
from tests.test_webview import CLI, Local

PROBE = CLI.parents[1] / 'examples/probe.json'


class Cli(Local):
    def setUp(self):
        super().setUp()
        self.snap = {'responses': {self.url + '/start': '<a href="/info">First</a>'}}
        self.file = self.root / 'source.json'
        self.file.write_text(json.dumps(self.source))

    def test_array_selection_and_gates(self):
        self.file.write_text(json.dumps([self.source, dict(self.source, bookSourceName='Other',bookSourceUrl=self.url + '/other')]))
        self.assertEqual(self.invoke('validate',self.file)['data']['valid'],2)
        self.assertEqual(self.invoke('inspect',self.file,'--source-name','Other')['source']['index'],1)
        self.assertEqual(self.invoke('inspect',self.file,'--source-url',self.url)['source']['index'],0)
        for options in [[],['--live','--min-interval-ms','499'],['--live','--break-at','step1']]:
            self.invoke('search',self.file,'--query','test',*options,code=2)
        doc = self.invoke('search', self.file, '--live','--query','test',code=2)
        self.assertEqual([s['index'] for s in doc['data']['candidates']],[0,1])
        self.source['loginUrl'] = 'restricted'
        self.search(code=4)
        self.assertEqual(self.paths(),[])

    def test_invalid_schema_and_rule(self):
        self.file.write_text(json.dumps([{}, dict(self.source,ruleSearch={'name':'@js:if ('})]))
        doc = self.invoke('validate',self.file,code=3)
        self.assertEqual(doc['data']['invalid'],2)
        self.assertIn('ruleSearch.name',doc['data']['sources'][1]['errors'])

    def test_pause_and_filter(self):
        self.source['ruleSearch']['bookUrl'] = "@js:java.ajax('"+self.url+"/unreached')"
        for target in ['step3','search.name']:
            doc = self.search('--break-at',target,fixture=self.snap)
            bp = doc['data']['breakpoint']
            self.assertEqual(bp['snapshot']['preview'],'First')
            self.assertIn('search.ruleSearch.bookUrl',bp['remainingSteps'])
            self.assertEqual(doc['budget']['usedRequests'],1)
        self.source['ruleSearch']['bookUrl'] = 'href'
        doc = self.search('--only-field','ruleSearch.name',fixture=self.snap)
        self.assertEqual([s['field'] for s in doc['stages'][0]['steps']],['ruleSearch.name'])
        self.assertEqual(doc['budget']['usedRequests'],1)
        self.assertFalse((self.root/'locks').exists())

    def test_private_session_and_credentials(self):
        session = self.root / 'session'
        cred = self.root / 'cred'
        cred.write_text(json.dumps({'headers':{'Authorization':'Bearer PRIVATE123'},'loginInfo':{'user':'LOGIN-PRIVATE123'}}))
        os.chmod(cred,0o600)
        self.snap['responses'][self.url+'/start'] = dict(headers={'Set-Cookie':'seed=PRIVATE123; Path=/'},body='<a href="/info">First</a>')
        self.source['ruleSearch']['name'] = "@js:cache.put('saved','persistent'); source.put('tag','held'); source.getLoginInfoMap().get('user') + ' First'"
        doc = self.search('--cred-file',cred,'--session-state',session,fixture=self.snap)
        self.assertIn('[REDACTED]',doc['data']['search'][0]['name'])
        self.assertEqual(session.stat().st_mode & 0o777,0o600)
        self.assertNotIn('LOGIN-PRIVATE123',session.read_text())
        self.assertNotIn('Bearer PRIVATE123',session.read_text())
        old = session.stat().st_ino
        self.snap['responses'][self.url+'/start'] = '<a href="/info">Second</a>'
        self.source['ruleSearch']['name'] = "@js:cache.get('saved')+'-'+source.get('tag')+'-'+cookie.getKey(baseUrl,'seed')"
        doc = self.search('--session-state',session,fixture=self.snap)
        self.assertEqual(doc['data']['search'][0]['name'],'persistent-held-[REDACTED]')
        self.assertNotEqual(old,session.stat().st_ino)
        os.chmod(session,0o644)
        self.search('--session-state',session,fixture=self.snap,code=4)
        os.chmod(cred,0o644)
        self.search('--cred-file',cred,fixture=self.snap,code=4)

    def test_redirects_and_ajax(self):
        rs = self.snap['responses']
        rs[self.url+'/jump'] = dict(status=302,headers={'Location':'/final'},body='')
        rs[self.url+'/final'] = 'Reached'
        self.source['ruleSearch']['name'] = "@js:java.ajax('"+self.url+"/jump')"
        doc = self.search(fixture=self.snap)
        self.assertEqual(doc['data']['search'][0]['name'],'Reached')
        self.assertEqual([doc['budget'][key] for key in ['usedRequests','redirectHops','jsNetworkCalls']],[3,1,2])
        for args,reason in [(['--max-requests','2'],'BUDGET_EXCEEDED'),(['--max-redirects','0'],'REDIRECT_LIMIT')]:
            doc = self.search(*args,fixture=self.snap,code=4)
            self.assertEqual(doc['diagnostics'][0]['code'],reason)
            self.assertEqual(doc['budget']['usedRequests'],2)

    def test_jsoup_direct_and_circuit(self):
        self.source['ruleSearch']['name'] = "@js:java.get('"+self.url+"/api',{}).body()"
        self.snap['responses'][self.url+'/api'] = 'FromJsoup'
        doc = self.search(fixture=self.snap)
        self.assertEqual(doc['data']['search'][0]['name'],'FromJsoup')
        self.assertEqual(doc['budget']['jsNetworkCalls'],1)
        self.source['ruleSearch']['name'] = "@js:try{java.get('"+self.url+"/api',{})}catch(e){};java.ajax('"+self.url+"/blocked')"
        for status,body in [(429,'slow down'),(403,''),(200,'<div>请输入图片中的验证码</div>')]:
            self.snap['responses'][self.url+'/api'] = dict(status=status,body=body)
            doc = self.search(fixture=self.snap,code=4)
            self.assertEqual(doc['budget']['usedRequests'],2)
            self.assertIn(doc['diagnostics'][0]['code'],['RESTRICTED_RESPONSE','CHALLENGE_REQUIRED'])
        self.assertFalse(self.paths())

    def test_cross_process_single_flight(self):
        events = []
        body = self.snap['responses'][self.url+'/start']
        class Slow(dict):
            def get(self,key,default):
                events.append(time.monotonic())
                time.sleep(0.6)
                events.append(time.monotonic())
                return 200,body,{}
        self.server.pages = Slow()
        def request(_):
            return self.invoke('search',self.file,'--query','t','--live','--min-interval-ms','500')
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            docs = list(pool.map(request,range(2)))
        self.assertEqual(self.paths(),['/start','/start'])
        self.assertGreaterEqual(events[2]-events[0],0.5)
        self.assertEqual([d['budget']['usedRequests'] for d in docs],[1,1])
        stamp, = (self.root/'locks').iterdir()
        self.assertEqual((len(stamp.name),stamp.stat().st_size),(64,8))

    def test_missing_snapshot_and_unsupported(self):
        doc = self.search(fixture={},code=5)
        self.assertEqual(doc['diagnostics'][0]['code'],'FIXTURE_MISS')
        self.source['ruleSearch']['name'] = '@js:java.startBrowser("about:blank","preview")'
        doc = self.search(fixture=self.snap,code=6)
        self.assertEqual(doc['capabilities']['unsupported'],['startBrowser'])
        self.assertEqual(self.paths(),[])

    def test_symlink_and_four_stages(self):
        launcher = self.root / 'bin with spaces' / 'legado-cli'
        launcher.parent.mkdir()
        launcher.symlink_to(CLI)
        (self.root / 'probe.json').symlink_to(PROBE)
        proc = subprocess.run([launcher,'replay','probe.json','--skip-explore','--max-requests','4'],
                              cwd=self.root,env=self.env,capture_output=True,text=True,timeout=20,check=True)
        report = json.loads(proc.stdout)
        self.assertEqual(list(report['data']), ['search','info','toc','content'])
        self.assertEqual(report['data']['content']['text'].strip(),'The river starts here.')
        self.assertEqual(report['budget']['usedRequests'],4)
        five = self.invoke('replay',PROBE)
        self.assertEqual(five['data']['explore'][0]['name'],'Estuary')
        source = json.loads(PROBE.read_text())['source']
        self.file.write_text(json.dumps(source))
        run = self.invoke('run',self.file,'--query','River','--fixture',PROBE,'--skip-explore','--no-cookies')
        self.assertEqual(run['data'],report['data'])
        self.invoke('run',self.file,'--query','River','--fixture',PROBE,'--skip-explore','--explore-index','0',code=2)

    def test_anonymous_all_hops(self):
        self.server.pages = {
            '/start': (302,'',{'Location':'/next','Set-Cookie':'sid=PRIVATE123; Path=/'}),
            '/next': (200,'<a href="/book">book</a>',{'Set-Cookie':'next=PRIVATE123; Path=/'}),
            '/api': (200,'public',{})}
        self.env['LEGADO_CLI_CRED_COOKIE'] = 'env=PRIVATE123'
        self.env['LEGADO_CLI_CRED_AUTHORIZATION'] = 'Bearer PRIVATE123'
        self.env['LEGADO_CLI_CRED_USER'] = 'PRIVATE123'
        self.source['header'] = {'Cookie':'header=PRIVATE123', 'Authorization':'Bearer PRIVATE123'}
        self.source['ruleSearch']['name'] = ("@js:cookie.setCookie(baseUrl,'script=PRIVATE123');"
            "var name=java.get('"+self.url+"/api',{'coOkie':'js=PRIVATE123','Authorization':'Bearer PRIVATE123'}).body();"
            "source.getLoginInfoMap().isEmpty()?name:'unexpected'")
        self.file.write_text(json.dumps(self.source))
        result = self.invoke('search',self.file,'--query','River','--live','--no-cookies',
                             '--min-interval-ms','3000','--max-requests','5')
        self.assertEqual(result['data']['search'][0]['name'],'public')
        self.assertEqual(result['budget']['usedRequests'],3)
        self.assertEqual(self.paths(),['/start','/next','/api'])
        for _, headers in self.server.seen:
            self.assertNotIn('Cookie',headers)
            self.assertNotIn('Authorization',headers)

    def test_anonymous_no_state_no_browser(self):
        for arg in ('--session-state','--cred-file'):
            result = self.search('--no-cookies',arg,self.root/'absent',code=2)
            self.assertEqual(result['diagnostics'][0]['code'],'ANONYMOUS_CONFLICT')
        result = self.search('--no-cookies','--interactive-browser',code=2)
        self.assertEqual(result['diagnostics'][0]['code'],'ANONYMOUS_CONFLICT')
        self.invoke('validate',self.file,'--interactive-browser',code=2)
        self.source['searchUrl'] = '/start,{"webView":true}'
        result = self.search('--no-cookies',code=4)
        self.assertEqual(result['diagnostics'][0]['code'],'ANONYMOUS_WEBVIEW_BLOCKED')
        self.assertEqual(result['budget']['usedRequests'],0)
        self.assertEqual(self.paths(),[])

    def test_verification_and_login_before_source_scripts(self):
        self.source['ruleSearch']['bookList'] = "@js:java.ajax('"+self.url+"/forbidden');[]"
        interactive = ['搜索验证','<form id="search_challenge">','<div class="cf-turnstile"></div>','请输入图片中的验证码']
        passive = ['<html class="no-js">','<script src="/somework.js"></script>','<title>Just a moment...</title>']
        restricted = ['请先登录', '<input type="password">', '<title>Sign in</title>']
        for body in interactive + restricted:
            with self.subTest(mode='normal', body=body):
                self.snap['responses'][self.url+'/start'] = body
                result = self.search(fixture=self.snap,code=4)
                expected = 'CHALLENGE_REQUIRED' if body in interactive else 'RESTRICTED_RESPONSE'
                self.assertEqual(result['diagnostics'][0]['code'],expected)
                self.assertEqual(result['budget']['jsNetworkCalls'],0)
                self.assertEqual(result['budget']['usedRequests'],1)
        for body in passive:
            with self.subTest(mode='anonymous', body=body):
                self.snap['responses'][self.url+'/start'] = body
                result = self.search('--no-cookies',fixture=self.snap,code=4)
                self.assertEqual(result['diagnostics'][0]['code'],'CHALLENGE_REQUIRED')
                self.assertEqual(result['budget']['jsNetworkCalls'],0)
                self.assertEqual(result['budget']['usedRequests'],1)
        for status in (302,401):
            self.server.pages['/start'] = (status,'',{'Location':'/login?redirect=/next'})
            result = self.search(code=4)
            self.assertEqual(result['diagnostics'][0]['code'],'RESTRICTED_RESPONSE')
        self.assertEqual(self.paths(),['/start','/start'])

    def test_release_install_sha256_and_pure_jre_runtime(self):
        import shutil
        repo = CLI.parents[1]
        dist = repo / 'dist'
        sums = dist / 'SHA256SUMS.txt'
        archive = None
        if sums.exists():
            for line in sums.read_text().splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    cand = dist / parts[1].lstrip('*')
                    if cand.exists():
                        archive = cand
                        break
        if archive is None:
            subprocess.run([str(repo / 'scripts/package-release.sh'), 'v0.1.1'], cwd=repo, check=True,
                           capture_output=True, text=True, timeout=120)
            archive = dist / 'legado-cli-v0.1.1.tar.gz'
        tag = archive.name.removeprefix('legado-cli-').removesuffix('.tar.gz')
        payloads = {'/SHA256SUMS.txt': sums.read_bytes(), '/' + archive.name: archive.read_bytes()}
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        class ReleaseHandler(BaseHTTPRequestHandler):
            def log_message(self, *args): return
            def do_GET(self):
                data = payloads.get(self.path)
                if data is None:
                    self.send_response(404); self.end_headers(); return
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        srv = ThreadingHTTPServer(('127.0.0.1', 0), ReleaseHandler)
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base_url = f'http://127.0.0.1:{srv.server_port}'
        fake_home = self.root / 'install-home'
        empty_cwd = self.root / 'empty-cwd'
        fake_home.mkdir()
        empty_cwd.mkdir()
        inst_env = dict(self.env, HOME=str(fake_home), LEGADO_RELEASE_BASE_URL=base_url)
        res = subprocess.run(['sh', str(repo / 'install.sh')], cwd=empty_cwd, env=inst_env,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        install_dir = fake_home / '.local/lib/legado-cli'
        bin_link = fake_home / '.local/bin/legado-cli'
        self.assertTrue(bin_link.is_symlink())
        self.assertFalse((install_dir / 'upstream').exists())
        self.assertFalse((install_dir / '.git').exists())
        self.assertTrue((install_dir / 'LICENSE').is_file())
        self.assertTrue((install_dir / 'bin/legado-cli.cmd').is_file())
        self.assertTrue((install_dir / 'webview-bridge/bin/legado-webview-bridge.cmd').is_file())
        notice = (install_dir / 'NOTICE.txt').read_text()
        self.assertIn(f'git clone --branch {tag} --recurse-submodules', notice)
        real_java = shutil.which('java')
        if not real_java:
            for cand in Path('/usr/lib/jvm').glob('*/bin/java'):
                if cand.is_file(): real_java = str(cand); break
        self.assertIsNotNone(real_java)
        jre_bin = self.root / 'jre-only-bin'
        jre_bin.mkdir()
        (jre_bin / 'java').symlink_to(real_java)
        for tool in ('sh', 'dirname', 'basename', 'readlink', 'awk', 'cat', 'uname'):
            found = shutil.which(tool)
            if found:
                (jre_bin / tool).symlink_to(found)
        jre_env = {'HOME': str(fake_home), 'PATH': str(jre_bin), 'LANG': 'C.UTF-8'}
        self.assertIsNone(shutil.which('javac', path=jre_env['PATH']))
        self.assertIsNotNone(shutil.which('java', path=jre_env['PATH']))
        ver = subprocess.run([str(bin_link), '--version'], cwd=empty_cwd, env=jre_env,
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(ver.returncode, 0, ver.stdout + ver.stderr)
        self.assertEqual(ver.stdout.strip(), 'legado-cli 0.1.1')
        rep = subprocess.run([str(bin_link), 'replay', str(install_dir / 'examples/probe.json'), '--skip-explore'],
                             cwd=empty_cwd, env=jre_env, capture_output=True, text=True, timeout=30)
        self.assertEqual(rep.returncode, 0, rep.stdout + rep.stderr)
        report = json.loads(rep.stdout)
        self.assertTrue(report['ok'])
        self.assertEqual(report['data']['content']['text'].strip(), 'The river starts here.')
        # Tampered archive must fail SHA-256 verification and leave existing install untouched
        payloads['/' + archive.name] = payloads['/' + archive.name][:-4] + b'XXXX'
        bad = subprocess.run(['sh', str(repo / 'install.sh')], cwd=empty_cwd, env=inst_env,
                             capture_output=True, text=True, timeout=30)
        self.assertNotEqual(bad.returncode, 0)
        ver2 = subprocess.run([str(bin_link), '--version'], cwd=empty_cwd, env=jre_env,
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(ver2.returncode, 0, ver2.stdout + ver2.stderr)
        self.assertEqual(ver2.stdout.strip(), 'legado-cli 0.1.1')

    def test_empty_inline_cookie_placeholder_vs_real_credentials(self):
        session = self.root / 'empty-cookie.session.json'
        self.server.pages['/start'] = (200, '<a href="/book">Seed</a>', {'Set-Cookie': 'clearance=PRIVATE123; Path=/'})
        self.source['header'] = json.dumps({'Referer': self.url + '/', 'User-Agent': '', 'Cookie': ''})
        doc1 = self.search('--session-state', session)
        self.assertEqual(doc1['data']['search'][0]['name'], 'Seed')
        self.assertEqual(session.stat().st_mode & 0o777, 0o600)
        self.server.seen.clear()
        self.source['header'] = json.dumps({'Referer': self.url + '/', 'User-Agent': '', 'Cookie': '   '})
        doc2 = self.search('--session-state', session)
        self.assertEqual(doc2['data']['search'][0]['name'], 'Seed')
        self.assertIn('clearance=PRIVATE123', self.server.seen[0][1].get('Cookie', ''))
        for bad_header in ({'Cookie': 'sid=PRIVATE123'}, {'Authorization': 'Bearer PRIVATE123'}):
            self.server.seen.clear()
            self.source['header'] = json.dumps(bad_header)
            bad = self.search('--session-state', session, code=4)
            self.assertEqual(bad['diagnostics'][0]['code'], 'INLINE_CREDENTIALS')
            self.assertEqual(self.paths(), [])

    def _start_mock_legado_web(self, initial_sources, ws_behavior):
        import base64
        import hashlib
        import socketserver
        import struct
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, urlsplit

        store = {s['bookSourceUrl']: dict(s) for s in initial_sources}
        events = []

        class LegadoHttpHandler(BaseHTTPRequestHandler):
            def log_message(self, *args): return
            def _send_html_json(self, obj):
                raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                # NanoHTTPD in Legado defaults to text/html for JSON envelopes.
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                u = urlsplit(self.path)
                events.append(('GET', u.path))
                if u.path == '/getBookSources':
                    if not store:
                        self._send_html_json({'isSuccess': False, 'errorMsg': '书源列表为空'})
                    else:
                        self._send_html_json({'isSuccess': True, 'errorMsg': '', 'data': list(store.values())})
                elif u.path == '/getBookSource':
                    target = (parse_qs(u.query).get('url') or [''])[0]
                    item = store.get(target)
                    if item is None:
                        self._send_html_json({'isSuccess': False, 'errorMsg': '未找到书源'})
                    else:
                        self._send_html_json({'isSuccess': True, 'errorMsg': '', 'data': item})
                else:
                    self.send_response(404); self.end_headers()

            def do_POST(self):
                u = urlsplit(self.path)
                length = int(self.headers.get('Content-Length', '0'))
                body = self.rfile.read(length).decode('utf-8')
                events.append(('POST', u.path))
                if u.path == '/saveBookSource':
                    obj = json.loads(body)
                    store[obj['bookSourceUrl']] = obj
                    self._send_html_json({'isSuccess': True, 'errorMsg': '', 'data': ''})
                elif u.path == '/deleteBookSources':
                    items = json.loads(body)
                    for item in items:
                        store.pop(item.get('bookSourceUrl'), None)
                    self._send_html_json({'isSuccess': True, 'errorMsg': '', 'data': '已执行'})
                else:
                    self.send_response(404); self.end_headers()

        class WsHandler(socketserver.BaseRequestHandler):
            def _recv_exact(self, n):
                buf = bytearray()
                while len(buf) < n:
                    chunk = self.request.recv(n - len(buf))
                    if not chunk:
                        return None
                    buf.extend(chunk)
                return bytes(buf)

            def _recv_frame(self):
                hdr = self._recv_exact(2)
                if not hdr:
                    return None
                opcode = hdr[0] & 0x0F
                masked = bool(hdr[1] & 0x80)
                length = hdr[1] & 0x7F
                if length == 126:
                    length = struct.unpack('!H', self._recv_exact(2))[0]
                elif length == 127:
                    length = struct.unpack('!Q', self._recv_exact(8))[0]
                mask = self._recv_exact(4) if masked else None
                payload = self._recv_exact(length) if length else b''
                if mask:
                    payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                return opcode, payload

            def _send_frame(self, opcode, payload):
                n = len(payload)
                out = bytearray([0x80 | opcode])
                if n < 126:
                    out.append(n)
                elif n < 65536:
                    out.append(126); out.extend(struct.pack('!H', n))
                else:
                    out.append(127); out.extend(struct.pack('!Q', n))
                out.extend(payload)
                self.request.sendall(bytes(out))

            def handle(self):
                req = b''
                while b'\r\n\r\n' not in req:
                    chunk = self.request.recv(4096)
                    if not chunk:
                        return
                    req += chunk
                lines = req.decode('latin1').split('\r\n')
                hdrs = {k.lower().strip(): v.strip() for ln in lines[1:] if ':' in ln for k, v in [ln.split(':', 1)]}
                key = hdrs.get('sec-websocket-key', '')
                accept = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
                self.request.sendall((
                    'HTTP/1.1 101 Switching Protocols\r\n'
                    'Upgrade: websocket\r\n'
                    'Connection: Upgrade\r\n'
                    f'Sec-WebSocket-Accept: {accept}\r\n\r\n'
                ).encode('ascii'))
                frame = self._recv_frame()
                if not frame:
                    return
                _, payload = frame
                msg = json.loads(payload.decode('utf-8'))
                events.append(('WS', msg.get('tag'), msg.get('key')))
                mode = ws_behavior['mode']
                if mode == 'hang':
                    self.request.settimeout(5)
                    try:
                        self.request.recv(1)
                    except OSError:
                        pass
                    return
                for line in ws_behavior.get('frames', []):
                    self._send_frame(0x1, line.encode('utf-8'))
                close_body = struct.pack('!H', 1000) + '调试结束'.encode('utf-8')
                self._send_frame(0x8, close_body)

        class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
            allow_reuse_address = True
            daemon_threads = True

        http_srv = ThreadingHTTPServer(('127.0.0.1', 0), LegadoHttpHandler)
        ws_srv = ThreadedTCPServer(('127.0.0.1', 0), WsHandler)
        threading.Thread(target=http_srv.serve_forever, args=(0.02,), daemon=True).start()
        threading.Thread(target=ws_srv.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(http_srv.server_close)
        self.addCleanup(http_srv.shutdown)
        self.addCleanup(ws_srv.server_close)
        self.addCleanup(ws_srv.shutdown)
        return http_srv.server_port, ws_srv.server_address[1], store, events

    def test_remote_debug_legado_web_full_lifecycle(self):
        import socket
        orig = dict(self.source, bookSourceName='OriginalSource', bookSourceUrl='https://mock.invalid')
        cand = dict(self.source, bookSourceName='CandidateSource', bookSourceUrl='https://mock.invalid',
                    header=json.dumps({'Cookie': 'sid=PRIVATE123'}))
        self.file.write_text(json.dumps(cand))

        ok_frames = [
            '[00:00.010] ⇒开始搜索关键字:魔女之旅',
            '[00:00.020] ︾开始解析搜索页',
            '[00:00.030] ◇书籍总数:2',
            '[00:00.040] ┌获取书名',
            '[00:00.041] └魔女之旅',
            '[00:00.050] ︽搜索页解析完成',
            '[00:00.060] ︾开始解析详情页',
            '[00:00.070] ┌获取作者',
            '[00:00.071] └白石定规',
            '[00:00.080] ︽详情页解析完成',
            '[00:00.090] ︾开始解析目录页',
            '[00:00.100] ◇目录总数:12',
            '[00:00.110] ︽目录页解析完成',
            '[00:00.120] ︾开始解析正文页',
            '[00:00.130] ┌获取章节名称',
            '[00:00.131] └第一章 旅途开始',
            '[00:00.140] ┌获取正文内容',
            '[00:00.141] └\n伊蕾娜踏上了旅途，Cookie=PRIVATE123 不应泄露。',
            '[00:00.150] ︽正文页解析完成',
        ]
        ws_behavior = {'mode': 'frames', 'frames': ok_frames}
        http_port, ws_port, store, events = self._start_mock_legado_web([orig], ws_behavior)

        # 1. Normal 4-stage pass + automatic rollback to OriginalSource + secret redaction
        doc = self.invoke('remote-debug', self.file, '--legado-web', f'http://127.0.0.1:{http_port}',
                          '--ws-port', str(ws_port), '--query', '魔女之旅')
        self.assertEqual(doc['mode'], 'legado-web')
        self.assertTrue(doc['ok'])
        self.assertTrue(all(s['ok'] for s in doc['stages']))
        self.assertEqual([s['stage'] for s in doc['stages']], ['search', 'info', 'toc', 'content'])
        self.assertEqual(doc['data']['summary']['bookName'], '魔女之旅')
        self.assertEqual(doc['data']['summary']['chapterCount'], 12)
        self.assertGreater(doc['data']['summary']['contentLength'], 0)
        self.assertEqual(doc['data']['rollback']['action'], 'restore')
        self.assertTrue(doc['data']['rollback']['ok'])
        self.assertEqual(store['https://mock.invalid']['bookSourceName'], 'OriginalSource')

        # 2. --keep-saved keeps CandidateSource
        doc_keep = self.invoke('remote-debug', self.file, '--legado-web', f'http://127.0.0.1:{http_port}',
                               '--ws-port', str(ws_port), '--query', '魔女之旅', '--keep-saved')
        self.assertTrue(doc_keep['ok'])
        self.assertEqual(doc_keep['data']['rollback']['action'], 'kept')
        self.assertEqual(store['https://mock.invalid']['bookSourceName'], 'CandidateSource')

        # 3. Empty store still probes online and rolls back newly saved source via /deleteBookSources
        store.clear()
        doc_new = self.invoke('remote-debug', self.file, '--legado-web', f'http://127.0.0.1:{http_port}',
                              '--ws-port', str(ws_port), '--query', '魔女之旅')
        self.assertTrue(doc_new['ok'])
        self.assertTrue(doc_new['data']['probe']['online'])
        self.assertFalse(doc_new['data']['probe']['isSuccess'])
        self.assertEqual(doc_new['data']['rollback']['action'], 'delete')
        self.assertEqual(store, {})

        # 4. WS close code 1000 with failure logs or empty content MUST fail (exit 5) and rollback
        store['https://mock.invalid'] = dict(orig)
        ws_behavior['frames'] = ['[00:00.010] ︾开始解析搜索页', '[00:00.020] ︽未获取到书籍']
        fail_search = self.invoke('remote-debug', self.file, '--legado-web', f'http://127.0.0.1:{http_port}',
                                  '--ws-port', str(ws_port), '--query', '魔女之旅', code=5)
        self.assertFalse(fail_search['ok'])
        self.assertEqual(fail_search['data']['ws']['closeCode'], 1000)
        self.assertEqual(fail_search['diagnostics'][0]['code'], 'REMOTE_DEBUG_FAILED')
        self.assertEqual(store['https://mock.invalid']['bookSourceName'], 'OriginalSource')

        ws_behavior['frames'] = [f for f in ok_frames if '伊蕾娜' not in f]
        ws_behavior['frames'].insert(-1, '[00:00.141] └\n')
        fail_empty = self.invoke('remote-debug', self.file, '--legado-web', f'http://127.0.0.1:{http_port}',
                                 '--ws-port', str(ws_port), '--query', '魔女之旅', code=5)
        self.assertFalse(fail_empty['ok'])
        self.assertEqual(fail_empty['data']['ws']['closeCode'], 1000)
        self.assertFalse(fail_empty['stages'][3]['ok'])
        self.assertEqual(store['https://mock.invalid']['bookSourceName'], 'OriginalSource')

        # 5. Unknown tag / silent hang triggers client timeout and still rolls back
        ws_behavior['mode'] = 'hang'
        timed = self.invoke('remote-debug', self.file, '--legado-web', f'http://127.0.0.1:{http_port}',
                            '--ws-port', str(ws_port), '--query', '魔女之旅', '--timeout-ms', '700', code=5)
        self.assertEqual(timed['diagnostics'][0]['code'], 'TIMEOUT')
        self.assertEqual(store['https://mock.invalid']['bookSourceName'], 'OriginalSource')

        # 6. Unreachable service reports clear LEGADO_WEB_UNREACHABLE error
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        unreach = self.invoke('remote-debug', self.file, '--legado-web', f'http://127.0.0.1:{closed_port}',
                              '--query', '魔女之旅', '--timeout-ms', '1500', code=5)
        self.assertEqual(unreach['diagnostics'][0]['code'], 'LEGADO_WEB_UNREACHABLE')
        self.assertFalse(unreach['data']['probe']['online'])
