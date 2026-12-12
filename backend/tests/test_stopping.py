"""Stopping follows actual events, not total-call budgets."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest

from inner_harness.journal import Journal
from inner_harness.loop import AgentLoop


def call(identifier,value=1):
    return {'role':'assistant','content':None,'tool_calls':[{'id':identifier,'type':'function',
        'function':{'name':'work','arguments':json.dumps({'value':value})}}]}


class Model:
    def __init__(self,replies):
        self.replies = list(replies)
        self.requests = []
    def complete(self,messages,tools,cancel):
        self.requests.append(copy.deepcopy(messages))
        return copy.deepcopy(self.replies.pop(0))


class Tool:
    name = 'work'
    def __init__(self,result=None):
        self.calls = []
        self.result = {'exitCode':0} if result is None else result
    def schema(self):
        return {'type':'function','function':{'name':self.name,'parameters':{'type':'object'}}}
    def execute(self,args,cancel):
        self.calls.append(copy.deepcopy(args))
        return copy.deepcopy(self.result)


class StoppingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.journal = Journal(Path(self.temp.name),'stop')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.journal.close)

    def test_default_continues_past_old_step_and_tool_limits(self):
        replies = [call('c'+str(i),i) for i in range(20)] + [{'role':'assistant','content':'最终总结'}]
        model,tool = Model(replies),Tool()
        result = AgentLoop(self.journal,model,[tool]).run('长任务',threading.Event())
        self.assertEqual(result['state'],'completed')
        self.assertEqual(len(tool.calls),20)
        self.assertEqual(len(model.requests),21)
        self.assertEqual(self.journal.messages()[-1]['content'],'最终总结')
        self.assertEqual(result['stop']['kind'],'model_complete')

    def test_identical_calls_only_remind_at_three_five_eight(self):
        for result in ({'exitCode':0},{'exitCode':1,'errorKind':'code_error','stderr':'same error'}):
            with self.subTest(result=result):
                model = Model([call('repeat'+str(i)) for i in range(10)] + [{'role':'assistant','content':'完成'}])
                tool = Tool(result)
                loop = AgentLoop(self.journal,model,[tool])
                self.assertEqual(loop.run('重复操作',threading.Event())['state'],'completed')
                self.assertEqual(len(tool.calls),10)
                reminders = [e['data'] for e in self.journal.events() if e['type']=='agent.reminder'][-3:]
                self.assertEqual([e['count'] for e in reminders],[3,5,8])
                self.assertTrue(any('[工作台运行提醒]' in str(m.get('content','')) for m in model.requests[3]))
                self.assertFalse(any('arguments' in e for e in reminders))

    def test_changed_arguments_reset_repeat_chain_and_new_user_turn_resets_it(self):
        replies = [call('a1'),call('a2'),call('b',2),call('a3'),call('a4'),{'role':'assistant','content':'完成'},
                   call('next1'),call('next2'),{'role':'assistant','content':'下一轮完成'}]
        model,tool = Model(replies),Tool()
        loop = AgentLoop(self.journal,model,[tool])
        self.assertEqual(loop.run('第一轮',threading.Event())['state'],'completed')
        self.assertEqual(loop.run('下一轮',threading.Event())['state'],'completed')
        self.assertFalse(any(e['type']=='agent.reminder' for e in self.journal.events()))

    def test_empty_response_pauses_with_local_notice_and_continues_without_replay(self):
        model = Model([call('one'),{'role':'assistant','content':'','reasoning_content':'private reasoning'},
                       {'role':'assistant','content':'文件已完成'}])
        tool = Tool()
        loop = AgentLoop(self.journal,model,[tool])
        result = loop.run('工作',threading.Event())
        self.assertEqual(result['state'],'paused')
        self.assertEqual(result['stop']['kind'],'empty_response')
        notice = [e for e in self.journal.events() if e['type']=='turn.notice'][-1]
        self.assertIn('没有返回正文',notice['data']['message'])
        self.assertNotIn('private reasoning',notice['data']['message'])
        self.assertEqual(len(tool.calls),1)
        self.assertEqual(loop.run('继续任务',threading.Event())['state'],'completed')
        self.assertEqual(len(tool.calls),1)

    def test_user_cancel_records_reason_and_all_remaining_tool_ids(self):
        cancel = threading.Event()
        tool = Tool()
        def execute(args,signal):
            tool.calls.append(args)
            cancel.set()
            return {'exitCode':0}
        tool.execute = execute
        reply = call('one')
        reply['tool_calls'].append(call('two')['tool_calls'][0])
        model = Model([reply])
        result = AgentLoop(self.journal,model,[tool]).run('工作',cancel)
        self.assertEqual(result['state'],'cancelled')
        self.assertEqual(result['stop']['kind'],'user_cancel')
        self.assertEqual(len(tool.calls),1)
        outcomes = [m for m in self.journal.messages() if m['role']=='tool']
        self.assertEqual([m['tool_call_id'] for m in outcomes],['one','two'])
        self.assertEqual(json.loads(outcomes[1]['content'])['error']['kind'],'cancelled_before_dispatch')
        self.assertTrue(any(e['type']=='turn.notice' for e in self.journal.events()))

    def test_canonical_argument_order_repeats_but_full_argument_changes_do_not(self):
        from inner_harness.stopping import RepeatReminder
        guard = RepeatReminder()
        for count in (1,2,3):
            message = guard.observe('work','{"b":2,"a":1}' if count%2 else '{"a":1,"b":2}')
        self.assertEqual(message['count'],3)
        self.assertIsNone(guard.observe('work','{"a":1,"b":3}'))
        self.assertIsNone(guard.observe('other','{"a":1,"b":3}'))


if __name__ == '__main__':
    unittest.main()
