"""Win7-compatible Win32 primitives; no ConPTY or third-party FFI modules."""
import ctypes
import os
import time
from ctypes import wintypes

from .base import Platform, ProcessScope


class BasicLimit(ctypes.Structure):
    _fields_ = [("perProcessUserTime", ctypes.c_longlong), ("perJobUserTime", ctypes.c_longlong),
                ("limitFlags", wintypes.DWORD), ("minimumWorkingSetSize", ctypes.c_size_t),
                ("maximumWorkingSetSize", ctypes.c_size_t), ("activeProcessLimit", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priorityClass", wintypes.DWORD), ("schedulingClass", wintypes.DWORD)]


class IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in ("readOperations", "writeOperations", "otherOperations", "readBytes", "writeBytes", "otherBytes")]


class ExtendedLimit(ctypes.Structure):
    _fields_ = [("basic", BasicLimit), ("io", IoCounters), ("processMemoryLimit", ctypes.c_size_t),
                ("jobMemoryLimit", ctypes.c_size_t), ("peakProcessMemory", ctypes.c_size_t), ("peakJobMemory", ctypes.c_size_t)]


class Accounting(ctypes.Structure):
    _fields_ = [("totalUserTime", ctypes.c_longlong), ("totalKernelTime", ctypes.c_longlong),
                ("periodUserTime", ctypes.c_longlong), ("periodKernelTime", ctypes.c_longlong),
                ("pageFaults", wintypes.DWORD), ("totalProcesses", wintypes.DWORD),
                ("activeProcesses", wintypes.DWORD), ("terminatedProcesses", wintypes.DWORD)]


class OsVersion(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("major", wintypes.DWORD), ("minor", wintypes.DWORD),
                ("build", wintypes.DWORD), ("platform", wintypes.DWORD), ("servicePack", wintypes.WCHAR * 128)]


def actual_windows_version():
    if os.name != "nt":
        raise RuntimeError("Windows provider requires Windows")
    library = ctypes.WinDLL("ntdll", use_last_error=True)
    function = library.RtlGetVersion
    function.argtypes = [ctypes.POINTER(OsVersion)]
    function.restype = ctypes.c_long
    version = OsVersion()
    version.size = ctypes.sizeof(version)
    if function(ctypes.byref(version)) != 0:
        raise OSError("Cannot establish actual Windows version")
    return (version.major, version.minor, version.build)


def kernel():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    bindings = {
        "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
        "SetInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        "QueryInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p], wintypes.BOOL),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
        "OpenProcess": ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        "GetExitCodeProcess": ([wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
    }
    for name, definition in bindings.items():
        function = getattr(api, name)
        function.argtypes, function.restype = definition
    return api


class WindowsJob(ProcessScope):
    def __init__(self):
        self.api = kernel()
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimit()
        limits.basic.limitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; breakaway is not allowed.
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            code = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(code)

    def attach(self, process):
        # CPython's retained native process handle; never release bootstrap if assignment fails.
        handle = getattr(process, "_handle", None)
        if handle is None or not self.api.AssignProcessToJobObject(self.handle, int(handle)):
            raise OSError("Cannot assign tool bootstrap to Windows Job; execution refused")

    def terminate(self):
        if self.handle and not self.api.TerminateJobObject(self.handle, 1):
            code = ctypes.get_last_error()
            raise ctypes.WinError(code)

    def wait_empty(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            counters = Accounting()
            if not self.api.QueryInformationJobObject(self.handle, 1, ctypes.byref(counters), ctypes.sizeof(counters), None):
                return False
            if counters.activeProcesses == 0:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


class WindowsPlatform(Platform):
    name = "windows"

    def create_scope(self):
        return WindowsJob()

    def pid_running(self, pid):
        api = kernel()
        handle = api.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION, Vista+.
        if not handle:
            if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER: PID does not exist.
                return False
            return True  # Access denied is not proof of exit.
        try:
            code = wintypes.DWORD()
            return not api.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259
        finally:
            api.CloseHandle(handle)

    def identity(self):
        major, minor, build = actual_windows_version()
        return {"provider": self.name, "os": "Windows", "major": major, "minor": minor, "build": build,
                "containment": "win32-job", "sandbox": False, "nestedJobSupport": major >= 8 or major >= 10 or (major == 6 and minor >= 2)}
