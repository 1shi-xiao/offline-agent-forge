"""Fail-closed dispatch for deliberately partial system write restrictions."""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

BOUNDARIES = [
    'File writes/deletes are restricted; reads and network are not isolated.',
    'Not a hostile-code container: desktop, devices and ambient Everyone/logon grants remain.',
    'Windows capability ACEs, parent-delete deny, Low labels and any owner WRITE_OWNER preparation persist.',
    'Hard links alias file objects; existing links can cause changes visible outside the workspace.',
    'Concurrent filesystem/ACL changes by other processes are outside the supported boundary.',
]


def _runner(override):
    if override is not None:
        return Path(override)
    if os.name == 'nt':
        root = Path(__file__).resolve().parents[3]
        bundled = root / 'app' / 'native' / 'inner-harness-sandbox.exe'
        return bundled if bundled.is_file() else root / 'native' / 'sandbox' / 'inner-harness-sandbox.exe'
    return Path(shutil.which('bwrap') or '/nonexistent/inner-harness-bwrap')


def capability(mode='workspace-write', runner=None):
    """Side-effect-free availability; per-directory enforcement is checked at launch."""
    backend = 'windows-restricted-token' if os.name == 'nt' else 'linux-bwrap' if sys.platform.startswith('linux') else 'unsupported'
    available = mode != 'off' and backend != 'unsupported' and _runner(runner).is_file()
    return {'mode': mode, 'backend': backend, 'available': available,
            'enforcement': 'partial' if available else 'none', 'enforced': False,
            'launchValidated': False, 'runner': str(_runner(runner)), 'boundaries': list(BOUNDARIES),
            'reason': None if available else 'Sandbox disabled' if mode == 'off' else 'Required sandbox runner is unavailable'}


def _reparse(path):
    stat = path.lstat()
    return path.is_symlink() or bool(getattr(stat, 'st_file_attributes', 0) & 0x400)


def _plain_path(path):
    path = Path(os.path.abspath(str(path)))
    for part in [path] + list(path.parents):
        if part.exists() and _reparse(part):
            raise ValueError('Sandbox paths must not traverse links or junctions')
    return path


def _nested(left, right):
    try:
        left.relative_to(right)
        return True
    except ValueError:
        return False


def _protected_roots(executor):
    """Protect dependencies as trees, including venv Lib beside Scripts/bin."""
    executable = Path(os.path.abspath(str(executor.executable)))
    roots = []
    for path in (executable, executable.resolve()):
        directory = path.parent
        if directory.name.lower() in ('scripts', 'bin'):
            directory = directory.parent
        roots.append(directory)
    backend = Path(__file__).resolve().parents[2]
    roots.append(backend)
    # Installed app code is app/, source UI/controller is portable/. They are
    # siblings of backend, not descendants of the sandbox module itself.
    roots.extend(backend.parent / name for name in ('app', 'portable', 'native'))
    runner_directory = _runner(executor.sandbox_runner).resolve().parent
    if runner_directory.name.lower() == 'native':
        roots.append(runner_directory.parent)
    else:
        roots.append(runner_directory)
    return roots


def _sid(value):
    words = struct.unpack('<8I', hashlib.sha256(value.encode('utf-8')).digest())
    # Non-unique authority, as in DSH. S-1-15-3 is reserved AppContainer capability
    # space and newer kernels reject those SIDs in CreateRestrictedToken.
    return 'S-1-4-' + '-'.join(str(word) for word in words)


def _remove_tree(path):
    """CP37 rmtree follows Windows junctions: explicitly unlink reparse entries."""
    if _reparse(path):
        if path.is_dir():
            path.rmdir()
        else:
            path.unlink()
        return
    for child in path.iterdir():
        if _reparse(child):
            if child.is_dir():
                child.rmdir()
            else:
                child.unlink()
        elif child.is_dir():
            _remove_tree(child)
        else:
            child.unlink()
    path.rmdir()


def _close(stream):
    if stream and not stream.closed:
        try:
            stream.close()
        except OSError:
            pass


def _native_failure_message(native, workspace, private_temp):
    stage, code = native['stage'], native['win32Error']
    message = 'Native sandbox setup/cleanup failed at {} (Win32 {})'.format(stage, code)
    if code == 1307 and stage in ('validate_paths', 'validate_workspace', 'validate_temp'):
        if stage == 'validate_workspace':
            target = 'selected workspace {}'.format(workspace)
        elif stage == 'validate_temp':
            target = 'private temporary directory {}'.format(private_temp)
        else:
            target = 'workspace or private temporary directory (older runner did not distinguish them)'
        allowed = ('current Windows user and the kernel-supplied token default owner'
                   if native.get('ownerPolicy') == 'user-or-token-default-owner' else 'current Windows user')
        message += (': ERROR_INVALID_OWNER; the owner of the ' + target
                    + ' does not match the ' + allowed + '. Choose a personal folder owned by'
                      ' this account or collect directory-owner diagnostics. This is a setup failure;'
                      ' do not retry generated code, bypass the sandbox, or change ownership automatically.')
    return message


def _create_session(path):
    """Create control files' parent without inheriting old workspace capabilities.

    On Windows a temp root may have been selected as a workspace earlier. Its
    standing capability policy must never enter a new session. A protected
    user/SYSTEM DACL is supplied atomically; Medium is set before any files.
    """
    if os.name != 'nt':
        path.mkdir(mode=0o700)
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    security = ctypes.WinDLL('advapi32', use_last_error=True)
    class Attributes(ctypes.Structure):
        _fields_ = [('length',wintypes.DWORD),('descriptor',ctypes.c_void_p),('inherit',wintypes.BOOL)]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR,ctypes.POINTER(Attributes)]
    kernel.CreateDirectoryW.restype = wintypes.BOOL
    security.OpenProcessToken.argtypes = [wintypes.HANDLE,wintypes.DWORD,ctypes.POINTER(wintypes.HANDLE)]
    security.GetTokenInformation.argtypes = [wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(wintypes.DWORD)]
    security.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p,ctypes.POINTER(ctypes.c_void_p)]
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,ctypes.POINTER(ctypes.c_void_p),ctypes.POINTER(wintypes.DWORD)]
    security.GetSecurityDescriptorSacl.argtypes = [ctypes.c_void_p,ctypes.POINTER(wintypes.BOOL),ctypes.POINTER(ctypes.c_void_p),ctypes.POINTER(wintypes.BOOL)]
    security.SetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR,ctypes.c_int,wintypes.DWORD,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p]
    security.SetNamedSecurityInfoW.restype = wintypes.DWORD
    token = wintypes.HANDLE()
    sid_text, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if not security.OpenProcessToken(kernel.GetCurrentProcess(),8,ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        needed = wintypes.DWORD()
        security.GetTokenInformation(token,1,None,0,ctypes.byref(needed))
        if not needed.value:
            raise ctypes.WinError(ctypes.get_last_error())
        data = ctypes.create_string_buffer(needed.value)
        if not security.GetTokenInformation(token,1,data,len(data),ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.cast(data,ctypes.POINTER(ctypes.c_void_p))[0]
        if not security.ConvertSidToStringSidW(sid,ctypes.byref(sid_text)):
            raise ctypes.WinError(ctypes.get_last_error())
        # Default object owner may be Administrators even for a domain user's
        # ordinary launch. Private control/temp directories name the user SID
        # explicitly instead of inheriting the process's default group owner.
        owner_sid = ctypes.wstring_at(sid_text)
        text = 'O:{}D:P(A;OICI;FA;;;{})(A;OICI;FA;;;SY)'.format(owner_sid,owner_sid)
        if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(text,1,ctypes.byref(descriptor),None):
            raise ctypes.WinError(ctypes.get_last_error())
        attributes = Attributes(ctypes.sizeof(Attributes),descriptor,False)
        if not kernel.CreateDirectoryW(str(path),ctypes.byref(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
        # CreateDirectory with any SACL requests SeSecurityPrivilege. LABEL-only
        # SetNamedSecurityInfo uses the new owner's WRITE_OWNER instead (Win7).
        kernel.LocalFree(descriptor)
        descriptor = ctypes.c_void_p()
        if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW('S:(ML;OICI;NW;;;ME)',1,ctypes.byref(descriptor),None):
            raise ctypes.WinError(ctypes.get_last_error())
        sacl, present, defaulted = ctypes.c_void_p(), wintypes.BOOL(), wintypes.BOOL()
        if not security.GetSecurityDescriptorSacl(descriptor,ctypes.byref(present),ctypes.byref(sacl),ctypes.byref(defaulted)) or not present.value:
            raise ctypes.WinError(ctypes.get_last_error())
        error = security.SetNamedSecurityInfoW(str(path),1,0x10,None,None,None,sacl)
        if error:
            raise ctypes.WinError(error)
    finally:
        if descriptor.value:
            kernel.LocalFree(descriptor)
        if sid_text.value:
            kernel.LocalFree(sid_text)
        if token.value:
            kernel.CloseHandle(token)


def execute(executor, code, workspace, cancel, timeout, output_limit, encoding='utf-8', write_scope=None):
    from ..executor import Capture, BOOTSTRAP
    began = time.monotonic()
    execution_id = uuid.uuid4().hex
    report = capability(executor.sandbox_mode, executor.sandbox_runner)
    result = {'executionId': execution_id, 'exitCode': None, 'stdout': '', 'stderr': '', 'truncated': False,
              'cleanupVerified': True, 'errorKind': None, 'platform': executor.platform.identity(),
              'interpreter': str(executor.executable), 'outputLimitPerStream': output_limit,
              'permissions': {'mode': executor.sandbox_mode, 'enforcement': 'partial', 'readIsolation': False,
                              'networkIsolation': False, 'workspaceWrite': executor.sandbox_mode == 'workspace-write', 'tempWrite': True},
              'sandbox': report}
    process = None
    session = None
    threads = []
    stdout, stderr = Capture(output_limit, encoding), Capture(output_limit, encoding)
    scope = None
    status_path = None
    try:
        if cancel.is_set():
            result['errorKind'] = 'cancelled'
            return result
        if not report['available']:
            raise ValueError(report['reason'])
        workspace = _plain_path(workspace)
        protected = _protected_roots(executor)
        if workspace == Path.home() or any(_nested(path, workspace) or _nested(workspace, path) for path in protected):
            raise ValueError('Workspace must not overlap application/runtime trees or be the whole user home')
        native_workspace = _plain_path(write_scope) if write_scope is not None else workspace
        if not _nested(native_workspace, workspace):
            raise ValueError('Write scope must be inside the workspace')
        temp_root = _plain_path(executor.sandbox_temp_root or workspace.parent / '.inner-harness-sandbox-temp')
        if workspace == Path(workspace.anchor) or _nested(workspace, temp_root) or _nested(temp_root, workspace):
            raise ValueError('Workspace and sandbox temp root must be separate, non-overlapping narrow directories')
        temp_root.mkdir(exist_ok=True)
        _plain_path(temp_root)
        session = temp_root / execution_id
        _create_session(session)
        private_temp = session / 'temp'
        _create_session(private_temp)
        report.update({'workspace': str(workspace), 'tempRoot': str(temp_root), 'privateTemp': str(private_temp),
                       'tempCleaned': False, 'aclPersistence': 'workspace grants and Low labels remain; no snapshot restoration'})
        script = session / 'task.py'
        script.write_text(code, encoding='utf-8')
        env = {'PATH': '', 'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1', 'TEMP': str(private_temp),
               'TMP': str(private_temp), 'TMPDIR': str(private_temp)}
        for actual, value in os.environ.items():
            if actual.upper() in ('SYSTEMROOT', 'WINDIR'):
                env[actual] = value
        command = [str(executor.executable), '-I', '-X', 'utf8', '-c', BOOTSTRAP, str(script)]
        kwargs = {}
        if os.name == 'nt':
            status_path = session / 'status.json'
            report['writeScope'] = str(native_workspace)
            command = [str(_runner(executor.sandbox_runner)), executor.sandbox_mode, str(native_workspace), str(private_temp), '1',
                       _sid(os.path.normcase(str(native_workspace))), _sid(execution_id), str(status_path), str(max(1,int(timeout*1000)))] + command
            # One hidden inherited console, never CREATE_NO_WINDOW on the restricted child.
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            kwargs.update(creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup)
        else:
            ready = private_temp / 'bootstrap-ready'
            command[-2] = BOOTSTRAP.replace("p=sys.argv[1]", "open(%r,'w').close(); p=sys.argv[1]" % str(ready))
            command = [str(_runner(executor.sandbox_runner)), '--die-with-parent', '--unshare-pid', '--new-session',
                       '--ro-bind', '/', '/', '--proc', '/proc', '--dev', '/dev',
                       '--bind', str(private_temp), str(private_temp)] + (
                       ['--bind', str(workspace), str(workspace)] if executor.sandbox_mode == 'workspace-write' else []) + ['--'] + command
            kwargs['start_new_session'] = True
            scope = executor.platform.create_scope()
        process = subprocess.Popen(command, cwd=str(workspace), env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
        if scope is not None:
            scope.attach(process)
        for stream, capture in ((process.stdout, stdout), (process.stderr, stderr)):
            thread = threading.Thread(target=capture.drain, args=(stream,), daemon=True)
            thread.start()
            threads.append(thread)
        process.stdin.write(b'GO\n')
        process.stdin.flush()
        # Windows runner owns the Job and monitors this still-open control pipe.
        while process.poll() is None:
            if cancel.is_set() or time.monotonic() - began >= timeout:
                result['errorKind'] = 'cancelled' if cancel.is_set() else 'timeout'
                _close(process.stdin)
                if scope is not None:
                    scope.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    result['cleanupVerified'] = False
                break
            time.sleep(.02)
    except (OSError, ValueError, RuntimeError) as exc:
        result['errorKind'] = 'sandbox_unavailable'
        report['reason'] = str(exc)
    finally:
        if process is not None:
            _close(process.stdin)
            if process.poll() is None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    result['cleanupVerified'] = False
            try:
                result['exitCode'] = process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                result['errorKind'] = 'cleanup_failed'
                result['cleanupVerified'] = False
            if scope is not None:
                scope.terminate()
                result['cleanupVerified'] = scope.wait_empty(3)
                scope.close()
            for thread in threads:
                thread.join(timeout=2)
            if any(thread.is_alive() for thread in threads):
                result['errorKind'] = 'output_drain_incomplete'
                result['cleanupVerified'] = False
            if not threads:
                for stream in (process.stdout, process.stderr):
                    stream.close()
            if os.name == 'nt':
                try:
                    native = json.loads(status_path.read_text(encoding='utf-8'))
                    if native.get('protocol') != 1:
                        raise ValueError('Native protocol mismatch')
                    report.update(native)
                    report['launchValidated'] = bool(native['enforced'])
                    if native['errorKind']:
                        report['reason'] = _native_failure_message(native, native_workspace, private_temp)
                    result['cleanupVerified'] = result['cleanupVerified'] and native['cleanupVerified']
                    result['exitCode'] = native['exitCode']
                    if native['errorKind']:
                        # Parent deadline/cancel classification wins the same control-pipe close.
                        if result['errorKind'] not in ('timeout', 'cancelled'):
                            result['errorKind'] = native['errorKind']
                except (OSError, ValueError, KeyError, TypeError):
                    report['reason'] = 'Native runner did not return a valid completion report'
                    result['cleanupVerified'] = False
                    if result['errorKind'] is None:
                        result['errorKind'] = 'sandbox_unavailable'
            elif session is not None:
                report['enforced'] = (session / 'temp' / 'bootstrap-ready').is_file()
                report['launchValidated'] = report['enforced']
        elif scope is not None:
            scope.close()
        if session is not None and session.exists():
            try:
                _remove_tree(session)
                report['tempCleaned'] = True
            except OSError as exc:
                report['tempCleanupError'] = str(exc)
                result['cleanupVerified'] = False
        result['stdout'], result['stderr'] = stdout.text(), stderr.text()
        result['truncated'] = stdout.truncated or stderr.truncated
        result['durationSeconds'] = round(time.monotonic()-began,3)
        result['permissions']['enforcement'] = 'partial' if report['enforced'] else 'none'
    if result['errorKind'] is None and result['exitCode'] != 0:
        result['errorKind'] = ('missing_dependency' if 'ModuleNotFoundError' in result['stderr'] else 'code_error') if report['enforced'] else 'sandbox_unavailable'
    if not result['cleanupVerified'] and result['errorKind'] is None:
        result['errorKind'] = 'cleanup_failed'
    return result
