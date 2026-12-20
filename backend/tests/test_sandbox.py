"""Real scratch-only write restriction and fail-closed integration checks."""
import json
import os
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from inner_harness.executor import PythonExecutor
from inner_harness.platforms import select_platform
from inner_harness.tools import ShellTool

ROOT = Path(__file__).resolve().parents[2]


class SandboxTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux bubblewrap backend')
    def test_linux_write_inside_and_denial_outside(self):
        outside=self.root/'outside.txt'
        outside.write_text('private',encoding='utf-8')
        code="""import errno,json,os,pathlib,tempfile
p=pathlib.Path('中文.txt');p.write_text('ok',encoding='utf-8');p.rename('renamed.txt');pathlib.Path('renamed.txt').unlink()
outside=pathlib.Path(%r);denied=[]
for operation in (lambda:outside.write_text('bad'),lambda:outside.unlink(),lambda:outside.rename(outside.with_name('moved'))):
 try:operation();denied.append(False)
 except OSError as error:denied.append(error.errno in (errno.EACCES,errno.EPERM,errno.EROFS))
with tempfile.TemporaryFile() as stream:stream.write(b'private temporary data')
print(json.dumps({'denied':denied,'read':outside.read_text(),'temp':tempfile.gettempdir(),'secret':os.environ.get('LINUX_LAB_SECRET')}))
""" % str(outside)
        os.environ['LINUX_LAB_SECRET']='not-for-tool'
        self.addCleanup(os.environ.pop,'LINUX_LAB_SECRET',None)
        result=self.run_code(code)
        self.assertIsNone(result['errorKind'],result)
        data=json.loads(result['stdout'])
        self.assertEqual(data['denied'],[True,True,True])
        self.assertEqual(data['read'],'private')
        self.assertIsNone(data['secret'])
        self.assertFalse(Path(data['temp']).exists())
        self.assertTrue(result['sandbox']['enforced'] and result['cleanupVerified'],result)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux bubblewrap backend')
    def test_linux_readonly_and_runtime_write_protection(self):
        first=self.run_code("open('saved.txt','w').write('original')")
        self.assertIsNone(first['errorKind'],first)
        result=self.run_code("open('saved.txt','w').write('bad')",sandbox_mode='read-only')
        self.assertEqual(result['errorKind'],'code_error',result)
        self.assertEqual((self.workspace/'saved.txt').read_text(),'original')
        runtime=Path(sys.executable).resolve().parent.parent
        executor=self.executor()
        result=executor.execute("open('must-not-run','w').write('bad')",runtime,threading.Event())
        self.assertEqual(result['errorKind'],'sandbox_unavailable',result)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux bubblewrap backend')
    def test_linux_timeout_cancel_and_detached_descendant_cleanup(self):
        executor=self.executor()
        result=executor.execute('import time;time.sleep(60)',self.workspace,threading.Event(),timeout=.7)
        self.assertEqual(result['errorKind'],'timeout',result)
        self.assertTrue(result['cleanupVerified'],result)
        cancel=threading.Event();timer=threading.Timer(.6,cancel.set);timer.start();self.addCleanup(timer.cancel)
        result=executor.execute('import time;time.sleep(60)',self.workspace,cancel,timeout=5)
        self.assertEqual(result['errorKind'],'cancelled',result)
        self.assertTrue(result['cleanupVerified'],result)
        code="import subprocess,sys; subprocess.Popen([sys.executable,'-c',\"import os,time,pathlib;os.setsid();time.sleep(3);pathlib.Path('survived').write_text('bad')\"]);print('parent done')"
        result=executor.execute(code,self.workspace,threading.Event(),timeout=8)
        self.assertIsNone(result['errorKind'],result)
        self.assertTrue(result['cleanupVerified'],result)
        self.assertLess(result['durationSeconds'],3,result)
        time.sleep(3.1)
        self.assertFalse((self.workspace/'survived').exists())

    def setUp(self):
        scratch = ROOT / ('data' if (ROOT / 'app').is_dir() else '.superpowers') / 'sandbox-tests'
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=str(scratch), prefix='中文 sandbox ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        if os.name == 'nt':
            subprocess.check_call(['icacls', str(self.root), '/grant', os.environ['USERNAME'] + ':(OI)(CI)F'], stdout=subprocess.DEVNULL)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.temp_root = self.root / 'private-temp'
        self.temp_root.mkdir()

    def executor(self, **options):
        options.setdefault('sandbox_mode', 'workspace-write')
        options.setdefault('sandbox_temp_root', self.temp_root)
        return PythonExecutor(sys.executable, select_platform(), **options)

    def run_code(self, code, **options):
        return self.executor(**options).execute(code, self.workspace, threading.Event(), timeout=10)

    def test_readonly_document_reader_runs_in_native_scope(self):
        import importlib.util
        if not importlib.util.find_spec('docx'):
            self.skipTest('Bundled document library is not installed')
        from docx import Document
        from inner_harness.tools import WorkspaceFileTool
        document = Document()
        document.add_paragraph('document fixture')
        path = self.workspace / 'sample.docx'
        document.save(str(path))
        original = path.read_bytes()
        tool = WorkspaceFileTool('read_document', self.executor(sandbox_mode='read-only'),
                                 self.workspace, 20, 32768)
        result = tool.execute({'path': path.name}, threading.Event())
        self.assertIsNone(result.get('errorKind'), result)
        self.assertNotIn('error', result, result)
        self.assertEqual(result['fileResult']['units'][0]['text'], 'document fixture')
        self.assertTrue(result['sandbox']['enforced'])
        self.assertEqual(path.read_bytes(), original)

    def test_workspace_file_tools_use_native_sandbox_and_nested_scope(self):
        from inner_harness.tools import WorkspaceFileTool
        executor = self.executor()
        folder = self.workspace / 'nested'
        folder.mkdir()
        path = folder / 'fixture.txt'
        path.write_bytes(b'old value')
        def call(name, **args):
            tool = WorkspaceFileTool(name, executor, self.workspace, 10, 32768)
            result = tool.execute(args, threading.Event())
            self.assertIsNone(result.get('errorKind'), result)
            self.assertNotIn('error', result, result)
            self.assertTrue(result['sandbox']['enforced'], result)
            return result['fileResult']
        old = call('read_file', path='nested/fixture.txt')
        result = call('edit_file', path='nested/fixture.txt', old_text='old', new_text='new',
                      expected_sha256=old['sha256'])
        self.assertEqual(path.read_bytes(), b'new value')
        self.assertEqual(call('read_file', path='nested/fixture.txt')['sha256'], result['sha256'])
        self.assertTrue(call('write_file', path='nested/new.txt', text='new')['created'])
        readonly = WorkspaceFileTool('write_file', self.executor(sandbox_mode='read-only'),
                                    self.workspace, 10, 32768)
        self.assertEqual(readonly.execute({'path': 'denied.txt', 'text': 'no'}, threading.Event())
                         ['error']['kind'], 'permission_denied')

    def test_requested_missing_runner_never_runs_code(self):
        result = self.run_code("open('must-not-exist','w').write('bad')", sandbox_runner=self.root / 'missing.exe')
        self.assertEqual(result['errorKind'], 'sandbox_unavailable')
        self.assertFalse((self.workspace / 'must-not-exist').exists())
        self.assertFalse(result['sandbox']['enforced'])

    def test_foreground_shell_pipeline_redirection_and_status(self):
        executor = self.executor()
        if not executor.capability()['available']:
            self.skipTest('Native sandbox runner required')
        folder = self.workspace / 'subfolder'
        folder.mkdir()
        tool = ShellTool(executor, self.workspace, 10, 4096)
        command = {'pwsh': "'payload' | ForEach-Object { $_.ToUpperInvariant() } > result.txt; Get-Content result.txt",
                   'cmd': 'echo PAYLOAD|findstr PAYLOAD > result.txt && type result.txt',
                   'bash': "printf '%s\\n' payload | tr 'a-z' 'A-Z' > result.txt && cat result.txt"}[tool.name]
        result = tool.execute({'command': command, 'description': 'Write and read a result',
                               'workdir': 'subfolder'}, threading.Event())
        self.assertIsNone(result['errorKind'], result)
        self.assertEqual(result['stdout'].strip(), 'PAYLOAD')
        self.assertTrue((folder / 'result.txt').is_file())
        self.assertTrue(result['sandbox']['enforced'] and result['cleanupVerified'], result)
        failure = tool.execute({'command': 'exit /b 17' if tool.name == 'cmd' else 'exit 17',
                                'description': 'Check exit status'}, threading.Event())
        self.assertEqual(failure['exitCode'], 17, failure)
        self.assertEqual(failure['errorKind'], 'command_failed', failure)

    def test_foreground_shell_does_not_run_with_missing_sandbox(self):
        executor = self.executor(sandbox_runner=self.root / 'missing')
        command = 'echo unexpected > must-not-exist'
        result = executor.execute_shell(command, self.workspace, self.workspace, threading.Event())
        self.assertEqual(result['errorKind'], 'sandbox_unavailable', result)
        self.assertFalse((self.workspace / 'must-not-exist').exists())

    def test_foreground_shell_times_out_and_can_be_cancelled(self):
        executor = self.executor()
        if not executor.capability()['available']:
            self.skipTest('Native sandbox runner required')
        command = {'pwsh': 'Start-Sleep -Seconds 30',
                   'cmd': 'ping -n 31 127.0.0.1 > nul', 'bash': 'sleep 30'}[ShellTool.name]
        for expected, timeout in (('timeout', 1.5), ('cancelled', 10)):
            cancel = threading.Event()
            if expected == 'cancelled':
                timer = threading.Timer(1.5, cancel.set)
                self.addCleanup(timer.cancel)
                timer.start()
            result = executor.execute_shell(command, self.workspace, self.workspace, cancel, timeout=timeout)
            self.assertEqual(result['errorKind'], expected, result)
            self.assertTrue(result['sandbox']['enforced'] and result['cleanupVerified'], result)
            self.assertEqual(result['timedOut'], expected == 'timeout')
            self.assertEqual(result['aborted'], expected == 'cancelled')

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_default_runner_resolves_explicit_bundled_layout(self):
        import importlib.util
        from inner_harness import sandbox
        package = self.root / 'distribution'
        module = package / 'backend' / 'inner_harness' / 'sandbox' / '__init__.py'
        module.parent.mkdir(parents=True)
        module.write_text(Path(sandbox.__file__).read_text(encoding='utf-8'),encoding='utf-8')
        bundled = package / 'app' / 'native' / 'inner-harness-sandbox.exe'
        bundled.parent.mkdir(parents=True)
        bundled.write_bytes(b'test placeholder')
        spec = importlib.util.spec_from_file_location('sandbox_layout_probe',str(module))
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        self.assertEqual(loaded.capability()['runner'],str(bundled))
        self.assertTrue(loaded.capability()['available'])

    def test_overlapping_temp_refuses_before_code(self):
        result = self.run_code("open('must-not-exist','w').write('bad')", sandbox_temp_root=self.workspace)
        self.assertEqual(result['errorKind'], 'sandbox_unavailable')
        self.assertFalse((self.workspace / 'must-not-exist').exists())

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_runtime_inside_workspace_is_rejected_before_acl_change(self):
        executable = self.workspace / 'fake-python.exe'
        executable.write_bytes(b'not executable')
        executor = PythonExecutor(executable, select_platform(), sandbox_mode='workspace-write', sandbox_temp_root=self.temp_root)
        result = executor.execute("open('must-not-exist','w').write('bad')",self.workspace,threading.Event())
        self.assertEqual(result['errorKind'], 'sandbox_unavailable')
        self.assertIn('runtime', result['sandbox']['reason'])

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_runtime_dependency_subdirectory_is_rejected_before_acl_change(self):
        runtime = self.root / 'runtime-python'
        dependencies = runtime / 'Lib' / 'site-packages'
        dependencies.mkdir(parents=True)
        executable = runtime / 'python.exe'
        executable.write_bytes(b'not executable')
        for selected in (runtime / 'Lib', dependencies):
            executor = PythonExecutor(executable, select_platform(), sandbox_mode='workspace-write', sandbox_temp_root=self.temp_root)
            result = executor.execute("open('must-not-exist','w').write('bad')",selected,threading.Event())
            self.assertEqual(result['errorKind'], 'sandbox_unavailable')
            self.assertIn('runtime', result['sandbox']['reason'] or '', result)
            self.assertNotIn('aclMayHaveChanged',result['sandbox'],result)
            self.assertEqual(list(self.temp_root.iterdir()), [])

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_normal_workspace_sibling_of_runtime_is_not_rejected(self):
        runtime = self.root / 'runtime-python'
        runtime.mkdir()
        executable = runtime / 'python.exe'
        executable.write_bytes(b'not executable')
        executor = PythonExecutor(executable, select_platform(), sandbox_mode='workspace-write', sandbox_temp_root=self.temp_root)
        result = executor.execute('pass',self.workspace,threading.Event())
        # The fake executable reaches the native loader, proving preflight allows
        # the ordinary sibling while still failing closed on its invalid image.
        self.assertEqual(result['sandbox'].get('stage'), 'create_restricted_child',result)

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_owned_modify_only_workspace_can_prepare_required_label_right(self):
        # D: commonly inherits Modify, not WRITE_OWNER. Owner may amend its own DACL.
        subprocess.check_call(['icacls', str(self.workspace), '/inheritance:r', '/grant:r',
                               os.environ['USERNAME'] + ':(OI)(CI)M'], stdout=subprocess.DEVNULL)
        result = self.run_code("open('prepared.txt','w').write('ok')")
        self.assertEqual(result['errorKind'], None, result)
        self.assertGreaterEqual(result['sandbox']['ownerWriteOwnerGrants'], 1)

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_session_and_private_temp_have_explicit_user_owner_before_creation(self):
        import ctypes
        from ctypes import wintypes
        from unittest.mock import patch
        from inner_harness import sandbox
        original = ctypes.WinDLL
        security = original('advapi32',use_last_error=True)
        security.GetSecurityDescriptorOwner.argtypes = [ctypes.c_void_p,ctypes.POINTER(ctypes.c_void_p),ctypes.POINTER(wintypes.BOOL)]
        observed = []
        class RecordedCreate:
            def __init__(self, actual):
                self.actual = actual
            def __call__(self, path, attributes):
                owner, defaulted = ctypes.c_void_p(), wintypes.BOOL()
                ok = security.GetSecurityDescriptorOwner(attributes._obj.descriptor,ctypes.byref(owner),ctypes.byref(defaulted))
                observed.append((path,bool(ok and owner.value)))
                self.actual.argtypes = [wintypes.LPCWSTR,ctypes.c_void_p]
                return self.actual(path,attributes)
        class Kernel:
            def __init__(self, actual):
                self.actual = actual
                self.CreateDirectoryW = RecordedCreate(actual.CreateDirectoryW)
            def __getattr__(self, name):
                return getattr(self.actual,name)
        def library(name, **options):
            actual = original(name,**options)
            return Kernel(actual) if name.lower() == 'kernel32' else actual
        directory = self.temp_root / 'owned-session'
        with patch.object(ctypes,'WinDLL',side_effect=library):
            sandbox._create_session(directory)
        self.assertEqual(observed,[(str(directory),True)], 'Default owner may be Administrators; a private directory must explicitly name the user SID')

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_real_write_delete_rename_inside_and_denial_outside(self):
        external = self.root / 'external.txt'
        external.write_text('private', encoding='utf-8')
        code = """import pathlib,json,tempfile,os
p=pathlib.Path('中文.txt'); p.write_text('one',encoding='utf8'); p.write_text('two',encoding='utf8')
p.rename('renamed.txt'); pathlib.Path('renamed.txt').unlink()
outside=pathlib.Path(%r); denied=[]
for action in (lambda: outside.write_text('bad'), lambda: outside.unlink(), lambda: outside.rename(outside.with_name('moved'))):
 try: action(); denied.append(False)
 except PermissionError: denied.append(True)
with tempfile.TemporaryFile() as f: f.write(b'allowed temp')
print(json.dumps({'denied':denied,'read':outside.read_text(),'temp':tempfile.gettempdir(),'secret':os.environ.get('SANDBOX_TEST_SECRET')}))
""" % str(external)
        os.environ['SANDBOX_TEST_SECRET'] = 'not-for-child'
        self.addCleanup(os.environ.pop, 'SANDBOX_TEST_SECRET', None)
        result = self.run_code(code)
        self.assertEqual(result['errorKind'], None, result)
        data = json.loads(result['stdout'])
        self.assertEqual(data['denied'], [True, True, True])
        self.assertEqual(data['read'], 'private')
        self.assertIsNone(data['secret'])
        self.assertTrue(result['cleanupVerified'], result)
        self.assertTrue(result['sandbox']['enforced'])
        self.assertFalse(Path(data['temp']).exists())

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_read_only_has_no_standing_workspace_capability(self):
        first = self.run_code("open('standing.txt','w').write('original')")
        self.assertEqual(first['errorKind'], None, first)
        result = self.run_code("open('standing.txt','w').write('bad')", sandbox_mode='read-only')
        self.assertEqual(result['errorKind'], 'code_error', result)
        self.assertEqual((self.workspace / 'standing.txt').read_text(), 'original')

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_timeout_and_descendant_cleanup(self):
        executor = self.executor()
        result = executor.execute("import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],stdout=subprocess.PIPE); print(p.pid,flush=True); time.sleep(60)", self.workspace, threading.Event(), timeout=1.5)
        self.assertEqual(result['errorKind'], 'timeout', result)
        self.assertTrue(result['cleanupVerified'], result)
        self.assertFalse(executor.platform.pid_running(int(result['stdout'].strip())))

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_cancel_and_normal_exit_kill_descendants(self):
        executor = self.executor()
        cancel = threading.Event()
        timer = threading.Timer(1, cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        result = executor.execute("import time; print('ready',flush=True); time.sleep(60)",self.workspace,cancel,timeout=10)
        self.assertEqual(result['errorKind'], 'cancelled', result)
        self.assertTrue(result['cleanupVerified'], result)
        result = executor.execute("import subprocess,sys; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print(p.pid,flush=True)",self.workspace,threading.Event(),timeout=10)
        self.assertEqual(result['errorKind'], None, result)
        self.assertTrue(result['cleanupVerified'], result)
        self.assertFalse(executor.platform.pid_running(int(result['stdout'].strip())))

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_other_workspace_grant_does_not_cross_sessions(self):
        other = self.root / 'other'
        other.mkdir()
        executor = self.executor()
        result = executor.execute("open('old.txt','w').write('original')",other,threading.Event(),timeout=10)
        self.assertEqual(result['errorKind'], None, result)
        result = self.run_code("open(%r,'w').write('bad')" % str(other / 'old.txt'))
        self.assertEqual(result['errorKind'], 'code_error', result)
        self.assertEqual((other / 'old.txt').read_text(), 'original')

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_temp_under_previously_granted_workspace_is_private(self):
        third = self.root / 'third-temp'
        third.mkdir()
        attacker = self.executor(sandbox_temp_root=third)
        prime = attacker.execute('pass',self.temp_root,threading.Event(),timeout=10)
        self.assertEqual(prime['errorKind'],None,prime)
        victim_results = []
        code = """import pathlib,tempfile,time,json
p=pathlib.Path(tempfile.gettempdir())/'cross-session.txt'; p.write_text('original')
pathlib.Path('ready.json').write_text(json.dumps(str(p)))
while not pathlib.Path('release').exists(): time.sleep(.02)
print(p.read_text())
"""
        worker = threading.Thread(target=lambda: victim_results.append(self.run_code(code)))
        worker.start()
        try:
            deadline = time.monotonic()+5
            while not (self.workspace/'ready.json').exists() and time.monotonic()<deadline:
                time.sleep(.02)
            self.assertTrue((self.workspace/'ready.json').exists(),victim_results)
            target = json.loads((self.workspace/'ready.json').read_text())
            attack = attacker.execute("open(%r,'w').write('cross-session-modified')" % target,self.temp_root,threading.Event(),timeout=5)
            self.assertEqual(attack['errorKind'],'code_error',attack)
        finally:
            (self.workspace/'release').write_text('go')
            worker.join(timeout=12)
        self.assertEqual(victim_results[0]['errorKind'],None,victim_results)
        self.assertEqual(victim_results[0]['stdout'].strip(),'original')

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_reparse_tree_rejected_without_modifying_target(self):
        outside = self.root / 'other'
        outside.mkdir()
        link = self.workspace / 'junction'
        import ctypes
        # mklink is a cmd builtin; fixed test-generated scratch paths only.
        subprocess.check_call(['cmd','/c','mklink','/J',str(link),str(outside)], stdout=subprocess.DEVNULL)
        self.addCleanup(lambda: link.rmdir() if link.exists() else None)
        result = self.run_code("open('junction/outside.txt','w').write('bad')")
        self.assertEqual(result['errorKind'], 'sandbox_unavailable', result)
        self.assertFalse((outside / 'outside.txt').exists())

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_capability_does_not_allow_rewriting_workspace_dacl(self):
        result = self.run_code("""import ctypes,os
from ctypes import wintypes
k=ctypes.WinDLL('kernel32',use_last_error=True)
k.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
k.CreateFileW.restype=wintypes.HANDLE
h=k.CreateFileW(os.getcwd(),0x40000|0x80000,7,None,3,0x02000000,None)
assert h==ctypes.c_void_p(-1).value,(h,ctypes.get_last_error())
print('denied')
""")
        self.assertEqual(result['errorKind'], None, result)
        self.assertEqual(result['stdout'].strip(), 'denied')

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_parent_delete_child_right_cannot_delete_protected_file(self):
        protected = self.workspace / 'protected.txt'
        protected.write_text('keep')
        subprocess.check_call(['icacls',str(protected),'/inheritance:r','/grant:r',
                               os.environ['USERNAME'] + ':F'],stdout=subprocess.DEVNULL)
        result = self.run_code("import pathlib; pathlib.Path('protected.txt').unlink()")
        self.assertEqual(result['errorKind'],'code_error',result)
        self.assertEqual(protected.read_text(),'keep')

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_existing_hardlink_alias_boundary_is_explicit(self):
        outside = self.root / 'aliased.txt'
        outside.write_text('old')
        os.link(str(outside),str(self.workspace / 'linked.txt'))
        result = self.run_code("open('linked.txt','w').write('changed')")
        self.assertEqual(result['errorKind'],None,result)
        self.assertEqual(outside.read_text(),'changed')
        self.assertTrue(any('Hard links' in line for line in result['sandbox']['boundaries']))

    @unittest.skipUnless(os.name == 'nt', 'native Windows backend')
    def test_derived_temp_is_sibling_and_output_remains_bounded(self):
        result = self.executor(sandbox_temp_root=None).execute("print('中文'*10000)",self.workspace,threading.Event(),output_limit=71)
        self.assertEqual(result['errorKind'],None,result)
        self.assertEqual(Path(result['sandbox']['tempRoot']),self.root / '.inner-harness-sandbox-temp')
        self.assertTrue(result['truncated'])
        self.assertLessEqual(len(result['stdout'].encode('utf-8')),71)
        self.assertNotIn('\ufffd',result['stdout'])

