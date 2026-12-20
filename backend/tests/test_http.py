import http.client
import json
import select
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from inner_harness.errors import BackendError
from inner_harness.http_server import make_server


class FakeService:
    def __init__(self, root):
        self.root = root
        self.submissions = []

    def list_skills(self):
        return {'skills': [], 'warnings': []}

    def save_skill(self, value):
        return value

    def read_skill(self, name):
        return {'name': name}

    def delete_skill(self, name):
        return {'deleted': name}

    def list_knowledge(self, session_id, **filters):
        return {'sessionId': session_id, 'filters': filters, 'records': []}

    def read_knowledge(self, session_id, identifier):
        return {'id': identifier}

    def save_knowledge(self, session_id, value):
        return value

    def delete_knowledge(self, session_id, identifier):
        return {'deleted': identifier}

    def set_permission_mode(self, session_id, mode):
        return {'sessionId':session_id,'permissionMode':mode}

    def create_session(self, workspace, permission_mode='auto'):
        result = {'sessionId': 's1'}
        if permission_mode != 'auto':
            result['permissionMode'] = permission_mode
        return result

    def submit(self, session_id, text):
        if session_id != 's1':
            raise KeyError(session_id)
        if text == 'busy':
            raise BackendError('session_busy', 'busy', 409)
        self.submissions.append((session_id, text))
        return {'turnId': 't1'}

    def cancel(self, session_id):
        return {'cancelled': session_id == 's1'}

    def status(self, session_id):
        if session_id == 'oops':
            raise RuntimeError('internal-secret')
        if session_id != 's1':
            raise KeyError(session_id)
        return {'sessionId': session_id, 'state': 'idle'}

    def events(self, session_id, after=0):
        return [event for event in [{'seq': 1, 'type': 'created'}, {'seq': 2, 'type': 'message'}] if event['seq'] > after]

    def artifact_path(self, session_id, relative):
        path = (self.root / relative).resolve()
        if self.root not in path.parents:
            raise BackendError('invalid_path', 'invalid path', 400)
        return path


class HttpTests(unittest.TestCase):
    def test_unauthorized_post_sends_error_then_drains_bounded_body_before_close(self):
        with socket.create_connection(('127.0.0.1', self.server.server_port), timeout=3) as connection:
            headers = ('POST /v1/sessions HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n'
                       'Content-Length: 2\r\nContent-Type: application/json\r\n\r\n') % self.server.server_port
            connection.sendall(headers.encode('ascii'))
            response = http.client.HTTPResponse(connection)
            response.begin()
            self.assertEqual(response.status, 401)
            self.assertEqual(json.loads(response.read())['error']['kind'], 'unauthorized')
            self.assertEqual(select.select([connection], [], [], .1)[0], [],
                             'Closing with unread request bytes can reset the Win7 client connection')
            connection.sendall(b'{}')
            self.assertEqual(connection.recv(1), b'')
            self.assertEqual(self.service.submissions, [])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # Win7 may return an 8.3 TEMP path while resolve() expands its parents.
        self.root = Path(self.temp.name).resolve()
        (self.root / '中文.txt').write_text('hello 中文', encoding='utf-8')
        self.service = FakeService(self.root)
        self.server = make_server(self.service, 'fixture-token')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        request_headers = {'Authorization': 'Bearer fixture-token'}
        if headers:
            request_headers.update(headers)
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            request_headers['Content-Type'] = 'application/json'
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        result = (response.status, dict(response.getheaders()), response.read())
        connection.close()
        return result

    def json_request(self, *args, **kwargs):
        status, headers, body = self.request(*args, **kwargs)
        return status, json.loads(body)

    def test_skill_routes_use_authenticated_local_api(self):
        self.assertEqual(self.json_request('GET', '/v1/skills'), (200, {'skills': [], 'warnings': []}))
        value = {'name': 'demo', 'title': 'Demo', 'description': 'Task', 'prompt': '{input}'}
        self.assertEqual(self.json_request('POST', '/v1/skills', value), (200, value))
        self.assertEqual(self.json_request('GET', '/v1/skills/demo'), (200, {'name': 'demo'}))
        self.assertEqual(self.json_request('DELETE', '/v1/skills/demo'), (200, {'deleted': 'demo'}))
        self.assertEqual(self.json_request('GET', '/v1/skills', headers={'Authorization': 'Bearer wrong'})[0], 401)

    def test_knowledge_routes_scope_filters_and_authentication(self):
        route = '/v1/sessions/s1/knowledge'
        self.assertEqual(self.json_request('GET', route+'?query=abc&kind=note&limit=2'),
                         (200, {'sessionId': 's1', 'filters': {'query':'abc','kind':'note','limit':2},'records':[]}))
        self.assertEqual(self.json_request('GET', route+'?limit=bad')[0], 400)
        self.assertEqual(self.json_request('POST', route, {'kind':'memory'}), (200, {'kind':'memory'}))
        self.assertEqual(self.json_request('GET', route+'/abc'), (200, {'id':'abc'}))
        self.assertEqual(self.json_request('DELETE', route+'/abc'), (200, {'deleted':'abc'}))
        self.assertEqual(self.json_request('GET', route, headers={'Authorization':'Bearer wrong'})[0], 401)

    def test_permission_mode_routes(self):
        self.assertEqual(self.json_request('POST', '/v1/sessions',
                         {'workspace': str(self.root), 'permission_mode': 'readonly'}),
                         (201, {'sessionId': 's1', 'permissionMode': 'readonly'}))
        self.assertEqual(self.json_request('POST', '/v1/sessions/s1/permission', {'mode':'readonly'}),
                         (200, {'sessionId':'s1','permissionMode':'readonly'}))
        self.assertEqual(self.json_request('POST', '/v1/sessions/s1/permission', {'mode':'auto','extra':1})[0], 400)

    def test_routes_submit_status_cancel_events(self):
        self.assertEqual(self.json_request('POST', '/v1/sessions', {'workspace': str(self.root)}), (201, {'sessionId': 's1'}))
        self.assertEqual(self.json_request('POST', '/v1/sessions/s1/messages', {'text': '中文'}), (202, {'turnId': 't1'}))
        self.assertEqual(self.service.submissions, [('s1', '中文')])
        self.assertEqual(self.json_request('GET', '/v1/sessions/s1'), (200, {'sessionId': 's1', 'state': 'idle'}))
        self.assertEqual(self.json_request('POST', '/v1/sessions/s1/cancel'), (200, {'cancelled': True}))
        self.assertEqual(self.json_request('GET', '/v1/sessions/s1/events?after=1'),
                         (200, {'events': [{'seq': 2, 'type': 'message'}]}))

    def test_all_paths_including_health_require_token(self):
        for path in ('/health', '/v1/sessions/s1', '/missing'):
            for token in ('', 'Bearer wrong', 'Basic fixture-token'):
                with self.subTest(path=path, token=token):
                    status, payload = self.json_request('GET', path, headers={'Authorization': token})
                    self.assertEqual(status, 401)
                    self.assertIn('error', payload)
                    self.assertNotIn('fixture-token', json.dumps(payload))

    def test_host_and_origin_checks(self):
        port = self.server.server_port
        for host in ('evil.example:%s' % port, '127.0.0.1:1', 'localhost', '127.0.0.1.evil:%s' % port):
            with self.subTest(host=host):
                self.assertEqual(self.request('GET', '/v1/sessions/s1', headers={'Host': host})[0], 403)
        for origin in ('https://evil.example', 'null', 'http://localhost:1', 'http://127.0.0.1:%s/path' % port):
            with self.subTest(origin=origin):
                self.assertEqual(self.request('GET', '/v1/sessions/s1', headers={'Origin': origin})[0], 403)
        self.assertEqual(self.request('GET', '/v1/sessions/s1', headers={
            'Host': 'localhost:%s' % port, 'Origin': 'http://localhost:%s' % port})[0], 200)

    def test_duplicate_authorization_and_host_are_rejected(self):
        for name, value, expected in (('Authorization', 'Bearer fixture-token', 401),
                                      ('Host', '127.0.0.1:%s' % self.server.server_port, 403)):
            connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
            connection.putrequest('GET', '/v1/sessions/s1', skip_host=True)
            connection.putheader('Host', '127.0.0.1:%s' % self.server.server_port)
            connection.putheader('Authorization', 'Bearer fixture-token')
            connection.putheader(name, value)
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, expected)
            response.read()
            connection.close()

    def test_deep_json_is_invalid_body(self):
        self.assertEqual(self.request('POST', '/v1/sessions/s1/messages',
                                     b'[' * 1500 + b'0' + b']' * 1500)[0], 400)

    def test_malformed_json_length_size_and_transfer_encoding_rejected(self):
        for body, headers, expected in ((b'broken', {}, 400), (b'{}', {'Content-Length': '-1'}, 400),
                                         (b'', {'Content-Length': '1048577'}, 413),
                                         (b'{}', {'Transfer-Encoding': 'chunked'}, 400)):
            with self.subTest(headers=headers):
                self.assertEqual(self.request('POST', '/v1/sessions/s1/messages', body, headers)[0], expected)
        for payload in ({}, {'text': 1}, {'text': ''}, {'text': '  '}):
            self.assertEqual(self.request('POST', '/v1/sessions/s1/messages', payload)[0], 400)

    def test_rejected_transfer_encoding_response_survives_late_body(self):
        # Simulate a client whose body arrives after the server has rejected
        # the headers. The response must be complete and no task submitted.
        with socket.create_connection(('127.0.0.1', self.server.server_port), timeout=3) as connection:
            headers = ('POST /v1/sessions/s1/messages HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n'
                       'Authorization: Bearer fixture-token\r\nTransfer-Encoding: chunked\r\n\r\n') % self.server.server_port
            connection.sendall(headers.encode('ascii'))
            response = http.client.HTTPResponse(connection)
            response.begin()
            self.assertEqual(response.status, 400)
            self.assertEqual(json.loads(response.read())['error']['kind'], 'invalid_body')
            connection.sendall(b'2\r\n{}\r\n0\r\n\r\n')
            connection.shutdown(socket.SHUT_WR)
            self.assertEqual(connection.recv(1), b'')
            self.assertEqual(self.service.submissions, [])

    def test_errors_have_single_shape_and_do_not_expose_internal_exception(self):
        for path, expected in (('/v1/sessions/missing', 404), ('/v1/sessions/oops', 500)):
            status, payload = self.json_request('GET', path)
            self.assertEqual(status, expected)
            self.assertEqual(set(payload), {'error'})
            self.assertEqual(set(payload['error']), {'kind', 'message'})
            self.assertNotIn('internal-secret', json.dumps(payload))
        self.assertEqual(self.json_request('POST', '/v1/sessions/s1/messages', {'text': 'busy'})[0], 409)

    def test_artifact_utf8_path_mime_and_traversal(self):
        status, headers, body = self.request('GET', '/v1/sessions/s1/artifacts/%E4%B8%AD%E6%96%87.txt')
        self.assertEqual(status, 200)
        self.assertTrue(headers['Content-Type'].startswith('text/plain'))
        self.assertEqual(body, 'hello 中文'.encode('utf-8'))
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        for path in ('../private', '%2e%2e/private', '%2Fprivate', 'bad%00.txt', 'a%5C..%5Cprivate'):
            self.assertEqual(self.request('GET', '/v1/sessions/s1/artifacts/' + path)[0], 400)
        self.assertEqual(self.request('GET', '/v1/sessions/s1/artifacts/missing.txt')[0], 404)

    def test_artifact_size_limit(self):
        with (self.root / 'large.bin').open('wb') as handle:
            handle.truncate(16 * 1024 * 1024 + 1)
        self.assertEqual(self.request('GET', '/v1/sessions/s1/artifacts/large.bin')[0], 413)

    def test_invalid_method_path_and_after_are_errors(self):
        for method, path, expected in (('DELETE', '/v1/sessions/s1', 405), ('POST', '/v1/sessions/s1', 405),
                                      ('GET', '/missing', 404), ('GET', '/v1/sessions/s1/events?after=-1', 400),
                                      ('GET', '/v1/sessions/s1/events?after=x', 400)):
            self.assertEqual(self.request(method, path)[0], expected)


if __name__ == '__main__':
    unittest.main()
