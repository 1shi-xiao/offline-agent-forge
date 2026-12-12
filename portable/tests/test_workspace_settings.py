"""Authenticated settings and workspace integration, using synthetic keys only."""
import http.client
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('settings_app', Path(__file__).resolve().parents[1] / 'app.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class WorkstationSettingsTests(unittest.TestCase):
    def test_http_cannot_create_a_task_without_an_explicit_working_folder(self):
        self.assertEqual(self.request('POST', '/v1/settings', self.settings)[0], 200)
        before = set(self.host.root.iterdir())
        for payload in ({}, {'workspace': None}, {'workspace': ''}):
            code, result = self.request('POST', '/v1/sessions', payload)
            self.assertIn(code, (400, 409))
            self.assertIn(result['error']['kind'], ('workspace_required', 'invalid_workspace'))
        self.assertEqual(set(self.host.root.iterdir()), before)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.host = app.FirstRunHost(self.data, Path(sys.executable))
        self.server = app.make_app_server(self.host, 'fixture-token', self.host.settings, self.data)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.settings = {'base_url': 'http://127.0.0.1:1/v1', 'model_id': 'first',
                         'api_key': 'synthetic-private', 'allow_code_execution': False, 'stream': True}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.host.close()
        self.temp.cleanup()

    def request(self, method, path, body=None, token='fixture-token'):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        connection.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        status, result = response.status, json.loads(response.read())
        connection.close()
        return status, result

    def test_settings_can_be_changed_without_restart_or_history_loss(self):
        self.assertEqual(self.request('POST', '/v1/settings', self.settings)[0], 200)
        sid = self.host.create_session(workspace=str(self.data.resolve()))['sessionId']
        changed = dict(self.settings, model_id='second', api_key='', stream=False)
        self.assertEqual(self.request('POST', '/v1/settings', changed)[0], 200)
        info = self.request('GET', '/v1/app')[1]
        self.assertEqual(info['model']['id'], 'second')
        self.assertTrue(info['model']['hasKey'])
        self.assertFalse(info['model']['stream'])
        self.assertNotIn('synthetic-private', json.dumps(info))
        self.assertEqual(app.load_settings(self.data)[1], 'synthetic-private')
        self.assertEqual(self.host.status(sid)['state'], 'idle')
        self.assertEqual(self.request('POST', '/v1/settings', dict(changed, clear_api_key=True))[0], 200)
        self.assertEqual(app.load_settings(self.data)[1], '')

    def test_busy_task_prevents_changes_without_touching_disk(self):
        self.request('POST', '/v1/settings', self.settings)
        sid = self.host.create_session(workspace=str(self.data.resolve()))['sessionId']
        item = self.host._service._sessions[sid]
        item['busy'] = True
        try:
            code, _ = self.request('POST', '/v1/settings', dict(self.settings, model_id='wrong'))
            self.assertEqual(code, 409)
            self.assertEqual(app.load_settings(self.data)[0]['model_id'], 'first')
        finally:
            item['busy'] = False

    def test_failed_config_commit_keeps_old_key_and_model_together(self):
        self.assertEqual(self.request('POST', '/v1/settings', self.settings)[0], 200)
        original = app.atomic_private_write
        def fail_config(path, content):
            if Path(path).name == 'config.json':
                raise OSError('synthetic occupied config file')
            return original(path, content)
        for key, clear in [('synthetic-replacement', False), ('', True)]:
            with mock.patch.object(app, 'atomic_private_write', side_effect=fail_config):
                code, _ = self.request('POST', '/v1/settings', dict(self.settings, model_id='new-endpoint', api_key=key, clear_api_key=clear))
            self.assertEqual(code, 500)
            settings, saved_key = app.load_settings(self.data)
            self.assertEqual(settings['model_id'], 'first')
            self.assertEqual(saved_key, 'synthetic-private')
            self.assertEqual(self.host.settings['model_id'], 'first')

    def test_folder_picker_requires_auth_and_cancel_does_not_change_default(self):
        with mock.patch.object(app, 'choose_folder', return_value=None) as picker:
            self.assertEqual(self.request('POST', '/v1/workspace/pick', {}, token=None)[0], 401)
            picker.assert_not_called()
            code, result = self.request('POST', '/v1/workspace/pick', {})
            self.assertEqual(code, 200)
            self.assertTrue(result['cancelled'])
        self.assertFalse((self.data / 'workspace.json').exists())

    def test_external_folder_api_and_persisted_default(self):
        self.request('POST', '/v1/settings', self.settings)
        folder = self.data / '工作文件'
        folder.mkdir()
        code, result = self.request('POST', '/v1/workspace', {'workspace': str(folder.resolve())})
        self.assertEqual(code, 200)
        self.assertEqual(result['workspace'], str(folder.resolve()))
        code, session = self.request('POST', '/v1/sessions', {'workspace': result['workspace']})
        self.assertEqual(code, 201)
        status = self.request('GET', '/v1/sessions/' + session['sessionId'])[1]
        self.assertEqual(status['workspace'], str(folder.resolve()))
        self.assertEqual(self.request('GET', '/v1/app')[1]['defaultWorkspace'], str(folder.resolve()))
        self.assertTrue(self.request('GET', '/v1/app')[1]['defaultWorkspaceReady'])
        folder.rmdir()
        self.assertFalse(self.request('GET', '/v1/app')[1]['defaultWorkspaceReady'])


if __name__ == '__main__':
    unittest.main(verbosity=2)

