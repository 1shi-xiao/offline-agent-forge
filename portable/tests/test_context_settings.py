"""Settings integration for bounded model contexts, with synthetic credentials."""
import http.client
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

spec = importlib.util.spec_from_file_location('context_settings_app', Path(__file__).resolve().parents[1] / 'app.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class ContextSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.host = app.FirstRunHost(self.data, Path(sys.executable))
        self.server = app.make_app_server(self.host, 'synthetic-token', self.host.settings, self.data)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.settings = {'base_url': 'http://127.0.0.1:1/v1', 'model_id': 'synthetic-model',
                         'api_key': 'synthetic-key', 'allow_code_execution': False, 'stream': True,
                         'context_window': 16384, 'max_output_tokens': 2048}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.host.close()
        self.temp.cleanup()

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None,
                               {'Authorization': 'Bearer synthetic-token', 'Content-Type': 'application/json'})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_context_and_output_limits_are_saved_exposed_and_applied_to_sessions(self):
        self.assertEqual(self.request('POST', '/v1/settings', self.settings)[0], 200)
        saved, key = app.load_settings(self.data)
        self.assertEqual((saved['context_window'], saved['max_output_tokens']), (16384, 2048))
        self.assertEqual(key, 'synthetic-key')
        info = self.request('GET', '/v1/app')[1]
        self.assertEqual(info['model']['context_window'], 16384)
        self.assertEqual(info['model']['max_output_tokens'], 2048)
        self.assertNotIn('synthetic-key', json.dumps(info))
        sid = self.host.create_session(workspace=str(self.data))['sessionId']
        state = self.host.status(sid)
        self.assertEqual(state['context']['contextWindow'], 16384)
        self.assertLess(state['context']['inputBudget'], 16384 - 2048)
        changed = dict(self.settings, api_key='', context_window=8192, max_output_tokens=1024)
        self.assertEqual(self.request('POST', '/v1/settings', changed)[0], 200)
        self.assertEqual(self.host.status(sid)['context']['contextWindow'], 8192)
        self.assertEqual(app.load_settings(self.data)[1], 'synthetic-key')

    def test_old_configuration_gets_default_limits_without_losing_key(self):
        app.save_settings(self.data, 'http://127.0.0.1:1/v1', 'legacy', 'synthetic-key', False)
        path = self.data / 'config.json'
        old = json.loads(path.read_text(encoding='utf-8'))
        old.pop('context_window', None)
        old.pop('max_output_tokens', None)
        old.pop('lazy_tool_schemas', None)
        path.write_text(json.dumps(old), encoding='utf-8')
        settings, key = app.load_settings(self.data)
        self.assertEqual((settings['context_window'], settings['max_output_tokens']), (32768, 4096))
        self.assertIs(settings['lazy_tool_schemas'], True)
        self.assertEqual(key, 'synthetic-key')

    def test_lazy_schema_setting_is_persisted_and_reconfigures_existing_sessions(self):
        self.assertEqual(self.request('POST', '/v1/settings', self.settings)[0], 200)
        sid = self.host.create_session(workspace=str(self.data))['sessionId']
        loop = self.host._service._sessions[sid]['loop']
        self.assertTrue(loop.lazy_tool_schemas)
        changed = dict(self.settings, lazy_tool_schemas=False)
        self.assertEqual(self.request('POST', '/v1/settings', changed)[0], 200)
        self.assertIs(app.load_settings(self.data)[0]['lazy_tool_schemas'], False)
        self.assertIs(self.request('GET', '/v1/app')[1]['model']['lazy_tool_schemas'], False)
        self.assertFalse(loop.lazy_tool_schemas)
        self.assertEqual(self.request('POST', '/v1/settings', dict(changed, lazy_tool_schemas='false'))[0], 400)
        self.assertFalse(loop.lazy_tool_schemas)

    def test_desktop_has_no_step_tool_or_total_usage_budgets(self):
        self.assertEqual(self.request('POST','/v1/settings',self.settings)[0],200)
        limits = self.host._service.config['limits']
        for field in ('max_steps','max_tool_calls','max_turn_tokens','max_turn_seconds'):
            self.assertNotIn(field,limits)
        self.assertIn('tool_timeout',limits)
        self.assertIn('output_limit',limits)

    def test_invalid_limits_do_not_replace_the_saved_model_or_credential(self):
        self.assertEqual(self.request('POST', '/v1/settings', self.settings)[0], 200)
        before = (self.data / 'config.json').read_bytes()
        for window, output in ((True, 1024), (1023, 128), (2097153, 1024),
                               ('32768', 1024), (32768, False), (32768, 127),
                               (131072, 65537), (2048, 2048), (1024, 900)):
            with self.subTest(window=window, output=output):
                body = dict(self.settings, model_id='must-not-save', api_key='replacement',
                            context_window=window, max_output_tokens=output)
                self.assertEqual(self.request('POST', '/v1/settings', body)[0], 400)
                self.assertEqual((self.data / 'config.json').read_bytes(), before)
                self.assertEqual(app.load_settings(self.data)[1], 'synthetic-key')

    def test_busy_session_rejects_context_change_without_changing_live_budget(self):
        self.assertEqual(self.request('POST', '/v1/settings', self.settings)[0], 200)
        sid = self.host.create_session(workspace=str(self.data))['sessionId']
        item = self.host._service._sessions[sid]
        item['busy'] = True
        try:
            changed = dict(self.settings, context_window=8192, max_output_tokens=1024)
            self.assertEqual(self.request('POST', '/v1/settings', changed)[0], 409)
            self.assertEqual(self.host.status(sid)['context']['contextWindow'], 16384)
        finally:
            item['busy'] = False


if __name__ == '__main__':
    unittest.main()
