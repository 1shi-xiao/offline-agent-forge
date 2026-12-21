"""Offline package integrity tests; fixtures never contact a model or network."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import warnings
import zipfile

SOURCE = Path(__file__).resolve().parents[1]


def module(name):
    path = SOURCE / (name + '.py')
    if not path.is_file():
        raise AssertionError('Required package implementation missing: ' + name)
    spec = importlib.util.spec_from_file_location('portable_' + name, str(path))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.build = module('build')
        self.verify = module('verify')
        self.temp = tempfile.TemporaryDirectory(prefix='offline-package-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        for name in self.build.OVERLAY_FILES:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(('fixture ' + name + '\n').encode('utf-8'))
        for name in getattr(self.build, 'BACKEND_FILES', ()):
            path = self.root / 'backend' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(('owned backend ' + name).encode('utf-8'))
        self.payload = {
            'README.md': b'old developer readme',
            'runtime-python/python.exe': b'frozen interpreter bytes',
            'runtime-python/LICENSE.txt': b'license bytes',
            'backend/run.py': b'frozen backend bytes',
            'run-tests.cmd': b'old offline fixture runner',
        }
        self.base = self.root / 'base.zip'
        self.write_base()

    def write_base(self, extras=None, manifest_change=None):
        manifest = {'schemaVersion': 1, 'taskEnvironment': {'pythonVersion': '3.7.9'},
                    'experimentalRuntime': {'experimental': True},
                    'files': [dict(path=p, bytes=len(b), sha256=hashlib.sha256(b).hexdigest())
                              for p, b in sorted(self.payload.items())]}
        if manifest_change:
            manifest_change(manifest)
        with zipfile.ZipFile(str(self.base), 'w') as archive:
            for path, content in self.payload.items():
                archive.writestr(path, content)
            archive.writestr('independent-backend-manifest.json', json.dumps(manifest))
            for path, content in (extras or {}).items():
                archive.writestr(path, content)
        self.base_hash = hashlib.sha256(self.base.read_bytes()).hexdigest()

    def package(self, filename='package.zip', **kwargs):
        output = self.root / filename
        self.build.build_package(self.base, output, self.source,
                                 expected_base_sha256=self.base_hash,
                                 expected_base_file_count=len(self.payload), **kwargs)
        return output

    def test_preserves_frozen_runtime_and_backend_and_complete_inventory(self):
        output = self.package()
        result = self.verify.verify_package(output)
        self.assertGreater(result['verifiedFiles'], len(self.payload))
        with zipfile.ZipFile(str(output)) as archive:
            prefix = self.build.PACKAGE_ROOT + '/'
            for path, content in self.payload.items():
                if path != 'README.md':
                    self.assertEqual(archive.read(prefix + path), content)
            manifest = json.loads(archive.read(prefix + self.verify.MANIFEST_NAME))
            self.assertEqual(manifest['baseZipSha256'], self.base_hash)
            self.assertFalse(manifest['supportScope']['allWin7Qualified'])
            self.assertEqual(set(archive.namelist()),
                             {prefix + row['path'] for row in manifest['files']} |
                             {prefix + self.verify.MANIFEST_NAME})
        self.assertTrue(Path(str(output) + '.sha256').is_file())

    def test_explicit_backend_updates_are_shipped_without_changing_runtime(self):
        output = self.package()
        with zipfile.ZipFile(str(output)) as archive:
            prefix = self.build.PACKAGE_ROOT + '/'
            self.assertIn(prefix + 'backend/inner_harness/model.py', archive.namelist())
            self.assertEqual(archive.read(prefix + 'LICENSE-WINDOWS.txt'),
                             (self.source / 'LICENSE-WINDOWS.txt').read_bytes())
            self.assertEqual(archive.read(prefix + 'runtime-python/python.exe'), b'frozen interpreter bytes')

    def test_deterministic_and_excludes_all_non_allowlisted_workspace_files(self):
        for relative in ['data/.private/key.txt', 'config.local.json', '.env',
                         'research/raw/private.txt', 'ui/extra.js']:
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'must never be distributed')
        first, second = self.package('first.zip'), self.package('second.zip')
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(str(first)) as archive:
            self.assertFalse(any('private' in p or 'config.local' in p or 'extra.js' in p
                                 for p in archive.namelist()))

    def test_rejects_input_zip_hash_tamper(self):
        self.base.write_bytes(self.base.read_bytes() + b'tampered')
        with self.assertRaisesRegex(ValueError, 'SHA256'):
            self.package()

    def test_rejects_input_manifest_payload_tamper(self):
        self.write_base(manifest_change=lambda m: m['files'][0].update(sha256='0' * 64))
        with self.assertRaisesRegex(ValueError, 'hash'):
            self.package()

    def test_rejects_unlisted_input_files_and_secret_paths(self):
        self.write_base(extras={'data/.private/key.txt': b'secret'})
        with self.assertRaises(ValueError):
            self.package()

    def test_rejects_unsafe_and_windows_ambiguous_zip_paths(self):
        for bad in ['../escape', '/absolute', 'a\\b', 'C:stream', 'a/../b',
                    'A/CON.txt', 'a/file. ', 'a//b', 'a/./b']:
            with self.subTest(path=bad):
                self.write_base(extras={bad: b'bad'})
                with self.assertRaises(ValueError):
                    self.package()

    def test_rejects_duplicate_and_case_colliding_zip_paths(self):
        for name in ['backend/run.py', 'BACKEND/RUN.PY']:
            self.write_base()
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', UserWarning)
                with zipfile.ZipFile(str(self.base), 'a') as archive:
                    archive.writestr(name, b'collision')
            self.base_hash = hashlib.sha256(self.base.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, 'duplicate|collision'):
                self.package()

    def test_refuses_overwrite_or_output_inside_source(self):
        self.package()
        with self.assertRaisesRegex(ValueError, 'exists'):
            self.package()
        with self.assertRaises(ValueError):
            self.build.build_package(self.base, self.source / 'output.zip', self.source,
                                     expected_base_sha256=self.base_hash,
                                     expected_base_file_count=len(self.payload))

    def test_verifier_rejects_tampered_payload(self):
        original = self.package()
        changed = self.root / 'changed.zip'
        with zipfile.ZipFile(str(original)) as source, zipfile.ZipFile(str(changed), 'w') as target:
            for name in source.namelist():
                content = source.read(name)
                if name.endswith('/app/app.py'):
                    content += b'changed'
                target.writestr(name, content)
        with self.assertRaisesRegex(ValueError, 'size|hash'):
            self.verify.verify_package(changed)

    def test_verifier_rejects_path_escape_in_manifest(self):
        original = self.package()
        changed = self.root / 'escape.zip'
        with zipfile.ZipFile(str(original)) as source, zipfile.ZipFile(str(changed), 'w') as target:
            for name in source.namelist():
                content = source.read(name)
                if name.endswith('/' + self.verify.MANIFEST_NAME):
                    manifest = json.loads(content)
                    manifest['files'][0]['path'] = '../outside'
                    content = json.dumps(manifest).encode('utf-8')
                target.writestr(name, content)
        with self.assertRaises(ValueError):
            self.verify.verify_package(changed)

    def test_directory_verification_allows_only_declared_mutable_data(self):
        output = self.package()
        with zipfile.ZipFile(str(output)) as archive:
            archive.extractall(str(self.root / 'extracted'))
        package = self.root / 'extracted' / self.build.PACKAGE_ROOT
        private = package / 'data' / '.private'
        private.mkdir(parents=True)
        (private / 'key.txt').write_bytes(b'local key not part of distributable')
        self.verify.verify_package(package)
        (package / 'unexpected.txt').write_bytes(b'unlisted')
        with self.assertRaisesRegex(ValueError, 'inventory'):
            self.verify.verify_package(package)

    def test_directory_allows_only_cache_derived_from_listed_source(self):
        output = self.package()
        with zipfile.ZipFile(str(output)) as archive:
            archive.extractall(str(self.root / 'extracted'))
        package = self.root / 'extracted' / self.build.PACKAGE_ROOT
        cache = package / 'app' / '__pycache__'
        cache.mkdir()
        (cache / 'app.cpython-37.pyc').write_bytes(b'generated cache not authenticated')
        self.verify.verify_package(package)
        (cache / 'unlisted.cpython-37.pyc').write_bytes(b'not derived from listed source')
        with self.assertRaisesRegex(ValueError, 'inventory'):
            self.verify.verify_package(package)

    def test_zip_rejects_generated_cache_even_when_source_is_listed(self):
        output = self.package()
        with zipfile.ZipFile(str(output), 'a') as archive:
            archive.writestr(self.build.PACKAGE_ROOT + '/app/__pycache__/app.cpython-37.pyc',
                             b'generated cache')
        with self.assertRaisesRegex(ValueError, 'inventory'):
            self.verify.verify_package(output)

    def test_pinned_real_base_is_valid_when_available(self):
        candidate = SOURCE.parent / 'artifacts' / 'independent-backend-win7-python37-20261014-v2.zip'
        if not candidate.is_file():
            self.skipTest('Build input intentionally absent from end-user package')
        payload, manifest = self.build.validate_base(candidate)
        self.assertEqual(len(manifest['files']), 395)
        self.assertIn('runtime-python/python.exe', payload)


if __name__ == '__main__':
    unittest.main(verbosity=2)
