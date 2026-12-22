"""Budget projections preserve the journal and never replay a tool chain."""
import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path

from inner_harness.context import estimate_request_tokens, project_context, validate_context_limits
from inner_harness.errors import ModelError
from inner_harness.journal import Journal
from inner_harness.loop import AgentLoop


class Model:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def complete(self, messages, tools, cancel):
        self.requests.append(copy.deepcopy(messages))
        value = self.replies.pop(0)
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)


def assistant(text='done', usage=None):
    result = {'role': 'assistant', 'content': text}
    if usage is not None:
        result['_usage'] = usage
    return result


class ContextTests(unittest.TestCase):
    def test_semantic_compaction_persists_and_reuses_checkpoint(self):
        class SummaryModel(Model):
            def __init__(self, replies):
                super().__init__(replies)
                self.summaries = []

            def summarize(self, messages, cancel, max_output_tokens):
                self.summaries.append(copy.deepcopy(messages))
                return assistant('DECISION: keep the verified source file and tested approach',
                                 usage={'promptTokens': 900, 'completionTokens': 20, 'totalTokens': 920})

        for i in range(10):
            self.old_turn('old-%d' % i, 'task %d ' % i + 'x' * 350)
        original = self.journal.messages()
        model = SummaryModel([assistant(), assistant()])
        loop = AgentLoop(self.journal, model, context_window=4096, max_output_tokens=512)
        self.assertEqual(loop.run('follow up', threading.Event())['state'], 'completed')
        self.assertGreaterEqual(len(model.summaries), 1)
        self.assertIn('task 0', model.summaries[0][-1]['content'])
        self.assertTrue(any('DECISION:' in m.get('content', '') for m in model.requests[0]))
        self.assertEqual(self.journal.messages()[:len(original)], original)
        summary_count = len(model.summaries)
        self.assertEqual(len(self.events('context.checkpoint')), summary_count)
        self.assertEqual(self.events('model.usage')[0]['purpose'], 'compaction')
        restored = AgentLoop(self.journal, model, context_window=4096, max_output_tokens=512)
        self.assertEqual(restored.run('continue', threading.Event())['state'], 'completed')
        self.assertEqual(len(model.summaries), summary_count)
        self.assertTrue(any('DECISION:' in m.get('content', '') for m in model.requests[-1]))

    def test_manual_compaction_summarizes_history_without_regular_model_or_tool_request(self):
        class SummaryModel(Model):
            def summarize(self, messages, cancel, max_output_tokens):
                return assistant('The task used the original source successfully.')
        self.old_turn('old', 'detail ' * 300)
        model = SummaryModel([])
        loop = AgentLoop(self.journal, model)
        result = loop.run('/compact', threading.Event())
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(model.requests, [])
        self.assertEqual(len(self.events('context.checkpoint')), 1)
        self.assertEqual(self.journal.messages()[-1]['role'], 'assistant')

    def test_failed_semantic_compaction_falls_back_to_local_projection(self):
        class SummaryModel(Model):
            def summarize(self, messages, cancel, max_output_tokens):
                raise ModelError('model_timeout', 'timed out')
        for i in range(10):
            self.old_turn('old-%d' % i, 'x' * 350)
        model = SummaryModel([assistant()])
        loop = AgentLoop(self.journal, model, context_window=4096, max_output_tokens=512)
        self.assertEqual(loop.run('follow up', threading.Event())['state'], 'completed')
        self.assertEqual(self.events('context.checkpoint'), [])
        self.assertEqual(len(self.events('context.summary_failed')), 1)
        self.assertTrue(loop.context_status()['compacted'])

    def test_compaction_can_summarize_a_large_ended_tool_result(self):
        class SummaryModel(Model):
            def summarize(self, messages, cancel, max_output_tokens):
                self.summary_input = messages
                return assistant('The command completed successfully.')
        self.journal.append('turn.start', {'turnId': 'large'})
        messages = [{'role': 'user', 'content': 'run once'},
                    {'role': 'assistant', 'content': None, 'tool_calls': [
                        {'id': 'id', 'type': 'function', 'function': {'name': 'tool', 'arguments': '{}'}}]},
                    {'role': 'tool', 'tool_call_id': 'id', 'content': json.dumps({
                        'stdout': 'start' + 'x' * 40000 + 'end', 'exitCode': 0})}]
        for message in messages:
            self.journal.append('message', {'turnId': 'large', 'message': message})
        self.journal.append('turn.end', {'turnId': 'large', 'state': 'completed'})
        model = SummaryModel([assistant()])
        loop = AgentLoop(self.journal, model, context_window=4096, max_output_tokens=512)
        self.assertEqual(loop.run('next', threading.Event())['state'], 'completed')
        self.assertEqual(len(self.events('context.checkpoint')), 1)
        self.assertIn('contextCompacted', model.summary_input[-1]['content'])
        self.assertEqual(self.journal.messages()[:3], messages)

    def test_manual_compaction_cancelled_before_start(self):
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(AgentLoop(self.journal, Model([])).run('/compact', cancel)['state'], 'cancelled')
        self.assertEqual(self.events('context.checkpoint'), [])

    def test_shared_calibration_store_deduplicates_and_retains_latest_samples(self):
        from inner_harness.context import CalibrationStore
        from datetime import datetime, timedelta
        store = CalibrationStore(Path(self.temp.name) / 'calibration.db')
        route = 'a' * 64
        start = datetime(2026, 1, 1)
        events = [{'at': (start + timedelta(seconds=i)).isoformat(),
                   'data': {'requestId': str(i), 'ratio': 2 if i < 20 else .5}}
                  for i in range(120)]
        self.assertEqual(store.merge(route, events), [.5] * 100)
        self.assertEqual(store.merge(route, events[:30]), [.5] * 100)
        self.assertEqual(store.merge('b' * 64, []), [])
        self.assertEqual(store.merge(route, []), [.5] * 100)

    def test_provider_usage_calibrates_long_window_for_same_model(self):
        class Provider:
            _scheme = 'http'
            _host = 'example.test'
            _port = 80
            _path = '/v1/chat/completions'
            model = 'fixture'

            def complete(self, messages, tools, cancel):
                from inner_harness.context import estimate_request_tokens
                estimated = estimate_request_tokens(messages, tools)
                return {'role': 'assistant', 'content': 'ok',
                        '_usage': {'promptTokens': estimated * 2,
                                   'completionTokens': 1, 'totalTokens': estimated * 2 + 1}}

        from inner_harness.loop import AgentLoop
        loop = AgentLoop(self.journal, Provider(), context_window=32768, max_output_tokens=512)
        for _ in range(6):
            self.assertEqual(loop.run('任务' * 100, threading.Event())['state'], 'completed')
        self.assertEqual(loop.context_status()['calibrationSamples'], 5)
        self.assertGreater(loop.context_status()['calibrationFactor'], 2)
        self.assertEqual(len([e for e in self.journal.events() if e['type'] == 'context.calibration']), 6)

    def test_overestimates_adjust_down_only_for_latest_100_samples_on_same_route(self):
        model = Model([assistant(), assistant(), assistant()])
        model._scheme, model._host, model._port = 'http', 'localhost', 80
        model._path, model.model = '/v1/chat/completions', 'first'
        loop = AgentLoop(self.journal, model)
        model.replies[0] = assistant(usage={'promptTokens': 200, 'completionTokens': 1, 'totalTokens': 201})
        loop.run('x' * 400, threading.Event())
        route = self.events('context.calibration')[0]['route']
        for ratio in [3.0] * 20 + [0.4] * 100:
            self.journal.append('context.calibration', {'route': route, 'ratio': ratio})
        loop.run('next', threading.Event())
        status = loop.context_status()
        self.assertEqual(status['calibrationSamples'], 100)
        self.assertAlmostEqual(status['calibrationFactor'], 0.44)
        self.assertLess(status['estimatedInputTokens'], status['rawEstimatedInputTokens'])
        model.model = 'second'
        loop.run('changed', threading.Event())
        self.assertEqual(loop.context_status()['calibrationSamples'], 0)
        self.assertEqual(loop.context_status()['calibrationFactor'], 1.0)

    def test_snapshot_restores_calibration_and_resets_on_reconfigure(self):
        loop = AgentLoop(self.journal, Model([assistant()]))
        loop.run('first', threading.Event())
        restored = AgentLoop(self.journal, Model([]))
        self.assertEqual(restored.context_status(), loop.context_status())
        loop.configure_context(8192, 1024)
        for key in ('calibrationFactor', 'calibrationSamples', 'breakdown', 'rawEstimatedInputTokens', 'usage'):
            self.assertNotIn(key, loop.context_status())

    def test_calibration_increases_estimate_and_reduces_effective_budget(self):
        from inner_harness.context import project_context
        args = ([], 'turn', 'short system prompt', [], 4096, 512)
        _, baseline, _ = project_context(*args)
        _, calibrated, _ = project_context(*args, calibration=1.5)
        self.assertEqual(calibrated['inputBudget'], baseline['inputBudget'])
        self.assertGreater(calibrated['estimatedInputTokens'], baseline['estimatedInputTokens'])
        self.assertEqual(calibrated['rawEstimatedInputTokens'], baseline['estimatedInputTokens'])
        self.assertIn('systemBytes', calibrated['breakdown'])
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.journal = Journal(Path(self.temp.name), 'context')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.journal.close)

    def old_turn(self, turn, text):
        self.journal.append('turn.start', {'turnId': turn})
        for message in ({'role': 'user', 'content': text}, assistant('answer ' + text)):
            self.journal.append('message', {'turnId': turn, 'message': message})
        self.journal.append('turn.end', {'turnId': turn, 'state': 'completed'})

    def events(self, kind):
        return [e['data'] for e in self.journal.events() if e['type'] == kind]

    def test_limits_reject_bools_fractions_and_no_output_space(self):
        self.assertEqual(validate_context_limits(1024, 128), (1024, 128))
        self.assertEqual(validate_context_limits(1024, 640), (1024, 640))
        self.assertEqual(validate_context_limits(2097152, 65536), (2097152, 65536))
        for window, output in ((True, 128), (32768, False), (1023, 128),
                               (2097153, 128), (1024, 1024), (32768, 127),
                               (32768, 65537), (32768.0, 4096), (1024, 900), (1024, 641)):
            with self.subTest(window=window, output=output):
                with self.assertRaises(ValueError):
                    validate_context_limits(window, output)

    def test_estimate_counts_utf8_schema_and_message_overhead(self):
        messages = [{'role': 'user', 'content': '中文'}]
        estimate = estimate_request_tokens(messages, [])
        self.assertGreater(estimate, len('中文'.encode('utf-8')))
        self.assertGreater(estimate_request_tokens(messages, [{'description': 'x' * 1000}]), estimate + 900)

    def test_provider_usage_metadata_is_event_only_and_snapshot_is_defensive(self):
        usage = {'promptTokens': 10, 'completionTokens': 3, 'totalTokens': 13}
        model = Model([assistant(usage=usage), assistant()])
        loop = AgentLoop(self.journal, model)
        self.assertEqual(loop.run('first', threading.Event())['state'], 'completed')
        event = self.events('model.usage')[0]
        self.assertEqual(event['source'], 'provider')
        self.assertEqual(event['totalTokens'], 13)
        self.assertTrue(event['requestId'])
        loop.run('second', threading.Event())
        self.assertEqual(self.events('model.usage')[1]['source'], 'estimate')
        self.assertFalse(any('_usage' in m for m in self.journal.messages()))
        self.assertFalse(any('_usage' in m for m in model.requests[1]))
        status = loop.context_status()
        status['usage']['totalTokens'] = -1
        self.assertGreater(loop.context_status()['usage']['totalTokens'], 0)

    def test_missing_or_malformed_usage_estimates_instead_of_failing(self):
        invalid = (None, {}, {'promptTokens': True, 'completionTokens': 2, 'totalTokens': 3},
                   {'promptTokens': -1, 'completionTokens': 2, 'totalTokens': 1},
                   {'promptTokens': 1, 'completionTokens': 2, 'totalTokens': 9})
        model = Model([assistant(usage=value) for value in invalid])
        loop = AgentLoop(self.journal, model)
        for unused in invalid:
            self.assertEqual(loop.run('hello', threading.Event())['state'], 'completed')
        self.assertTrue(all(e['source'] == 'estimate' for e in self.events('model.usage')))

    def test_compaction_preserves_current_request_latest_turn_and_original_log(self):
        for i in range(8):
            self.old_turn('old-%d' % i, ('history-%d ' % i) + 'x' * 150)
        original = self.journal.messages()
        model = Model([assistant()])
        loop = AgentLoop(self.journal, model, context_window=2048, max_output_tokens=256)
        loop.run('CURRENT REQUEST KEEP EXACTLY', threading.Event())
        sent = model.requests[0]
        self.assertEqual(sent[-1]['content'], 'CURRENT REQUEST KEEP EXACTLY')
        self.assertIn(original[-2], sent)
        self.assertEqual(self.journal.messages()[:len(original)], original)
        status = loop.context_status()
        self.assertTrue(status['compacted'])
        self.assertLessEqual(status['estimatedInputTokens'], status['inputBudget'])
        self.assertEqual(status['estimatedInputTokens'], estimate_request_tokens(sent, []))
        compacted = self.events('context.compacted')[-1]
        self.assertGreater(compacted['removedTurns'], 0)
        self.assertIn('details', compacted['summary'].lower())
        self.assertTrue(compacted['originalJournalPreserved'])

    def test_oversized_previous_turn_can_be_summarized_for_short_followup(self):
        self.old_turn('big', 'x' * 3000)
        model = Model([assistant()])
        loop = AgentLoop(self.journal, model, context_window=1024, max_output_tokens=128)
        self.assertEqual(loop.run('small', threading.Event())['state'], 'completed')
        self.assertEqual(model.requests[0][-1]['content'], 'small')
        self.assertTrue(loop.context_status()['compacted'])

    def test_summary_shrinks_before_sacrificing_latest_turn_that_can_fit(self):
        for i in range(5):
            self.old_turn('older-%d' % i, 'a' * 300)
        self.old_turn('latest', 'x' * 480)
        latest = self.journal.messages()[-2:]
        model = Model([assistant()])
        loop = AgentLoop(self.journal, model, context_window=2048, max_output_tokens=256)
        self.assertEqual(loop.run('current' * 10, threading.Event())['state'], 'completed')
        for message in latest:
            self.assertIn(message, model.requests[0])

    def test_active_tool_result_exceeding_budget_continues_without_reexecution(self):
        class Tool:
            name = 'large'
            calls = 0
            def schema(self):
                return {'type': 'function', 'function': {'name': 'large'}}
            def execute(self, args, cancel):
                self.calls += 1
                return {'data': 'x' * 3000}
        call = {'role': 'assistant', 'content': None, 'tool_calls': [{
            'id': 'once', 'type': 'function', 'function': {'name': 'large', 'arguments': '{}'}}]}
        model, tool = Model([call, assistant()]), Tool()
        loop = AgentLoop(self.journal, model, [tool], context_window=1024, max_output_tokens=128)
        result = loop.run('create', threading.Event())
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(tool.calls, 1)
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(model.requests[-1][1], call)
        self.assertTrue(json.loads(model.requests[-1][2]['content'])['contextCompacted'])
        self.assertEqual(json.loads(self.journal.messages()[2]['content'])['data'], 'x' * 3000)
        self.assertEqual(len([m for m in self.journal.messages() if m['role'] == 'tool']), 1)
        loop.model = Model([assistant()])
        self.assertEqual(loop.run('short followup', threading.Event())['state'], 'completed')
        self.assertEqual(tool.calls, 1)

    def test_completed_parallel_results_are_bounded_with_status_and_unicode_preserved(self):
        calls=[{'id':str(i),'type':'function','function':{'name':'read','arguments':'{"section":%d}'%i}} for i in range(5)]
        messages=[{'role':'user','content':'KEEP ORIGINAL TASK'},
                  {'role':'assistant','content':None,'tool_calls':calls}]
        for i in range(5):
            result={'stdout':'BEGIN-%d '%i+'中文\\"\n'*10000+' END-%d'%i,'exitCode':0,
                    'cleanupVerified':True,'errorKind':None,'sandbox':{'enforced':True,'enforcement':'partial'}}
            messages.append({'role':'tool','tool_call_id':str(i),'content':json.dumps(result,ensure_ascii=False)})
        events=[{'seq':i+1,'type':'message','data':{'turnId':'now','message':m}} for i,m in enumerate(messages)]
        original=copy.deepcopy(events)
        sent,status,facts=project_context(events,'now','system',[],12000,1024)
        self.assertEqual(events,original)
        self.assertEqual(sent[:3],[{'role':'system','content':'system'}]+messages[:2])
        self.assertEqual([m['tool_call_id'] for m in sent if m['role']=='tool'],list(map(str,range(5))))
        self.assertEqual(status['estimatedInputTokens'],estimate_request_tokens(sent,[]))
        self.assertLessEqual(status['estimatedInputTokens'],status['inputBudget'])
        self.assertEqual(facts['compressedToolResults'],5)
        for i,message in enumerate(sent[3:]):
            value=json.loads(message['content'])
            self.assertTrue(value['contextCompacted'])
            self.assertEqual(value['sourceEventSeq'],i+3)
            self.assertEqual(value['status']['exitCode'],0)
            self.assertTrue(value['status']['cleanupVerified'])
            self.assertTrue(value['status']['sandbox']['enforced'])
            self.assertIn('BEGIN-%d'%i,value['excerpt'])
            self.assertIn('END-%d'%i,value['excerpt'])
        self.assertEqual(project_context(events,'now','system',[],12000,1024),(sent,status,facts))

    def test_incomplete_or_duplicate_tool_batches_are_not_shortened(self):
        for identities in (['one'],['one','one']):
            messages=[{'role':'user','content':'task'}, {'role':'assistant','content':None,'tool_calls':[
                {'id':'one','type':'function','function':{'name':'tool','arguments':'{}'}},
                {'id':'two','type':'function','function':{'name':'tool','arguments':'{}'}}]}]
            messages += [{'role':'tool','tool_call_id':identity,'content':'x'*5000} for identity in identities]
            events=[{'type':'message','data':{'turnId':'now','message':m}} for m in messages]
            with self.assertRaises(ModelError):project_context(events,'now','',[],2048,256)

    def test_non_sandbox_permissions_warning_survives_shortening(self):
        warning='current-user-account; not an OS sandbox'
        messages=[{'role':'user','content':'task'}, {'role':'assistant','content':None,'tool_calls':[
            {'id':'one','type':'function','function':{'name':'tool','arguments':'{}'}}]},
            {'role':'tool','tool_call_id':'one','content':json.dumps({'stdout':'x'*5000,'exitCode':0,'permissions':warning})}]
        events=[{'type':'message','data':{'turnId':'now','message':m}} for m in messages]
        sent,_,_=project_context(events,'now','',[],1024,128)
        self.assertEqual(json.loads(sent[-1]['content'])['status']['permissions'],warning)

    def test_large_schema_rejected_and_busy_reconfiguration_preserves_limits(self):
        class Tool:
            name = 'huge'
            def schema(self):
                return {'type': 'function', 'function': {'name': self.name,
                        'description': 'x' * 2000, 'parameters': {'type': 'object'}}}
        model = Model([])
        loop = AgentLoop(self.journal, model, [Tool()], context_window=1024, max_output_tokens=128)
        self.assertEqual(loop.run('tiny', threading.Event())['error']['kind'], 'context_limit')
        self.assertEqual(model.requests, [])
        loop._running.acquire()
        try:
            with self.assertRaises(Exception) as caught:
                loop.configure_context(4096, 512)
            self.assertEqual(caught.exception.kind, 'session_busy')
            self.assertEqual(loop.context_status()['contextWindow'], 1024)
        finally:
            loop._running.release()

    def test_required_input_and_system_or_schema_over_budget_rejected_before_http(self):
        for text, system in (('x' * 3000, ''), ('small', 'system' * 500)):
            with self.subTest(system=bool(system)):
                model = Model([])
                loop = AgentLoop(self.journal, model, system_prompt=system,
                                 context_window=1024, max_output_tokens=128)
                result = loop.run(text, threading.Event())
                self.assertEqual(result['state'], 'failed')
                self.assertEqual(result['error']['kind'], 'context_limit')
                self.assertEqual(model.requests, [])
        self.assertEqual(self.events('model.usage'), [])

    def test_multiround_active_chain_is_never_summarized_or_reexecuted(self):
        class Tool:
            name = 'echo'
            def __init__(self):
                self.calls = []
            def schema(self):
                return {'type': 'function', 'function': {'name': 'echo'}}
            def execute(self, args, cancel):
                self.calls.append(args)
                return {'value': args['value']}
        def call(identity):
            return {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': identity, 'type': 'function', 'function': {
                    'name': 'echo', 'arguments': '{"value":"KEEP ARGUMENTS"}'}}]}
        for i in range(6):
            self.old_turn('past-%d' % i, 'x' * 300)
        tool = Tool()
        model = Model([call('a'), ModelError('transient', 'retry', True), call('b'), assistant()])
        loop = AgentLoop(self.journal, model, [tool], retry_delay=0,
                         context_window=3072, max_output_tokens=256)
        self.assertEqual(loop.run('current task', threading.Event())['state'], 'completed')
        self.assertEqual(len(tool.calls), 2)
        last = model.requests[-1]
        active = last[last.index({'role': 'user', 'content': 'current task'}):]
        self.assertEqual([m['role'] for m in active], ['user', 'assistant', 'tool', 'assistant', 'tool'])
        self.assertEqual([m['tool_call_id'] for m in active if m['role'] == 'tool'], ['a', 'b'])
        self.assertEqual(len(self.events('model.usage')), 3)

    def test_large_active_arguments_fold_old_completed_batches_without_reexecution(self):
        class Tool:
            name = 'write'
            def __init__(self):
                self.calls = []
            def schema(self):
                return {'type': 'function', 'function': {'name': self.name}}
            def execute(self, args, cancel):
                self.calls.append(args)
                return {'exitCode': 0, 'path': args['path']}
        def call(index):
            return {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': str(index), 'type': 'function', 'function': {
                    'name': 'write', 'arguments': json.dumps({
                        'path': 'part-%d.txt' % index, 'text': 'x' * 900})}}]}
        tool = Tool()
        model = Model([call(i) for i in range(8)] + [assistant()])
        loop = AgentLoop(self.journal, model, [tool], context_window=3072, max_output_tokens=256)
        self.assertEqual(loop.run('Write each part exactly once', threading.Event())['state'], 'completed')
        self.assertEqual([entry['path'] for entry in tool.calls], ['part-%d.txt' % i for i in range(8)])
        messages = model.requests[-1]
        self.assertIn({'role': 'user', 'content': 'Write each part exactly once'}, messages)
        self.assertTrue(any('completed batches summarized' in (m.get('content') or '') for m in messages))
        self.assertEqual(messages[-2], call(7))
        self.assertEqual(messages[-1]['tool_call_id'], '7')
        self.assertEqual(len([m for m in self.journal.messages() if m['role'] == 'tool']), 8)
        status = loop.context_status()
        self.assertGreater(status['compactedToolBatches'], 0)
        self.assertLessEqual(status['estimatedInputTokens'], status['inputBudget'])
        self.assertEqual(status['estimatedInputTokens'], estimate_request_tokens(messages, [tool.schema()]))
        self.assertTrue(self.events('context.compacted')[-1]['compactedBatchSourceSeqs'])

    def test_restart_rebuilds_projection_and_status_and_reconfigures_atomically(self):
        for i in range(5):
            self.old_turn('past-%d' % i, 'x' * 250)
        loop = AgentLoop(self.journal, Model([assistant()]), context_window=2048, max_output_tokens=256)
        loop.run('before restart', threading.Event())
        old_status = loop.context_status()
        self.journal.close()
        self.journal = Journal(Path(self.temp.name), 'context')
        self.addCleanup(self.journal.close)
        model = Model([assistant()])
        loop = AgentLoop(self.journal, model, context_window=2048, max_output_tokens=256)
        self.assertEqual(loop.context_status()['usage'], old_status['usage'])
        loop.run('after restart', threading.Event())
        self.assertLessEqual(loop.context_status()['estimatedInputTokens'], loop.context_status()['inputBudget'])
        loop.configure_context(4096, 512)
        self.assertEqual(loop.context_status()['contextWindow'], 4096)
        with self.assertRaises(ValueError):
            loop.configure_context(1024, 1024)
        self.assertEqual(loop.context_status()['contextWindow'], 4096)

    def test_cancelled_or_failed_response_never_emits_success_usage(self):
        cancel = threading.Event()
        cancel.set()
        loop = AgentLoop(self.journal, Model([]))
        self.assertEqual(loop.run('cancel', cancel)['state'], 'cancelled')
        model = Model([ModelError('model_protocol_error', 'invalid')])
        loop.model = model
        self.assertEqual(loop.run('fail', threading.Event())['state'], 'failed')
        self.assertEqual(self.events('model.usage'), [])

    def test_large_history_has_bounded_deterministic_projection_with_unicode(self):
        events = []
        for i in range(1500):
            turn = 'history-%d' % i
            events.append({'type': 'message', 'data': {'turnId': turn, 'message': {
                'role': 'user', 'content': ('中文\\\"\n%d ' % i) * 40}}})
            events.append({'type': 'message', 'data': {'turnId': turn, 'message': assistant('done')}})
            events.append({'type': 'turn.end', 'data': {'turnId': turn}})
        events.append({'type': 'message', 'data': {'turnId': 'current', 'message': {
            'role': 'user', 'content': 'KEEP CURRENT 中文'}}})
        options = (events, 'current', 'system', [{'description': 'tool schema'}], 2048, 256)
        messages, status, compacted = project_context(*options)
        self.assertEqual(project_context(*options), (messages, status, compacted))
        self.assertEqual(messages[-1]['content'], 'KEEP CURRENT 中文')
        self.assertLessEqual(status['estimatedInputTokens'], status['inputBudget'])
        self.assertEqual(status['estimatedInputTokens'], estimate_request_tokens(messages, options[3]))
        self.assertLessEqual(len(compacted['summary'].encode('utf-8')), 2048)
        self.assertGreater(compacted['removedTurns'], 1400)

    def test_output_cap_records_usage_and_partial_text_without_dispatch_or_retry(self):
        class Tool:
            name = 'fixture'
            calls = []
            def schema(self):
                return {'type': 'function', 'function': {'name': self.name}}
            def execute(self, args, cancel):
                self.calls.append(args)
                return {}
        response = assistant('partial answer', {'promptTokens': 20, 'completionTokens': 128, 'totalTokens': 148})
        response['_finish_reason'] = 'length'
        response['tool_calls'] = [{'id': 'capped', 'type': 'function',
                                   'function': {'name': 'fixture', 'arguments': '{}'}}]
        model, tool = Model([response]), Tool()
        loop = AgentLoop(self.journal, model, [tool])
        result = loop.run('start', threading.Event())
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['error']['kind'], 'model_output_limit')
        self.assertEqual(tool.calls, [])
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(self.events('model.usage')[0]['totalTokens'], 148)
        self.assertIn('partial answer', self.journal.messages()[-1]['content'])
        self.assertIn('truncated', self.journal.messages()[-1]['content'].lower())
        self.assertNotIn('tool_calls', self.journal.messages()[-1])

    def test_small_valid_window_retains_useful_summary_detail_when_it_fits(self):
        self.old_turn('older', 'Preferred filename: quarter-report.docx. ' + 'background ' * 400)
        self.journal.append('message', {'turnId': 'now', 'message': {
            'role': 'user', 'content': 'Use my preferred filename.'}})
        messages, status, facts = project_context(self.journal.events(), 'now', '', [], 1024, 128)
        self.assertIn('quarter-report.docx', facts['summary'])
        self.assertLessEqual(status['estimatedInputTokens'], status['inputBudget'])
        self.assertEqual(messages[-1]['content'], 'Use my preferred filename.')


if __name__ == '__main__':
    unittest.main()
