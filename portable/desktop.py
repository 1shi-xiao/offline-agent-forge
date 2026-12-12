"""Windowless installed launcher. CPython 3.7 stdlib; no GUI dependencies."""
import ctypes
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from urllib.parse import quote


class InstallationLock:
    """Bootstrap the shared guard before importing mutable application code.

    Use the installer's exclusive CreateFileW guard on Windows. A legacy
    backend file handle also prevents this exclusive open. Avoid msvcrt's
    byte-lock wrapper: contention waits a second on the frozen Win7 runtime.
    """
    def __init__(self, path):
        self.stream = self.handle = None
        self.windows = os.name == 'nt'
        if self.windows:
            from ctypes import wintypes
            self.provider = ctypes.WinDLL('kernel32', use_last_error=True)
            create = self.provider.CreateFileW
            create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                               wintypes.HANDLE]
            create.restype = wintypes.HANDLE
            self.provider.CloseHandle.argtypes = [wintypes.HANDLE]
            self.provider.CloseHandle.restype = wintypes.BOOL
            # GENERIC_READ | GENERIC_WRITE, share0, OPEN_ALWAYS, NORMAL.
            handle = create(str(path), 0xC0000000, 0, None, 4, 0x80, None)
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle = handle
            return
        self.stream = path.open('a+b')
        try:
            if sys.platform.startswith('linux'):
                import fcntl
                self.provider = fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                raise RuntimeError('Unsupported installation lock platform')
        except Exception:
            self.stream.close()
            self.stream = None
            raise

    def close(self):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            if not self.provider.CloseHandle(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        if self.stream is not None:
            stream, self.stream = self.stream, None
            try:
                self.provider.flock(stream.fileno(), self.provider.LOCK_UN)
            finally:
                stream.close()


def open_workbench(address):
    """Bootstrap browser opening without loading files an installer can replace.

    Keep Firefox selection aligned with app.open_workbench. The duplicate
    owner may exit after authentication, so this path must stay stdlib-only.
    """
    if os.name == 'nt':
        for folder in (os.environ.get('ProgramW6432'), os.environ.get('ProgramFiles'),
                       os.environ.get('ProgramFiles(x86)')):
            if not folder:
                continue
            browser = Path(folder) / 'Mozilla Firefox/firefox.exe'
            if browser.is_file():
                try:
                    subprocess.Popen([str(browser), '-new-window', address],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return True
                except OSError:
                    continue
    return webbrowser.open(address, new=2)


def installation_home():
    if sys.platform.startswith('linux'):
        local = os.environ.get('XDG_DATA_HOME')
        if local is not None and (not local or not Path(local).is_absolute()):
            raise ValueError('An absolute local application data directory is required')
        return (Path(local) if local is not None else Path.home() / '.local/share') / 'InnerHarness'
    local = os.environ.get('LOCALAPPDATA')
    if not local or not Path(local).is_absolute():
        raise ValueError('A local application data directory is required')
    return Path(local) / 'InnerHarness'


def read_endpoint(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(value, dict) or type(value.get('port')) is not int
                or not 1 <= value['port'] <= 65535 or type(value.get('pid')) is not int
                or value['pid'] <= 0 or not isinstance(value.get('nonce'), str)
                or not 1 <= len(value['nonce']) <= 128):
            return None
        return value
    except (OSError, ValueError, UnicodeError):
        return None


def existing_workbench(data, endpoint, timeout):
    """Never trust an endpoint's process id, arbitrary URL, or unauthenticated port."""
    if endpoint is None:
        return None
    connection = timer = None
    try:
        token_path = data / '.private/backend-token'
        if token_path.is_symlink() or not token_path.is_file() or token_path.stat().st_size > 256:
            return None
        token = token_path.read_text(encoding='ascii').strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]{40,128}', token):
            return None
        connection = http.client.HTTPConnection('127.0.0.1', endpoint['port'], timeout=timeout)
        deadline = time.monotonic() + timeout
        connection.connect()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        transport = connection.sock

        def expire():
            # Socket timeouts measure idle gaps. An absolute deadline also
            # bounds a foreign service that keeps sending partial headers.
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(remaining, expire)
        timer.daemon = True
        timer.start()
        connection.request('GET', '/v1/app', headers={'Authorization': 'Bearer ' + token})
        response = connection.getresponse()
        if response.status != 200:
            return None
        payload = response.read(65537)
        if len(payload) > 65536:
            return None
        info = json.loads(payload.decode('utf-8'))
        if (not isinstance(info, dict) or not isinstance(info.get('dataDir'), str)
                or not os.path.isabs(info['dataDir'])):
            return None
        expected = os.path.normcase(os.path.normpath(str(data.resolve())))
        # The real service publishes its resolved absolute directory. Treat
        # remembered-port metadata as text: resolve() on a forged UNC path
        # could start filesystem/network work outside the readiness deadline.
        actual = os.path.normcase(os.path.normpath(info['dataDir']))
        if actual != expected:
            return None
        return 'http://127.0.0.1:%d/#token=%s' % (endpoint['port'], quote(token, safe=''))
    except (OSError, ValueError, UnicodeError, http.client.HTTPException):
        return None
    finally:
        if timer:
            timer.cancel()
        if connection:
            connection.close()


def show_failure(log_path):
    if os.name == 'nt':
        ctypes.windll.user32.MessageBoxW(None,
            '无法启动本机工作台。请确认目录可写，或稍后重试。\n诊断日志：\n' + str(log_path),
            'Inner Harness', 0x10)


def main(home=None, wait_timeout=8):
    """Hold installation ownership through backend shutdown and endpoint cleanup."""
    original_out, original_err = sys.stdout, sys.stderr
    lock = stream = None
    endpoint_path = owned_endpoint = None
    log_path = None
    result = 1
    try:
        home = Path(home).resolve() if home is not None else installation_home().resolve()
        data = home / 'data'
        private = data / '.private'
        private.mkdir(parents=True, exist_ok=True)
        log_path = private / 'desktop.log'
        if log_path.is_symlink():
            raise ValueError('Diagnostic file must not be a symlink')
        # Messages are deliberately generic. Do not record exceptions, config,
        # request headers, browser command lines or authentication-bearing URLs.
        fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        stream = os.fdopen(fd, 'a', encoding='utf-8', buffering=1)
        sys.stdout = sys.stderr = stream
        print('Desktop launch requested.', flush=True)
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        endpoint_path = private / 'desktop-endpoint.json'
        deadline = time.monotonic() + max(0, wait_timeout)
        while True:
            try:
                lock = InstallationLock(home / '.installation.lock')
                break
            except OSError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError('Local ownership was unavailable')
                address = existing_workbench(data, read_endpoint(endpoint_path), min(.4, remaining))
                if address:
                    if not open_workbench(address):
                        raise RuntimeError('The workbench browser could not be opened')
                    print('Existing workbench reopened.', flush=True)
                    return 0
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError('Local readiness timed out')
                time.sleep(min(.1, remaining))
        import app
        ca = data / 'model-ca.pem'
        if ca.is_file() and not ca.is_symlink():
            os.environ['SSL_CERT_FILE'] = str(ca.resolve())

        def ready(server, token):
            nonlocal owned_endpoint
            owned_endpoint = {'pid': os.getpid(), 'port': server.server_port,
                              'nonce': secrets.token_hex(16)}
            app.atomic_private_write(endpoint_path, json.dumps(owned_endpoint) + '\n')
            if not app.open_workbench('http://127.0.0.1:%d/#token=%s' %
                                      (server.server_port, quote(token, safe=''))):
                raise RuntimeError('The workbench browser could not be opened')

        result = app.main(['serve', '--data', str(data), '--port', '0', '--no-browser'],
                          ready_callback=ready)
        if result:
            print('Desktop startup failed. Check local configuration and runtime.', flush=True)
    except Exception:
        if stream:
            print('Desktop startup failed. Check writable directories and local ownership.', flush=True)
        result = 1
    finally:
        try:
            if owned_endpoint and read_endpoint(endpoint_path) == owned_endpoint:
                endpoint_path.unlink()
        except OSError:
            if stream:
                print('Desktop endpoint cleanup failed.', flush=True)
        finally:
            if lock:
                lock.close()
            sys.stdout, sys.stderr = original_out, original_err
            if stream:
                stream.close()
    if result:
        show_failure(log_path or '本机用户数据目录不可用')
    return result


if __name__ == '__main__':
    raise SystemExit(main())
