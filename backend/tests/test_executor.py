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

    def test_file_tools_read_search_edit_and_conflict(self):
        from inner_harness.tools import WorkspaceFileTool
        def call(name, **args):
            tool = WorkspaceFileTool(name, self.executor, self.workspace, 5, 32768)
            result = tool.execute(args, threading.Event())
            self.assertIsNone(result.get('errorKind'), result)
            return result
        created = call('write_file', path='中文.txt', text='第一行\r\nsecond\r\n')
        self.assertTrue(created['fileResult']['created'])
        listed = call('list_dir', path='.')
        self.assertIn('中文.txt', [row['name'] for row in listed['fileResult']['entries']])
        read = call('read_file', path='中文.txt', start_line=2, max_lines=1)['fileResult']
        self.assertEqual(read['text'], 'second\r\n')
        matches = call('search_files', path='.', query='second')['fileResult']['matches']
        self.assertEqual([(row['path'], row['line']) for row in matches], [('中文.txt', 2)])
        changed = call('edit_file', path='中文.txt', old_text='second', new_text='changed',
                       expected_sha256=read['sha256'])
        self.assertNotIn('error', changed)
        self.assertEqual((self.workspace / '中文.txt').read_bytes(), '第一行\r\nchanged\r\n'.encode('utf8'))
        current = call('read_file', path='中文.txt')['fileResult']
        original_stat = (self.workspace / '中文.txt').stat()
        (self.workspace / '中文.txt').write_bytes('第一行\r\nreplace\r\n'.encode('utf-8'))
        os.utime(str(self.workspace / '中文.txt'), ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        self.assertEqual(call('edit_file', path='中文.txt', old_text='replace', new_text='wrong',
                              expected_sha256=current['sha256'])['error']['kind'], 'conflict')
        stale = call('edit_file', path='中文.txt', old_text='changed', new_text='wrong',
                     expected_sha256=read['sha256'])
        self.assertEqual(stale['error']['kind'], 'conflict')
        self.assertEqual(call('write_file', path='中文.txt', text='wrong')['error']['kind'], 'conflict')

    def test_file_tools_reject_escape_hardlinks_and_cancelled_writes(self):
        from inner_harness.tools import WorkspaceFileTool
        outside = self.workspace.parent / ('outside-' + self.workspace.name)
        outside.write_bytes(b'preserve')
        self.addCleanup(outside.unlink)
        read = WorkspaceFileTool('read_file', self.executor, self.workspace, 5, 32768)
        write = WorkspaceFileTool('write_file', self.executor, self.workspace, 5, 32768)
        for path in ('../' + outside.name, str(outside), 'NUL', 'file.txt:stream', '.git/config'):
            result = read.execute({'path': path}, threading.Event())
            self.assertIn('error', result, path)
        alias = self.workspace / 'alias'
        try:
            os.link(str(outside), str(alias))
        except OSError:
            pass
        else:
            result = write.execute({'path': 'alias', 'text': 'changed'}, threading.Event())
            self.assertIn('error', result)
            self.assertEqual(outside.read_bytes(), b'preserve')
        cancel = threading.Event()
        cancel.set()
        result = write.execute({'path': 'new.txt', 'text': 'cancelled'}, cancel)
        self.assertFalse((self.workspace / 'new.txt').exists())
        self.assertTrue(result.get('error') or result.get('errorKind'))

    def test_document_reader_rejects_malformed_and_unsupported_inputs(self):
        from inner_harness.tools import WorkspaceFileTool
        tool = WorkspaceFileTool('read_document', self.executor, self.workspace, 10, 32768)
        (self.workspace / 'bad.docx').write_bytes(b'not a document')
        (self.workspace / 'text.txt').write_bytes(b'text')
        for path, expected in (('bad.docx', 'invalid_document'), ('text.txt', 'unsupported_document'),
                               ('../outside.pdf', 'invalid_path')):
            result = tool.execute({'path': path}, threading.Event())
            self.assertEqual(result['error']['kind'], expected, result)
        result = tool.execute({'path': 'bad.docx', 'sheet': 'Sheet1'}, threading.Event())
        self.assertEqual(result['error']['kind'], 'invalid_arguments')

    def test_document_reader_all_installed_office_formats_and_pagination(self):
        import importlib.util
        if not all(importlib.util.find_spec(name) for name in ('docx', 'openpyxl', 'pptx', 'reportlab', 'pypdf')):
            self.skipTest('Full office capability pack is not installed')
        from docx import Document
        from openpyxl import Workbook
        from pptx import Presentation
        from reportlab.pdfgen import canvas
        from inner_harness.tools import WorkspaceFileTool
        tool = WorkspaceFileTool('read_document', self.executor, self.workspace, 20, 32768)
        def read(path, **kwargs):
            result = tool.execute(dict(kwargs, path=path), threading.Event())
            self.assertNotIn('error', result, result)
            self.assertIsNone(result.get('errorKind'), result)
            return result['fileResult']
        document = Document()
        document.add_paragraph('中文标题')
        table = document.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text = 'item'
        table.rows[0].cells[1].text = 'value'
        document.add_paragraph('中文' * 4000)
        docpath = self.workspace / '报告.docx'
        document.save(str(docpath))
        before = docpath.read_bytes()
        first = read(docpath.name, max_units=2)
        self.assertEqual([unit['kind'] for unit in first['units']], ['paragraph', 'table'])
        self.assertIn('item | value', first['units'][1]['text'])
        self.assertEqual(first['nextUnit'], 3)
        page = read(docpath.name, start_unit=3)
        self.assertEqual(page['nextUnit'], 3)
        unit = page['units'][0]
        self.assertGreater(unit['nextChar'], 0)
        following = read(docpath.name, start_unit=3, start_char=unit['nextChar'])['units'][0]
        self.assertEqual(following['startChar'], len(unit['text']))
        self.assertEqual(docpath.read_bytes(), before)
        book = Workbook()
        book.active.append(['one', 2, '=B1*2'])
        sheet = book.create_sheet('数据')
        sheet.append(['设备', 42])
        book.save(str(self.workspace / 'data.xlsx'))
        result = read('data.xlsx')
        self.assertEqual(result['sheetNames'], ['Sheet', '数据'])
        self.assertIn('=B1*2', result['units'][0]['text'])
        result = read('data.xlsx', sheet='数据')
        self.assertIn('设备 | 42', result['units'][0]['text'])
        self.assertIsNone(result['nextUnit'])
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[0])
        slide.shapes.title.text = '汇报内容'
        deck.save(str(self.workspace / 'slides.pptx'))
        self.assertIn('汇报内容', read('slides.pptx')['units'][0]['text'])
        pdf = canvas.Canvas(str(self.workspace / 'doc.pdf'))
        pdf.drawString(30, 500, 'Page One')
        pdf.showPage()
        pdf.drawString(30, 500, 'Page Two')
        pdf.save()
        self.assertIn('Page Two', read('doc.pdf', start_unit=2, max_units=1)['units'][0]['text'])
        self.assertEqual(read('doc.pdf', start_unit=3)['units'], [])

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
