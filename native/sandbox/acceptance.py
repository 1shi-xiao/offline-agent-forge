"""Scratch-only acceptance entry, also runnable by pythonw.exe on Win7."""
import ctypes
import io
import json
import os
import sys
import threading
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / 'backend'), str(root / 'backend' / 'tests')]
from test_sandbox import SandboxTests

stream = io.StringIO()
suite = unittest.defaultTestLoader.loadTestsFromTestCase(SandboxTests)
outcome = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
facts = {'python': sys.version, 'windows': list(sys.getwindowsversion()[:3]),
         'testsRun': outcome.testsRun, 'testsPassed': outcome.wasSuccessful(), 'output': stream.getvalue()}
from ctypes import wintypes
adv = ctypes.WinDLL('advapi32', use_last_error=True)
kernel = ctypes.WinDLL('kernel32', use_last_error=True)
kernel.GetCurrentProcess.restype = wintypes.HANDLE
adv.OpenProcessToken.argtypes = [wintypes.HANDLE,wintypes.DWORD,ctypes.POINTER(wintypes.HANDLE)]
adv.GetTokenInformation.argtypes = [wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(wintypes.DWORD)]
token = wintypes.HANDLE()
if adv.OpenProcessToken(kernel.GetCurrentProcess(),8,ctypes.byref(token)):
    elevated, needed = wintypes.DWORD(), wintypes.DWORD()
    if adv.GetTokenInformation(token,20,ctypes.byref(elevated),4,ctypes.byref(needed)):
        facts['parentElevated'] = bool(elevated.value)
    kernel.CloseHandle(token)
case = SandboxTests()
case.setUp()
try:
    result = case.run_code("from docx import Document; import lxml.etree; d=Document(); d.add_paragraph('中文沙盒验收'); d.save('中文.docx'); assert Document('中文.docx').paragraphs[0].text=='中文沙盒验收'; print('docx-lxml-ok')")
    facts['docx'] = result
finally:
    case.doCleanups()
destination = Path(sys.argv[1]) if len(sys.argv)>1 else root / 'sandbox-acceptance.json'
destination.write_text(json.dumps(facts,ensure_ascii=False,indent=2),encoding='utf-8')
if sys.stdout is not None:
    print(json.dumps({'passed': facts['testsPassed'], 'docxError': facts['docx']['errorKind'], 'report': str(destination)}))
sys.exit(0 if facts['testsPassed'] and facts['docx']['errorKind'] is None else 1)
