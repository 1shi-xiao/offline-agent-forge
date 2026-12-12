"""Real HTTP streaming tests; no external credentials or network."""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from inner_harness.model import OpenAICompatibleModel
from inner_harness.errors import ModelError
from inner_harness.journal import Journal
from inner_harness.loop import AgentLoop


class StreamHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.send_response(200)
        self.send_header('Content-Type', self.server.content_type)
        if getattr(self.server, 'with_length', False):
            self.send_header('Content-Length', str(sum(map(len, self.server.frames))))
        self.end_headers()
        try:
            for frame in self.server.frames:
                self.wfile.write(frame)
                self.wfile.flush()
                if self.server.pause:
                    self.server.first.set()
                    self.server.release.wait(3)
        except OSError:
            pass

    def log_message(self, *args):
        pass


def frame(delta, finish=None):
    return ('data: ' + json.dumps({'choices': [{'index': 0, 'delta': delta,
                                               'finish_reason': finish}]}, ensure_ascii=False) + '\n\n').encode('utf-8')


class StreamingTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), StreamHandler)
        self.server.daemon_threads = True
        self.server.content_type = 'text/event-stream'
        self.server.pause = False
        self.server.first = threading.Event()
        self.server.release = threading.Event()
        self.server.frames = [frame({'role': 'assistant', 'content': '你'}),
                              frame({'content': '好'}, 'stop'), b'data: [DONE]\n\n']
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.model = OpenAICompatibleModel('http://127.0.0.1:%d/v1' % self.server.server_port,
                                           'fixture', timeout=3)

    def tearDown(self):
        self.server.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_delta_arrives_before_model_response_completes(self):
        self.server.pause = True
        delta_ready, complete = threading.Event(), threading.Event()
        deltas, result, errors = [], [], []
        def delta(value):
            deltas.append(value)
            delta_ready.set()
        def run():
            try:
                result.append(self.model.complete_stream([], [], threading.Event(), delta))
            except Exception as error:
                errors.append(error)
            finally:
                complete.set()
        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.assertTrue(delta_ready.wait(1), errors)
            self.assertFalse(complete.is_set(), 'Must deliver live deltas before EOF')
        finally:
            self.server.release.set()
            worker.join(4)
        self.assertFalse(errors)
        self.assertTrue(self.server.payload['stream'])
        self.assertEqual(result[0]['content'], '你好')
        self.assertEqual(''.join(d.get('content', '') for d in deltas), '你好')

    def test_fragmented_tool_arguments_are_assembled_only_after_terminal_frame(self):
        self.server.frames = [frame({'tool_calls': [{'index': 0, 'id': 'c1', 'type': 'function',
            'function': {'name': 'execute_python', 'arguments': '{"code":'}}]}),
            frame({'tool_calls': [{'index': 0, 'function': {'arguments': '"print(1)"}'}}]}, 'tool_calls'),
            b'data: [DONE]\n\n']
        result = self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(result['tool_calls'][0]['id'], 'c1')
        self.assertEqual(json.loads(result['tool_calls'][0]['function']['arguments']), {'code': 'print(1)'})

    def test_truncated_stream_fails_instead_of_committing_partial_response(self):
        self.server.frames = [frame({'content': 'partial'})]
        with self.assertRaises(ModelError) as caught:
            self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(caught.exception.kind, 'model_protocol_error')

    def test_json_only_endpoint_remains_usable(self):
        self.server.content_type = 'application/json'
        self.server.frames = [json.dumps({'choices': [{'message': {'role': 'assistant', 'content': 'json'}}]}).encode()]
        result = self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(result['content'], 'json')

    def test_sse_metadata_can_exceed_json_byte_budget_with_or_without_length(self):
        # A provider repeats this envelope per token. Only 4096 Chinese
        # characters are generated, despite more than 1 MiB on the wire.
        event = {'id':'chatcmpl-' + 'a'*32,'object':'chat.completion.chunk',
                 'created':0,'model':'deepseek-fixture','system_fingerprint':None,
                 'choices':[{'index':0,'delta':{'role':None,'content':'字',
                     'reasoning_content':None,'tool_calls':None},'logprobs':None,'finish_reason':None}],
                 'usage':None}
        chunk = ('data: '+json.dumps(event,ensure_ascii=False)+'\n\n').encode('utf-8')
        self.server.frames = [chunk]*4096 + [frame({},'stop'),b'data: [DONE]\n\n']
        self.assertGreater(sum(map(len,self.server.frames)),1048576)
        self.model.timeout = 10
        for declared in (False,True):
            with self.subTest(contentLength=declared):
                self.server.with_length = declared
                result = self.model.complete_stream([],[],threading.Event(),lambda value:None)
                self.assertEqual(result['content'],'字'*4096)

    def test_stream_text_and_reasoning_and_tools_share_one_content_budget(self):
        self.model.max_response_bytes = 2000
        self.server.frames = [frame({'content':'a'*700}),frame({'reasoning_content':'b'*700}),
            frame({'tool_calls':[{'index':0,'id':'one','type':'function',
                'function':{'name':'fixture','arguments':'c'*700}}]},'tool_calls'),b'data: [DONE]\n\n']
        with self.assertRaises(ModelError) as caught:
            self.model.complete_stream([],[],threading.Event(),lambda value:None)
        self.assertEqual(caught.exception.kind,'model_response_limit')
        self.assertFalse(caught.exception.retryable)
        self.assertIn('assembled',str(caught.exception).lower())

    def test_stream_final_serialized_envelope_is_bounded_including_json_escapes(self):
        self.model.max_response_bytes = 512
        self.server.frames = [frame({'content':'中'*80},'stop'),b'data: [DONE]\n\n']
        result = self.model.complete_stream([],[],threading.Event(),lambda value:None)
        self.assertEqual(result['content'],'中'*80)
        self.server.frames = [frame({'content':'\x00'*150},'stop'),b'data: [DONE]\n\n']
        with self.assertRaises(ModelError) as caught:
            self.model.complete_stream([],[],threading.Event(),lambda value:None)
        self.assertEqual(caught.exception.kind,'model_response_limit')
        self.assertIn('assembled',str(caught.exception).lower())

    def test_stream_tool_ids_and_names_also_consume_the_shared_budget(self):
        self.model.max_response_bytes = 2000
        self.server.frames = [frame({'tool_calls':[{'index':0,'id':'i'*1100,'type':'function',
            'function':{'name':'n'*1100,'arguments':'{}'}}]},'tool_calls'),b'data: [DONE]\n\n']
        with self.assertRaises(ModelError) as caught:
            self.model.complete_stream([],[],threading.Event(),lambda value:None)
        self.assertEqual(caught.exception.kind,'model_response_limit')
        self.assertIn('assembled',str(caught.exception).lower())

    def test_sse_wire_budget_still_bounds_ignored_heartbeat_bytes(self):
        self.model.max_stream_bytes = 256
        self.server.frames = [b': heartbeat\n\n'*30,frame({'content':'small'},'stop'),b'data: [DONE]\n\n']
        with self.assertRaises(ModelError) as caught:
            self.model.complete_stream([],[],threading.Event(),lambda value:None)
        self.assertEqual(caught.exception.kind,'model_response_limit')
        self.assertIn('wire',str(caught.exception).lower())

    def test_sse_event_budget_bounds_unfinished_or_multiline_events(self):
        from unittest.mock import patch
        with patch('inner_harness.model.MAX_SSE_EVENT_BYTES',512,create=True):
            for raw in (b'data: '+b'x'*600,b'data: '+b'x'*300+b'\ndata: '+b'y'*300+b'\n\n',b':'+b'x'*600+b'\n'):
                with self.subTest(length=len(raw)):
                    self.server.frames = [raw]
                    with self.assertRaises(ModelError) as caught:
                        self.model.complete_stream([],[],threading.Event(),lambda value:None)
                    self.assertEqual(caught.exception.kind,'model_response_limit')
                    self.assertIn('event',str(caught.exception).lower())

    def test_wire_limit_never_commits_reply_or_dispatches_already_streamed_tools(self):
        class Tool:
            name = 'fixture'
            calls = 0
            def schema(self):
                return {'type':'function','function':{'name':self.name,'parameters':{'type':'object'}}}
            def execute(self,args,cancel):
                self.calls += 1
                return {}
        self.model.max_stream_bytes = 700
        self.server.frames = [frame({'content':'partial','tool_calls':[{'index':0,'id':'one','type':'function',
            'function':{'name':'fixture','arguments':'{}'}}]},'tool_calls'),b':'+b'x'*800+b'\n\n',b'data: [DONE]\n\n']
        with tempfile.TemporaryDirectory() as directory:
            journal = Journal(Path(directory),'stream-byte-limit')
            try:
                tool = Tool()
                result = AgentLoop(journal,self.model,[tool],stream=True).run('fixture',threading.Event())
                self.assertEqual(result['state'],'failed')
                end = [event for event in journal.events() if event['type'] == 'turn.end'][-1]
                self.assertEqual(end['data']['error']['kind'],'model_response_limit')
                self.assertEqual(tool.calls,0)
                self.assertEqual(journal.messages(),[{'role':'user','content':'fixture'}])
                self.assertFalse(any(event['type']=='model.retry' for event in journal.events()))
            finally:
                journal.close()

    def test_stream_requests_usage_and_reads_final_usage_only_frame(self):
        self.server.frames = [frame({'content': 'answer'}, 'stop'),
            b'data: {"choices":[],"usage":{"prompt_tokens":42,"completion_tokens":6,"total_tokens":48}}\n\n',
            b'data: [DONE]\n\n']
        self.model.max_output_tokens = 512
        result = self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(result['_usage'], {'promptTokens': 42, 'completionTokens': 6, 'totalTokens': 48})
        self.assertEqual(self.server.payload['stream_options'], {'include_usage': True})
        self.assertEqual(self.server.payload['max_tokens'], 512)

    def test_malformed_stream_usage_never_replaces_valid_usage_or_fails_reply(self):
        self.server.frames = [frame({'content': 'answer'}, 'stop'),
            b'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2,"total_tokens":6}}\n\n',
            b'data: {"choices":[],"usage":{"prompt_tokens":"bad"}}\n\n', b'data: [DONE]\n\n']
        result = self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(result['content'], 'answer')
        self.assertEqual(result['_usage']['totalTokens'], 6)

    def test_vllm_nullable_role_with_reasoning_and_usage_is_valid(self):
        # vLLM's DeltaMessage.role is Optional[str], not a required field on
        # every increment. Explicit null has the same meaning as omission.
        self.server.frames = [
            frame({'role': 'assistant', 'content': ''}),
            frame({'role': None, 'content': None, 'reasoning_content': 'think'}),
            frame({'role': None, 'content': 'answer'}, 'stop'),
            b'data: {"choices":[],"usage":{"completion_tokens":2}}\n\n',
            b'data: [DONE]\n\n',
        ]
        deltas = []
        reply = self.model.complete_stream([], [], threading.Event(), deltas.append)
        self.assertEqual(reply['content'], 'answer')
        self.assertEqual(reply['reasoning_content'], 'think')
        self.assertEqual(deltas, [{'reasoning_content': 'think'}, {'content': 'answer'}])

    def test_vllm_nullable_tool_metadata_does_not_erase_earlier_values(self):
        self.server.frames = [
            frame({'tool_calls': [{'index': 0, 'id': 'call-one', 'type': 'function',
                                   'function': {'name': 'execute_python', 'arguments': None}}]}),
            frame({'tool_calls': [{'index': 0, 'id': None, 'type': None,
                                   'function': None}]}),
            frame({'tool_calls': [{'index': 0, 'id': None, 'type': None,
                                   'function': {'name': None, 'arguments': '{"code":'}}]}),
            frame({'tool_calls': [{'index': 0, 'function': {'name': None,
                                                          'arguments': '"print(1)"}'}}]}, 'tool_calls'),
            b'data: [DONE]\n\n',
        ]
        reply = self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(reply['tool_calls'], [{'id': 'call-one', 'type': 'function',
            'function': {'name': 'execute_python', 'arguments': '{"code":"print(1)"}'}}])

    def test_nullable_metadata_does_not_allow_invalid_nonnull_types(self):
        for delta in ({'role': 'user'}, {'role': False},
                      {'tool_calls': [{'index': 0, 'type': False}]},
                      {'tool_calls': [{'index': 0, 'id': 42}]},
                      {'tool_calls': [{'index': 0, 'function': []}]},
                      {'tool_calls': [{'index': 0, 'function': {'name': 42}}]},
                      {'tool_calls': [{'index': 0, 'function': {'arguments': {}}}]}):
            with self.subTest(delta=delta):
                self.server.frames = [frame(delta, 'stop'), b'data: [DONE]\n\n']
                with self.assertRaises(ModelError) as caught:
                    self.model.complete_stream([], [], threading.Event(), lambda value: None)
                self.assertEqual(caught.exception.kind, 'model_protocol_error')

    def test_null_metadata_cannot_make_an_incomplete_tool_call_executable(self):
        self.server.frames = [frame({'tool_calls': [{'index': 0, 'id': None, 'type': None,
            'function': {'name': 'execute_python', 'arguments': '{}'}}]}, 'tool_calls'),
            b'data: [DONE]\n\n']
        with self.assertRaises(ModelError) as caught:
            self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(caught.exception.kind, 'model_protocol_error')

    def test_vllm_first_frame_server_error_is_not_a_format_error(self):
        # vLLM can return HTTP 200, then an SSE error from parser setup.
        # Keep arbitrary server messages/tracebacks out of durable task logs.
        self.server.frames = [b'data: {"error":{"message":"secret-test stacktrace",'
                              b'"type":"BadRequestError","code":400}}\n\n',
                              b'data: [DONE]\n\n']
        with self.assertRaises(ModelError) as caught:
            self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(caught.exception.kind, 'model_stream_error')
        self.assertFalse(caught.exception.retryable)
        self.assertIn('server', caught.exception.message.lower())
        self.assertNotIn('secret-test', str(caught.exception))
        self.assertNotIn('stacktrace', str(caught.exception))

    def test_error_word_in_nonobject_json_is_still_a_protocol_error(self):
        for raw in (b'["error"]', b'"error"'):
            with self.subTest(raw=raw):
                self.server.frames = [b'data: ' + raw + b'\n\n']
                with self.assertRaises(ModelError) as caught:
                    self.model.complete_stream([], [], threading.Event(), lambda value: None)
                self.assertEqual(caught.exception.kind, 'model_protocol_error')

    def test_output_cap_is_a_terminal_response_with_usage_not_a_format_error(self):
        self.server.frames = [frame({'content': 'partial', 'tool_calls': [{
            'index': 0, 'id': 'unfinished', 'type': 'function',
            'function': {'arguments': '{"code":'}}]}, 'length'),
            b'data: {"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":128,"total_tokens":148}}\n\n',
            b'data: [DONE]\n\n']
        reply = self.model.complete_stream([], [], threading.Event(), lambda value: None)
        self.assertEqual(reply['_finish_reason'], 'length')
        self.assertEqual(reply['_usage']['totalTokens'], 148)
        self.assertEqual(reply['content'], 'partial')
        self.assertEqual(reply['tool_calls'], [], 'Never expose partially generated tools as executable')

    def test_json_output_cap_preserves_usage_and_discards_partial_tools(self):
        self.server.content_type = 'application/json'
        self.server.frames = [json.dumps({'choices': [{'finish_reason': 'length', 'message': {
            'role': 'assistant', 'content': 'partial', 'tool_calls': [{'function': {'arguments': '{'}}]}}],
            'usage': {'prompt_tokens': 20, 'completion_tokens': 128, 'total_tokens': 148}}).encode()]
        reply = self.model.complete([], [], threading.Event())
        self.assertEqual(reply['_finish_reason'], 'length')
        self.assertEqual(reply['_usage']['totalTokens'], 148)
        self.assertEqual(reply['tool_calls'], [])

    def test_later_terminal_frame_cannot_turn_capped_tools_into_executable_calls(self):
        for later in ('tool_calls', 'stop'):
            with self.subTest(later=later):
                self.server.frames = [frame({'tool_calls': [{
                    'index': 0, 'id': 'capped', 'type': 'function',
                    'function': {'name': 'execute_python', 'arguments': '{"code":"print(1)"}'}}]}, 'length'),
                    frame({}, later), b'data: [DONE]\n\n']
                with self.assertRaises(ModelError) as caught:
                    self.model.complete_stream([], [], threading.Event(), lambda value: None)
                self.assertEqual(caught.exception.kind, 'model_protocol_error')

    def test_server_stream_error_never_commits_reply_or_dispatches_tools(self):
        class Tool:
            name = 'fixture'
            def __init__(self):
                self.calls = []
            def schema(self):
                return {'type': 'function', 'function': {'name': self.name,
                        'parameters': {'type': 'object', 'properties': {}}}}
            def execute(self, args, cancel):
                self.calls.append(args)
                return {}
        self.server.frames = [frame({'content': 'partial', 'tool_calls': [{
            'index': 0, 'id': 'c1', 'type': 'function',
            'function': {'name': 'fixture', 'arguments': '{}'}}]}),
            b'data: {"error":{"message":"parser failed","type":"InternalServerError","code":500}}\n\n',
            b'data: [DONE]\n\n']
        with tempfile.TemporaryDirectory() as directory:
            journal = Journal(Path(directory), 'stream-error-test')
            try:
                tool = Tool()
                loop = AgentLoop(journal, self.model, [tool], stream=True)
                result = loop.run('fixture prompt', threading.Event())
                self.assertEqual(result['state'], 'failed')
                end = [event for event in journal.events() if event['type'] == 'turn.end'][-1]
                self.assertEqual(end['data']['error']['kind'], 'model_stream_error')
                self.assertEqual(journal.messages(), [{'role': 'user', 'content': 'fixture prompt'}])
                self.assertEqual(tool.calls, [])
                self.assertFalse(any(event['type'] == 'model.retry' for event in journal.events()))
            finally:
                journal.close()

    def test_cancel_drops_late_deltas_and_returns_promptly(self):
        self.server.pause = True
        cancel = threading.Event()
        seen = []
        def delta(value):
            seen.append(value)
            cancel.set()
        start = time.monotonic()
        with self.assertRaises(ModelError) as caught:
            self.model.complete_stream([], [], cancel, delta)
        self.assertEqual(caught.exception.kind, 'model_cancelled')
        self.assertLess(time.monotonic() - start, 1)
        self.server.release.set()
        time.sleep(.1)
        self.assertEqual(len(seen), 1)


if __name__ == '__main__':
    unittest.main()
