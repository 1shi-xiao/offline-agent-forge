import os
import sys


def select_platform():
    if os.name == "nt":
        from .windows import actual_windows_version
        major, minor, _ = actual_windows_version()
        if (major, minor) == (6, 1):
            from .win7 import Win7Platform
            return Win7Platform()
        if major >= 10:
            from .win10 import Win10Platform
            return Win10Platform()
        raise RuntimeError("This Windows version has no qualified backend candidate")
    if sys.platform.startswith("linux"):
        from .linux import LinuxPlatform
        return LinuxPlatform()
    raise RuntimeError("No platform backend for this operating system")
