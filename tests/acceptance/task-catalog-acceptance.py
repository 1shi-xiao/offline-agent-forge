"""Final product check: authenticated task catalog, history >32 and restart."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('package', 'out', 'report'):
        parser.add_argument('--'+name, type=Path, required=True)
    args = parser.parse_args()
    package, output = args.package.resolve(), args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    workspace = output/'workspace'
    workspace.mkdir()
    (workspace/'user-material.txt').write_text('preserve', encoding='utf-8')
    spec = importlib.util.spec_from_file_location('catalog_product_app', package/'app/app.py')
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    model_requests = []

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *unused):
            pass
        def do_POST(self):
            assert self.headers.get('Authorization') is None
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            model_requests.append(body)
            payload = json.dumps({'choices':[{'message':{'role':'assistant','content':'本轮任务完成。'},'finish_reason':'stop'}]}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    fixture = ThreadingHTTPServer(('127.0.0.1',0),Fixture)
    fixture_thread = threading.Thread(target=fixture.serve_forever,daemon=True)
    fixture_thread.start()
    runtime=app.default_runtime(package) if hasattr(app,'default_runtime') else package/'runtime-python/python.exe'
    host = app.FirstRunHost(output/'data', runtime)
    server = app.make_app_server(host,'synthetic-catalog-local-token',host.settings,output/'data')
    server_thread = threading.Thread(target=server.serve_forever,daemon=True)
    server_thread.start()

    def api(method,path,payload=None,expected=200,auth=True):
        data = json.dumps(payload,ensure_ascii=False).encode('utf-8') if payload is not None else None
        headers = {'Content-Type':'application/json'}
        if auth:
            headers['Authorization']='Bearer synthetic-catalog-local-token'
        request = Request('http://127.0.0.1:%d%s'%(server.server_port,path),data=data,headers=headers,method=method)
        try:
            response = urlopen(request,timeout=15)
        except HTTPError as error:
            response = error
        with response:
            result = json.loads(response.read().decode('utf-8'))
            assert response.code == expected, (path,response.code,result)
            return result

    facts = {'passed':False,'model':'synthetic localhost JSON; no real model or key','package':str(package)}
    try:
        api('GET','/v1/sessions',expected=401,auth=False)
        assert api('GET','/v1/app')['sessions'] == []
        api('POST','/v1/setup',{'base_url':'http://127.0.0.1:%d/v1'%fixture.server_port,
                              'model_id':'offline-catalog-fixture','api_key':'','allow_code_execution':False,
                              'stream':False,'context_window':32768,'max_output_tokens':1024})
        ids=[]
        for unused in range(40):
            task=api('POST','/v1/sessions',{'workspace':str(workspace)},201)
            assert task['title']=='新任务'
            ids.append(task['sessionId'])
        listing=api('GET','/v1/sessions?limit=25')
        assert listing['total']==40 and len(listing['sessions'])==25 and listing['nextOffset']==25
        second=api('GET','/v1/sessions?offset=25&limit=25')
        assert len(second['sessions'])==15 and second['nextOffset'] is None
        assert len({row['sessionId'] for row in listing['sessions']+second['sessions']})==40
        # Reopening the oldest task after forty creations exercises idle cache eviction.
        sid=ids[0]
        api('POST','/v1/sessions/'+sid+'/messages',{'text':'整理项目资料，生成周报','workspace':str(workspace)},202)
        deadline=time.monotonic()+15
        while api('GET','/v1/sessions/'+sid)['busy']:
            if time.monotonic()>deadline:
                raise RuntimeError('Model fixture did not finish')
            time.sleep(.05)
        status=api('GET','/v1/sessions/'+sid)
        assert status['title']=='整理项目资料，生成周报' and status['state']=='completed'
        original_events=(output/'data/sessions'/sid/'events.jsonl').read_bytes()
        metadata=api('POST','/v1/sessions/'+sid+'/metadata',{'title':'工程项目周报','pinned':True})
        assert metadata['title']=='工程项目周报' and metadata['pinned'] is True
        assert api('GET','/v1/sessions')['sessions'][0]['sessionId']==sid
        search=api('GET','/v1/sessions?'+urlencode({'q':'工程项目'}))
        assert search['total']==1 and search['sessions'][0]['sessionId']==sid
        api('POST','/v1/sessions/'+sid+'/metadata',{'archived':True})
        assert api('GET','/v1/sessions')['total']==39
        assert api('GET','/v1/sessions?view=archived')['sessions'][0]['sessionId']==sid
        api('POST','/v1/sessions/'+sid+'/messages',{'text':'此请求必须被拒绝','workspace':str(workspace)},409)
        assert len(model_requests)==1
        assert original_events==(output/'data/sessions'/sid/'events.jsonl').read_bytes()
        api('POST','/v1/sessions/'+sid+'/metadata',{'title':'   '},400)
        api('GET','/v1/sessions?view=all&view=active',expected=400)
        api('POST','/v1/sessions/'+sid+'/metadata',{'archived':False})
        assert api('GET','/v1/app')['sessions'][0]['title']=='工程项目周报'
        server.shutdown();server.server_close();server_thread.join(3);host.close()
        host=app.FirstRunHost(output/'data',runtime)
        server=app.make_app_server(host,'synthetic-catalog-local-token',host.settings,output/'data')
        server_thread=threading.Thread(target=server.serve_forever,daemon=True);server_thread.start()
        status=api('GET','/v1/sessions/'+sid)
        assert status['title']=='工程项目周报' and status['pinned'] is True and status['archived'] is False
        assert api('GET','/v1/sessions')['total']==40
        assert (workspace/'user-material.txt').read_text(encoding='utf-8')=='preserve'
        assert len(model_requests)==1
        facts.update(passed=True,storedTasks=40,firstPage=25,secondPage=15,oldestTaskReopened=True,
                     automaticTitle=True,renamed=True,pinned=True,search=True,archiveSubmitRejected=True,
                     restored=True,restartPersisted=True,originalJournalAndMaterialsPreserved=True,
                     metadataRequestsDidNotCallModel=True,modelRequests=1)
    except Exception as error:
        facts.update(errorType=type(error).__name__,error=str(error))
        raise
    finally:
        server.shutdown();server.server_close();server_thread.join(3);host.close()
        fixture.shutdown();fixture.server_close();fixture_thread.join(3)
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(facts,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'passed':True,'report':str(args.report)},ensure_ascii=False))


if __name__=='__main__':
    main()
