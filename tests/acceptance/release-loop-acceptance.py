"""Offline final-product check: real SSE HTTP, native tools, follow-up and usage."""
import argparse
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    package, output = args.package.resolve(), args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    workspace = output / 'workspace'
    workspace.mkdir(exist_ok=True)
    spec = importlib.util.spec_from_file_location('release_loop_app', package / 'app/app.py')
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    requests, errors = [], []

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                assert self.headers.get('Authorization') is None
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(body)
                assert body['stream'] is True
                assert body['stream_options']['include_usage'] is True
                assert body['max_tokens'] == 1024
                assert not any('_usage' in item for item in body['messages'])
                turn = sum(message['role'] == 'user' for message in body['messages'])
                assert turn in (1, 2)
                if body['messages'][-1]['role'] == 'tool':
                    result = json.loads(body['messages'][-1]['content'])
                    assert result['errorKind'] is None and result['exitCode'] == 0
                    assert result['sandbox']['enforced'] and result['cleanupVerified']
                    delta = {'role': None, 'content': 'Offline file task complete.'}
                    finish = 'stop'
                else:
                    if turn == 1:
                        code = "from docx import Document\nfrom openpyxl import Workbook\nd=Document(); d.add_paragraph('第一轮办公验收'); d.save('report.docx')\nw=Workbook(); w.active.append(['金额',100]); w.save('summary.xlsx')\nprint('created')"
                    else:
                        code = "from docx import Document\nfrom openpyxl import load_workbook\nd=Document('report.docx'); d.add_paragraph('第二轮修改'); d.save('report.docx')\nw=load_workbook('summary.xlsx'); assert w.active['B1'].value==100; w.active['B1']=200; w.save('summary.xlsx')\nprint('modified')"
                    delta = {'role': None, 'content': None, 'tool_calls': [
                        {'index': 0, 'id': 'offline-call-%d' % turn, 'type': 'function',
                         'function': {'name': 'execute_python', 'arguments': json.dumps({'code': code}, ensure_ascii=False)}}]}
                    finish = 'tool_calls'
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for frame in ({'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]},
                              {'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]},
                              {'choices': [], 'usage': {'prompt_tokens': 100 + len(requests),
                               'completion_tokens': 20, 'total_tokens': 120 + len(requests)}}):
                    self.wfile.write(('data: ' + json.dumps(frame, ensure_ascii=False) + '\n\n').encode('utf-8'))
                    self.wfile.flush()
                self.wfile.write(b'data: [DONE]\n\n')
            except Exception as error:
                errors.append(type(error).__name__)
                self.send_error(400, 'Offline fixture validation failed')

    fixture = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
    thread = threading.Thread(target=fixture.serve_forever, daemon=True)
    thread.start()
    host = app.FirstRunHost(output / 'data', app.default_runtime(package) if hasattr(app,'default_runtime') else package/'runtime-python/python.exe')
    facts = {'passed': False, 'model': 'synthetic localhost SSE, no real model or key'}
    try:
        host.configure_once({'base_url': 'http://127.0.0.1:%d/v1' % fixture.server_port,
                             'model_id': 'offline-sse-tool-fixture', 'api_key': '',
                             'allow_code_execution': True, 'stream': True,
                             'context_window': 32768, 'max_output_tokens': 1024})
        assert host.execution_capability()['mode'] == 'workspace-write'
        assert all(item['available'] for item in host.runtime['modules'].values())
        sid = host.create_session(workspace=str(workspace))['sessionId']
        states = []
        for prompt in ('创建办公验收文件', '继续修改当前目录文件'):
            host.submit(sid, prompt)
            deadline = time.monotonic() + 90
            while host.status(sid)['busy']:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Offline loop timed out')
                time.sleep(.05)
            states.append(host.status(sid)['state'])
        events = host.events(sid)
        usage = [event['data'] for event in events if event['type'] == 'model.usage']
        tools = [event['data']['result'] for event in events if event['type'] == 'tool.result']
        assert states == ['completed', 'completed'], states
        assert len(requests) == 4 and len(usage) == 4 and len(tools) == 2
        assert not errors
        assert sum(row['totalTokens'] for row in usage) == 490
        assert all(row['source'] == 'provider' for row in usage)
        assert all(row['sandbox']['enforced'] and row['cleanupVerified'] for row in tools)
        assert (workspace / 'report.docx').is_file() and (workspace / 'summary.xlsx').is_file()
        facts.update(passed=True, modelRequests=len(requests), providerTotalTokens=490,
                     tools=len(tools), states=states, usage=usage,
                     context=host.status(sid)['context'], sandbox=host.execution_capability(),
                     runtime=host.runtime, workspace=str(workspace))
    except Exception as error:
        facts['failureType'] = type(error).__name__
        facts['fixtureErrors'] = errors
        raise
    finally:
        host.close()
        fixture.shutdown()
        fixture.server_close()
        thread.join(3)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(facts, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if sys.stdout is not None:
        print(json.dumps({'passed': facts['passed'], 'report': str(args.report)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
