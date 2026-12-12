import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('linux_layout_app', APP/'app.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
desktop_spec = importlib.util.spec_from_file_location('linux_layout_desktop', APP/'desktop.py')
desktop = importlib.util.module_from_spec(desktop_spec)
desktop_spec.loader.exec_module(desktop)


class LinuxLayoutTests(unittest.TestCase):
    def test_linux_runtime_has_bin_layout_and_windows_path_is_preserved(self):
        root = Path(tempfile.gettempdir())/'layout with spaces'
        choose = getattr(app, 'default_runtime', None)
        self.assertTrue(callable(choose), 'Platform runtime selection is missing')
        self.assertEqual(choose(root, 'linux'), root/'runtime-python/bin/python3')
        self.assertEqual(choose(root, 'win32'), root/'runtime-python/python.exe')

    def test_linux_service_selects_its_bundled_bwrap_without_windows_runner(self):
        with tempfile.TemporaryDirectory() as directory:
            application = Path(directory)/'app'
            runner = application/'native/bwrap'
            runner.parent.mkdir(parents=True)
            runner.write_bytes(b'layout placeholder')
            settings={'allow_code_execution':True,'base_url':'http://localhost:12345/v1','model_id':'fixture'}
            with mock.patch.object(app,'APP',application), mock.patch.object(app.sys,'platform','linux'), mock.patch.object(app,'AgentService') as service:
                app.service_from_settings(settings,'',Path(directory)/'data',Path(directory)/'runtime-python/bin/python3')
            config=service.call_args[0][0]
            self.assertEqual(config.get('sandbox_runner'),str(runner.resolve()))

    def test_linux_desktop_uses_xdg_data_without_localappdata(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(desktop.sys,'platform','linux'), mock.patch.dict(os.environ,{'XDG_DATA_HOME':directory},clear=True):
                self.assertEqual(desktop.installation_home(),Path(directory)/'InnerHarness')
            with mock.patch.object(desktop.sys,'platform','linux'), mock.patch.dict(os.environ,{'XDG_DATA_HOME':'relative/unsafe'},clear=True):
                with self.assertRaises(ValueError): desktop.installation_home()


if __name__=='__main__': unittest.main()
