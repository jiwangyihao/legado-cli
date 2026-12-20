import concurrent.futures
import json
import os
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

    def test_remote_debug_legado_web_unreachable(self):
        import socket

        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            unreach = self.invoke('remote-debug', self.file, '--legado-web', f'http://127.0.0.1:{port}',
                                  '--query', '魔女之旅', '--timeout-ms', '1500', code=5)
        self.assertEqual(unreach['diagnostics'][0]['code'], 'LEGADO_WEB_UNREACHABLE')
        self.assertFalse(unreach['data']['probe']['online'])
