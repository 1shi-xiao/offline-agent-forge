"""Two-turn HTTP protocol fixture, real local execution and artifact download.
This deterministic fixture is NOT an actual Qwen model or quality benchmark.
"""
import argparse
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import threading
import time
from urllib.parse import quote
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inner_harness.http_server import make_server
from inner_harness.service import AgentService
from inner_harness.model import OpenAICompatibleModel


class ProtocolFixture:
    def __init__(self, word=False):
        self.word = word
        self.requests = []
        self.errors = []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                try:
                    if self.headers.get('Authorization') is not None:
                        raise ValueError('Fixture must not receive any model credential')
                    if self.path != '/v1/chat/completions':
                        raise ValueError('Unexpected model path')
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 1024 * 1024:
                        raise ValueError('Unexpected request size')
                    body = json.loads(self.rfile.read(length))
                    fixture.requests.append(body)
                    if body.get('stream') is not False or body.get('model') != 'deterministic-protocol-fixture':
                        raise ValueError('Unexpected protocol settings')
                    if not any(t.get('function', {}).get('name') == 'execute_python' for t in body.get('tools', [])):
                        raise ValueError('Python tool not advertised')
                    messages = body['messages']
                    turn = sum(m.get('role') == 'user' for m in messages)
                    if turn not in (1, 2):
                        raise ValueError('Unexpected turn')
                    if messages[-1]['role'] == 'tool':
                        result = json.loads(messages[-1]['content'])
                        if result.get('exitCode') != 0 or result.get('errorKind') or not result.get('cleanupVerified'):
                            raise ValueError('Tool execution did not succeed')
                        expected_id = 'fixture-call-%d' % turn
                        if messages[-1]['tool_call_id'] != expected_id:
                            raise ValueError('Tool identity lost')
                        message = {'role': 'assistant', 'content': 'Fixture completed turn %d' % turn}
                    else:
                        code = fixture.code(turn)
                        message = {'role': 'assistant', 'content': None, 'tool_calls': [
                            {'id': 'fixture-call-%d' % turn, 'type': 'function', 'function':
                             {'name': 'execute_python', 'arguments': json.dumps({'code': code}, ensure_ascii=False)}}]}
                    response = {'id': 'fixture-response', 'object': 'chat.completion',
                                'choices': [{'index': 0, 'message': message, 'finish_reason': 'stop'}]}
                    data = json.dumps(response, ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                except Exception as error:
                    fixture.errors.append(type(error).__name__ + ': ' + str(error))
                    data = b'{"error":"Protocol fixture rejected request"}'
                    self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def code(self, turn):
        if self.word:
            if turn == 1:
                return "from docx import Document\nd=Document()\nd.add_heading('第一轮中文',0)\nd.add_paragraph('由确定性 HTTP fixture 返回的代码创建')\nt=d.add_table(rows=1,cols=2)\nt.cell(0,0).text='项目'\nt.cell(0,1).text='结果'\nd.save('report.docx')\nprint('created')"
            return "from docx import Document\nd=Document('report.docx')\nd.add_paragraph('第二轮修改')\nd.save('report.docx')\nprint('modified')"
        if turn == 1:
            return "from pathlib import Path\nPath('report.txt').write_bytes('第一轮中文\\n'.encode('utf-8'))\nprint('created')"
        return "from pathlib import Path\np=Path('report.txt')\np.write_bytes(p.read_bytes()+'第二轮修改\\n'.encode('utf-8'))\nprint('modified')"

    def start(self):
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def _request(port, credential, method, path, payload=None):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
    try:
        connection.request(method, path, body=body,
                           headers={'Authorization': 'Bearer ' + credential, 'Content-Type': 'application/json'})
        response = connection.getresponse()
        data = response.read()
        if response.status >= 400:
            raise RuntimeError('Backend request failed with HTTP %d' % response.status)
        return data
    finally:
        connection.close()


def run_demo(directory, executable, word=False):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    fixture = ProtocolFixture(word)
    fixture.start()
    service = server = None
    thread = None
    credential = secrets.token_urlsafe(32)
    try:
        config = {'allow_code_execution': True,
                  'model': {'base_url': 'http://127.0.0.1:%d/v1' % fixture.server.server_port,
                            'id': 'deterministic-protocol-fixture', 'timeout': 5},
                  'python': {'executable': str(Path(executable).resolve()), 'modules': ['docx'] if word else [],
                             'runtime_id': 'explicit-demo-interpreter'},
                  'limits': {'tool_timeout': 10, 'output_limit': 32768}}
        # Explicit empty fixture credential: never read the real model key environment.
        model = OpenAICompatibleModel(config['model']['base_url'], config['model']['id'], api_key='', timeout=5)
        service = AgentService(config, directory / 'sessions', model=model)
        server = make_server(service, credential)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_port
        def request(method, path, payload=None):
            return json.loads(_request(port, credential, method, path, payload))
        workspace = directory / 'workspace'
        workspace.mkdir(exist_ok=True)
        session = request('POST', '/v1/sessions', {'workspace': str(workspace)})
        session_id = session['sessionId']
        base = '/v1/sessions/' + session_id
        states = []
        for prompt in ('创建包含中文内容的报告', '读取已有报告并追加第二轮修改'):
            submitted = request('POST', base + '/messages', {'text': prompt})
            deadline = time.monotonic() + 20
            while True:
                status = request('GET', base)
                if not status['busy']:
                    break
                if time.monotonic() > deadline:
                    request('POST', base + '/cancel')
                    raise RuntimeError('Demo turn timed out')
                time.sleep(.03)
            states.append(status['state'])
            if status['state'] != 'completed' or status['turnId'] != submitted['turnId']:
                raise RuntimeError('Demo turn did not complete')
        events = request('GET', base + '/events')['events']
        results = [e['data']['result'] for e in events if e['type'] == 'tool.result']
        success = len(results) == 2 and all(r.get('exitCode') == 0 and not r.get('errorKind') and r.get('cleanupVerified') for r in results)
        if fixture.errors or not success:
            raise RuntimeError('Fixture or tool failed')
        name = 'report.docx' if word else 'report.txt'
        data = _request(port, credential, 'GET', base + '/artifacts/' + quote(name))
        downloaded = directory / ('downloaded-' + name)
        downloaded.write_bytes(data)
        if word:
            with zipfile.ZipFile(downloaded) as archive:
                xml = archive.read('word/document.xml').decode('utf-8')
                if not all(text in xml for text in ('第一轮中文', '第二轮修改', '<w:tbl>')):
                    raise RuntimeError('Downloaded DOCX content is incomplete')
        elif data != '第一轮中文\n第二轮修改\n'.encode('utf-8'):
            raise RuntimeError('Downloaded text differs from expected content')
        history = len(fixture.requests) == 4 and any(m.get('role') == 'tool' for m in fixture.requests[2]['messages'])
        artifacts = {a['path']: a['bytes'] for a in status['artifacts']}
        report = {'passed': success and history, 'modelKind': 'deterministic-http-fixture; not actual Qwen',
                  'modelRequests': len(fixture.requests), 'toolCalls': len(results), 'allToolResultsSuccessful': success,
                  'states': states, 'historyPreserved': history, 'sessionId': session_id,
                  'runtime': session['runtime'], 'targetQualified': False,
                  'artifact': {'path': str(downloaded), 'sha256': hashlib.sha256(data).hexdigest(),
                               'bytes': artifacts[name], 'downloadedBytes': len(data)},
                  'limits': ['Protocol fixture does not measure actual model quality.',
                             'DOCX XML validation does not establish office viewer layout.',
                             'Host test does not establish Win7 compatibility.']}
        (directory / 'independent-backend-demo.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        return report
    finally:
        if server:
            server.shutdown()
            server.server_close()
        if thread:
            thread.join(timeout=3)
        if service:
            service.close()
        fixture.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True, help='Private local demo storage')
    parser.add_argument('--python', default=sys.executable, help='Existing local task interpreter')
    parser.add_argument('--word', action='store_true', help='Use preinstalled python-docx; no downloads')
    args = parser.parse_args()
    try:
        print(json.dumps(run_demo(args.out, args.python, args.word), ensure_ascii=True, indent=2))
        return 0
    except Exception:
        print('Demo failed; inspect local session state. No automatic package installation.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
