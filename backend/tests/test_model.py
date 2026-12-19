import json
import gc
import socket
import threading
import time
import unittest
import warnings
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from inner_harness.errors import ModelError
from inner_harness.model import OpenAICompatibleModel


class ModelFixture(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        self.server.requests.append((self.path, dict(self.headers), body))
        if self.server.delay:
            time.sleep(self.server.delay)
        if self.server.drip_headers:
            try:
                for value in b'HTTP/1.0 200 OK\r\nContent-Length: 1\r\n\r\nx':
                    self.wfile.write(bytes([value]))
                    time.sleep(0.01)
            except OSError:
                pass
            return
        self.send_response(self.server.code)
        if self.server.with_length:
            self.send_header('Content-Length', str(len(self.server.payload)))
        self.end_headers()
        try:
            self.wfile.write(self.server.payload)
        except OSError:
            pass

    def log_message(self, *args):
        pass


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), ModelFixture)
        self.server.daemon_threads = True
        self.server.requests = []
        self.server.code = 200
        self.server.delay = 0
        self.server.drip_headers = False
        self.server.with_length = True
        self.reply({'role': 'assistant', 'content': '你好'})
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:%s/v1' % self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def reply(self, message):
        self.server.payload = json.dumps({'choices': [{'message': message}]}, ensure_ascii=False).encode('utf-8')

    def call(self, **kwargs):
        return OpenAICompatibleModel(self.url, 'fixture', **kwargs).complete(
            [{'role': 'user', 'content': '中文任务'}], [], threading.Event())

    def test_only_structured_context_errors_allow_compaction(self):
        self.server.code = 400
        for code, expected in [('context_length_exceeded', 'provider_context_limit'),
                               ('invalid_request', 'model_http_error')]:
            self.server.payload = json.dumps({'error': {'code': code,
                'message': 'context_length_exceeded private-text'}}).encode()
            with self.assertRaises(ModelError) as exc:
                self.call()
            self.assertEqual(exc.exception.kind, expected)
            self.assertNotIn('private-text', str(exc.exception))

    def test_summarize_uses_same_endpoint_with_per_request_output_limit_and_no_tools(self):
        model = OpenAICompatibleModel(self.url, 'fixture', max_output_tokens=4096)
        messages = [{'role': 'system', 'content': 'Summarize'}, {'role': 'user', 'content': 'History'}]
        self.assertEqual(model.summarize(messages, threading.Event(), 256)['content'], '你好')
        payload = json.loads(self.server.requests[-1][2])
        self.assertEqual(payload['messages'], messages)
        self.assertEqual(payload['max_tokens'], 256)
        self.assertFalse(payload['stream'])
        self.assertNotIn('tools', payload)
        model.complete(messages, [], threading.Event())
        self.assertEqual(json.loads(self.server.requests[-1][2])['max_tokens'], 4096)

    def test_real_request_is_utf8_nonstream_and_key_only_in_header(self):
        tools = [{'type': 'function', 'function': {'name': 'execute_python', 'parameters': {'type': 'object'}}}]
        result = OpenAICompatibleModel(self.url, 'fixture', api_key='secret-test').complete(
            [{'role': 'user', 'content': '中文任务'}], tools, threading.Event())
        self.assertEqual(result, {'role': 'assistant', 'content': '你好', 'tool_calls': []})
        path, headers, body = self.server.requests[0]
        self.assertEqual(path, '/v1/chat/completions')
        self.assertEqual(headers['Authorization'], 'Bearer secret-test')
        self.assertNotIn(b'secret-test', body)
        self.assertIn('中文任务'.encode('utf-8'), body)
        payload = json.loads(body)
        self.assertIs(payload['stream'], False)
        self.assertEqual(payload['tools'], tools)

    def test_normalizes_tool_arguments_and_preserves_ids(self):
        self.reply({'role': 'assistant', 'content': None, 'reasoning': 'thinking', 'tool_calls': [
            {'id': 'call-1', 'type': 'function', 'function': {'name': 'execute_python', 'arguments': {'code': 'print("中")'}}}]})
        result = self.call()
        self.assertIsNone(result['content'])
        self.assertEqual(result['tool_calls'][0]['id'], 'call-1')
        self.assertEqual(json.loads(result['tool_calls'][0]['function']['arguments']), {'code': 'print("中")'})
        self.assertEqual(result['reasoning'], 'thinking')

    def test_provider_usage_is_normalized_and_output_cap_is_sent(self):
        self.server.payload = json.dumps({'choices': [{'message': {
            'role': 'assistant', 'content': 'answer'}}], 'usage': {
                'prompt_tokens': 41, 'completion_tokens': 7, 'total_tokens': 48,
                'completion_tokens_details': {'reasoning_tokens': 2}}}).encode()
        result = self.call(max_output_tokens=512)
        self.assertEqual(result['_usage'], {'promptTokens': 41, 'completionTokens': 7, 'totalTokens': 48})
        payload = json.loads(self.server.requests[-1][2])
        self.assertEqual(payload['max_tokens'], 512)
        self.assertNotIn('stream_options', payload)

    def test_optional_malformed_usage_does_not_break_a_valid_reply(self):
        for usage in (None, [], {}, {'prompt_tokens': '1', 'completion_tokens': 2, 'total_tokens': 3},
                      {'prompt_tokens': True, 'completion_tokens': 2, 'total_tokens': 3},
                      {'prompt_tokens': -1, 'completion_tokens': 2, 'total_tokens': 1},
                      {'prompt_tokens': 1, 'completion_tokens': 2, 'total_tokens': 9}):
            with self.subTest(usage=usage):
                self.server.payload = json.dumps({'choices': [{'message': {
                    'role': 'assistant', 'content': 'ok'}}], 'usage': usage}).encode()
                result = self.call()
                self.assertEqual(result['content'], 'ok')
                self.assertNotIn('_usage', result)

    def test_optional_output_cap_rejects_invalid_types_and_bounds(self):
        for value in (True, 0, -1, 1.5, '128', 65537):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    OpenAICompatibleModel(self.url, 'fixture', max_output_tokens=value)

    def test_stream_wire_limit_rejects_invalid_types_and_nonpositive_values(self):
        for value in (True,0,-1,1.5,'128'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    OpenAICompatibleModel(self.url,'fixture',max_stream_bytes=value)

    def test_json_fallback_does_not_inherit_the_larger_stream_wire_budget(self):
        self.reply({'role':'assistant','content':'x'*500})
        model = OpenAICompatibleModel(self.url,'fixture',max_response_bytes=128)
        with self.assertRaises(ModelError) as caught:
            model.complete_stream([],[],threading.Event(),lambda value:None)
        self.assertEqual(caught.exception.kind,'model_response_limit')

    def test_bad_json_and_bad_message_shape_are_nonretryable(self):
        for payload in (b'not json', b'{"choices":[]}', b'{"choices":[{"message":{"role":"user","content":"x"}}]}',
                        b'{"choices":[{"message":{"role":"assistant","content":42}}]}'):
            with self.subTest(payload=payload):
                self.server.payload = payload
                with self.assertRaises(ModelError) as caught:
                    self.call()
                self.assertFalse(caught.exception.retryable)

    def test_http_status_classification_does_not_expose_body(self):
        self.server.payload = b'credential secret-test stacktrace'
        for code, retryable in ((401, False), (429, True), (500, True), (302, False)):
            with self.subTest(code=code):
                self.server.code = code
                with self.assertRaises(ModelError) as caught:
                    self.call(api_key='secret-test')
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertNotIn('secret-test', str(caught.exception))

    def test_cancelled_response_does_not_leak_its_socket(self):
        self.server.delay = 0.1
        cancel = threading.Event()
        timer = threading.Timer(0.02, cancel.set)
        model = OpenAICompatibleModel(self.url, 'fixture', timeout=0.3)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', ResourceWarning)
            timer.start()
            try:
                with self.assertRaises(ModelError):
                    model.complete([], [], cancel)
            finally:
                timer.cancel()
            deadline = time.monotonic() + 1
            while model.in_flight_requests and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.02)
            gc.collect()
        self.assertEqual([item for item in caught if issubclass(item.category, ResourceWarning)], [])

    def test_response_limit_is_enforced(self):
        self.server.payload = b'x' * 129
        with self.assertRaises(ModelError) as caught:
            self.call(max_response_bytes=128)
        self.assertEqual(caught.exception.kind, 'model_response_limit')
        self.assertFalse(caught.exception.retryable)

    def test_response_without_declared_length_still_has_byte_limit(self):
        self.server.with_length = False
        self.server.payload = b'x' * 129
        with self.assertRaises(ModelError) as caught:
            self.call(max_response_bytes=128)
        self.assertEqual(caught.exception.kind, 'model_response_limit')

    def test_deep_json_is_protocol_error(self):
        self.server.payload = b'[' * 1500 + b'0' + b']' * 1500
        with self.assertRaises(ModelError) as caught:
            self.call()
        self.assertFalse(caught.exception.retryable)

    def test_header_slow_drip_cannot_extend_request_timeout(self):
        self.server.drip_headers = True
        started = time.monotonic()
        with self.assertRaises(ModelError) as caught:
            self.call(timeout=0.06)
        self.assertEqual(caught.exception.kind, 'model_timeout')
        self.assertLess(time.monotonic() - started, 0.25)

    def test_os_dns_delay_cannot_hold_caller_past_deadline(self):
        original = socket.getaddrinfo

        def delayed_lookup(*args, **kwargs):
            time.sleep(0.3)
            return original(*args, **kwargs)

        started = time.monotonic()
        with patch('socket.getaddrinfo', delayed_lookup):
            with self.assertRaises(ModelError) as caught:
                self.call(timeout=0.05)
        self.assertEqual(caught.exception.kind, 'model_timeout')
        self.assertLess(time.monotonic() - started, 0.2)

    def test_unfinished_network_workers_are_bounded(self):
        original = socket.getaddrinfo
        release = threading.Event()

        def blocked_lookup(*args, **kwargs):
            release.wait(2)
            return original(*args, **kwargs)

        model = OpenAICompatibleModel(self.url, 'fixture', timeout=0.03)
        try:
            with patch('socket.getaddrinfo', blocked_lookup):
                for _ in range(2):
                    with self.assertRaises(ModelError):
                        model.complete([], [], threading.Event())
                self.assertEqual(model.in_flight_requests, 2)
                with self.assertRaises(ModelError) as caught:
                    model.complete([], [], threading.Event())
            self.assertEqual(caught.exception.kind, 'model_busy')
            self.assertTrue(caught.exception.retryable)
        finally:
            release.set()
            deadline = time.monotonic() + 1
            while model.in_flight_requests and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(model.in_flight_requests, 0)

    def test_duplicate_tool_ids_and_invalid_arguments_are_protocol_errors(self):
        call = {'id': 'a', 'type': 'function', 'function': {'name': 'execute_python', 'arguments': '{}'}}
        for calls in ([call, call], [{'id': 'a', 'type': 'function', 'function': {'name': 'f', 'arguments': 42}}]):
            self.reply({'role': 'assistant', 'content': None, 'tool_calls': calls})
            with self.assertRaises(ModelError) as caught:
                self.call()
            self.assertFalse(caught.exception.retryable)

    def test_cancel_precheck_sends_no_request(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ModelError) as caught:
            OpenAICompatibleModel(self.url, 'fixture').complete([], [], cancel)
        self.assertEqual(caught.exception.kind, 'model_cancelled')
        self.assertEqual(self.server.requests, [])

    def test_socket_timeout_is_finite_and_retryable(self):
        self.server.delay = 0.3
        started = time.monotonic()
        with self.assertRaises(ModelError) as caught:
            self.call(timeout=0.05)
        self.assertEqual(caught.exception.kind, 'model_timeout')
        self.assertTrue(caught.exception.retryable)
        self.assertLess(time.monotonic() - started, 0.25)

    def test_cancel_during_response_discards_result(self):
        self.server.delay = 0.1
        cancel = threading.Event()
        timer = threading.Timer(0.02, cancel.set)
        timer.start()
        try:
            with self.assertRaises(ModelError) as caught:
                OpenAICompatibleModel(self.url, 'fixture', timeout=0.5).complete([], [], cancel)
            self.assertEqual(caught.exception.kind, 'model_cancelled')
        finally:
            timer.cancel()


if __name__ == '__main__':
    unittest.main()
