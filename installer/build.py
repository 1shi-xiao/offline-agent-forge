"""Offline NSIS installer builder; verifies payload and pinned build-only compiler."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import re
import os


ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location('installer_payload_verify', str(ROOT / 'portable/verify.py'))
verify = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify)
_portable_spec = importlib.util.spec_from_file_location('installer_portable_builder', str(ROOT / 'portable/build.py'))
portable_builder = importlib.util.module_from_spec(_portable_spec)
_portable_spec.loader.exec_module(portable_builder)
MAINTENANCE_FILES = ('data/installed-product.ini', 'data/Uninstall.exe', 'data/install-error.txt')
ROOT_FILES = {'README.md', 'LICENSE-WINDOWS.txt', '.gitignore', 'chat.cmd', 'configure.cmd', 'start.cmd',
              'self-test.cmd', 'verify.cmd', 'run-backend.cmd', 'run-demo-word.cmd',
              'run-tests.cmd', 'independent-backend-manifest.json', verify.MANIFEST_NAME}
FORBIDDEN_PARTS = {'data', '.private', '.git', '.env', 'sessions', 'profiles', 'profile',
                   'browser', 'browsers', 'firefox', 'chromium', 'credentials', 'secrets',
                   '__pycache__', 'research', 'raw', 'models', 'weights'}


def nsis_literal(path):
    """A verified relative Windows path, escaped for an NSIS quoted string."""
    verify.validate_path(path)
    if '${' in path:
        raise ValueError('NSIS preprocessor expression forbidden in payload path')
    return path.replace('$', '$$').replace('/', '\\')


def load_payload(path, materials_root=None):
    materials = Path(materials_root or ROOT).resolve()
    verify.verify_package(path)
    archive = verify.read_zip_files(path)
    root = next(iter(archive)).split('/')[0]
    payload = {n[len(root) + 1:]: v for n, v in archive.items()}
    manifest = verify.load_manifest(payload[verify.MANIFEST_NAME])
    verify.validate_inventory(payload, manifest, verify.MANIFEST_NAME)
    if manifest.get('kind') != 'offline-portable-agent-application':
        raise ValueError('installer requires the portable application manifest')
    for name in payload:
        nsis_literal(name)
        parts = name.casefold().split('/')
        if parts[0] not in ('app', 'backend', 'runtime-python', 'packs') and name not in ROOT_FILES:
            raise ValueError('unexpected installer payload path: ' + name)
        if (set(parts) & FORBIDDEN_PARTS or
                any(p.startswith('.env') for p in parts) or
                parts[-1] in {'config.local.json', 'prefs.js', 'user.js', 'cookies.sqlite', 'logins.json'} or
                parts[-1].endswith(('.pem', '.key', '.pfx', '.p12', '.pyc', '.pyo', '.gguf', '.safetensors')) or
                parts[-1] in {'firefox.exe', 'chrome.exe', 'msedge.exe'}):
            raise ValueError('private/generated/browser payload forbidden: ' + name)
    for name in ('app/desktop.py', 'app/app.py', 'runtime-python/pythonw.exe', 'runtime-python/python.exe'):
        if name not in payload:
            raise ValueError('installed launcher payload missing: ' + name)
    # Independently pinned frozen bytes + explicit application overlay allowlist.
    # A self-consistent manifest alone must never admit arbitrary added files.
    base, _ = portable_builder.validate_base(
        materials / 'artifacts/independent-backend-win7-python37-20261014-v2.zip')
    overlay = set(portable_builder.OVERLAY_FILES.values()) | {'app/desktop.py'} | {'backend/' + n for n in portable_builder.BACKEND_FILES}
    extras = {}
    if manifest.get('officePack') is not None:
        office, metadata = portable_builder.load_office_pack(ROOT / 'packs/office-common', materials / 'packs/office-common')
        expected = {k: v for k, v in metadata.items() if k != 'frozenBase'}
        if manifest['officePack'] != expected:
            raise ValueError('office pack identity differs from independently verified source')
        extras.update(office)
    if manifest.get('sandboxRunner') is not None:
        native, metadata = portable_builder.load_sandbox_runner(materials / 'native/sandbox/inner-harness-sandbox.exe', ROOT / 'native/sandbox')
        if manifest['sandboxRunner'] != metadata:
            raise ValueError('sandbox runner differs from independently verified source')
        extras.update(native)
    if set(extras) & (set(base) | overlay):
        raise ValueError('additional capability payload cannot replace frozen/app files')
    if set(payload) != set(base) | overlay | set(extras) | {verify.MANIFEST_NAME}:
        raise ValueError('installer inventory differs from pinned base and app allowlist')
    for name, content in extras.items():
        if payload[name] != content:
            raise ValueError('capability content differs from verified source: ' + name)
    for name, content in base.items():
        if name not in overlay and payload[name] != content:
            raise ValueError('frozen backend/runtime content differs from pinned input: ' + name)
    return payload


def make_plan(payload):
    files = sorted(set(payload) | set(MAINTENANCE_FILES))
    for name in files:
        nsis_literal(name)
    directories = set()
    for name in files:
        parts = name.split('/')
        directories.update('/'.join(parts[:n]) for n in range(1, len(parts)))
    return {'files': files, 'directories': sorted(directories, key=lambda n: (-n.count('/'), n))}


def runtime_cache_tag(payload, materials_root=None):
    """Cache tag belongs to the pinned embedded runtime, never the build host."""
    if portable_builder.BASE_MANIFEST in payload:
        manifest = verify.load_manifest(payload[portable_builder.BASE_MANIFEST])
    else:
        _, manifest = portable_builder.validate_base(
            Path(materials_root or ROOT).resolve() / 'artifacts/independent-backend-win7-python37-20261014-v2.zip')
    identity = manifest.get('taskEnvironment', {})
    if identity.get('pythonVersion') != '3.7.9' or identity.get('abi') != 'cp37-cp37m-win_amd64':
        raise ValueError('unsupported pinned runtime cache identity')
    return 'cpython-' + ''.join(identity['pythonVersion'].split('.')[:2])


def derived_cache_plan(payload, cache_tag):
    """Only optional caches whose exact .py source is installer-owned."""
    if not isinstance(cache_tag, str) or not re.fullmatch(r'cpython-[0-9]+', cache_tag):
        raise ValueError('unsafe runtime cache tag')
    sources = sorted(name for name in payload if name.endswith('.py'))
    files = set()
    directories = set()
    for source in sources:
        nsis_literal(source)
        parent, _, leaf = source.rpartition('/')
        directory = (parent + '/' if parent else '') + '__pycache__'
        directories.add(directory)
        for variant in ('', '.opt-1', '.opt-2'):
            path = directory + '/' + leaf[:-3] + '.' + cache_tag + variant + '.pyc'
            nsis_literal(path)
            files.add(path)
    return {'cacheTag': cache_tag, 'sourceFiles': sources, 'files': sorted(files),
            'directories': sorted(directories, key=lambda n: (-n.count('/'), n))}


def verified_compiler(lock_path=None, materials_root=None):
    materials = Path(materials_root or ROOT).resolve()
    lock_file = Path(lock_path or ROOT / 'builder/recipes/nsis.lock.json').resolve()
    lock = json.loads(lock_file.read_text(encoding='utf-8'))
    if lock.get('version') != '3.11' or lock.get('publisherAuthenticated') is not False:
        raise ValueError('unsupported compiler provenance lock')
    archive_path = materials / lock['archivePath']
    if hashlib.sha256(archive_path.read_bytes()).hexdigest() != lock['sha256']:
        raise ValueError('compiler archive differs from pinned SHA256')
    archive = verify.read_zip_files(archive_path)
    compiler_root = materials / lock['extractedRoot']
    # Validate every compiler/plugin/include/stub byte used by makensis, not only its EXE.
    for name, content in archive.items():
        candidate = archive_path.parent / name
        if candidate.is_symlink() or not candidate.is_file() or candidate.read_bytes() != content:
            raise ValueError('extracted compiler differs from pinned ZIP: ' + name)
    compiler = compiler_root / 'makensis.exe'
    version = subprocess.check_output([str(compiler), '/NOCONFIG', '/VERSION'],
                                      env=compiler_environment(compiler), text=True).strip()
    if version != 'v3.11':
        raise ValueError('unexpected NSIS compiler version')
    return compiler, lock


def compiler_environment(compiler):
    environment = os.environ.copy()
    environment['NSISDIR'] = str(Path(compiler).resolve().parent)
    environment['NSISCONFDIR'] = str(Path(compiler).resolve().parent)
    return environment


def _absolute_nsis(path):
    # Compile-time File/OutFile arguments preserve '$' literally. Doubling it
    # would change the source filename. File requires native Windows slashes.
    value = str(Path(path).resolve())
    if ('${' in value or any(token in value for token in ('$\\r', '$\\n', '$\\t')) or
            any(ord(c) < 32 or c == '"' for c in value)):
        raise ValueError('unsafe absolute build path')
    return value


def render_script(payload, staging, output, materials_root=None):
    plan = make_plan(payload)
    optional_cache = derived_cache_plan(payload, runtime_cache_tag(payload, materials_root))
    installs = []
    for name in sorted(payload):
        relative = nsis_literal(name)
        parent = relative.rpartition('\\')[0]
        installs += ['  SetOutPath "$INSTDIR' + ('\\' + parent if parent else '') + '"',
                     '  File "/oname=' + relative.rsplit('\\', 1)[-1] + '" "' +
                     _absolute_nsis(Path(staging).joinpath(*name.split('/'))) + '"']
    deletes = []
    for index, name in enumerate(sorted(set(payload) | set(optional_cache['files']) | {'data/install-error.txt'})):
        destination = '$INSTDIR\\' + nsis_literal(name)
        next_label = 'owned_delete_next_' + str(index)
        deletes += ['  IfFileExists "' + destination + '" 0 ' + next_label,
                    '  ClearErrors', '  Delete "' + destination + '"',
                    '  IfErrors 0 ' + next_label,
                    '  StrCpy $DeleteFailed 1', '  ' + next_label + ':']
    directories = sorted(set(plan['directories']) | set(optional_cache['directories']),
                         key=lambda n: (-n.count('/'), n))
    removes = ['  RMDir "$INSTDIR\\' + nsis_literal(name) + '"' for name in directories]
    template = Path(__file__).with_name('installer.nsi.in').read_text(encoding='utf-8')
    substitutions = {'OUTPUT': _absolute_nsis(output),
                     'LICENSE': _absolute_nsis(ROOT / 'portable/LICENSE-WINDOWS.txt'),
                     'INSTALL_FILES': '\n'.join(installs), 'DELETE_FILES': '\n'.join(deletes),
                     'REMOVE_DIRS': '\n'.join(removes)}
    return re.sub(r'@(OUTPUT|LICENSE|INSTALL_FILES|DELETE_FILES|REMOVE_DIRS)@',
                  lambda match: substitutions[match.group(1)], template)


def build_installer(portable_zip, output_exe, compiler_lock=None, materials_root=None):
    output = Path(output_exe).resolve()
    sidecar = Path(str(output) + '.sha256')
    report_file = Path(str(output) + '.build.json')
    if output.suffix.lower() != '.exe':
        raise ValueError('installer output must end in .exe')
    if any(p.exists() for p in (output, sidecar, report_file)):
        raise ValueError('installer output, SHA256 sidecar or build report already exists')
    payload = load_payload(portable_zip, materials_root)
    compiler, lock = verified_compiler(compiler_lock, materials_root)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Reserve our output with exclusive creation. Parallel builders cannot
    # overwrite a previously finished EXE or a concurrent build reservation.
    with output.open('xb'):
        pass
    with tempfile.TemporaryDirectory(prefix='inner-harness-nsis-', dir=str(output.parent)) as td:
        staging = Path(td) / 'payload'
        staging.mkdir()
        for name, content in payload.items():
            target = staging.joinpath(*name.split('/'))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        script = Path(td) / 'installer.nsi'
        script.write_text(render_script(payload, staging, output, materials_root), encoding='utf-8-sig')
        result = subprocess.run([str(compiler), '/NOCONFIG', '/INPUTCHARSET', 'UTF8', '/WX', '/V2', str(script)],
                                env=compiler_environment(compiler),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode:
            if output.exists():
                output.unlink()
            raise RuntimeError('NSIS compilation failed: ' + result.stdout)
    if not output.is_file() or output.read_bytes()[:2] != b'MZ':
        raise RuntimeError('NSIS did not produce a Windows executable')
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    report = {'schemaVersion': 1, 'kind': 'current-user-offline-installer',
              'installer': output.name, 'sha256': digest, 'signed': False,
              'portableZip': Path(portable_zip).name,
              'portableZipSha256': hashlib.sha256(Path(portable_zip).read_bytes()).hexdigest(),
              'compiler': lock, 'installedPayloadFiles': len(payload),
              'ownedInventory': make_plan(payload),
              'optionalDerivedCleanup': derived_cache_plan(payload, runtime_cache_tag(payload, materials_root)),
              'userDataPolicy': 'External LOCALAPPDATA/InnerHarness/data retained on uninstall',
              'verificationLimits': 'Payload hashes and compiler archive pin do not authenticate publisher; installed data maintenance files are excluded by portable verification.'}
    with sidecar.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(digest + '  ' + output.name + '\n')
    with report_file.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(report, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write('\n')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--portable', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--materials-root')
    args = parser.parse_args(argv)
    try:
        result = build_installer(args.portable, args.output, materials_root=args.materials_root)
    except (ValueError, OSError, RuntimeError) as error:
        print('INSTALLER BUILD FAILED: ' + str(error), file=sys.stderr)
        return 1
    print(json.dumps({k: result[k] for k in ('installer', 'sha256', 'installedPayloadFiles')}, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
