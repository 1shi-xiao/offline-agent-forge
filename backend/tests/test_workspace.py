import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

from inner_harness.service import AgentService
from inner_harness.errors import BackendError


class FileModel:
    def __init__(self):
        self.messages = []

    def complete(self, messages, tools, cancel):
        self.messages = messages
        if messages[-1]['role'] == 'tool':
            return {'role': 'assistant', 'content': 'done'}
        return {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 'file1', 'type': 'function', 'function': {'name': 'execute_python',
            'arguments': json.dumps({'code': "from pathlib import Path\np=Path('材料.txt').read_text(encoding='utf-8')\nPath('结果.txt').write_text(p+'完成',encoding='utf-8')"})}}]}


class WorkspaceTests(unittest.TestCase):
    def test_missing_workspace_is_rejected_before_creating_any_session(self):
        before = set(self.service.root.iterdir())
        with self.assertRaises(BackendError) as failure:
            self.service.create_session()
        self.assertEqual(failure.exception.kind, 'workspace_required')
        self.assertEqual(set(self.service.root.iterdir()), before)

    def test_submit_rejects_a_workspace_changed_since_the_ui_loaded(self):
        sid = self.service.create_session(workspace=str(self.folder))['sessionId']
        other = self.root / '其他目录'
        other.mkdir()
        self.service.set_workspace(sid, str(other))
        with self.assertRaises(BackendError) as failure:
            self.service.submit(sid, 'must not run in a different folder', workspace=str(self.folder))
        self.assertEqual(failure.exception.kind, 'workspace_changed')
        self.assertEqual(self.service.events(sid), [])

    def test_legacy_session_can_be_viewed_but_requires_explicit_path_before_submit(self):
        sid = self.service.create_session(workspace=str(self.folder))['sessionId']
        self.service.close()
        metadata_path = self.service.root / sid / 'session.json'
        metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
        del metadata['workspace']
        metadata_path.write_text(json.dumps(metadata), encoding='utf-8')
        self.service = AgentService(self.config, self.root / 'data/sessions', model=FileModel())
        status = self.service.status(sid)
        self.assertFalse(status['workspaceSelected'])
        self.assertFalse(status['workspaceReady'])
        self.assertFalse((self.service.root / sid / 'workspace').exists())
        with self.assertRaises(BackendError) as failure:
            self.service.submit(sid, 'must not start')
        self.assertEqual(failure.exception.kind, 'workspace_required')
        self.assertEqual(self.service.events(sid), [])
        self.service.set_workspace(sid, str(self.folder))
        self.assertTrue(self.service.status(sid)['workspaceReady'])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.folder = self.root / '项目 甲'
        self.folder.mkdir()
        self.config = {'allow_code_execution': True, 'python': {'executable': sys.executable, 'modules': []}}
        self.service = AgentService(self.config, self.root / 'data/sessions', model=FileModel())

    def tearDown(self):
        self.service.close()
        self.temp.cleanup()

    def test_external_folder_is_real_cwd_and_survives_reopen(self):
        (self.folder / '材料.txt').write_text('中文', encoding='utf-8')
        sid = self.service.create_session(workspace=str(self.folder))['sessionId']
        self.service.submit(sid, 'work')
        deadline = time.monotonic() + 8
        while self.service.status(sid)['busy'] and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(self.service.status(sid)['state'], 'completed')
        self.assertEqual((self.folder / '结果.txt').read_text(encoding='utf-8'), '中文完成')
        self.assertEqual(self.service.status(sid)['workspace'], str(self.folder))
        self.assertFalse((self.service.root / sid / 'workspace').exists())
        self.assertIn(str(self.folder), self.service.model.messages[0]['content'])
        self.service.close()
        self.service = AgentService(self.config, self.root / 'data/sessions', model=FileModel())
        self.assertEqual(self.service.status(sid)['workspace'], str(self.folder))
        self.assertEqual(self.service.artifact_path(sid, '结果.txt'), self.folder / '结果.txt')

    def test_invalid_paths_are_rejected_and_never_fall_back(self):
        for invalid in ('relative/path', str(self.root / 'missing'), ''):
            with self.assertRaises(BackendError):
                self.service.create_session(workspace=invalid)
        sid = self.service.create_session(workspace=str(self.folder))['sessionId']
        self.folder.rmdir()
        with self.assertRaises(BackendError) as error:
            self.service.submit(sid, 'work')
        self.assertEqual(error.exception.kind, 'workspace_unavailable')
        self.assertFalse(self.folder.exists())
        self.assertFalse((self.service.root / sid / 'workspace').exists())

    def test_idle_workspace_change_preserves_old_files_and_history(self):
        sid = self.service.create_session(workspace=str(self.folder))['sessionId']
        (self.folder / '旧.txt').write_text('old', encoding='utf-8')
        other = self.root / '项目乙'
        other.mkdir()
        self.service.set_workspace(sid, str(other))
        self.assertEqual(self.service.status(sid)['workspace'], str(other))
        self.assertTrue((self.folder / '旧.txt').exists())
        self.assertNotIn('旧.txt', [a['path'] for a in self.service.status(sid)['artifacts']])

