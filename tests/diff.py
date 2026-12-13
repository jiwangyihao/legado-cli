"""Compare independent executables. Only synthesized responses; never pass --live."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SRC, TS, PR, OUT = [Path(p).resolve() for p in sys.argv[1:]]
OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
SOURCES = sorted(SRC.glob('*.json'))
ENGINES = {'jvm': [str(ROOT / 'bin/legado-cli')], 'ts': ['bun','run',str(TS / 'src/cli.ts')]}
URL = 'https://fixture.invalid/api/novel/1'
TITLE = 'Orbit'
CHAPTER = 'https://www.bilinovel.com/novel/700/711.html'


def save(name, content):
    path = OUT / (name+'.json')
    path.write_text(json.dumps(content,ensure_ascii=False,indent=2)+'\n')
    return str(path)


def probe(name, payload):
    return save(name,{'responses':payload})


def build_cases():
    cases = {action:[action,*map(str,SOURCES)] if action=='validate' else [action,str(SRC)] for action in ['validate','inspect']}
    bodies = ['<meta property="og:novel:book_name" content="Orbit">']*4 + [
        '<div class="col-md-9 book-detail"><h2>Orbit</h2></div>',
        '{"titleZh":"Orbit","authors":[{"name":"A"}],"visited":5}',
        '{"data":[{"book_name":"Orbit","author":"A","book_id":"42"}]}',
        '<script>window.__NUXT__={data:[{series:{name:"Orbit",author:"A"}}]};</script>',
        '<div class="content"><h1 class="novel-title">Orbit</h1></div>',
        '<div id="content"><h1>heading</h1><p>Orbit</p></div>',
        '<div id="content"><table><tr><td><table><tr><td><b>Orbit</b></td></tr></table></td></tr></table></div>',
        '{"data":{"id":1,"comicInfo":{"title":"Orbit"}}}']
    n = 0
    for path in SOURCES:
        source = json.loads(path.read_text())
        for index, rule in enumerate(source if isinstance(source,list) else [source]):
            name = f'S{n+1:02}'
            fixture = probe(name,{URL:bodies[n]})
            command,field,flag = ('content','content.content','--chapter-url') if n == 9 else ('info','info.name','--book-url')
            cases[name] = [command,str(path),'--source-index',str(index),flag,URL,'--fixture',fixture]
            if command == 'info':
                cases[name] += ['--break-at',field]
            n += 1
    assert n == len(bodies)
    cases['five'] = ['replay',str(TS/'tests/fixtures/probe.json')]
    probe_source = json.loads((TS/'tests/fixtures/probe.json').read_text())['source']
    paper = save('paper',probe_source)
    for action,params in [('run',['--query','sky']),('toc',['--toc-url','/toc/1']),('explore',['--explore-index','0'])]:
        cases['paper-'+action]=[action,paper,'--fixture',str(TS/'tests/fixtures/probe.json'),*params]
    search = 'https://www.bilinovel.com/search.html?searchkey=A'
    html = ('<ol class="book-ol book-ol-normal"><li><div class="book-title-x"><a class="book-title" href="/novel/700.html">Orbit</a></div>'
            '<span class="book-author">Ada</span><div class="tag-small-group origin-right"><em>日常</em><em>旅行</em></div>'
            '<p class="book-desc">Night</p></li></ol>')
    cases['kind'] = ['search',str(SRC/'bilinovel.json'),'--source-index','0','--query','A','--fixture',probe('kind',{search:html})]
    for case,folder,fixture in [('base','base','b-multi'),('head','head','b-multi-new'),('legacy','head','b-multi')]:
        cases[case]=['content',str(PR/folder/'bilinovel.json'),'--source-index','0','--chapter-url',CHAPTER,'--fixture',str(PR/'fx'/(fixture+'.json'))]
    for name,script in {
        'scope':"try { const acontentTarget = {innerHTML:'Orbit'}; const blankLines=[2]; } catch(e) { throw e; } acontentTarget.innerHTML + blankLines[0]",
        'package':"new Packages.example.Missing()",
        'interactive':"java.getVerificationCode('https://fixture.invalid/verify')",
        'blocked':"java.ajax('https://fixture.invalid/extra');java.ajax('https://fixture.invalid/forbidden')",
        'challenge':"java.ajax('https://fixture.invalid/extra');java.ajax('https://fixture.invalid/forbidden')"
    }.items():
        source = dict(bookSourceName='Control',bookSourceUrl='https://fixture.invalid',ruleContent={'content':'@js:'+script})
        extra = {'status':429,'body':'slow'} if name=='blocked' else '<script>window._cf_chl_opt={}</script>'
        cases[name]=['content',save(name+'-source',source),'--chapter-url',URL,'--fixture',probe(name,{URL:'control','https://fixture.invalid/extra':extra})]
    return cases


def call(task):
    key, engine, args = task
    with tempfile.TemporaryDirectory() as home:
        env=dict(PATH=os.environ['PATH'],HOME=home,LANG='C.UTF-8',TZ='UTC',BUN_INSTALL_CACHE_DIR=home)
        proc = subprocess.run(ENGINES[engine]+args,cwd=ROOT,env=env,text=True,capture_output=True,timeout=40)
    doc = json.loads(proc.stdout)
    assert proc.returncode == doc['exitCode'] and doc['mode'] != 'live'
    data = doc['data']
    bp = data.get('breakpoint',{}).get('snapshot',{})
    diag = doc['diagnostics']
    steps = [step for st in doc['stages'] for step in st['steps']]
    kind = next((s for s in steps if s['field']=='ruleSearch.kind'),{})
    content = data.get('content',{})
    summary = dict(exit=proc.returncode,requests=doc['budget']['usedRequests'],js=doc['budget']['jsNetworkCalls'],
                   status=[d['code'] for d in diag],rule=[d['rule'] for d in diag],unsupported=doc['capabilities']['unsupported'],
                   preview=bp.get('preview'),matches=bp.get('matchCount'),steps=len(steps),stageCount=len(doc['stages']),
                   kind=(data.get('search') or [{}])[0].get('kind'),kindCount=kind.get('matchCount'),
                   pages=content.get('pages'),text=content.get('text','')[:160],
                   errors=[s['error'] for s in steps if not s['ok']][:2])
    if 'sources' in data:
        summary['profiles']=[dict(file=Path(p['file']).name,index=p.get('index',0),name=p.get('name'),valid=p['valid'],errors=p['errors']) for p in data['sources']]
    summary['command']=ENGINES[engine]+args
    return key,engine,summary


if __name__=='__main__':
    cases=build_cases()
    results={k:{} for k in cases}
    tasks=[(k,e,args) for k,args in cases.items() for e in ENGINES]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for key,engine,summary in pool.map(call,tasks):
            results[key][engine]=summary
    save('results',results)
    def j(case):
        return results[case]['jvm']
    for k, pair in results.items():
        print(k, *[(x['exit'],x['requests'],x['preview'] or x['kind'] or x['text'][:40] or x['status']) for x in pair.values()])
        if 'profiles' in pair['jvm']:
            print([(p['file'],p['index'],p['errors']) for p in pair['jvm']['profiles'] if not p['valid']])
    for action in ('validate','inspect'):
        for engine in ENGINES:
            check = results[action][engine]
            assert check['exit'] == 0 and check['requests'] == 0 and len(check['profiles']) == 12
            assert all(p['valid'] for p in check['profiles'])
    for case in (f'S{i:02}' for i in range(1,13)):
        assert j(case)['exit'] == 0 and j(case)['requests'] == 1
        assert (j(case)['preview'] or j(case)['text'].strip()) == TITLE
    for case in ('five','paper-run'):
        assert j(case)['stageCount'] == 5 and j(case)['exit'] == 0 and j(case)['requests'] == 7
        assert j(case)['text'].split() == ['Wind.','Cloud.']
    assert j('paper-toc')['exit'] == j('paper-explore')['exit'] == 0
    assert j('kind')['kind'] == '日常,旅行' and j('kind')['kindCount'] == 2
    assert results['kind']['ts']['errors'][0]['jsError'] == 'TypeError'
    for case in ('base','head','legacy'):
        assert j(case)['pages'] == 2 and '甲末行NET-解码乙首句' in j(case)['text'] and '乙末行' in j(case)['text']
        assert results[case]['ts']['errors'][0]['jsError'] == 'ReferenceError'
    assert j('scope')['text'].strip() == 'Orbit2' and results['scope']['ts']['exit'] == 5
    for case in ('package','interactive'):
        assert j(case)['exit'] == 6 and j(case)['unsupported']
    for case in ('blocked','challenge'):
        assert j(case)['exit'] == 4 and j(case)['requests'] == 2
