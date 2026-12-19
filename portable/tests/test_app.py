import http.client
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import sys
import threading
import time
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
spec = importlib.util.spec_from_file_location('portable_app', APP / 'app.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class SettingsTests(unittest.TestCase):
    def test_aborted_response_never_sends_a_second_error(self):
        for path in ('/health', '/v1/settings'):
            handler = object.__new__(app.AppHandler)
            handler.path = path
            handler.command = 'GET' if path == '/health' else 'POST'
            handler._authenticate = mock.Mock()
            handler.server = mock.MagicMock()
            handler.server.service = mock.Mock(spec=app.FirstRunHost)
            handler._body = mock.Mock(return_value={})
            handler._json = mock.Mock(side_effect=ConnectionAbortedError())
            handler._error = mock.Mock()
            handler._dispatch()
            handler._json.assert_called_once()
            handler._error.assert_not_called()


    def test_first_setup_separates_credential_and_has_no_default_external_service(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            app.save_settings(data, 'http://model.intra:8000/v1', 'local-qwen', 'synthetic-key', True)
            config = json.loads((data / 'config.json').read_text(encoding='utf-8'))
            self.assertNotIn('synthetic-key', json.dumps(config))
            self.assertNotIn('api_key', config)
            loaded, key = app.load_settings(data)
            self.assertEqual(key, 'synthetic-key')
            self.assertEqual(loaded['base_url'], 'http://model.intra:8000/v1')
            self.assertTrue(loaded['allow_code_execution'])
            self.assertFalse(loaded['allow_shell_execution'])

    def test_independent_shell_setting_is_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            app.save_settings(data, 'http://model.intra/v1', 'local-qwen', '', True, allow_shell=True)
            self.assertTrue(app.load_settings(data)[0]['allow_shell_execution'])

    def test_invalid_url_and_nonboolean_execution_are_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            for url in ('http://name:password@model.intra', 'http://model.intra?key=secret', 'bad'):
                with self.assertRaises(ValueError):
                    app.save_settings(data, url, 'qwen', '', True)
            with self.assertRaises(ValueError):
                app.save_settings(data, 'http://model.intra', 'qwen', '', 'true')
            self.assertFalse((data / 'config.json').exists())

    def test_blank_key_removes_previous_key_and_false_execution_stays_false(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            app.save_settings(data, 'http://model.intra', 'qwen', 'old-synthetic', True)
            app.save_settings(data, 'http://model.intra', 'qwen', '', False)
            config, key = app.load_settings(data)
            self.assertEqual(key, '')
            self.assertFalse(config['allow_code_execution'])
            self.assertFalse((data / '.private/model-key.txt').exists())

    def test_corrupt_or_oversized_config_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            data.mkdir(exist_ok=True)
            for content in ('{}', 'broken', ' ' * 65537):
                (data / 'config.json').write_text(content, encoding='utf-8')
                with self.assertRaises(ValueError):
                    app.load_settings(data)


class StaticBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ui = Path(self.temp.name) / 'ui'
        self.ui.mkdir()
        (self.ui / 'index.html').write_text('<html>real UI</html>', encoding='utf-8')
        (self.ui / 'app.js').write_text('/* local */', encoding='utf-8')
        (self.ui / 'markdown.js').write_text('/* local markdown */', encoding='utf-8')
        (self.ui / 'styles.css').write_text('body{}', encoding='utf-8')
        config = {'allow_code_execution': False, 'model': {'base_url': 'http://127.0.0.1:1', 'id': 'not-contacted'}}
        self.service = app.AgentService(config, Path(self.temp.name) / 'sessions')
        self.server = app.make_app_server(self.service, 'fixture-local-token',
                                          {'base_url': 'http://model.intra', 'model_id': 'qwen'},
                                          Path(self.temp.name), self.ui)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.service.close()
        self.temp.cleanup()

    def request(self, path, token=None, host=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        headers = {}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if host:
            headers['Host'] = host
        conn.request('GET', path, headers=headers)
        r = conn.getresponse()
        result = r.status, dict(r.getheaders()), r.read()
        conn.close()
        return result

    def test_only_fixed_public_ui_routes_and_no_cache(self):
        for path in ('/', '/ui/index.html', '/ui/app.js', '/ui/markdown.js', '/ui/styles.css'):
            status, headers, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn('no-store', headers['Cache-Control'])
            self.assertIn("default-src 'self'", headers['Content-Security-Policy'])
        for path in ('/data/.private/model-key.txt', '/ui/../app.py', '/ui/%2e%2e/app.py', '/ui/index.html?key=x'):
            self.assertEqual(self.request(path)[0], 401)

    def test_public_ui_still_rejects_foreign_host(self):
        self.assertEqual(self.request('/', host='evil.example')[0], 403)

    def test_app_metadata_and_all_original_api_routes_require_bearer(self):
        self.assertEqual(self.request('/v1/app')[0], 401)
        self.assertEqual(self.request('/health')[0], 401)
        status, _, body = self.request('/v1/app', 'fixture-local-token')
        self.assertEqual(status, 200)
        info = json.loads(body)
        self.assertEqual(info['model']['id'], 'qwen')
        self.assertFalse(info['allowCode'])
        self.assertNotIn('api_key', info['model'])
        self.assertEqual(self.request('/health', 'fixture-local-token')[0], 200)

    def test_persisted_session_is_reopenable_in_metadata(self):
        session = self.service.create_session(workspace=str(Path(self.temp.name).resolve()))
        _, _, body = self.request('/v1/app', 'fixture-local-token')
        self.assertIn(session['sessionId'], [s['sessionId'] for s in json.loads(body)['sessions']])

    def test_app_catalog_returns_fifty_active_summaries_and_continuation(self):
        ids = [self.service.create_session(workspace=str(Path(self.temp.name).resolve()))['sessionId'] for _ in range(52)]
        self.service.update_metadata(ids[0], {'title': 'Pinned task', 'pinned': True})
        self.service.update_metadata(ids[1], {'archived': True})
        _, _, body = self.request('/v1/app', 'fixture-local-token')
        payload = json.loads(body)
        self.assertEqual((len(payload['sessions']), payload['sessionsTotal'], payload['sessionsNextOffset']), (50, 51, 50))
        self.assertEqual(payload['sessions'][0]['title'], 'Pinned task')
        self.assertTrue(payload['sessions'][0]['pinned'])
        self.assertNotIn(ids[1], [row['sessionId'] for row in payload['sessions']])

    def exit_request(self, body='{}', token='fixture-local-token', method='POST', origin=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        headers = {'Content-Type':'application/json'}
        if token:
            headers['Authorization'] = 'Bearer '+token
        if origin:
            headers['Origin'] = origin
        conn.request(method, '/v1/app/exit', body=body, headers=headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_exit_requires_authenticated_post_empty_object_and_same_origin(self):
        self.assertEqual(self.exit_request(token=None)[0], 401)
        self.assertEqual(self.exit_request(token='wrong')[0], 401)
        self.assertEqual(self.exit_request(method='GET')[0], 405)
        self.assertEqual(self.exit_request(origin='http://foreign.example')[0], 403)
        for body in ('', 'null', '[]', '{"cancel":true}', 'false'):
            self.assertEqual(self.exit_request(body=body)[0], 400)
        self.assertEqual(self.request('/v1/app', 'fixture-local-token')[0], 200)

    def test_exit_delivers_full_response_before_http_loop_stops(self):
        self.assertEqual(self.exit_request(), (200, {'stopping':True}))
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive(), 'Exit must stop the HTTP loop')


class LiveAppTests(unittest.TestCase):
    def test_real_workstation_boundary_preserves_two_turns_and_download(self):
        from demo import ProtocolFixture, _request
        fixture = ProtocolFixture(word=False)
        fixture.start()
        service = server = thread = None
        try:
            with tempfile.TemporaryDirectory() as directory:
                data = Path(directory)
                config = {'allow_code_execution': True,
                          'python': {'executable': sys.executable, 'modules': []}}
                model = app.OpenAICompatibleModel('http://127.0.0.1:%d/v1' % fixture.server.server_port,
                                                  'deterministic-protocol-fixture', api_key='', timeout=5)
                service = app.AgentService(config, data / 'sessions', model=model)
                settings = {'base_url': 'http://127.0.0.1:%d/v1' % fixture.server.server_port,
                            'model_id': 'deterministic-protocol-fixture'}
                server = app.make_app_server(service, 'workstation-fixture-token', settings, data)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                def request(method, path, body=None):
                    return json.loads(_request(server.server_port, 'workstation-fixture-token', method, path, body))
                workspace = data / 'chosen-workspace'
                workspace.mkdir()
                session = request('POST', '/v1/sessions', {'workspace': str(workspace.resolve())})
                route = '/v1/sessions/' + session['sessionId']
                for text in ('创建中文文本', '修改已有文本'):
                    request('POST', route + '/messages', {'text': text})
                    deadline = time.monotonic() + 20
                    while request('GET', route)['busy']:
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.05)
                    self.assertEqual(request('GET', route)['state'], 'completed')
                info = request('GET', '/v1/app')
                self.assertTrue(info['allowCode'])
                self.assertIn(session['sessionId'], [s['sessionId'] for s in info['sessions']])
                downloaded = _request(server.server_port, 'workstation-fixture-token',
                                      'GET', route + '/artifacts/report.txt')
                self.assertEqual(downloaded, '第一轮中文\n第二轮修改\n'.encode('utf-8'))
                self.assertFalse(fixture.errors)
                self.assertEqual(len(fixture.requests), 4)
                # Close resources before temporary-file cleanup on Windows.
                server.shutdown()
                server.server_close()
                thread.join()
                service.close()
                server = service = thread = None
        finally:
            if server:
                server.shutdown()
                server.server_close()
            if thread:
                thread.join()
            if service:
                service.close()
            fixture.close()


class FirstLaunchTests(unittest.TestCase):
    def test_preconfiguration_catalog_is_empty_and_still_validates_query(self):
        with tempfile.TemporaryDirectory() as directory:
            host = app.FirstRunHost(Path(directory), Path(sys.executable))
            try:
                self.assertEqual(host.list_sessions(), {'sessions': [], 'total': 0, 'nextOffset': None, 'warnings': []})
                with self.assertRaises(app.BackendError) as failure:
                    host.list_sessions(limit=0)
                self.assertEqual(failure.exception.status, 400)
            finally:
                host.close()

    def test_close_waits_for_inflight_setup_and_prevents_configuration_after_close(self):
        with tempfile.TemporaryDirectory() as directory:
            host = app.FirstRunHost(Path(directory), Path(sys.executable))
            entered, release = threading.Event(), threading.Event()
            fake_service = mock.Mock()
            failures = []
            payload = {'base_url':'http://model.intra','model_id':'qwen','api_key':'','allow_code_execution':False}
            def factory(settings, key, data, runtime):
                entered.set()
                if not release.wait(3):
                    raise RuntimeError('Test barrier deadline')
                return fake_service, settings
            def setup():
                try:
                    host.configure_once(payload)
                except Exception as error:
                    failures.append(error)
            with mock.patch.object(app, 'service_from_settings', side_effect=factory):
                worker = threading.Thread(target=setup)
                closer = threading.Thread(target=host.close)
                worker.start()
                try:
                    self.assertTrue(entered.wait(1))
                    closer.start()
                    time.sleep(.05)
                    self.assertTrue(closer.is_alive(), 'Close must not release application ownership before setup finishes')
                finally:
                    release.set()
                    worker.join(3)
                    if closer.ident:
                        closer.join(3)
            self.assertFalse(failures)
            fake_service.close.assert_called_once()
            with self.assertRaises(app.BackendError) as failure:
                host.configure_once(payload)
            self.assertEqual(failure.exception.kind, 'service_closed')
            host.close()
            fake_service.close.assert_called_once()

    def test_serve_command_does_not_wait_for_console_input_on_empty_install(self):
        with tempfile.TemporaryDirectory() as directory:
            server = mock.Mock(server_port=18765)
            server.serve_forever.side_effect = KeyboardInterrupt()
            with mock.patch.object(app, 'configure', side_effect=AssertionError('First launch must not wait on console')):
                with mock.patch.object(app, 'make_app_server', return_value=server), mock.patch.object(app, 'open_workbench', return_value=True) as opener:
                    self.assertEqual(app.main(['serve','--data',directory,'--runtime',sys.executable,'--port','0']), 0)
            self.assertTrue(opener.call_args[0][0].startswith('http://127.0.0.1:18765/#token='))
            self.assertFalse((Path(directory) / 'config.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows installed Firefox discovery')
    def test_installed_firefox_is_selected_without_exposing_local_token_to_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            firefox = Path(directory) / 'Mozilla Firefox/firefox.exe'
            firefox.parent.mkdir()
            firefox.write_bytes(b'fake-executable-not-run')
            with mock.patch.dict(app.os.environ, {'ProgramW6432':directory,'ProgramFiles':directory}):
                with mock.patch.object(app.subprocess, 'Popen') as launched, mock.patch.object(app.webbrowser, 'open', side_effect=AssertionError('Do not open IE8 when Firefox exists')):
                    self.assertTrue(app.open_workbench('http://127.0.0.1:8765/#token=synthetic'))
            self.assertEqual(launched.call_args[0][0], [str(firefox),'-new-window','http://127.0.0.1:8765/#token=synthetic'])

    @unittest.skipIf(os.name == 'nt', 'Linux system browser discovery')
    def test_linux_opens_the_system_browser_without_a_windows_executable(self):
        address='http://127.0.0.1:8765/#token=synthetic'
        with mock.patch.object(app.webbrowser,'open',return_value=True) as opener, mock.patch.object(app.subprocess,'Popen') as windows:
            self.assertTrue(app.open_workbench(address))
        opener.assert_called_once_with(address,new=2)
        windows.assert_not_called()

    def test_empty_install_binds_real_http_before_model_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            host = app.FirstRunHost(data, Path(sys.executable))
            self.assertFalse(host.configured)
            self.assertFalse((data / 'config.json').exists())
            with self.assertRaises(app.BackendError) as failure:
                host.create_session()
            self.assertEqual(failure.exception.kind, 'configuration_required')
            server = app.make_app_server(host, 'setup-fixture-token', host.settings, data)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                from demo import _request
                info = json.loads(_request(server.server_port, 'setup-fixture-token', 'GET', '/v1/app'))
                self.assertFalse(info['configured'])
                self.assertFalse(info['allowCode'])
                self.assertEqual(info['model']['base_url'], '')
                self.assertEqual(info['sessions'], [])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
                host.close()

    def test_authenticated_setup_separates_key_and_never_tests_remote_model(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            host = app.FirstRunHost(data, Path(sys.executable))
            server = app.make_app_server(host, 'setup-fixture-token', host.settings, data)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                # Isolate authentication from body transport. Win7 may reset a
                # closing HTTP/1.0 connection that still has unread POST bytes.
                conn.request('POST', '/v1/setup', headers={'Content-Type': 'application/json'})
                response = conn.getresponse()
                self.assertEqual(response.status, 401)
                response.read()
                conn.close()
                from demo import _request
                payload = {'base_url': 'http://model.intra:1/v1', 'model_id': 'qwen',
                           'api_key': 'synthetic-setup-key', 'allow_code_execution': False}
                with mock.patch.object(app.OpenAICompatibleModel, 'complete', side_effect=AssertionError('No model request during setup')):
                    answer = json.loads(_request(server.server_port, 'setup-fixture-token', 'POST', '/v1/setup', payload))
                self.assertTrue(answer['configured'])
                self.assertTrue(host.configured)
                info = json.loads(_request(server.server_port, 'setup-fixture-token', 'GET', '/v1/app'))
                self.assertTrue(info['configured'])
                self.assertEqual(info['model']['id'], 'qwen')
                self.assertNotIn('synthetic-setup-key', json.dumps(info))
                config, key = app.load_settings(data)
                self.assertEqual(key, 'synthetic-setup-key')
                self.assertNotIn('synthetic-setup-key', (data / 'config.json').read_text(encoding='utf-8'))
                with self.assertRaises(app.BackendError) as failure:
                    host.configure_once(payload)
                self.assertEqual(failure.exception.status, 409)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
                host.close()

    def test_invalid_setup_leaves_host_and_disk_unconfigured(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            host = app.FirstRunHost(data, Path(sys.executable))
            for payload in ({}, {'base_url':'http://model.intra','model_id':'qwen','api_key':'secret','allow_code_execution':'true'},
                            {'base_url':'http://user:password@model.intra','model_id':'qwen','api_key':'','allow_code_execution':False}):
                with self.assertRaises(app.BackendError):
                    host.configure_once(payload)
                self.assertFalse(host.configured)
                self.assertFalse((data / 'config.json').exists())
            host.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
