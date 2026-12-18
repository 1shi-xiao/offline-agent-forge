"""Execute generated Python in a selected installed runtime, with explicit containment."""
import base64
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path


BOOTSTRAP = "import sys; token=sys.stdin.buffer.readline(); sys.stdin.close();\nif token!=b'GO\\n': raise SystemExit(125)\np=sys.argv[1]; sys.argv=[p]; source=open(p,'r',encoding='utf-8').read(); exec(compile(source,p,'exec'),{'__name__':'__main__','__file__':p})"

SHELL_TOOL_NAME = ('cmd' if tuple(sys.getwindowsversion()[:2]) <= (6, 1) else 'pwsh') if os.name == 'nt' else 'bash'


class Capture:
    def __init__(self, limit, encoding='utf-8'):
        self.limit = limit
        self.encoding = encoding
        self.data = bytearray()
        self.truncated = False

    def drain(self, stream):
        try:
            while True:
                block = stream.read(4096)
                if not block:
                    break
                room = self.limit - len(self.data)
                self.data.extend(block[:max(0, room)])
                if len(block) > room:
                    self.truncated = True
        finally:
            stream.close()

    def text(self):
        raw = bytes(self.data)
        if self.truncated:
            # Ignore only an incomplete ending character, not complete U+FFFD data.
            import codecs
            decoder = codecs.getincrementaldecoder(self.encoding)("replace")
            text = decoder.decode(raw, final=False)
        else:
            text = raw.decode(self.encoding, "replace")
        return text.encode("utf-8")[:self.limit].decode("utf-8", "ignore")


class PythonExecutor:
    def __init__(self, executable, platform, sandbox_mode="off", sandbox_temp_root=None, sandbox_runner=None):
        self.executable = Path(executable)
        if not self.executable.is_absolute() or not self.executable.is_file():
            raise ValueError("Python executable must be an existing absolute path")
        self.platform = platform
        if sandbox_mode not in ("off", "workspace-write", "read-only"):
            raise ValueError("Invalid sandbox mode")
        self.sandbox_mode = sandbox_mode
        self.sandbox_temp_root = sandbox_temp_root
        self.sandbox_runner = sandbox_runner

    def capability(self):
        from .sandbox import capability
        return capability(self.sandbox_mode, self.sandbox_runner)

    def execute_shell(self, command, workspace, workdir, cancel, timeout=20, output_limit=32768):
        if self.sandbox_mode == 'off':
            return {'errorKind': 'sandbox_unavailable', 'stderr': 'Shell execution requires an OS sandbox'}
        workspace = Path(os.path.abspath(str(workspace)))
        workspace_real = workspace.resolve()
        path_entries = []
        for entry in os.environ.get('PATH', os.defpath).split(os.pathsep):
            path = Path(entry)
            if path.is_absolute():
                path = path.resolve()
                if path != workspace_real and workspace_real not in path.parents:
                    path_entries.append(str(path))
        encoding = 'utf-8'
        if SHELL_TOOL_NAME == 'cmd':
            import ctypes
            encoding = 'cp{}'.format(ctypes.windll.kernel32.GetOEMCP())
            shell = Path(os.environ.get('SYSTEMROOT', 'C:/Windows')) / 'System32/cmd.exe'
            # cmd's /s /c strips the enclosing pair; pass the model's text
            # according to cmd's quoting rules, not the C argv rules.
            args = subprocess.list2cmdline([str(shell), '/d', '/s', '/c']) + ' "' + command + '"'
            if len(args.encode('utf-16-le')) > 16000:
                return {'error': {'kind': 'invalid_arguments', 'message': 'Command exceeds the cmd.exe execution limit'}}
        elif os.name == 'nt':
            modern = shutil.which('pwsh.exe', path=os.pathsep.join(path_entries)) if path_entries else None
            # On Windows, shutil.which can include the current directory.
            if modern and Path(modern).resolve().parent not in map(Path, path_entries):
                modern = None
            shell = (Path(modern) if modern else Path(os.environ.get('SYSTEMROOT', 'C:/Windows'))
                     / 'System32/WindowsPowerShell/v1.0/powershell.exe')
            script = "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding\n" + command
            script += '\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }\n'
            encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
            if len(encoded) > 28000:
                return {'error': {'kind': 'invalid_arguments', 'message': 'PowerShell command exceeds the execution limit'}}
            args = [str(shell), '-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded]
        else:
            shell = Path('/bin/bash')
            args = [str(shell), '--noprofile', '--norc', '-c', command]
        if not shell.is_file():
            return {'error': {'kind': 'shell_unavailable', 'message': 'The platform shell is not installed'}}
        # Launch inside the existing token/Job or namespace. The launcher starts
        # with a scrubbed environment and supplies only the executable search path.
        launcher = ('import os, subprocess, sys\n'
                    'os.environ["PATH"] = {!r}\n'
                    'status = subprocess.call({!r}, executable={!r}, cwd={!r}, stdin=subprocess.DEVNULL)\n'
                    'sys.exit(status if status >= 0 else 128 - status)\n').format(
                        os.pathsep.join(path_entries), args, str(shell), str(workdir))
        # Windows 7 does not reliably propagate the workspace label to an existing
        # child directory. Apply the same policy directly to the selected subtree.
        write_scope = workdir if SHELL_TOOL_NAME == 'cmd' and workdir != workspace else None
        result = self.execute(launcher, workspace, cancel, timeout, output_limit,
                              encoding=encoding, write_scope=write_scope)
        result['cwd'] = str(workdir)
        result['timedOut'] = result['errorKind'] == 'timeout'
        result['aborted'] = result['errorKind'] == 'cancelled'
        if result['errorKind'] in ('missing_dependency', 'code_error'):
            result['errorKind'] = 'command_failed'
        return result

    def execute(self, code, workspace, cancel, timeout=20, output_limit=32768, encoding='utf-8', write_scope=None):
        if not isinstance(code, str) or len(code.encode("utf-8")) > 256 * 1024:
            raise ValueError("Code must be a bounded string")
        if not 0 < timeout <= 300 or not 1 <= output_limit <= 1024 * 1024:
            raise ValueError("Invalid execution limits")
        # Keep the original path for sandbox link/junction validation.
        workspace = Path(os.path.abspath(str(workspace))) if self.sandbox_mode != "off" else Path(workspace).resolve()
        if not workspace.is_dir():
            raise ValueError("Workspace does not exist")
        if self.sandbox_mode != "off":
            from .sandbox import execute
            return execute(self, code, workspace, cancel, timeout, output_limit,
                           encoding=encoding, write_scope=write_scope)
        execution_id = uuid.uuid4().hex
        execution_dir = workspace / ".executions" / execution_id
        execution_dir.mkdir(parents=True)
        script = execution_dir / "task.py"
        script.write_text(code, encoding="utf-8")
        env = {"PATH": "", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC"):
            for actual, value in os.environ.items():
                if actual.upper() == key:
                    env[actual] = value
        stdout, stderr = Capture(output_limit), Capture(output_limit)
        result = {"executionId": execution_id, "exitCode": None, "stdout": "", "stderr": "", "truncated": False,
                  "cleanupVerified": False, "errorKind": None, "platform": self.platform.identity(),
                  "interpreter": str(self.executable), "outputLimitPerStream": output_limit,
                  "permissions": "current-user-account; not an OS sandbox"}
        process, scope, threads = None, None, []
        start = time.monotonic()
        try:
            if cancel.is_set():
                result["errorKind"] = "cancelled"
                result["cleanupVerified"] = True
                return result
            scope = self.platform.create_scope()
            process = subprocess.Popen([str(self.executable), "-I", "-X", "utf8", "-c", BOOTSTRAP, str(script)],
                                       cwd=str(workspace), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, start_new_session=self.platform.start_new_session,
                                       **({"creationflags": 0x08000000} if os.name == "nt" else {}))
            scope.attach(process)
            for stream, capture in ((process.stdout, stdout), (process.stderr, stderr)):
                thread = threading.Thread(target=capture.drain, args=(stream,), daemon=True)
                thread.start()
                threads.append(thread)
            # No generated code runs before the platform has accepted ownership.
            process.stdin.write(b"GO\n")
            process.stdin.flush()
            process.stdin.close()
            while process.poll() is None:
                if cancel.is_set():
                    result["errorKind"] = "cancelled"
                    break
                if time.monotonic() - start >= timeout:
                    result["errorKind"] = "timeout"
                    break
                time.sleep(0.02)
        except Exception:
            result["errorKind"] = "process_isolation_failed"
        finally:
            if process is not None:
                if process.stdin and not process.stdin.closed:
                    process.stdin.close()
                if scope is not None:
                    try:
                        scope.terminate()  # Also clear descendants when the direct process ended normally.
                    except OSError:
                        result["errorKind"] = "cleanup_failed"
                if process.poll() is None:
                    try:
                        process.kill()  # Bootstrap fallback only; generated code was never released if attach failed.
                    except OSError:
                        pass
                try:
                    result["exitCode"] = process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    result["errorKind"] = "cleanup_failed"
                if scope is not None:
                    result["cleanupVerified"] = scope.wait_empty(3)
                for thread in threads:
                    thread.join(timeout=2)
                if any(thread.is_alive() for thread in threads):
                    result["errorKind"] = "output_drain_incomplete"
                    result["cleanupVerified"] = False
                if not threads:
                    for stream in (process.stdout, process.stderr):
                        if stream:
                            stream.close()
            if scope is not None:
                scope.close()
        result["stdout"], result["stderr"] = stdout.text(), stderr.text()
        result["truncated"] = stdout.truncated or stderr.truncated
        result["durationSeconds"] = round(time.monotonic() - start, 3)
        if result["errorKind"] is None and result["exitCode"] != 0:
            result["errorKind"] = "missing_dependency" if "ModuleNotFoundError" in result["stderr"] else "code_error"
        if not result["cleanupVerified"] and result["errorKind"] is None:
            result["errorKind"] = "cleanup_failed"
        return result
