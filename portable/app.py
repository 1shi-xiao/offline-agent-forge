"""Portable local workstation; shared loop and execution code stay unchanged."""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import subprocess
import threading
import time
import webbrowser
from urllib.parse import quote

APP = Path(__file__).resolve().parent
ROOT = APP.parent


def default_runtime(root=None, platform_name=None):
    base = Path(root) if root is not None else ROOT
    name = platform_name if platform_name is not None else sys.platform
    return base / ('runtime-python/bin/python3' if name.startswith('linux') else 'runtime-python/python.exe')


sys.path.insert(0, str(ROOT / 'backend'))
from inner_harness.errors import BackendError
from inner_harness.http_server import _Handler, make_server
from inner_harness.model import OpenAICompatibleModel
from inner_harness.platforms.file_lock import acquire_writer_lock
from inner_harness.service import AgentService
from inner_harness.task_catalog import validate_query
from run import load_token


def validate_settings(config):
    if (not isinstance(config, dict) or not isinstance(config.get('base_url'), str)
            or not isinstance(config.get('model_id'), str) or not config['model_id'].strip()
            or not isinstance(config.get('allow_code_execution'), bool)
            or not isinstance(config.get('allow_shell_execution', False), bool)
            or not isinstance(config.get('lazy_tool_schemas', True), bool)):
        raise ValueError('Invalid settings')
    OpenAICompatibleModel(config['base_url'], config['model_id'])
    if config.get('timeout', 60) != 60:
        raise ValueError('Unsupported request timeout')
    if not isinstance(config.get('stream', True), bool):
        raise ValueError('Invalid streaming choice')
    config.setdefault('stream', True)
    config.setdefault('lazy_tool_schemas', True)
    from inner_harness.context import validate_context_limits
    window, output = validate_context_limits(config.get('context_window', 32768),
                                             config.get('max_output_tokens', 4096))
    config['context_window'], config['max_output_tokens'] = window, output
    return config


def atomic_private_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError('Private file must not be a symlink')
    temporary = path.with_name(path.name + '.' + secrets.token_hex(8) + '.tmp')
    fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def save_settings(data, base_url, model_id, key, allow_code, stream=True,
                  context_window=32768, max_output_tokens=4096, allow_shell=False,
                  lazy_tool_schemas=True):
    config = validate_settings({'schemaVersion': 2, 'base_url': base_url.strip(),
                                'model_id': model_id.strip(), 'timeout': 60,
                                'allow_code_execution': allow_code, 'allow_shell_execution': allow_shell, 'stream': stream,
                                'context_window': context_window, 'max_output_tokens': max_output_tokens,
                                'lazy_tool_schemas': lazy_tool_schemas})
    if not isinstance(key, str) or '\n' in key or '\r' in key or len(key.encode('utf-8')) > 4096:
        raise ValueError('Invalid credential')
    data = Path(data)
    old_key_path = data / '.private/model-key.txt'
    if (data / 'config.json').is_file():
        previous = json.loads((data / 'config.json').read_text(encoding='utf-8'))
        previous_file = previous.get('credential_file', '.private/model-key.txt')
        if previous_file is None:
            old_key_path = None
        elif not isinstance(previous_file, str) or not re.fullmatch(r'\.private/model-key(?:-[a-f0-9]{32})?\.txt', previous_file):
            raise ValueError('Invalid private credential reference')
        else:
            old_key_path = data / previous_file
    # Prepare a new immutable credential generation. The config replacement is
    # the commit point; failures leave the old config AND credential untouched.
    config['credential_file'] = '.private/model-key-' + secrets.token_hex(16) + '.txt' if key else None
    key_path = data / config['credential_file'] if key else None
    try:
        if key_path:
            atomic_private_write(key_path, key)
        atomic_private_write(data / 'config.json', json.dumps(config, ensure_ascii=False, indent=2) + '\n')
    except Exception:
        if key_path and key_path.is_file():
            try:
                key_path.unlink()
            except OSError:
                pass  # An unreferenced private generation cannot change active settings.
        raise
    if old_key_path and old_key_path != key_path and not old_key_path.is_symlink():
        try:
            old_key_path.unlink()
        except OSError:
            pass  # Successful commit remains authoritative if old-key cleanup fails.


def load_settings(data):
    data = Path(data)
    config_path = data / 'config.json'
    if config_path.is_symlink() or config_path.stat().st_size > 65536:
        raise ValueError('Invalid configuration file')
    config = validate_settings(json.loads(config_path.read_text(encoding='utf-8')))
    reference = config.get('credential_file', '.private/model-key.txt')
    if reference is None:
        return config, ''
    if not isinstance(reference, str) or not re.fullmatch(r'\.private/model-key(?:-[a-f0-9]{32})?\.txt', reference):
        raise ValueError('Invalid private credential reference')
    key_path = data / reference
    key = ''
    if key_path.exists():
        if key_path.is_symlink() or not key_path.is_file() or key_path.stat().st_size > 4096:
            raise ValueError('Invalid private credential file')
        key = key_path.read_text(encoding='utf-8').strip()
        if '\r' in key or '\n' in key:
            raise ValueError('Invalid private credential file')
    return config, key


def configure(data):
    print('配置本机智能体。任务上下文将发送到下面填写的模型服务。')
    print('请填写内网服务信息；本程序不会下载运行环境或依赖。')
    url = input('模型 API Base URL（例如 http://模型地址:8000/v1）：').strip()
    model = input('准确模型 ID：').strip()
    key = getpass.getpass('模型 API Key（不显示；无鉴权留空，重新配置留空会移除旧密钥）：').strip()
    print('脚本启用部分系统写入限制，仅允许写入工作目录和专用临时目录；无法建立限制时拒绝执行。')
    print('读取和联网未隔离，目录权限修改会保留；请仅对可信任务开启，并先备份材料。')
    allow = input('允许模型执行本机 Python 代码？输入 YES 开启，其余输入只启用对话：').strip() == 'YES'
    allow_shell = allow and input('同时允许模型执行本机 Shell 命令？输入 YES 开启：').strip() == 'YES'
    save_settings(data, url, model, key, allow, allow_shell=allow_shell)
    print('配置已保存在 data/config.json；密钥单独保存在 data/.private/。')


def choose_folder():
    """Native Windows shell folder picker, available on Win7 without Tk/Node."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        class BrowseInfo(ctypes.Structure):
            _fields_ = [('hwndOwner', wintypes.HWND), ('pidlRoot', ctypes.c_void_p),
                        ('pszDisplayName', wintypes.LPWSTR), ('lpszTitle', wintypes.LPCWSTR),
                        ('ulFlags', wintypes.UINT), ('lpfn', ctypes.c_void_p),
                        ('lParam', wintypes.LPARAM), ('iImage', ctypes.c_int)]
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        ole = ctypes.WinDLL('ole32', use_last_error=True)
        ole.CoInitialize.argtypes = [ctypes.c_void_p]
        ole.CoInitialize.restype = ctypes.c_long
        ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        shell.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BrowseInfo)]
        shell.SHBrowseForFolderW.restype = ctypes.c_void_p
        shell.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
        shell.SHGetPathFromIDListW.restype = wintypes.BOOL
        initialized = ole.CoInitialize(None)
        if initialized < 0:
            raise BackendError('picker_unavailable', 'Folder dialog is unavailable; paste an absolute path instead', 409)
        pidl = None
        try:
            display = ctypes.create_unicode_buffer(32768)
            info = BrowseInfo(None, None, ctypes.cast(display, wintypes.LPWSTR),
                              '选择任务工作文件夹（智能体将在这里读取材料并保存成果）', 0x41, None, 0, 0)
            pidl = shell.SHBrowseForFolderW(ctypes.byref(info))
            if not pidl:
                return None
            path = ctypes.create_unicode_buffer(32768)
            if not shell.SHGetPathFromIDListW(pidl, path):
                raise BackendError('picker_unavailable', 'Select a local filesystem folder', 409)
            return path.value
        finally:
            if pidl:
                ole.CoTaskMemFree(pidl)
            ole.CoUninitialize()
    # Tk is optional on Linux distributions. Manual paths always remain usable.
    try:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        try:
            return filedialog.askdirectory(title='选择任务工作文件夹', mustexist=True) or None
        finally:
            root.destroy()
    except Exception:
        raise BackendError('picker_unavailable', 'Folder dialog is unavailable; paste an absolute path instead', 409) from None


def default_workspace(data):
    try:
        value = json.loads((Path(data) / 'workspace.json').read_text(encoding='utf-8')).get('workspace', '')
        return value if isinstance(value, str) and Path(value).is_absolute() else ''
    except (ValueError, OSError, TypeError, AttributeError):
        return ''


def workspace_ready(path):
    if not path:
        return False
    try:
        AgentService.validate_workspace(path)
        return True
    except BackendError:
        return False


class AppHandler(_Handler):
    def _dispatch(self):
        static = {'/': ('index.html', 'text/html; charset=utf-8'),
                  '/ui/index.html': ('index.html', 'text/html; charset=utf-8'),
                  '/ui/app.js': ('app.js', 'application/javascript; charset=utf-8'),
                  '/ui/markdown.js': ('markdown.js', 'application/javascript; charset=utf-8'),
                  '/ui/styles.css': ('styles.css', 'text/css; charset=utf-8')}
        if self.path not in static and self.path not in ('/v1/app', '/v1/setup', '/v1/settings', '/v1/app/exit',
                                                       '/v1/workspace', '/v1/workspace/pick'):
            return super()._dispatch()
        self.close_connection = True
        try:
            if self.path == '/v1/app/exit':
                self._authenticate()
                self._method('POST')
                if self._body() != {}:
                    raise BackendError('invalid_body', 'An empty JSON object is required', 400)
                self._json(200, {'stopping': True})
                self.wfile.flush()
                # shutdown must run outside the serving thread. main owns close
                # and worker cancellation after the HTTP loop has returned.
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if self.path in ('/v1/workspace', '/v1/workspace/pick'):
                self._authenticate()
                self._method('POST')
                payload = self._body()
                if self.path.endswith('/pick'):
                    if payload != {}:
                        raise BackendError('invalid_body', 'Expected an empty JSON object', 400)
                    if not self.server.picker_lock.acquire(False):
                        raise BackendError('picker_busy', 'A folder dialog is already open', 409)
                    try:
                        path = choose_folder()
                    finally:
                        self.server.picker_lock.release()
                    self._json(200, {'cancelled': not bool(path), 'workspace': path or ''})
                    return
                if not isinstance(payload, dict) or set(payload) != {'workspace'}:
                    raise BackendError('invalid_body', 'Expected only a workspace path', 400)
                path = AgentService.validate_workspace(payload['workspace'])
                atomic_private_write(self.server.data_directory / 'workspace.json',
                                     json.dumps({'workspace': str(path)}, ensure_ascii=False) + '\n')
                self._json(200, {'workspace': str(path)})
                return
            if self.path in ('/v1/setup', '/v1/settings'):
                self._authenticate()
                self._method('POST')
                if not isinstance(self.server.service, FirstRunHost):
                    raise BackendError('setup_unavailable', 'This entry requires the desktop application host', 409)
                configure = self.server.service.update_settings if self.path == '/v1/settings' else self.server.service.configure_once
                configure(self._body())
                self._json(200, {'configured': True, 'modelNetworkTested': False})
                return
            if self.path == '/v1/app':
                self._authenticate()
                self._method('GET')
                catalog = self.server.service.list_sessions()
                settings = getattr(self.server.service, 'settings', self.server.settings)
                workspace = default_workspace(self.server.data_directory)
                self._json(200, {'configured': getattr(self.server.service, 'configured', True),
                                 'model': {'base_url': settings['base_url'],
                                          'id': settings['model_id'], 'stream': settings.get('stream', True),
                                          'context_window': settings.get('context_window', 32768),
                                          'max_output_tokens': settings.get('max_output_tokens', 4096),
                                          'lazy_tool_schemas': settings.get('lazy_tool_schemas', True),
                                          'hasKey': getattr(self.server.service, 'has_key', False)},
                                 'runtime': self.server.service.runtime,
                                 'office': office_capabilities(),
                                 'sandbox': self.server.service.execution_capability() if getattr(self.server.service, 'configured', True) else {'mode': 'off', 'available': False, 'enforcement': 'none'},
                                 'allowCode': self.server.service.allow_code,
                                 'allowShell': settings.get('allow_shell_execution', False),
                                 'dataDir': str(self.server.data_directory),
                                 'defaultWorkspace': workspace, 'defaultWorkspaceReady': workspace_ready(workspace),
                                 'sessions': catalog['sessions'], 'sessionsTotal': catalog['total'],
                                 'sessionsNextOffset': catalog['nextOffset'], 'warnings': catalog['warnings']})
                return
            hosts = self.headers.get_all('Host', [])
            allowed = ['127.0.0.1:%d' % self.server.server_port, 'localhost:%d' % self.server.server_port]
            if len(hosts) != 1 or hosts[0].lower() not in allowed:
                raise BackendError('invalid_host', 'Host is not allowed', 403)
            if self.command not in ('GET', 'HEAD'):
                raise BackendError('method_not_allowed', 'Method not allowed', 405)
            name, content_type = static[self.path]
            data = (self.server.ui_directory / name).read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)
        except BackendError as error:
            self._error(error)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass
        except Exception:
            self._error(BackendError('internal_error', 'Local application failed', 500))


def make_app_server(service, token, settings, data, ui=None, port=0):
    server = make_server(service, token, port)
    server.RequestHandlerClass = AppHandler
    server.settings = settings
    server.data_directory = Path(data).resolve()
    server.ui_directory = Path(ui or APP / 'ui').resolve()
    server.picker_lock = threading.Lock()
    return server


def service_from_settings(settings, key, data, runtime):
    office = office_capabilities()
    config = {'allow_code_execution': settings['allow_code_execution'], 'stream': settings.get('stream', True),
              'allow_shell_execution': settings.get('allow_shell_execution', False),
              'lazy_tool_schemas': settings.get('lazy_tool_schemas', True),
              'sandbox_mode': 'workspace-write',
              'context_window': settings.get('context_window', 32768),
              'max_output_tokens': settings.get('max_output_tokens', 4096),
              'python': {'executable': str(runtime), 'modules': office['modules'],
                         'runtime_id': office['runtimeId']},
              'limits': {'tool_timeout': 30, 'output_limit': 32768}}
    runner = APP / ('native/bwrap' if sys.platform.startswith('linux') else 'native/inner-harness-sandbox.exe')
    if runner.is_file():
        config['sandbox_runner'] = str(runner.resolve())
    model = OpenAICompatibleModel(settings['base_url'], settings['model_id'], key, timeout=60,
                                  max_output_tokens=config['max_output_tokens'])
    return AgentService(config, Path(data) / 'sessions', model=model), settings


def office_capabilities():
    """Public package facts, never a claim that every format has been rendered."""
    path = ROOT / 'packs/office-common/manifest.json'
    base = {'runtimeId': 'bundled-word-runtime', 'modules': ['docx', 'lxml'],
            'formats': ['DOCX', 'CSV', 'TXT', 'JSON'], 'expanded': False}
    if not path.is_file():
        return base
    if path.is_symlink() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError('Invalid office capability manifest')
    manifest = json.loads(path.read_text(encoding='utf-8'))
    records = manifest.get('modules')
    if manifest.get('id') != 'office-common' or not isinstance(records, list):
        raise ValueError('Invalid office capability manifest')
    modules = [row['name'] for row in records]
    if len(modules) > 30 or any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]*', name) for name in modules):
        raise ValueError('Invalid office capability modules')
    return {'runtimeId': 'office-common', 'modules': modules, 'expanded': True,
            'formats': ['DOCX', 'XLSX', 'PPTX', 'PDF', 'CSV', 'TXT', 'JSON', 'PNG', 'JPEG'],
            'limits': ['File-level operations; no Office/WPS application automation',
                       'No legacy DOC/XLS/PPT, macros, OCR, formula engine or high-fidelity PDF conversion',
                       'PDF creation does not bundle Chinese fonts; viewer layout unqualified']}


def create_service(data, runtime):
    settings, key = load_settings(data)
    return service_from_settings(settings, key, data, runtime)


class FirstRunHost:
    """Bind the workbench before configuration; delegate to real service afterwards."""
    def __init__(self, data, runtime):
        self.data = Path(data).resolve()
        self.root = self.data / 'sessions'
        self.root.mkdir(parents=True, exist_ok=True)
        self.runtime_path = Path(runtime).resolve()
        self.settings = {'base_url': '', 'model_id': '', 'allow_code_execution': False}
        self._service = None
        self._setup_lock = threading.Lock()
        self._closed = False
        self.has_key = False
        if (self.data / 'config.json').exists():
            self._service, self.settings = create_service(self.data, self.runtime_path)
            self.has_key = bool(load_settings(self.data)[1])

    @property
    def configured(self):
        return self._service is not None

    @property
    def runtime(self):
        return self._service.runtime if self.configured else {}

    @property
    def allow_code(self):
        return self._service.allow_code if self.configured else False

    def list_sessions(self, view='active', q='', offset=0, limit=50):
        validate_query(view, q, offset, limit)
        with self._setup_lock:
            if self._closed:
                raise BackendError('service_closed', 'Service is shutting down', 503)
            if not self.configured:
                return {'sessions': [], 'total': 0, 'nextOffset': None, 'warnings': []}
            return self._service.list_sessions(view=view, q=q, offset=offset, limit=limit)

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        if not self.configured:
            raise BackendError('configuration_required', 'Complete the model configuration first', 409)
        value = getattr(self._service, name)
        if not callable(value):
            return value
        def call(*args, **kwargs):
            with self._setup_lock:
                if self._closed:
                    raise BackendError('service_closed', 'The local application is shutting down', 503)
                return getattr(self._service, name)(*args, **kwargs)
        return call

    def configure_once(self, payload):
        return self._configure(payload, update=False)

    def update_settings(self, payload):
        return self._configure(payload, update=True)

    def _configure(self, payload, update):
        with self._setup_lock:
            if self._closed:
                raise BackendError('service_closed', 'The local application is shutting down', 503)
            if self.configured and not update:
                raise BackendError('already_configured', 'Stop the application and use configure.cmd to change settings', 409)
            try:
                if not isinstance(payload, dict) or set(payload) - {'base_url','model_id','api_key','allow_code_execution','allow_shell_execution','stream','clear_api_key','context_window','max_output_tokens','lazy_tool_schemas'}:
                    raise ValueError()
                settings = validate_settings({'schemaVersion':1, 'base_url':payload['base_url'],
                                               'model_id':payload['model_id'], 'timeout':60,
                                               'allow_code_execution':payload['allow_code_execution'],
                                               'allow_shell_execution':payload.get('allow_shell_execution', self.settings.get('allow_shell_execution', False)),
                                               'lazy_tool_schemas':payload.get('lazy_tool_schemas', self.settings.get('lazy_tool_schemas', True)),
                                               'stream': payload.get('stream', True),
                                               'context_window': payload.get('context_window', 32768),
                                               'max_output_tokens': payload.get('max_output_tokens', 4096)})
                key = payload.get('api_key', '')
                if not isinstance(payload.get('clear_api_key', False), bool):
                    raise ValueError()
                if (not isinstance(key, str) or '\r' in key or '\n' in key
                        or len(key.encode('utf-8')) > 4096
                        or len(settings['base_url']) > 4096 or len(settings['model_id']) > 512):
                    raise ValueError()
            except (KeyError, ValueError, TypeError):
                raise BackendError('invalid_configuration', 'Enter valid model settings; window 1024–2097152, output 128–65536 tokens, with at least 256 input tokens left after output and safety reserve', 400) from None
            if update and self.configured and not key and not payload.get('clear_api_key', False):
                key = load_settings(self.data)[1]
            if payload.get('clear_api_key', False):
                key = ''
            new_service, _ = service_from_settings(settings, key, self.data, self.runtime_path)
            def persist():
                save_settings(self.data, settings['base_url'], settings['model_id'], key,
                              settings['allow_code_execution'], settings['stream'],
                              settings['context_window'], settings['max_output_tokens'],
                              allow_shell=settings['allow_shell_execution'],
                              lazy_tool_schemas=settings['lazy_tool_schemas'])
            try:
                if self.configured:
                    self._service.reconfigure(new_service, persist)
                    new_service.close()
                else:
                    persist()
            except Exception:
                new_service.close()
                raise
            self.settings = settings
            self.has_key = bool(key)
            if not self.configured:
                self._service = new_service

    def close(self):
        with self._setup_lock:
            if self._closed:
                return
            self._closed = True
            if self._service:
                self._service.close()


def open_workbench(address):
    # An installed ESR Firefox can support Win7, whose default browser may be IE8.
    if os.name == 'nt':
        folders = [os.environ.get('ProgramW6432'), os.environ.get('ProgramFiles'),
                   os.environ.get('ProgramFiles(x86)')]
        for folder in folders:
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


def chat(service):
    workspace = input('工作文件夹绝对路径（必填）：').strip()
    session = service.create_session(workspace=workspace)
    workspace = session['workspace']
    sid = session['sessionId']
    after = 0
    print('本机任务会话已创建。输入任务并回车；/new 新建，/skills 技能列表，/compact 压缩，/exit 退出。Ctrl+C 取消本轮。')
    while True:
        text = input('\n你：').strip()
        if text == '/exit':
            return
        if text == '/new':
            sid = service.create_session(workspace=workspace)['sessionId']
            after = 0
            continue
        if not text:
            continue
        if text == '/skills':
            for skill in service.list_skills()['skills']:
                print('/' + skill['name'] + '  ' + skill['title'] + '  ' + skill['description'])
            continue
        try:
            service.submit(sid, text)
        except BackendError as error:
            print(error.message)
            continue
        try:
            while service.status(sid)['busy']:
                time.sleep(.2)
        except KeyboardInterrupt:
            service.cancel(sid)
            print('\n已请求取消，等待清理……')
            while service.status(sid)['busy']:
                time.sleep(.1)
        events = service.events(sid, after)
        for event in events:
            after = event['seq']
            if event['type'] == 'message':
                message = event['data']['message']
                if message['role'] == 'assistant' and message.get('content'):
                    print('\n智能体：' + message['content'])
            if event['type'] == 'tool.result':
                result = event['data']['result']
                print('脚本执行：exit=%s，错误=%s' % (result.get('exitCode'), result.get('errorKind')))
        status = service.status(sid)
        print('任务状态：' + status['state'])
        if status.get('error'):
            print('任务失败：' + json.dumps(status['error'], ensure_ascii=False))
        for artifact in status['artifacts']:
            print('成果：' + str(service.artifact_path(sid, artifact['path'])))


def main(argv=None, ready_callback=None):
    parser = argparse.ArgumentParser(description='Inner Harness offline local workstation')
    parser.add_argument('command', choices=['serve', 'chat', 'setup', 'diagnose'])
    parser.add_argument('--data', type=Path, default=ROOT / 'data')
    parser.add_argument('--runtime', type=Path, default=default_runtime())
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('port must be between 0 and 65535')
    service = server = lock = None
    try:
        args.data = args.data.resolve()
        args.data.mkdir(parents=True, exist_ok=True)
        lock = acquire_writer_lock(args.data / '.application.lock')
        if args.command == 'setup' or (args.command != 'serve' and not (args.data / 'config.json').exists()):
            configure(args.data)
            if args.command == 'setup':
                return 0
        if args.command == 'serve':
            service = FirstRunHost(args.data, args.runtime.resolve())
            settings = service.settings
        else:
            service, settings = create_service(args.data, args.runtime.resolve())
        if args.command == 'diagnose':
            print(json.dumps({'localRuntimeReady': True, 'runtime': service.runtime,
                              'modelUrl': settings['base_url'], 'modelId': settings['model_id'],
                              'modelNetworkTested': False, 'codeExecutionEnabled': service.allow_code}, ensure_ascii=True))
            return 0
        if args.command == 'chat':
            chat(service)
        else:
            token = load_token(args.data / '.private/backend-token')
            server = make_app_server(service, token, settings, args.data, port=args.port)
            address = 'http://127.0.0.1:%d/' % server.server_port
            if ready_callback is not None:
                ready_callback(server, token)
            print('本机工作台：' + address, flush=True)
            print('关闭此窗口或按 Ctrl+C 停止。模型配置使用网页右上角“模型设置”。', flush=True)
            if not service.configured:
                print('首次使用：请在网页中填写模型地址、模型 ID 和执行选项。', flush=True)
            if not args.no_browser:
                opened = open_workbench(address + '#token=' + quote(token, safe=''))
                if not opened:
                    print('未能打开浏览器，请使用 chat.cmd；也可打开上述地址并从本机 data/.private/backend-token 复制访问口令。')
            server.serve_forever()
    except (KeyboardInterrupt, EOFError):
        print('\n本机服务已停止。')
    except Exception:
        # Never echo URL/config/credential-bearing exception text.
        print('启动失败：请确认目录可写、没有另一实例、端口未占用，以及模型配置和运行环境正确。', file=sys.stderr)
        return 1
    finally:
        if server:
            server.server_close()
        if service:
            service.close()
        if lock:
            lock.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
