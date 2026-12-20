import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from builder.export import export_source


class ExportTests(unittest.TestCase):
    def setUp(self):
        (ROOT/'.superpowers').mkdir(exist_ok=True)

    def test_export_contains_tests_and_configs_but_no_experimental_records(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT/'.superpowers')) as temp:
            output=Path(temp)/'source.zip'
            export_source(output)
            with zipfile.ZipFile(str(output)) as archive:
                names=archive.namelist()
                for name in ('LICENSE','builder/server.py','builder/recipes/catalog.json','backend/inner_harness/loop.py',
                             'backend/inner_harness/workspace_files.py','backend/inner_harness/skills.py','backend/inner_harness/knowledge.py',
                             'lab/vm-path-guard.ps1','backend/tests/test_context.py','builder/tests/test_export.py'):
                    self.assertIn('InnerHarness-source/'+name,names)
                for name in names:
                    self.assertNotIn('/research/',name)
                    self.assertNotIn('/artifacts/',name)
                    self.assertNotIn('/.private/',name)
                    self.assertFalse(name.endswith(('acceptance-results.json','.png','.jpg','.pyc','.log','.exe')))
                manifest=json.loads(archive.read('InnerHarness-source/source-inventory.json'))
                self.assertEqual(manifest['projectLicense'],'MIT')
                for row in manifest['files']:
                    self.assertEqual(hashlib.sha256(archive.read('InnerHarness-source/'+row['path'])).hexdigest(),row['sha256'])
            with self.assertRaises(FileExistsError):export_source(output)

    def test_export_rejects_traversal_records_and_missing_allowlisted_files(self):
        for bad in ('../outside.txt','research/results/report.md','backend/config.local.json',
                    'backend/.private/key.txt','builder/missing.py'):
            with self.subTest(bad=bad),tempfile.TemporaryDirectory(dir=str(ROOT/'.superpowers')) as temp:
                root=Path(temp);(root/'builder').mkdir()
                (root/'builder/public-source.json').write_text(json.dumps({'schemaVersion':1,'groups':{'platform':[bad]}}),encoding='utf-8')
                with self.assertRaises((ValueError,FileNotFoundError)):export_source(root/'out.zip',root=root)
                self.assertFalse((root/'out.zip').exists())


if __name__=='__main__':unittest.main()
