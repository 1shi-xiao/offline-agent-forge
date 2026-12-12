"""Installed lifecycle tests exercise a real HTTP service in separate processes."""
import http.client
import json
import os
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import app


class DesktopLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue((APP / 'desktop.py').is_file(), 'Installed desktop launcher is missing')
        self.temp = tempfile.TemporaryDirectory(prefix='安装 空格 ')
        self.home = Path(self.temp.name) / 'InnerHarness'
        self.home.mkdir()
        self.data = self.home / 'data'
        self.endpoint = self.data / '.private/desktop-endpoint.json'
        self.processes = []

    def tearDown(self):
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
        self.temp.cleanup()

    def launch(self, delay=0, wait_timeout=3):
        # Replace only the external browser; all locks, files and HTTP are real.
        program = '''import sys,time,json,os
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import app,desktop
home=Path(sys.argv[2])
def open_browser(address):
    (home / ('opened-'+str(os.getpid()))).write_text(str(__import__('urllib.parse',fromlist=['urlsplit']).urlsplit(address).port))
    (home / ('ca-'+str(os.getpid()))).write_text(os.environ.get('SSL_CERT_FILE',''),encoding='utf-8')
    return True
app.open_workbench=open_browser
desktop.open_workbench=open_browser
desktop.show_failure=lambda log_path: (home / 'failure-dialog').write_text(str(log_path),encoding='utf-8')
original=app.make_app_server
def delayed(*args,**kwargs):
    time.sleep(float(sys.argv[3]))
    return original(*args,**kwargs)
app.make_app_server=delayed
sys.stdout=sys.stderr=None
started=time.monotonic()
result=desktop.main(home=home,wait_timeout=float(sys.argv[4]))
(home / ('elapsed-'+str(os.getpid()))).write_text(str(time.monotonic()-started),encoding='ascii')
raise SystemExit(result)
'''
        process = subprocess.Popen([sys.executable, '-I', '-c', program, str(APP), str(self.home),
                                    str(delay), str(wait_timeout)], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.processes.append(process)
        return process

    def wait_endpoint(self):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if self.endpoint.is_file():
                return json.loads(self.endpoint.read_text(encoding='utf-8'))
            self.assertIsNone(self.processes[0].poll(), 'Desktop exited before becoming ready')
            time.sleep(.03)
        self.fail('Desktop did not publish readiness')

    def request(self, port, path, method='GET', body=None):
        token = (self.data / '.private/backend-token').read_text(encoding='ascii').strip()
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        conn.request(method, path, body=body, headers={'Authorization': 'Bearer '+token,
                                                     'Content-Type':'application/json'})
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_windowed_start_holds_installation_lock_and_exit_removes_endpoint(self):
        process = self.launch()
        endpoint = self.wait_endpoint()
        self.assertEqual(endpoint['pid'], process.pid)
        self.assertTrue(endpoint['nonce'])
        with self.assertRaises(OSError):
            app.acquire_writer_lock(self.home / '.installation.lock')
        status, info = self.request(endpoint['port'], '/v1/app')
        self.assertEqual(status, 200)
        self.assertEqual(Path(info['dataDir']), self.data.resolve())
        self.assertFalse(info['configured'])
        self.assertEqual(self.request(endpoint['port'], '/v1/app/exit', 'POST', '{}'),
                         (200, {'stopping': True}))
        self.assertEqual(process.wait(timeout=6), 0)
        self.assertFalse(self.endpoint.exists())
        lock = app.acquire_writer_lock(self.home / '.installation.lock')
        lock.close()
        token = (self.data / '.private/backend-token').read_text().strip()
        log = (self.data / '.private/desktop.log').read_text(encoding='utf-8')
        self.assertNotIn(token, log)
        self.assertNotIn('#token=', log)

    def test_duplicate_during_startup_reopens_same_authenticated_port(self):
        first = self.launch(delay=.4)
        deadline = time.monotonic() + 3
        while not (self.home / '.installation.lock').exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        second = self.launch()
        endpoint = self.wait_endpoint()
        self.assertEqual(second.wait(timeout=6), 0)
        self.assertIsNone(first.poll())
        self.assertEqual(endpoint['pid'], first.pid)
        self.assertEqual((self.home / ('opened-'+str(second.pid))).read_text(), str(endpoint['port']))
        self.assertEqual(json.loads(self.endpoint.read_text()), endpoint)
        self.request(endpoint['port'], '/v1/app/exit', 'POST', '{}')
        self.assertEqual(first.wait(timeout=6), 0)

    def test_cleanup_never_deletes_another_launchers_endpoint(self):
        process = self.launch()
        endpoint = self.wait_endpoint()
        replacement = dict(endpoint, nonce='different-owner', pid=process.pid+1)
        self.endpoint.write_text(json.dumps(replacement), encoding='utf-8')
        self.request(endpoint['port'], '/v1/app/exit', 'POST', '{}')
        self.assertEqual(process.wait(timeout=6), 0)
        self.assertEqual(json.loads(self.endpoint.read_text()), replacement)

    def test_foreign_authenticated_service_is_not_reopened_or_endpoint_deleted(self):
        self.data.mkdir()
        token = app.load_token(self.data / '.private/backend-token')
        foreign_data = self.home / 'foreign'
        foreign = app.FirstRunHost(foreign_data, Path(sys.executable))
        server = app.make_app_server(foreign, token, foreign.settings, foreign_data)
        import threading
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        lock = app.acquire_writer_lock(self.home / '.installation.lock')
        remembered = {'port': server.server_port, 'pid': os.getpid(), 'nonce': 'other-owner'}
        self.endpoint.write_text(json.dumps(remembered), encoding='utf-8')
        try:
            process = self.launch(wait_timeout=.3)
            self.assertEqual(process.wait(timeout=4), 1)
            self.assertFalse((self.home / ('opened-'+str(process.pid))).exists())
            self.assertEqual(json.loads(self.endpoint.read_text()), remembered)
        finally:
            lock.close()
            server.shutdown()
            server.server_close()
            thread.join()
            foreign.close()

    def test_forged_port_cannot_extend_duplicate_launch_deadline_by_trickling_headers(self):
        self.data.mkdir()
        app.load_token(self.data / '.private/backend-token')
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        listener.settimeout(3)
        lock = app.acquire_writer_lock(self.home / '.installation.lock')
        remembered = {'port':listener.getsockname()[1], 'pid':os.getpid(), 'nonce':'forged'}
        self.endpoint.write_text(json.dumps(remembered), encoding='utf-8')
        import threading
        def trickle():
            connection = None
            try:
                connection, _ = listener.accept()
                connection.recv(8192)
                for fragment in (b'HTTP/1.0 200 OK\r\n', b'X-Test: ', b'a', b'a', b'a', b'a', b'a', b'a', b'a', b'a', b'\r\n'):
                    connection.sendall(fragment)
                    time.sleep(.08)
            except OSError:
                pass
            finally:
                if connection:
                    connection.close()
        thread = threading.Thread(target=trickle, daemon=True)
        thread.start()
        try:
            process = self.launch(wait_timeout=.2)
            self.assertEqual(process.wait(timeout=3), 1)
            elapsed = float((self.home / ('elapsed-'+str(process.pid))).read_text(encoding='ascii'))
            self.assertLess(elapsed, .7, 'Untrusted HTTP must not defeat the launch deadline')
            self.assertEqual(json.loads(self.endpoint.read_text()), remembered)
        finally:
            listener.close()
            lock.close()
            thread.join(3)

    def test_bad_configuration_failure_logs_no_exception_secret_and_releases_ownership(self):
        self.data.mkdir()
        (self.data / 'config.json').write_text('{"secret":"synthetic-exception-secret"}', encoding='utf-8')
        process = self.launch()
        self.assertEqual(process.wait(timeout=4), 1)
        self.assertFalse(self.endpoint.exists())
        log = (self.data / '.private/desktop.log').read_text(encoding='utf-8')
        self.assertNotIn('synthetic-exception-secret', log)
        self.assertIn('failed', log.lower())
        self.assertEqual(Path((self.home / 'failure-dialog').read_text(encoding='utf-8')),
                         (self.data / '.private/desktop.log').resolve())
        lock = app.acquire_writer_lock(self.home / '.installation.lock')
        lock.close()

    def test_optional_model_ca_is_selected_only_in_launched_process(self):
        self.data.mkdir()
        ca = self.data / 'model-ca.pem'
        ca.write_text('synthetic-test-not-used-for-network', encoding='ascii')
        previous = os.environ.get('SSL_CERT_FILE')
        process = self.launch()
        endpoint = self.wait_endpoint()
        deadline = time.monotonic() + 3
        marker = self.home / ('ca-'+str(process.pid))
        while not marker.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        self.assertEqual(marker.read_text(encoding='utf-8'), str(ca.resolve()))
        self.assertEqual(os.environ.get('SSL_CERT_FILE'), previous)
        self.request(endpoint['port'], '/v1/app/exit', 'POST', '{}')
        self.assertEqual(process.wait(timeout=6), 0)

    def test_stale_endpoint_is_replaced_after_reacquiring_installation_ownership(self):
        self.endpoint.parent.mkdir(parents=True)
        self.endpoint.write_text(json.dumps({'pid':1,'port':True,'nonce':'stale-forged'}), encoding='utf-8')
        process = self.launch()
        deadline = time.monotonic() + 6
        while True:
            endpoint = json.loads(self.endpoint.read_text(encoding='utf-8'))
            if endpoint['pid'] == process.pid:
                break
            self.assertLess(time.monotonic(), deadline)
            self.assertIsNone(process.poll())
            time.sleep(.03)
        self.assertIs(type(endpoint['port']), int)
        self.assertNotEqual(endpoint['nonce'], 'stale-forged')
        self.request(endpoint['port'], '/v1/app/exit', 'POST', '{}')
        self.assertEqual(process.wait(timeout=6), 0)

    def test_different_bearer_at_remembered_port_is_not_reopened(self):
        self.data.mkdir()
        token = app.load_token(self.data / '.private/backend-token')
        host = app.FirstRunHost(self.data, Path(sys.executable))
        server = app.make_app_server(host, token+'different', host.settings, self.data)
        import threading
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        lock = app.acquire_writer_lock(self.home / '.installation.lock')
        remembered = {'port':server.server_port, 'pid':os.getpid(), 'nonce':'wrong-token'}
        self.endpoint.write_text(json.dumps(remembered), encoding='utf-8')
        try:
            process = self.launch(wait_timeout=.2)
            self.assertEqual(process.wait(timeout=4), 1)
            self.assertFalse((self.home / ('opened-'+str(process.pid))).exists())
            self.assertEqual(json.loads(self.endpoint.read_text()), remembered)
        finally:
            lock.close()
            server.shutdown()
            server.server_close()
            thread.join()
            host.close()

    def test_untrusted_data_directory_is_compared_without_filesystem_lookup(self):
        import desktop
        self.data.mkdir()
        token = app.load_token(self.data / '.private/backend-token')
        host = app.FirstRunHost(self.data, Path(sys.executable))
        server = app.make_app_server(host, token, host.settings, self.data)
        server.data_directory = Path('\\\\foreign-host\\share\\forged-data')
        import threading
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = {'port':server.server_port, 'pid':os.getpid(), 'nonce':'forged-directory'}
        original = Path.resolve
        def guarded(path, *args, **kwargs):
            self.assertEqual(path, self.data, 'Untrusted server metadata must not cause a filesystem lookup')
            return original(path, *args, **kwargs)
        try:
            with mock.patch.object(Path, 'resolve', guarded):
                self.assertIsNone(desktop.existing_workbench(self.data, endpoint, .3))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            host.close()

    def test_installer_owned_lock_prevents_loading_mutable_application_modules(self):
        lock = app.acquire_writer_lock(self.home / '.installation.lock')
        program = '''import sys,builtins
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import desktop
home=Path(sys.argv[2])
original=builtins.__import__
def guarded(name,*args,**kwargs):
    if name == 'app' or name == 'run' or name.startswith('inner_harness'):
        (home / 'unguarded-import').write_text(name,encoding='ascii')
        raise RuntimeError('Application import occurred while installer owned lock')
    return original(name,*args,**kwargs)
builtins.__import__=guarded
desktop.show_failure=lambda path:None
raise SystemExit(desktop.main(home=home,wait_timeout=.2))
'''
        try:
            process = subprocess.Popen([sys.executable,'-I','-c',program,str(APP),str(self.home)],
                                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            self.processes.append(process)
            self.assertEqual(process.wait(timeout=4),1)
            self.assertFalse((self.home / 'unguarded-import').exists(),
                             'Launcher must guard installed modules before importing them')
        finally:
            lock.close()

    def test_owner_exit_after_authenticated_probe_does_not_import_mutable_application(self):
        self.data.mkdir()
        token = app.load_token(self.data / '.private/backend-token')
        host = app.FirstRunHost(self.data, Path(sys.executable))
        server = app.make_app_server(host, token, host.settings, self.data)
        import threading
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        lock = app.acquire_writer_lock(self.home / '.installation.lock')
        self.endpoint.write_text(json.dumps({'port':server.server_port,'pid':os.getpid(),'nonce':'exiting-owner'}))
        program = '''import sys,builtins,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import desktop
home=Path(sys.argv[2])
original_import=builtins.__import__
def guarded(name,*args,**kwargs):
    if name == 'app' or name == 'run' or name.startswith('inner_harness'):
        (home / 'unguarded-import').write_text(name,encoding='ascii')
        raise RuntimeError('Duplicate imported mutable application after owner exit')
    return original_import(name,*args,**kwargs)
builtins.__import__=guarded
original_probe=desktop.existing_workbench
def probe(*args):
    address=original_probe(*args)
    if address:
        (home / 'probe-authenticated').write_text('ready',encoding='ascii')
        deadline=time.monotonic()+3
        while not (home / 'owner-exited').exists():
            if time.monotonic() >= deadline:
                raise RuntimeError('Owner exit barrier timed out')
            time.sleep(.01)
    return address
desktop.existing_workbench=probe
desktop.open_workbench=lambda address: (home / 'bootstrap-browser').write_text('opened',encoding='ascii') or True
desktop.show_failure=lambda path:None
raise SystemExit(desktop.main(home=home,wait_timeout=1))
'''
        try:
            process = subprocess.Popen([sys.executable,'-I','-c',program,str(APP),str(self.home)],
                                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            self.processes.append(process)
            deadline = time.monotonic()+4
            while not (self.home / 'probe-authenticated').exists():
                self.assertIsNone(process.poll(), 'Duplicate must authenticate running owner')
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.02)
            lock.close()
            lock = None
            server.shutdown()
            (self.home / 'owner-exited').write_text('stopped',encoding='ascii')
            self.assertEqual(process.wait(timeout=4),0)
            self.assertFalse((self.home / 'unguarded-import').exists())
            self.assertTrue((self.home / 'bootstrap-browser').exists())
        finally:
            if lock:
                lock.close()
            server.shutdown()
            server.server_close()
            worker.join()
            host.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
