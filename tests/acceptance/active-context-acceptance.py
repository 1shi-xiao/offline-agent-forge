"""Final-package long DOCX reads through real SSE and enforced local tools."""
import argparse
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--package',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    package=args.package.resolve();output=args.out.resolve();output.mkdir(parents=True,exist_ok=False)
    workspace=output/'办公文档';workspace.mkdir()
    spec=importlib.util.spec_from_file_location('long_context_app',package/'app/app.py')
    app=importlib.util.module_from_spec(spec);spec.loader.exec_module(app)
    sys.path.insert(0,str(package/'backend'))
    from inner_harness.context import estimate_request_tokens, input_budget
    from docx import Document
    for number in range(5):
        document=Document()
        document.add_heading('规范第%d部分'%number,0)
        for index in range(70):document.add_paragraph('章节%d '%index+'办公需求与产品规范。'*8)
        table=document.add_table(rows=1,cols=2);table.cell(0,0).text='表格验收';table.cell(0,1).text='完成'
        document.save(str(workspace/('规范%d.docx'%number)))
    requests=[];errors=[]
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            try:
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                assert self.headers.get('Authorization') is None
                assert body['stream'] and body['max_tokens']==1024
                estimate=estimate_request_tokens(body['messages'],body.get('tools',[]))
                assert estimate<=input_budget(32768,1024)
                requests.append({'estimatedInput':estimate,'toolMessages':sum(m['role']=='tool' for m in body['messages'])})
                # Active chains retain all pairs; after restart, ended history
                # may legitimately be summarized. The fixture must not confuse
                # a summarized history with a request to repeat file operations.
                if len(requests)<=6:assert requests[-1]['toolMessages']==len(requests)-1
                number=len(requests)-1
                if number<5:
                    code=("from pathlib import Path\nfrom docx import Document\n"
                          "p=Path('executed-%d.txt'); assert not p.exists(), 'duplicate side effect'\n"
                          "p.write_text('once',encoding='utf-8')\n"
                          "d=Document('规范%d.docx')\nprint('BEGIN-%d')\n"
                          "print('\\n'.join(p.text for p in d.paragraphs))\nprint('END-%d')"%(number,number,number,number))
                    delta={'tool_calls':[{'index':0,'id':'doc-read-%d'%number,'type':'function',
                           'function':{'name':'execute_python','arguments':json.dumps({'code':code},ensure_ascii=False)}}]}
                    finish='tool_calls'
                else:delta={'content':'文档分批处理完成，沿用已有成果。'};finish='stop'
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
                for frame in ({'choices':[{'index':0,'delta':delta,'finish_reason':None}]},
                              {'choices':[{'index':0,'delta':{},'finish_reason':finish}]},
                              {'choices':[],'usage':{'prompt_tokens':100,'completion_tokens':20,'total_tokens':120}}):
                    self.wfile.write(('data: '+json.dumps(frame,ensure_ascii=False)+'\n\n').encode('utf-8'));self.wfile.flush()
                self.wfile.write(b'data: [DONE]\n\n')
            except Exception as error:
                errors.append(str(error));self.send_error(400,'Fixture check failed')
    fixture=ThreadingHTTPServer(('127.0.0.1',0),Fixture)
    threading.Thread(target=fixture.serve_forever,daemon=True).start()
    runtime=app.default_runtime(package);data=output/'data';host=app.FirstRunHost(data,runtime)
    report={'passed':False,'package':str(package),'model':'synthetic guest/host localhost SSE, no API/key','python':sys.version}
    def wait(sid):
        deadline=time.monotonic()+120
        while host.status(sid)['busy']:
            if time.monotonic()>deadline:raise RuntimeError('Long document fixture timed out')
            time.sleep(.05)
        assert host.status(sid)['state']=='completed',host.status(sid)
    try:
        host.configure_once({'base_url':'http://127.0.0.1:%d/v1'%fixture.server_port,'model_id':'long-doc-fixture',
                             'api_key':'','allow_code_execution':True,'stream':True,'context_window':32768,'max_output_tokens':1024})
        sid=host.create_session(workspace=str(workspace))['sessionId'];host.submit(sid,'依次读取五份规范，保留表格，不要重复执行已完成操作。');wait(sid)
        events=host.events(sid);tool_results=[e['data']['result'] for e in events if e['type']=='tool.result']
        compacted=[e['data'] for e in events if e['type']=='context.compacted' and e['data'].get('compressedToolResults',0)>0]
        assert len(requests)==6 and len(tool_results)==5 and compacted and not errors
        for number,result in enumerate(tool_results):
            assert result['exitCode']==0 and result['cleanupVerified'] and result['sandbox']['enforced'],result
            assert len(result['stdout'].encode('utf-8'))>10000 and 'END-%d'%number in result['stdout']
            assert (workspace/('executed-%d.txt'%number)).read_text()=='once'
        host.close();host=app.FirstRunHost(data,runtime)
        host.submit(sid,'沿用此前处理结果，给出完成摘要，不再执行工具。');wait(sid)
        assert len([e for e in host.events(sid) if e['type']=='tool.result'])==5
        report.update(passed=True,documents=5,modelRequests=len(requests),toolsExecuted=5,
                      allRequestsWithinWindow=True,currentTurnCompactionEvents=len(compacted),
                      originalOutputsPreserved=True,allSandboxEnforced=True,allCleanupVerified=True,
                      duplicateSideEffects=0,restartFollowupCompleted=True,requests=requests)
    finally:
        host.close();fixture.shutdown();fixture.server_close()
        (output/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
