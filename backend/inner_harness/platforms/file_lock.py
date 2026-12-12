"""Select only the local file-lock provider; no foreign-platform imports."""
import os
import sys


def acquire_writer_lock(path):
    if os.name == "nt":
        from .win_file_lock import WindowsFileLock
        return WindowsFileLock(path)
    if sys.platform.startswith("linux"):
        from .linux_file_lock import LinuxFileLock
        return LinuxFileLock(path)
    raise RuntimeError("This candidate provides only Windows and Linux file locks")
