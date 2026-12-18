import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from inner_harness.executor import PythonExecutor
from inner_harness.platforms import select_platform
from inner_harness.tools import ShellTool


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="inner-python-中文 ")
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.executor = PythonExecutor(sys.executable, select_platform())

    def execute(self, code, **kwargs):
        return self.executor.execute(code,self.workspace,kwargs.pop("cancel",threading.Event()),kwargs.pop("timeout",3),kwargs.pop("output_limit",4096))

    def test_unicode_code_and_paths_execute_with_empty_path_and_no_secret(self):
        os.environ["INNER_TEST_MODEL_SECRET"] = "must-not-reach-tool"
        self.addCleanup(os.environ.pop,"INNER_TEST_MODEL_SECRET",None)
        result = self.execute("import os,json; print(json.dumps({'text':'中文','path':os.environ.get('PATH'),'secret':os.environ.get('INNER_TEST_MODEL_SECRET')},ensure_ascii=False))")
        self.assertEqual(result["exitCode"],0)
        data = json.loads(result["stdout"])
        self.assertEqual(data,{"text":"中文","path":"","secret":None})
        self.assertTrue(result["cleanupVerified"])

    def test_missing_dependency_is_explicit_without_installation(self):
        result = self.execute("import inner_missing_library_92f15")
        self.assertEqual(result["errorKind"],"missing_dependency")
        self.assertNotEqual(result["exitCode"],0)

    def test_shell_requires_isolation_and_rejects_a_workdir_outside_workspace(self):
        tool = ShellTool(self.executor, self.workspace, 3, 4096)
        arguments = {'command': 'exit 0', 'description': 'Check exit status'}
        self.assertEqual(tool.execute(dict(arguments, workdir='..'), threading.Event())['error']['kind'],
                         'invalid_workdir')
        self.assertEqual(tool.execute(arguments, threading.Event())['errorKind'], 'sandbox_unavailable')

    def test_exception_is_reported(self):
        self.assertEqual(self.execute("raise ValueError('失败')")["errorKind"],"code_error")

    def test_utf8_output_is_bounded_without_partial_character(self):
        result = self.execute("print('中文'*10000)",output_limit=71)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["stdout"].encode("utf-8")),71)
        self.assertNotIn("\ufffd",result["stdout"])

    def test_timeout_terminates_descendant_range(self):
        result = self.execute("import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print(p.pid,flush=True); time.sleep(60)",timeout=1)
        self.assertEqual(result["errorKind"],"timeout")
        self.assertTrue(result["cleanupVerified"])
        pid = int(result["stdout"].strip())
        self.assertFalse(self.executor.platform.pid_running(pid))

    def test_parent_exit_does_not_leave_child_running(self):
        result = self.execute("import subprocess,sys; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print(p.pid,flush=True)")
        self.assertTrue(result["cleanupVerified"])
        self.assertFalse(self.executor.platform.pid_running(int(result["stdout"].strip())))

    def test_cancellation_actively_terminates_running_code(self):
        token = threading.Event()
        thread = threading.Timer(.7,token.set)
        thread.start()
        self.addCleanup(thread.cancel)
        start = time.monotonic()
        result = self.execute("import time; print('started',flush=True); time.sleep(60)",cancel=token,timeout=20)
        self.assertEqual(result["errorKind"],"cancelled")
        self.assertLess(time.monotonic()-start,5)
        self.assertTrue(result["cleanupVerified"])

    def test_relative_interpreter_is_rejected(self):
        with self.assertRaises(ValueError):
            PythonExecutor("python",select_platform())

    def test_failed_assignment_does_not_release_generated_code(self):
        actual = select_platform()
        scope_factory = actual.create_scope
        def rejecting_scope():
            scope = scope_factory()
            def reject(process):
                raise OSError("Deliberate assignment failure")
            scope.attach = reject
            return scope
        actual.create_scope = rejecting_scope
        self.executor = PythonExecutor(sys.executable, actual)
        result = self.execute("open('must-not-exist.txt','w').write('side effect')")
        self.assertEqual(result["errorKind"], "process_isolation_failed")
        self.assertFalse((self.workspace / "must-not-exist.txt").exists())
