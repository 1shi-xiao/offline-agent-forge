"""Explicit office overlays must not weaken the frozen-runtime boundary."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

spec = importlib.util.spec_from_file_location('office_overlay_build', Path(__file__).resolve().parents[1] / 'build.py')
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class OfficeOverlayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.pack = Path(self.temp.name)
        self.files = {'fixture/__init__.py': b'__version__="1"\n'}
        for name, data in self.files.items():
            path = self.pack / 'overlay' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        archive = self.pack / 'office.zip'
        with zipfile.ZipFile(archive, 'w') as bundle:
            for name, data in self.files.items():
                bundle.writestr(name, data)
        self.manifest = {'schemaVersion': 1, 'id': 'office-common', 'version': 'fixture',
            'python': {'version': '3.7.9', 'implementation': 'CPython', 'platform': 'win_amd64'},
            'modules': [{'name': 'fixture', 'version': '1'}], 'packages': [], 'frozenBase': [],
            'overlay': {'directory': 'overlay', 'archive': archive.name,
                        'sha256': hashlib.sha256(archive.read_bytes()).hexdigest(),
                        'bytes': archive.stat().st_size, 'files': [
                            {'path': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                            for name, data in self.files.items()]}}
        for name in ('README.md', 'dependencies.lock.json', 'acceptance.py', 'manifest.schema.md'):
            (self.pack / name).write_bytes(b'public fixture\n')
        self.write_manifest()

    def write_manifest(self):
        (self.pack / 'manifest.json').write_text(json.dumps(self.manifest), encoding='utf-8')

    def test_only_verified_files_and_explicit_public_docs_are_admitted(self):
        (self.pack / 'private-key.txt').write_text('do not package', encoding='ascii')
        payload, metadata = build.load_office_pack(self.pack)
        self.assertEqual(payload['runtime-python/Lib/site-packages/fixture/__init__.py'], self.files['fixture/__init__.py'])
        self.assertIn('packs/office-common/acceptance.py', payload)
        self.assertNotIn('packs/office-common/private-key.txt', payload)
        self.assertEqual(metadata['id'], 'office-common')

    def test_external_verified_archive_is_sufficient_without_extracted_overlay(self):
        with tempfile.TemporaryDirectory() as directory:
            materials = Path(directory)
            archive = self.pack / 'office.zip'
            (materials / archive.name).write_bytes(archive.read_bytes())
            payload, metadata = build.load_office_pack(self.pack, materials)
            self.assertEqual(payload['runtime-python/Lib/site-packages/fixture/__init__.py'],
                             self.files['fixture/__init__.py'])
            self.assertEqual(metadata['overlaySha256'], self.manifest['overlay']['sha256'])

    def test_modified_overlay_is_refused_even_with_an_unchanged_archive(self):
        (self.pack / 'overlay/fixture/__init__.py').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            build.load_office_pack(self.pack)

    def test_archive_hash_and_member_inventory_are_checked(self):
        archive = self.pack / 'office.zip'
        with zipfile.ZipFile(archive, 'a') as bundle:
            bundle.writestr('extra.py', b'not listed')
        # A self-consistent ZIP hash does not authorize extra members.
        self.manifest['overlay']['sha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.manifest['overlay']['bytes'] = archive.stat().st_size
        self.write_manifest()
        with self.assertRaises(ValueError):
            build.load_office_pack(self.pack)

    def test_traversal_and_non_cp37_packs_are_refused(self):
        self.manifest['overlay']['files'][0]['path'] = '../escape.py'
        self.write_manifest()
        with self.assertRaises(ValueError):
            build.load_office_pack(self.pack)
        self.manifest['overlay']['files'][0]['path'] = 'fixture/__init__.py'
        self.manifest['python']['version'] = '3.12.0'
        self.write_manifest()
        with self.assertRaises(ValueError):
            build.load_office_pack(self.pack)


if __name__ == '__main__':
    unittest.main()
