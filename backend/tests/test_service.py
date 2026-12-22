import tempfile
import threading
import time
import unittest
import os
from pathlib import Path
from unittest.mock import patch

from inner_harness.errors import BackendError
from inner_harness.service import AgentService
from inner_harness.tools import ShellTool


class PausingModel:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def complete(self, messages, tools, cancel):
        self.entered.set()
        while not self.release.wait(.02):
            if cancel.is_set():
                break
        return {"role": "assistant", "content": "回复"}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.model = PausingModel()
        self.workspace = Path(self.temp.name) / 'chosen-workspace'
        self.workspace.mkdir()
        self.service = AgentService({},Path(self.temp.name),model=self.model)
        self.addCleanup(self.service.close)

    def wait_idle(self, session_id):
        for _ in range(100):
            if not self.service.status(session_id)["busy"]:
                return self.service.status(session_id)
            time.sleep(.02)
        self.fail("Session did not stop")

    def test_calibration_shared_by_model_across_sessions_and_service_restarts(self):
        class Provider:
            _scheme, _host, _port = 'http', 'example.test', 80
            _path, model = '/v1/chat/completions', 'model-1'
            def complete(self, messages, tools, cancel):
                from inner_harness.context import estimate_request_tokens
                count = estimate_request_tokens(messages, tools) // 2
                return {'role': 'assistant', 'content': 'ok',
                        '_usage': {'promptTokens': count, 'completionTokens': 1, 'totalTokens': count + 1}}
        self.service.close()
        root = Path(self.temp.name) / 'calibration'
        provider = Provider()
        self.service = AgentService({}, root, model=provider)
        self.addCleanup(self.service.close)
        first = self.service.create_session(workspace=str(self.workspace))['sessionId']
        for _ in range(5):
            self.service.submit(first, 'task')
            self.assertEqual(self.wait_idle(first)['state'], 'completed')
        self.service.close()
        self.service = AgentService({}, root, model=provider)
        self.addCleanup(self.service.close)
        second = self.service.create_session(workspace=str(self.workspace))['sessionId']
        self.service.submit(second, 'new task')
        status = self.wait_idle(second)['context']
        self.assertEqual(status['calibrationSamples'], 5)
        self.assertAlmostEqual(status['calibrationFactor'], .55, places=2)
        self.service.submit(first, 'more')
        self.assertEqual(self.wait_idle(first)['context']['calibrationSamples'], 6)
        provider.model = 'model-2'
        third = self.service.create_session(workspace=str(self.workspace))['sessionId']
        self.service.submit(third, 'different model')
        self.assertEqual(self.wait_idle(third)['context']['calibrationSamples'], 0)

    def test_workspace_file_tools_are_registered_with_execution_and_follow_workspace(self):
        class Executor:
            sandbox_mode = 'workspace-write'
        with patch.object(AgentService, '_inspect_runtime', return_value={}):
            enabled = AgentService({'allow_code_execution': True}, Path(self.temp.name) / 'files',
                                   model=self.model, executor=Executor())
        self.addCleanup(enabled.close)
        session = enabled.create_session(workspace=str(self.workspace))['sessionId']
        names = {'list_dir', 'read_file', 'search_files', 'read_document', 'write_file', 'edit_file'}
        tools = enabled._load(session)['loop'].tools
        self.assertTrue(names <= set(tools))
        other = Path(self.temp.name) / 'other'
        other.mkdir()
        enabled.set_workspace(session, str(other))
        self.assertTrue(all(tools[name].workspace == other.resolve() for name in names))
        disabled = self.service.create_session(workspace=str(self.workspace))['sessionId']
        self.assertTrue(names.isdisjoint(self.service._load(disabled)['loop'].tools))

    def test_skills_are_discoverable_editable_and_explicitly_applied(self):
        class Model:
            def __init__(self):
                self.requests = []
            def complete(self, messages, tools, cancel):
                self.requests.append((messages, tools))
                return {'role': 'assistant', 'content': 'done'}
        model = Model()
        self.service.close()
        root = Path(self.temp.name) / 'skills-session'
        self.service = AgentService({}, root, model=model)
        self.addCleanup(self.service.close)
        builtin = self.service.list_skills()
        self.assertTrue(any(row['name'] == 'office-report' for row in builtin['skills']))
        skill = {'name': 'project-check', 'title': 'Project check',
                 'description': 'Review our project', 'prompt': 'Check requirements: {input}'}
        saved = self.service.save_skill(skill)
        self.assertEqual(saved['source'], 'user')
        self.assertEqual(self.service.read_skill('project-check')['prompt'], skill['prompt'])
        session = self.service.create_session(workspace=str(self.workspace))['sessionId']
        tool = self.service._load(session)['loop'].tools['skill']
        self.assertEqual(tool.execute({'name': 'project-check'}, threading.Event())['skill']['prompt'], skill['prompt'])
        self.service.submit(session, '/project-check details')
        self.assertEqual(self.wait_idle(session)['state'], 'completed')
        self.assertIn('Check requirements: details', model.requests[-1][0][-1]['content'])
        events = self.service.events(session)
        self.assertEqual(next(e['data']['displayText'] for e in events if e['type'] == 'message'
                              and e['data']['message']['role'] == 'user'), '/project-check details')
        self.service.close()
        self.service = AgentService({}, root, model=model)
        self.addCleanup(self.service.close)
        self.assertEqual(self.service.read_skill('project-check')['prompt'], skill['prompt'])
        self.service.delete_skill('project-check')
        self.assertFalse(any(row['name'] == 'project-check' for row in self.service.list_skills()['skills']))
        self.assertTrue(any('Check requirements: details' in e['data']['message'].get('content', '')
                            for e in self.service.events(session) if e['type'] == 'message'))
        for invalid in (dict(skill, name='../outside'), dict(skill, prompt='no placeholder'),
                        dict(skill, name='compact'), dict(skill, name='office-report')):
            with self.assertRaises(BackendError):
                self.service.save_skill(invalid)

    def test_knowledge_persists_across_tasks_but_is_scoped_to_workspace(self):
        first = self.service.create_session(workspace=str(self.workspace))['sessionId']
        second = self.service.create_session(workspace=str(self.workspace))['sessionId']
        other = Path(self.temp.name) / 'other-project'
        other.mkdir()
        third = self.service.create_session(workspace=str(other))['sessionId']
        tools = self.service._load(first)['loop'].tools
        memory = tools['save_memory'].execute({'title': '项目偏好', 'content': '报告统一使用中文'},
                                               threading.Event())['record']
        note = tools['save_note'].execute({'title': '验收记录', 'summary': '设备检查',
                                         'content': '设备 A 测试通过'}, threading.Event())['record']
        second_tools = self.service._load(second)['loop'].tools
        matches = second_tools['recall_memory'].execute({'query': '中文'}, threading.Event())['records']
        self.assertEqual([row['id'] for row in matches], [memory['id']])
        notes = second_tools['query_notes'].execute({'query': '设备'}, threading.Event())['records']
        self.assertEqual(notes[0]['id'], note['id'])
        self.assertNotIn('content', notes[0])
        read = second_tools['read_note'].execute({'id': note['id']}, threading.Event())['record']
        self.assertEqual(read['content'], '设备 A 测试通过')
        self.assertEqual(self.service.list_knowledge(third)['records'], [])
        self.assertIn('error', self.service._load(third)['loop'].tools['read_note'].execute(
            {'id': note['id']}, threading.Event()))
        self.service.close()
        self.service = AgentService({},Path(self.temp.name),model=self.model)
        self.addCleanup(self.service.close)
        records = self.service.list_knowledge(second)['records']
        self.assertEqual({row['id'] for row in records}, {memory['id'], note['id']})
        self.service.delete_knowledge(second, memory['id'])
        self.assertEqual([row['id'] for row in self.service.list_knowledge(first)['records']], [note['id']])

    def test_task_read_only_persists_and_disables_side_effect_tools(self):
        class Executor:
            sandbox_mode = 'workspace-write'
        with patch.object(AgentService, '_inspect_runtime', return_value={}):
            service = AgentService({'allow_code_execution': True, 'allow_shell_execution': True},
                                   Path(self.temp.name) / 'readonly-test', model=self.model, executor=Executor())
        self.addCleanup(service.close)
        first = service.create_session(workspace=str(self.workspace))['sessionId']
        second = service.create_session(workspace=str(self.workspace))['sessionId']
        self.assertEqual(service.set_permission_mode(first, 'readonly')['permissionMode'], 'readonly')
        readonly = service._load(first)['loop'].tools
        self.assertTrue({'list_dir','read_file','search_files','read_document','recall_memory','read_note','skill','update_plan'} <= set(readonly))
        self.assertTrue({'execute_python','write_file','edit_file','save_memory','save_note','forget_memory',
                         ShellTool.name}.isdisjoint(readonly))
        directory = service._load(first)['loop']._tool_directory()
        self.assertEqual(set(directory), {'skill','read_document','recall_memory','query_notes','read_note'})
        self.assertEqual(readonly['read_file'].executor.sandbox_mode, 'read-only')
        self.assertIn('execute_python',service._load(second)['loop'].tools)
        self.assertEqual(service._load(second)['loop'].tools['execute_python'].executor.sandbox_mode, 'workspace-write')
        self.model.release.set()
        self.assertEqual(service.status(first)['permissionMode'], 'readonly')
        service.close()
        with patch.object(AgentService, '_inspect_runtime', return_value={}):
            reopened = AgentService({'allow_code_execution': True}, Path(self.temp.name) / 'readonly-test',
                                    model=self.model, executor=Executor())
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.status(first)['permissionMode'], 'readonly')
        self.assertNotIn('execute_python', reopened._load(first)['loop'].tools)
        reopened.set_permission_mode(first, 'auto')
        self.assertIn('execute_python', reopened._load(first)['loop'].tools)
        with self.assertRaises(BackendError):
            reopened.set_permission_mode(first, 'invalid')

    def test_permission_change_rejected_while_task_is_running(self):
        session = self.service.create_session(workspace=str(self.workspace))['sessionId']
        self.service.submit(session, 'work')
        self.assertTrue(self.model.entered.wait(1))
        try:
            with self.assertRaises(BackendError) as error:
                self.service.set_permission_mode(session, 'readonly')
            self.assertEqual(error.exception.kind, 'session_busy')
        finally:
            self.model.release.set()
        self.wait_idle(session)
        self.service.set_permission_mode(session, 'readonly')
        self.assertEqual(self.service.status(session)['permissionMode'], 'readonly')

    def test_submit_runs_async_and_rejects_same_session_concurrency(self):
        session = self.service.create_session(workspace=str(self.workspace))
        session_id = session["sessionId"]
        turn = self.service.submit(session_id,"开始")
        self.assertTrue(self.model.entered.wait(1))
        self.assertTrue(self.service.status(session_id)["busy"])
        with self.assertRaises(BackendError) as rejected:
            self.service.submit(session_id,"并发")
        self.assertEqual(rejected.exception.status,409)
        self.model.release.set()
        state = self.wait_idle(session_id)
        self.assertEqual(state["state"],"completed")
        end = [e for e in self.service.events(session_id) if e["type"] == "turn.end"][-1]
        self.assertEqual(end["data"]["turnId"],turn["turnId"])

    def test_shell_is_registered_only_when_enabled_with_isolation(self):
        class Executor:
            sandbox_mode = 'workspace-write'

            def execute_shell(self, *args):
                raise AssertionError('Registration must not execute a command')

        executor = Executor()
        common = {'allow_code_execution': True}
        with patch.object(AgentService, '_inspect_runtime', return_value={}):
            enabled = AgentService(dict(common, allow_shell_execution=True),
                                   self.workspace / 'enabled', model=self.model, executor=executor)
            disabled = AgentService(common, self.workspace / 'disabled', model=self.model, executor=executor)
        self.addCleanup(enabled.close)
        self.addCleanup(disabled.close)
        session = enabled.create_session(workspace=str(self.workspace))['sessionId']
        self.assertIn(ShellTool.name, enabled._load(session)['loop'].tools)
        enabled.reconfigure(disabled, lambda: None)
        self.assertNotIn(ShellTool.name, enabled._load(session)['loop'].tools)

    def test_cancel_is_requested_until_worker_stops(self):
        session_id = self.service.create_session(workspace=str(self.workspace))["sessionId"]
        self.service.submit(session_id,"开始")
        self.assertTrue(self.model.entered.wait(1))
        self.assertTrue(self.service.cancel(session_id)["cancelRequested"])
        self.assertEqual(self.wait_idle(session_id)["state"],"cancelled")

    def test_artifact_path_rejects_traversal_and_unknown_session(self):
        session_id = self.service.create_session(workspace=str(self.workspace))["sessionId"]
        with self.assertRaises(BackendError):
            self.service.artifact_path(session_id,"../session.json")
        with self.assertRaises(BackendError):
            self.service.status("../../escape")

    def test_closed_service_does_not_accept_new_sessions(self):
        self.service.close()
        with self.assertRaises(BackendError):
            self.service.create_session()

    def test_events_cursor_and_completed_session_can_reopen(self):
        session_id = self.service.create_session(workspace=str(self.workspace))["sessionId"]
        self.model.release.set()
        submitted = self.service.submit(session_id,"开始")
        self.wait_idle(session_id)
        last = self.service.events(session_id)[-1]["seq"]
        self.assertEqual(self.service.events(session_id,last),[])
        self.service.close()
        reopened = AgentService({},Path(self.temp.name),model=self.model)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.status(session_id)["state"],"completed")
        self.assertEqual(reopened.status(session_id)["turnId"],submitted["turnId"])

    def test_paused_reason_reopens_and_next_user_turn_can_continue(self):
        class Replies:
            def __init__(inner):
                inner.values = ['', '完成']
            def complete(inner,messages,tools,cancel):
                return {'role':'assistant','content':inner.values.pop(0)}
        self.service.model = Replies()
        sid = self.service.create_session(workspace=str(self.workspace))['sessionId']
        self.service.submit(sid,'工作')
        status = self.wait_idle(sid)
        self.assertEqual(status['state'],'paused')
        self.assertEqual(status['stop']['kind'],'empty_response')
        self.service.close()
        self.service = AgentService({'limits':{'max_steps':1,'max_tool_calls':1}},Path(self.temp.name),model=self.model)
        self.addCleanup(self.service.close)
        self.assertEqual(self.service.status(sid)['stop']['kind'],'empty_response')
        self.model.release.set()
        self.service.submit(sid,'继续任务')
        self.assertEqual(self.wait_idle(sid)['state'],'completed')

    def test_repeated_close_releases_journal_after_slow_model_finishes(self):
        class SlowModel:
            def complete(inner, messages, tools, cancel):
                self.model.entered.set()
                self.model.release.wait(2)
                return {"role":"assistant","content":"late"}
        self.service.close()
        self.service = AgentService({},Path(self.temp.name),model=SlowModel())
        self.addCleanup(self.service.close)
        session_id = self.service.create_session(workspace=str(self.workspace))["sessionId"]
        self.service.submit(session_id,"开始")
        self.assertTrue(self.model.entered.wait(1))
        self.service.close(timeout=0)
        self.model.release.set()
        self.service.close(timeout=3)
        reopened = AgentService({},Path(self.temp.name),model=self.model)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.status(session_id)["state"],"cancelled")

    @unittest.skipIf(os.name == "nt", "Creating symlinks may require a host privilege")
    def test_artifact_listing_does_not_follow_external_directory_link(self):
        session_id = self.service.create_session(workspace=str(self.workspace))["sessionId"]
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("private", encoding="utf-8")
        workspace = self.workspace
        (workspace / "external").symlink_to(outside, target_is_directory=True)
        self.assertEqual(self.service.status(session_id)["artifacts"], [])
