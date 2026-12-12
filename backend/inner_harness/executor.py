"""Execute generated Python in a selected installed runtime, with explicit containment."""
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path


BOOTSTRAP = "import sys; token=sys.stdin.buffer.readline(); sys.stdin.close();\nif token!=b'GO\\n': raise SystemExit(125)\np=sys.argv[1]; sys.argv=[p]; source=open(p,'r',encoding='utf-8').read(); exec(compile(source,p,'exec'),{'__name__':'__main__','__file__':p})"


class Capture:
    def __init__(self, limit):
        self.limit = limit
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
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            text = decoder.decode(raw, final=False)
        else:
            text = raw.decode("utf-8", "replace")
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

    def execute(self, code, workspace, cancel, timeout=20, output_limit=32768):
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
            return execute(self, code, workspace, cancel, timeout, output_limit)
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
