"""Deterministic, offline-only builder. No workspace scan and no downloads."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import zipfile

_spec = importlib.util.spec_from_file_location('offline_package_verify', str(Path(__file__).with_name('verify.py')))
verify = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify)

PINNED_BASE_SHA256 = '5a99b4fa849ac01594ce15dc9749acb4cb22ad9bb432cf835742c9a2c46fd990'
BASE_MANIFEST = 'independent-backend-manifest.json'
PACKAGE_ROOT = 'InnerHarness-offline-0.1.0-win-x64'
OVERLAY_FILES = {
    'app.py': 'app/app.py',
    'desktop.py': 'app/desktop.py',
    'ui/index.html': 'app/ui/index.html',
    'ui/app.js': 'app/ui/app.js',
    'ui/markdown.js': 'app/ui/markdown.js',
    'ui/styles.css': 'app/ui/styles.css',
    'verify.py': 'app/verify.py',
    'build.py': 'app/build.py',
    'tests/test_app.py': 'app/tests/test_app.py',
    'tests/test_desktop.py': 'app/tests/test_desktop.py',
    'tests/test_workspace_settings.py': 'app/tests/test_workspace_settings.py',
    'tests/test_build.py': 'app/tests/test_build.py',
    'tests/test_context_settings.py': 'app/tests/test_context_settings.py',
    'tests/test_office_overlay.py': 'app/tests/test_office_overlay.py',
    'README.zh.md': 'README.md',
    'LICENSE-WINDOWS.txt': 'LICENSE-WINDOWS.txt',
    'start.cmd': 'start.cmd',
    'chat.cmd': 'chat.cmd',
    'configure.cmd': 'configure.cmd',
    'self-test.cmd': 'self-test.cmd',
    'verify.cmd': 'verify.cmd',
}
BACKEND_FILES = ('inner_harness/model.py', 'inner_harness/loop.py',
                 'inner_harness/context.py', 'inner_harness/workspace_files.py', 'inner_harness/skills.py', 'inner_harness/knowledge.py', 'inner_harness/stopping.py', 'inner_harness/executor.py', 'inner_harness/tools.py', 'inner_harness/sandbox/__init__.py',
                 'inner_harness/service.py', 'inner_harness/http_server.py', 'inner_harness/task_catalog.py',
                 'tests/test_context.py', 'tests/test_executor.py', 'tests/test_stopping.py', 'tests/test_model.py', 'tests/test_sandbox.py', 'tests/test_sandbox_errors.py', 'tests/test_integration.py',
                 'tests/test_streaming.py', 'tests/test_workspace.py', 'tests/test_loop.py',
                 'tests/test_service.py', 'tests/test_http.py', 'tests/test_task_catalog.py', 'demo.py', 'README.md', 'config.example.json')


def validate_base(path, expected_sha256=PINNED_BASE_SHA256, expected_file_count=395):
    path = Path(path)
    actual_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual_hash != expected_sha256:
        raise ValueError('base ZIP SHA256 differs from pinned input')
    payload = verify.read_zip_files(path)
    if BASE_MANIFEST not in payload:
        raise ValueError('base manifest missing')
    manifest = verify.load_manifest(payload[BASE_MANIFEST])
    count = verify.validate_inventory(payload, manifest, BASE_MANIFEST)
    if count != expected_file_count:
        raise ValueError('base file inventory count differs from pinned input')
    for name in payload:
        parts = {part.casefold() for part in name.split('/')}
        if parts & {'data', '.private', 'sessions', '__pycache__', '.git', '.env', 'research', 'raw'}:
            raise ValueError('private or generated files forbidden in base: ' + name)
        if name.lower().endswith(('.pyc', '.pyo')) or name.lower().endswith('config.local.json'):
            raise ValueError('private or generated files forbidden in base: ' + name)
    return payload, manifest


def _inside(path, parent):
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def load_office_pack(directory, materials_directory=None):
    """Admit only explicit, hashed wheel-derived files and public pack docs."""
    directory = Path(directory).resolve()
    materials = Path(materials_directory or directory).resolve()
    def read(relative, root=directory):
        verify.validate_path(relative)
        target = root.joinpath(*relative.split('/'))
        if target.is_symlink() or not target.is_file() or not _inside(target.resolve(), root):
            raise ValueError('unsafe or missing office pack file: ' + relative)
        return target.read_bytes()
    raw = read('manifest.json')
    manifest = json.loads(raw.decode('utf-8'))
    if (manifest.get('schemaVersion') != 1 or manifest.get('id') != 'office-common'
            or manifest.get('python') != {'version': '3.7.9', 'implementation': 'CPython', 'platform': 'win_amd64'}):
        raise ValueError('unsupported office pack identity')
    overlay = manifest['overlay']
    verify.validate_path(overlay['directory'])
    archive_data = read(overlay['archive'], materials)
    if len(archive_data) != overlay['bytes'] or hashlib.sha256(archive_data).hexdigest() != overlay['sha256']:
        raise ValueError('office pack archive differs from manifest')
    archive = verify.read_zip_files(materials / overlay['archive'])
    records = overlay['files']
    if not isinstance(records, list) or not 1 <= len(records) <= 10000:
        raise ValueError('office pack inventory must be a bounded nonempty list')
    payload, seen = {}, set()
    for row in records:
        name = row['path']
        verify.validate_path(name)
        folded = name.casefold()
        if (folded in seen or any(part.casefold() in {'__pycache__', '.private', 'node_modules'} for part in name.split('/'))
                or name.casefold().endswith(('.pyc', '.pyo'))):
            raise ValueError('office pack file forbidden or duplicated: ' + name)
        seen.add(folded)
        content = archive.get(name)
        if (content is None or len(content) != row['bytes'] or hashlib.sha256(content).hexdigest() != row['sha256']):
            raise ValueError('office overlay content differs: ' + name)
        # The pinned ZIP is sufficient. If an extracted overlay is provided,
        # verify that it is identical rather than silently using changed bytes.
        if (materials / overlay['directory']).exists():
            if read(overlay['directory'] + '/' + name, materials) != content:
                raise ValueError('office overlay content differs: ' + name)
        payload['runtime-python/Lib/site-packages/' + name] = content
    if set(archive) != {row['path'] for row in records}:
        raise ValueError('office archive has unlisted files')
    for name in ('manifest.json', 'README.md', 'dependencies.lock.json', 'acceptance.py', 'manifest.schema.md'):
        payload['packs/office-common/' + name] = read(name)
    for package in manifest.get('packages', []):
        for license_file in package.get('licenseFiles', []):
            name = license_file['path']
            if not name.startswith('licenses/'):
                raise ValueError('office license path must be explicit under licenses')
            content = read(name)
            if hashlib.sha256(content).hexdigest() != license_file['sha256']:
                raise ValueError('office license differs from manifest')
            payload['packs/office-common/' + name] = content
    return payload, {'id': manifest['id'], 'version': manifest['version'],
                     'overlaySha256': overlay['sha256'], 'modules': manifest.get('modules', []),
                     'frozenBase': manifest.get('frozenBase', [])}


def load_sandbox_runner(runner_path, source_directory=None):
    original = Path(runner_path)
    if original.is_symlink():
        raise ValueError('native sandbox runner must not be a symbolic link')
    runner = original.resolve()
    if not runner.is_file():
        raise ValueError('native sandbox runner missing')
    content = runner.read_bytes()
    source = Path(source_directory).resolve() if source_directory else runner.parent
    license_file = source / 'LICENSE.deepseek'
    readme = source / 'README.md'
    if (not content.startswith(b'MZ') or not license_file.is_file() or license_file.is_symlink()
            or not readme.is_file() or readme.is_symlink()):
        raise ValueError('native sandbox executable or license invalid')
    record = {'kind': 'windows-restricted-token-write-sandbox', 'enforcement': 'partial',
              'bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest()}
    return {'app/native/inner-harness-sandbox.exe': content,
            'app/native/LICENSE.deepseek': license_file.read_bytes(),
            'app/native/README.md': readme.read_bytes(),
            'app/native/sandbox-build.json': (json.dumps(record, sort_keys=True) + '\n').encode('utf-8')}, record


def build_package(base_zip, output_zip, app_source=None,
                  expected_base_sha256=PINNED_BASE_SHA256, expected_base_file_count=395,
                  office_pack=None, sandbox_runner=None, office_materials=None, sandbox_source=None):
    source = Path(app_source or Path(__file__).resolve().parent).resolve()
    output = Path(output_zip).resolve()
    sidecar = Path(str(output) + '.sha256')
    if output.suffix.lower() != '.zip' or _inside(output, source):
        raise ValueError('output must be a ZIP outside the app source directory')
    if output.exists() or sidecar.exists():
        raise ValueError('output ZIP or SHA256 sidecar already exists')
    payload, base_manifest = validate_base(base_zip, expected_base_sha256, expected_base_file_count)
    overlay = {}
    for relative, target in sorted(OVERLAY_FILES.items()):
        verify.validate_path(target)
        candidate = source.joinpath(*relative.split('/'))
        if candidate.is_symlink() or not candidate.is_file() or not _inside(candidate.resolve(), source):
            raise ValueError('overlay file missing or unsafe: ' + relative)
        overlay[target] = candidate.read_bytes()
    backend_source = source.parent / 'backend'
    for relative in BACKEND_FILES:
        candidate = backend_source / relative
        if candidate.is_symlink() or not candidate.is_file() or not _inside(candidate.resolve(), backend_source.resolve()):
            raise ValueError('owned backend file missing or unsafe: ' + relative)
        overlay['backend/' + relative] = candidate.read_bytes()
    allowed_replacements = {'README.md'} | {'backend/' + name for name in BACKEND_FILES}
    if (set(payload) & set(overlay)) - allowed_replacements:
        raise ValueError('overlay would replace frozen backend/runtime files')
    replaced = sorted(set(payload) & set(overlay))
    payload.update(overlay)
    extra_metadata = {}
    if office_pack is not None:
        extra, office_metadata = load_office_pack(office_pack, office_materials)
        for frozen in office_metadata['frozenBase']:
            for row in frozen.get('files', []):
                verify.validate_path(row['path'])
                content = payload.get('runtime-python/Lib/site-packages/' + row['path'])
                if content is None or len(content) != row['bytes'] or hashlib.sha256(content).hexdigest() != row['sha256']:
                    raise ValueError('frozen office base differs from office pack')
        if set(payload) & set(extra):
            raise ValueError('office overlay cannot replace any frozen file')
        payload.update(extra)
        extra_metadata['officePack'] = {k: v for k, v in office_metadata.items() if k != 'frozenBase'}
    if sandbox_runner is not None:
        extra, native_metadata = load_sandbox_runner(sandbox_runner, sandbox_source)
        if set(payload) & set(extra):
            raise ValueError('sandbox payload cannot replace frozen files')
        payload.update(extra)
        extra_metadata['sandboxRunner'] = native_metadata
    rows = [dict(path=name, bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
            for name, content in sorted(payload.items())]
    manifest = {
        'schemaVersion': 1,
        'kind': 'offline-portable-agent-application',
        'packageRoot': PACKAGE_ROOT,
        'manifestPath': verify.MANIFEST_NAME,
        'baseZipSha256': expected_base_sha256,
        'basePayloadFiles': expected_base_file_count,
        'baseReplacedFiles': replaced,
        'inheritedLaunchers': ['run-backend.cmd', 'run-tests.cmd', 'run-demo-word.cmd'],
        'runtimeIdentity': base_manifest.get('taskEnvironment', {}),
        'experimentalRuntime': base_manifest.get('experimentalRuntime', {}),
        'supportScope': {
            'primaryTarget': 'Windows 7 SP1 x64 personal PC; exact machine validation required',
            'secondaryTarget': 'Modern Windows x64; no universal OS guarantee',
            'allWin7Qualified': False,
            'legacyPythonEol': True,
            'publicRedistribution': 'Windows SDK redistribution terms apply to the included unmodified UCRT; see LICENSE-WINDOWS.txt',
            'browser': 'XHR Blob capable browser: IE10/11+ or suitable Chrome; console fallback available',
            'officeViewerVerified': False,
            'realModelVerified': False,
        },
        'validationEvidence': {
            'inheritedBase': 'Pinned CP37v2 runtime/backend passed 67 core tests and a deterministic two-turn DOCX fixture on one network-disabled Windows 7 SP1 x64 guest on 2026-10-14.',
            'newPackageWin7': 'Pending at build time; see the delivery acceptance report for this exact ZIP SHA256. Inherited base evidence does not qualify the new app.',
            'modelKind': 'Deterministic HTTP fixture; no real Qwen validation',
        },
        'overlayFiles': [row for row in rows if row['path'] in overlay],
        'mutableDirectoryPolicy': ['data/ is local user state, never included in ZIP',
                                   'Extracted derived __pycache__/*.pyc are ignored only when their source .py is listed'],
        'integrityLimits': ['Manifest lists every payload file, excludes its own self-hash; ZIP SHA256 covers the manifest.',
                            'Hashes do not authenticate publisher.',
                            'Extracted user data and derived bytecode are not authenticated or hashed.'],
        'files': rows,
    }
    manifest.update(extra_metadata)
    payload[verify.MANIFEST_NAME] = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')
    verify.validate_inventory(payload, manifest, verify.MANIFEST_NAME)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('xb') as target:
        with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, content in sorted(payload.items()):
                entry = zipfile.ZipInfo(PACKAGE_ROOT + '/' + name, date_time=(2026, 10, 14, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, content)
    verify.verify_package(output)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    with sidecar.open('x', encoding='ascii', newline='\n') as stream:
        stream.write(digest + '  ' + output.name + '\n')
    return {'path': str(output), 'sha256': digest, 'payloadFiles': len(rows)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default=str(Path(__file__).resolve().parent.parent / 'artifacts' / 'independent-backend-win7-python37-20261014-v2.zip'))
    parser.add_argument('--output', required=True)
    parser.add_argument('--app-source')
    parser.add_argument('--office-pack')
    parser.add_argument('--sandbox-runner')
    args = parser.parse_args(argv)
    try:
        result = build_package(args.base, args.output, args.app_source,
                               office_pack=args.office_pack, sandbox_runner=args.sandbox_runner)
    except (ValueError, OSError, zipfile.BadZipFile, RuntimeError) as error:
        print('BUILD FAILED: ' + str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
