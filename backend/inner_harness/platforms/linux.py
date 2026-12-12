import os
import platform
import signal
import time
from pathlib import Path

from .base import Platform, ProcessScope


def group_running(group):
    """Linux /proc observation; zombies do not execute. Failure to observe is conservative."""
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            text = (entry / "stat").read_text()
            fields = text[text.rfind(")") + 2:].split()
            if int(fields[2]) == group and fields[0] != "Z":
                return True
        except (OSError, ValueError, IndexError):
            continue
    return False


class LinuxGroup(ProcessScope):
    def __init__(self):
        self.group = None

    def attach(self, process):
        self.group = process.pid
        if os.getpgid(process.pid) != self.group:
            raise OSError("Process group ownership was not established")

    def terminate(self):
        if self.group is not None:
            try:
                os.killpg(self.group, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def wait_empty(self, timeout):
        deadline = time.monotonic() + timeout
        while group_running(self.group):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
        return True

    def close(self):
        pass


class LinuxPlatform(Platform):
    name = "linux"
    start_new_session = True

    def create_scope(self):
        return LinuxGroup()

    def pid_running(self, pid):
        try:
            text = Path("/proc/{}/stat".format(pid)).read_text()
            return text[text.rfind(")") + 2:].split()[0] != "Z"
        except FileNotFoundError:
            return False
        except OSError:
            return True

    def identity(self):
        return {"provider": self.name, "os": "Linux", "kernel": platform.release(), "arch": platform.machine(),
                "containment": "process-group", "sandbox": False,
                "constraints": ["Children deliberately leaving the process group are not contained", "Exact distribution/architecture still requires qualification"]}
