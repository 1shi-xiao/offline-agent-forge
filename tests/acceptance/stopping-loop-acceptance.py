"""Final-package offline stopping check: real SSE and native sandbox tools."""
import argparse
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time


def wait_idle(host, sid, timeout=180):
    deadline = time.monotonic() + timeout
    while host.status(sid)['busy']:
        if time.monotonic() >= deadline:
            raise RuntimeError('Scratch acceptance timed out')
        time.sleep(.05)
    return host.status(sid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('package', 'out', 'report'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    package, output = args.package.resolve(), args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location('stopping_product_app', package / 'app/app.py')
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    phase, counts, errors = ['long'], {'long': 0, 'pause': 0, 'cancel': 0}, []
    marker_code = "from pathlib import Path\np=Path('operations.txt')\nwith p.open('a',encoding='utf-8') as f: f.write('done\\n')\nprint('saved')"

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *unused):
            pass

        def do_POST(self):
            try:
                assert self.headers.get('Authorization') is None
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                assert body['stream'] is True
                # A reminder must never split an assistant envelope's tool results.
                outstanding = set()
                for message in body['messages']:
                    if message['role'] == 'assistant':
                        assert not outstanding
                        outstanding = {c['id'] for c in message.get('tool_calls', [])}
                    elif message['role'] == 'tool':
                        assert message['tool_call_id'] in outstanding
                        outstanding.remove(message['tool_call_id'])
                    else:
                        assert not outstanding
                assert not outstanding
                mode = phase[0]
                counts[mode] += 1
                index = counts[mode]
                codes = []
                if mode == 'long' and index <= 10:
                    codes = [marker_code, marker_code]
                elif mode == 'pause' and index == 1:
                    codes = [marker_code]
                elif mode == 'cancel':
                    assert index == 1
                    codes = ["from pathlib import Path\nimport time\nPath('cancel.ready').write_text('ready',encoding='utf-8')\ntime.sleep(60)",
                             "from pathlib import Path\nPath('must-not-run.txt').write_text('unexpected',encoding='utf-8')"]
                if codes:
                    delta = {'role': None, 'content': None, 'tool_calls': [
                        {'index': i, 'id': '%s-%d-%d' % (mode, index, i), 'type': 'function',
                         'function': {'name': 'execute_python', 'arguments': json.dumps({'code': code})}}
                        for i, code in enumerate(codes)]}
                    finish = 'tool_calls'
                elif mode == 'pause' and index == 2:
                    delta, finish = {'role': None, 'content': ''}, 'stop'
                else:
                    if mode == 'pause':
                        assert index == 3
                        assert body['messages'][-1]['role'] == 'user'
                        assert body['messages'][-1]['content'].startswith('继续当前任务')
                    delta, finish = {'role': None, 'content': '已核对已有文件，本轮任务完成。'}, 'stop'
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for frame in ({'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]},
                              {'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]},
                              {'choices': [], 'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}}):
                    self.wfile.write(('data: ' + json.dumps(frame, ensure_ascii=False) + '\n\n').encode('utf-8'))
                    self.wfile.flush()
                self.wfile.write(b'data: [DONE]\n\n')
            except Exception as error:
                errors.append({'phase': phase[0], 'type': type(error).__name__, 'message': str(error)})
                self.send_error(400, 'Scratch fixture validation failed')

    fixture = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
    thread = threading.Thread(target=fixture.serve_forever, daemon=True)
    thread.start()
    runtime=app.default_runtime(package) if hasattr(app,'default_runtime') else package/'runtime-python/python.exe'
    host = app.FirstRunHost(output / 'data', runtime)
    facts = {'passed': False, 'model': 'synthetic localhost SSE; no real model or key', 'package': str(package)}
    try:
        host.configure_once({'base_url': 'http://127.0.0.1:%d/v1' % fixture.server_port,
                             'model_id': 'offline-stopping-fixture', 'api_key': '', 'allow_code_execution': True,
                             'stream': True, 'context_window': 262144, 'max_output_tokens': 1024})
        assert host.execution_capability()['mode'] == 'workspace-write'
        workspace = output / 'long-workspace'
        workspace.mkdir()
        sid = host.create_session(workspace=str(workspace))['sessionId']
        host.submit(sid, '连续处理二十项，检查完成后总结')
        status = wait_idle(host, sid)
        events = host.events(sid)
        tools = [e['data']['result'] for e in events if e['type'] == 'tool.result']
        reminders = [e['data']['count'] for e in events if e['type'] == 'agent.reminder']
        assert status['state'] == 'completed', status
        assert status['stop']['kind'] == 'model_complete'
        assert len(tools) == 20 and counts['long'] == 11, (len(tools), counts)
        assert reminders == [3, 5, 8], reminders
        assert all(t['exitCode'] == 0 and t['errorKind'] is None and t['cleanupVerified'] and t['sandbox']['enforced'] for t in tools)
        assert (workspace / 'operations.txt').read_text(encoding='utf-8').splitlines() == ['done'] * 20
        facts['longTask'] = {'state': status['state'], 'modelRequests': 11, 'toolsExecuted': 20,
                             'reminderCounts': reminders, 'allSandboxEnforced': True, 'allCleanupVerified': True}

        phase[0] = 'pause'
        workspace = output / 'pause-workspace'
        workspace.mkdir()
        sid = host.create_session(workspace=str(workspace))['sessionId']
        host.submit(sid, '保存结果后检查暂停与继续')
        status = wait_idle(host, sid)
        assert status['state'] == 'paused' and status['stop']['kind'] == 'empty_response', status
        assert any(e['type'] == 'turn.notice' for e in host.events(sid))
        host.close()
        host = app.FirstRunHost(output / 'data', runtime)
        assert host.status(sid)['stop']['kind'] == 'empty_response'
        host.submit(sid, '继续当前任务。先检查已有文件和最近执行结果，完成剩余工作，不要重复已完成的操作。')
        status = wait_idle(host, sid)
        assert status['state'] == 'completed', status
        assert (workspace / 'operations.txt').read_text(encoding='utf-8').splitlines() == ['done']
        assert len([e for e in host.events(sid) if e['type'] == 'tool.started']) == 1
        facts['pauseContinue'] = {'pauseReason': 'empty_response', 'survivedRestart': True,
                                  'resumedState': status['state'], 'toolReplayCount': 0}

        phase[0] = 'cancel'
        workspace = output / 'cancel-workspace'
        workspace.mkdir()
        sid = host.create_session(workspace=str(workspace))['sessionId']
        host.submit(sid, '测试停止当前执行')
        deadline = time.monotonic() + 20
        while not (workspace / 'cancel.ready').is_file():
            assert host.status(sid)['busy'], host.status(sid)
            if time.monotonic() >= deadline:
                raise RuntimeError('Cancellation tool did not become ready')
            time.sleep(.05)
        host.cancel(sid)
        status = wait_idle(host, sid, 30)
        results = [e['data']['result'] for e in host.events(sid) if e['type'] == 'tool.result']
        assert status['state'] == 'cancelled' and status['stop']['kind'] == 'user_cancel', status
        assert len(results) == 2 and results[0]['errorKind'] == 'cancelled'
        assert results[0]['cleanupVerified'] and results[0]['sandbox']['enforced']
        assert results[1]['error']['kind'] == 'cancelled_before_dispatch'
        assert not (workspace / 'must-not-run.txt').exists()
        facts['cancel'] = {'state': status['state'], 'toolsExecuted': 1, 'toolResultsClosed': 2,
                           'remainingToolNotExecuted': True, 'cleanupVerified': True}
        assert not errors, errors
        facts['passed'] = True
    except Exception as error:
        facts.update(failureType=type(error).__name__, failure=str(error), fixtureErrors=errors, requestCounts=counts)
        raise
    finally:
        host.close()
        fixture.shutdown()
        fixture.server_close()
        thread.join(3)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(facts, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'passed': facts['passed'], 'report': str(args.report)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
