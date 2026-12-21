import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from functools import lru_cache
import re
import os
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
MATERIALS = Path(os.environ.get('FORGE_MATERIALS_ROOT', str(ROOT))).resolve()
SPEC = importlib.util.spec_from_file_location('installer_build', str(ROOT / 'installer/build.py'))
builder = importlib.util.module_from_spec(SPEC)
if SPEC.loader and (ROOT / 'installer/build.py').exists():
    SPEC.loader.exec_module(builder)


@lru_cache(maxsize=1)
def pinned_base():
    with zipfile.ZipFile(MATERIALS / 'artifacts/independent-backend-win7-python37-20261014-v2.zip') as archive:
        return {n: archive.read(n) for n in archive.namelist()}


def fixture(path, extra=None, tamper=None, metadata=None):
    payload = dict(pinned_base())
    spec = importlib.util.spec_from_file_location('test_portable_builder', str(ROOT / 'portable/build.py'))
    pb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pb)
    payload.update({n: b'# fixture overlay\n' for n in pb.OVERLAY_FILES.values()})
    payload.update({'backend/' + n: b'# owned backend overlay\n' for n in pb.BACKEND_FILES})
    payload['app/desktop.py'] = b'# launcher\n'
    payload.update(extra or {})
    rows = [dict(path=n, bytes=len(v), sha256=hashlib.sha256(v).hexdigest())
            for n, v in sorted(payload.items())]
    manifest = {'schemaVersion': 1, 'manifestPath': 'offline-app-manifest.json',
                'packageRoot': 'InnerHarness-test', 'kind': 'offline-portable-agent-application',
                'files': rows}
    manifest.update(metadata or {})
    payload['offline-app-manifest.json'] = json.dumps(manifest).encode()
    if tamper:
        payload[tamper] = b'changed'
    with zipfile.ZipFile(path, 'w') as archive:
        for n, v in payload.items():
            archive.writestr('InnerHarness-test/' + n, v)
    return set(payload)


class BuildSafetyTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(hasattr(builder, 'load_payload'),
                        'Installer has no verified ZIP ingestion yet')

    def test_verified_inventory_is_exact_and_contains_no_user_state(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'input.zip'
            expected = fixture(path)
            result = builder.load_payload(path, materials_root=MATERIALS)
            self.assertEqual(set(result), expected)

    def test_capability_bytes_need_independent_source_identity_not_only_zip_hashes(self):
        pb = builder.portable_builder
        office, meta = pb.load_office_pack(ROOT / 'packs/office-common', MATERIALS / 'packs/office-common')
        native, native_meta = pb.load_sandbox_runner(MATERIALS / 'native/sandbox/inner-harness-sandbox.exe', ROOT / 'native/sandbox')
        extra = dict(office)
        extra.update(native)
        metadata = {'officePack': {key: value for key, value in meta.items() if key != 'frozenBase'},
                    'sandboxRunner': native_meta}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'capabilities.zip'
            expected = fixture(path, extra, metadata=metadata)
            self.assertEqual(set(builder.load_payload(path, materials_root=MATERIALS)), expected)
            # Rebuild a fully self-consistent ZIP with modified dependency bytes.
            changed = dict(extra)
            changed['runtime-python/Lib/site-packages/openpyxl/__init__.py'] = b'changed dependency'
            fixture(path, changed, metadata=metadata)
            with self.assertRaisesRegex(ValueError, 'capability content differs'):
                builder.load_payload(path, materials_root=MATERIALS)
            changed = dict(extra)
            changed['app/native/inner-harness-sandbox.exe'] = b'MZchanged native runner'
            fixture(path, changed, metadata=metadata)
            with self.assertRaisesRegex(ValueError, 'capability content differs'):
                builder.load_payload(path, materials_root=MATERIALS)
            wrong = dict(metadata)
            wrong['sandboxRunner'] = dict(native_meta, sha256='0' * 64)
            fixture(path, extra, metadata=wrong)
            with self.assertRaisesRegex(ValueError, 'sandbox runner differs'):
                builder.load_payload(path, materials_root=MATERIALS)

    def test_validly_hashed_private_or_browser_files_are_refused(self):
        for name in ['data/config.json', 'app/.env', 'backend/config.local.json',
                     'app/profiles/default/prefs.js', 'runtime-python/firefox.exe',
                     'app/key.pem', 'backend/sessions/record.json', 'surprise.txt']:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                path = Path(td) / 'input.zip'
                fixture(path, {name: b'not safe'})
                with self.assertRaises(ValueError):
                    builder.load_payload(path, materials_root=MATERIALS)

    def test_validly_hashed_unlisted_app_or_backend_file_is_refused(self):
        for name in ['app/extra.txt', 'backend/extra.txt', 'runtime-python/extra.dll']:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                path = Path(td) / 'input.zip'
                fixture(path, {name: b'unlisted payload'})
                with self.assertRaises(ValueError):
                    builder.load_payload(path, materials_root=MATERIALS)

    def test_validly_hashed_frozen_runtime_mutation_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'input.zip'
            fixture(path, {'runtime-python/pythonw.exe': b'altered runtime'})
            with self.assertRaises(ValueError):
                builder.load_payload(path, materials_root=MATERIALS)

    def test_tampered_verified_payload_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'input.zip'
            fixture(path, tamper='app/desktop.py')
            with self.assertRaises(ValueError):
                builder.load_payload(path, materials_root=MATERIALS)

    def test_dollar_unicode_and_spaces_are_literal_nsis_paths(self):
        self.assertEqual(builder.nsis_literal('app/中文 $x.py'), 'app\\中文 $$x.py')
        for name in ['../oops', 'app/quote".py', 'app/a\nb.py', '/absolute', 'app\\oops']:
            with self.subTest(name=name), self.assertRaises(ValueError):
                builder.nsis_literal(name)

    def test_uninstall_plan_only_owns_inventory_and_nonrecursive_parents(self):
        plan = builder.make_plan({'app/deep/x.py': b'x', 'README.md': b'r'})
        self.assertEqual(set(plan['files']), {'app/deep/x.py', 'README.md',
                         'data/installed-product.ini', 'data/Uninstall.exe', 'data/install-error.txt'})
        self.assertEqual(plan['directories'], ['app/deep', 'app', 'data'])

    def test_refuses_existing_output_and_missing_desktop_before_compilation(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'input.zip'
            fixture(path)
            output = Path(td) / 'existing.exe'
            output.write_bytes(b'preserve me')
            with self.assertRaises(ValueError):
                builder.build_installer(path, output, materials_root=MATERIALS)
            self.assertEqual(output.read_bytes(), b'preserve me')

    def test_compiles_verified_fixture_and_records_exact_owned_inventory(self):
        with tempfile.TemporaryDirectory(prefix='nsis-中文-$-') as td:
            path = Path(td) / 'input.zip'
            expected = fixture(path)
            output = Path(td) / 'setup 中文 $.exe'
            report = builder.build_installer(path, output, materials_root=MATERIALS)
            self.assertEqual(output.read_bytes()[:2], b'MZ')
            digest = hashlib.sha256(output.read_bytes()).hexdigest()
            self.assertEqual(report['sha256'], digest)
            self.assertEqual(Path(str(output) + '.sha256').read_text(encoding='utf-8'),
                             digest + '  setup 中文 $.exe\n')
            disk_report = json.loads(Path(str(output) + '.build.json').read_text(encoding='utf-8'))
            self.assertEqual(set(disk_report['ownedInventory']['files']),
                             expected | {'data/installed-product.ini', 'data/Uninstall.exe', 'data/install-error.txt'})
            self.assertFalse(disk_report['signed'])
            self.assertFalse(disk_report['compiler']['publisherAuthenticated'])
            self.assertEqual(disk_report['optionalDerivedCleanup']['cacheTag'], 'cpython-37')
            self.assertIn('app/__pycache__/desktop.cpython-37.pyc',
                          disk_report['optionalDerivedCleanup']['files'])
            self.assertNotIn('app/__pycache__/desktop.cpython-37.pyc',
                             disk_report['ownedInventory']['files'])

    def test_emitted_deletions_are_exact_literal_inventory_and_never_recursive(self):
        with tempfile.TemporaryDirectory() as td:
            script = builder.render_script({'app/deep/中文 $x.py': b'x', 'README.md': b'r'},
                                           Path(td), Path(td) / 'setup.exe', materials_root=MATERIALS)
            deletes = re.findall(r'^  Delete "\$INSTDIR\\([^"\n]+)"$', script, re.M)
            self.assertEqual(set(deletes), {'app\\deep\\中文 $$x.py', 'README.md',
                                           'data\\installed-product.ini', 'data\\Uninstall.exe', 'data\\install-error.txt',
                                           'app\\deep\\__pycache__\\中文 $$x.cpython-37.pyc',
                                           'app\\deep\\__pycache__\\中文 $$x.cpython-37.opt-1.pyc',
                                           'app\\deep\\__pycache__\\中文 $$x.cpython-37.opt-2.pyc'})
            directory_removals = re.findall(r'^  RMDir "\$INSTDIR(?:\\([^"\n]+))?"$', script, re.M)
            self.assertEqual(directory_removals, ['app\\deep\\__pycache__', 'app\\deep', 'app', 'data', ''])
            self.assertNotRegex(script, r'(?im)^\s*RMDir\s+/r\b')

    def test_compiler_archive_pin_cannot_be_replaced_with_invalid_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            archive = Path(td) / 'compiler.zip'
            archive.write_bytes(b'not the approved compiler')
            lock = json.loads((ROOT / 'builder/recipes/nsis.lock.json').read_text(encoding='utf-8'))
            lock['archivePath'] = str(archive)
            lock_file = Path(td) / 'lock.json'
            lock_file.write_text(json.dumps(lock), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'compiler archive differs'):
                builder.verified_compiler(lock_file)

    def test_owned_marker_precedes_first_payload_file_for_retryable_extraction(self):
        with tempfile.TemporaryDirectory() as td:
            script = builder.render_script({'app/desktop.py': b'x'}, Path(td), Path(td) / 'setup.exe', materials_root=MATERIALS)
            section = script.split('Section "Inner Harness" Install', 1)[1].split('SectionEnd', 1)[0]
            marker_write = section.index('FileOpen $0 "$INSTDIR\\data\\installed-product.ini.prepare" w')
            first_payload_file = section.index('  File "/oname=desktop.py"')
            self.assertIn('!insertmacro MUI_PAGE_LICENSE', script)
            self.assertIn('LICENSE-WINDOWS.txt', script)
            self.assertLess(marker_write, first_payload_file,
                            'A failed extraction must retain ownership for installation retry')

    def test_installer_reports_precise_failed_stage_and_cleans_owned_diagnostic(self):
        with tempfile.TemporaryDirectory() as td:
            script = builder.render_script({'app/desktop.py': b'x'}, Path(td), Path(td) / 'setup.exe', materials_root=MATERIALS)
            section = script.split('Section "Inner Harness" Install', 1)[1].split('SectionEnd', 1)[0]
            self.assertRegex(section, r'StrCpy \$InstallStage "uninstall registration: DisplayName"\s+WriteRegStr[^\n]+\s+IfErrors install_failed')
            self.assertIn('FileWrite $0 "$InstallStage', section)
            self.assertIn('Delete "$INSTDIR\\data\\install-error.txt"', section)
            uninstall = script.split('Section "Uninstall"', 1)[1]
            self.assertIn('Delete "$INSTDIR\\data\\install-error.txt"', uninstall)

    def test_new_claim_is_staged_and_failed_preparation_cleans_only_empty_owned_paths(self):
        with tempfile.TemporaryDirectory() as td:
            script = builder.render_script({'README.md': b'r'}, Path(td), Path(td) / 'setup.exe', materials_root=MATERIALS)
            section = script.split('Section "Inner Harness" Install', 1)[1].split('SectionEnd', 1)[0]
            self.assertIn('Rename "$INSTDIR\\data\\installed-product.ini.prepare" "$INSTDIR\\data\\installed-product.ini"',
                          section, 'A partial ownership write must never become the committed marker')
            self.assertIn('${If} $HadValidOwner == 0', section)
            self.assertIn('${AndIf} $ClaimComplete == 0', section)
            self.assertIn('Delete "$INSTDIR\\data\\installed-product.ini.prepare"', section)
            self.assertNotIn('FileOpen $0 "$INSTDIR\\data\\installed-product.ini" w', section,
                             'Upgrade must preserve the already valid ownership claim')

    def test_registry_delete_is_checked_before_maintenance_commit_and_restored_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            script = builder.render_script({'README.md': b'r'}, Path(td), Path(td) / 'setup.exe', materials_root=MATERIALS)
            section = script.split('Section "Uninstall"', 1)[1].split('SectionEnd', 1)[0]
            registry_delete = section.index('DeleteRegKey HKCU "${PRODUCT_KEY}"')
            self.assertLess(registry_delete, section.index('Delete "$INSTDIR\\data\\Uninstall.exe"'),
                            'Uninstall metadata must survive registry permission denial')
            self.assertRegex(section, r'DeleteRegKey HKCU "\$\{PRODUCT_KEY\}"\s+IfErrors uninstall_failed')
            failure = section.split('uninstall_failed:', 1)[1]
            self.assertIn('Call un.RestoreRegistration', failure)

    def test_optional_cache_cleanup_is_exactly_derived_from_owned_python_sources(self):
        self.assertTrue(hasattr(builder, 'derived_cache_plan'),
                        'Installer has no declared-source bytecode cleanup inventory')
        plan = builder.derived_cache_plan({'app/a.py': b'a', 'app/nested/b.py': b'b',
                                           'app/readme.txt': b'r'}, 'cpython-37')
        self.assertEqual(plan['files'], [
            'app/__pycache__/a.cpython-37.opt-1.pyc',
            'app/__pycache__/a.cpython-37.opt-2.pyc',
            'app/__pycache__/a.cpython-37.pyc',
            'app/nested/__pycache__/b.cpython-37.opt-1.pyc',
            'app/nested/__pycache__/b.cpython-37.opt-2.pyc',
            'app/nested/__pycache__/b.cpython-37.pyc'])
        self.assertEqual(plan['directories'], ['app/nested/__pycache__', 'app/__pycache__'])
        self.assertNotIn('app/__pycache__/unknown.cpython-37.pyc', plan['files'])
        self.assertNotIn('app/__pycache__/a.cpython-312.pyc', plan['files'])

    def test_optional_cache_cleanup_leaves_unknown_module_caches_and_unknown_files(self):
        self.assertTrue(hasattr(builder, 'derived_cache_plan'),
                        'Installer has no declared-source bytecode cleanup inventory')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache = root / 'app/__pycache__'
            cache.mkdir(parents=True)
            for name in ['a.cpython-37.pyc', 'a.cpython-37.opt-1.pyc',
                         'a.cpython-37.opt-2.pyc', 'unknown.cpython-37.pyc',
                         'a.cpython-312.pyc', 'user-note.txt']:
                (cache / name).write_bytes(b'preserve unknown files')
            plan = builder.derived_cache_plan({'app/a.py': b'a'}, 'cpython-37')
            for name in plan['files']:
                root.joinpath(*name.split('/')).unlink()
            self.assertEqual({p.name for p in cache.iterdir()},
                             {'unknown.cpython-37.pyc', 'a.cpython-312.pyc', 'user-note.txt'})

    def test_delete_failures_branch_before_metadata_and_skip_missing_retry_paths(self):
        with tempfile.TemporaryDirectory() as td:
            script = builder.render_script({'README.md': b'r'}, Path(td), Path(td) / 'setup.exe', materials_root=MATERIALS)
            section = script.split('Section "Uninstall"', 1)[1].split('SectionEnd', 1)[0]
            self.assertIn('StrCpy $DeleteFailed 1', section,
                          'An owned payload Delete error must be recorded')
            failure_branch = section.index('Goto uninstall_failed')
            for operation in ['DeleteRegKey HKCU',
                              'Delete "$INSTDIR\\data\\installed-product.ini"',
                              'Delete "$INSTDIR\\data\\Uninstall.exe"']:
                self.assertGreater(section.index(operation), failure_branch,
                                   'Retry metadata must survive a failed owned deletion')
            self.assertRegex(section, r'IfFileExists "\$INSTDIR\\README.md" 0 owned_delete_next_\d+')

    def test_poisoned_host_nsis_config_and_resources_are_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            poison = parent / 'host-config'
            poison.mkdir()
            (poison / 'nsisconf.nsh').write_text('!error HOST_CONFIG_WAS_READ\n', encoding='utf-8')
            source = parent / 'input.zip'
            expected_files = fixture(source)
            output = parent / 'InnerHarness-config-fixture.exe'
            with patch.dict(os.environ, {'NSISDIR': str(poison), 'NSISCONFDIR': str(poison)}):
                report = builder.build_installer(source, output, materials_root=MATERIALS)
            self.assertEqual(output.read_bytes()[:2], b'MZ')
            self.assertEqual(report['installedPayloadFiles'], len(expected_files))


if __name__ == '__main__':
    unittest.main()
