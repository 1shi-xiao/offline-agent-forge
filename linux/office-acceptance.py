"""Common office behavior cases, with the separately frozen Linux runtime identity."""
import importlib.util
import json
from pathlib import Path
import platform
import sys

here=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('shared_office_acceptance',here/'base-acceptance.py')
base=importlib.util.module_from_spec(spec);spec.loader.exec_module(base)


class LinuxOfficeAcceptance(base.OfficeAcceptance):
    def test_frozen_base(self):
        import docx
        import lxml.etree
        manifest=json.loads((here/'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(platform.python_version(),manifest['python']['version'])
        self.assertEqual(docx.__version__,'1.2.0')
        self.assertEqual(lxml.etree.LXML_VERSION[:3],(6,0,2))


base.OfficeAcceptance=LinuxOfficeAcceptance
if __name__=='__main__':sys.exit(base.main())
