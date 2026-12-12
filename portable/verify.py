"""Python 3.7+ stdlib verifier for an offline ZIP or its extracted directory.

Hashes detect accidental/tampered content changes, not publisher authenticity.
The manifest excludes its own hash; the independently supplied ZIP SHA covers it.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata
import zipfile

MANIFEST_NAME = 'offline-app-manifest.json'
MAX_FILES = 8192
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
_RESERVED = {'CON', 'PRN', 'AUX', 'NUL'} | {
    prefix + str(number) for prefix in ('COM', 'LPT') for number in range(1, 10)}


def validate_path(path):
    if not isinstance(path, str) or not path or '\\' in path:
        raise ValueError('unsafe path: ' + repr(path))
    parts = path.split('/')
    for part in parts:
        if (not part or part in ('.', '..') or part.endswith((' ', '.')) or
                any(ord(c) < 32 or c in ':<>"|?*' for c in part) or
                part.split('.')[0].upper() in _RESERVED):
            raise ValueError('unsafe Windows path: ' + repr(path))
    return unicodedata.normalize('NFC', path).casefold()


def _unique_paths(paths):
    seen = set()
    for path in paths:
        key = validate_path(path)
        if key in seen:
            raise ValueError('duplicate or Windows path collision: ' + path)
        seen.add(key)
    for key in seen:
        parts = key.split('/')
        if any('/'.join(parts[:n]) in seen for n in range(1, len(parts))):
            raise ValueError('file/directory path collision: ' + key)


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key: ' + key)
        result[key] = value
    return result


def load_manifest(content):
    try:
        result = json.loads(content.decode('utf-8'), object_pairs_hook=_json_object)
    except (UnicodeError, TypeError, json.JSONDecodeError) as error:
        raise ValueError('invalid manifest JSON: ' + str(error))
    if not isinstance(result, dict) or not isinstance(result.get('files'), list):
        raise ValueError('invalid manifest files inventory')
    return result


def read_zip_files(path):
    result = {}
    with zipfile.ZipFile(str(path)) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES:
            raise ValueError('ZIP inventory limit exceeded')
        _unique_paths(entry.filename for entry in entries)
        if sum(entry.file_size for entry in entries) > MAX_TOTAL_BYTES:
            raise ValueError('ZIP total size limit exceeded')
        for entry in entries:
            mode = entry.external_attr >> 16
            if entry.is_dir() or stat.S_ISLNK(mode):
                raise ValueError('ZIP directory/symlink entries are forbidden: ' + entry.filename)
            if entry.file_size > MAX_FILE_BYTES:
                raise ValueError('ZIP file size limit exceeded: ' + entry.filename)
            result[entry.filename] = archive.read(entry)
    return result


def validate_inventory(payload, manifest, manifest_name):
    rows = manifest['files']
    if len(rows) > MAX_FILES:
        raise ValueError('manifest inventory limit exceeded')
    paths = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('invalid manifest inventory row')
        path = row.get('path')
        validate_path(path)
        if path == manifest_name:
            raise ValueError('manifest cannot hash itself')
        if type(row.get('bytes')) is not int or not 0 <= row['bytes'] <= MAX_FILE_BYTES:
            raise ValueError('invalid manifest size: ' + path)
        if not isinstance(row.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', row['sha256']):
            raise ValueError('invalid manifest hash: ' + path)
        paths.append(path)
    _unique_paths(paths + [manifest_name])
    _unique_paths(payload)
    if set(payload) != set(paths) | {manifest_name}:
        raise ValueError('file inventory differs from manifest')
    for row in rows:
        content = payload[row['path']]
        if len(content) != row['bytes']:
            raise ValueError('file size mismatch: ' + row['path'])
        if hashlib.sha256(content).hexdigest() != row['sha256']:
            raise ValueError('file hash mismatch: ' + row['path'])
    return len(rows)


def _contained_file(root, path):
    candidate = root.joinpath(*path.split('/'))
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError('file path escapes package root: ' + path)
    if candidate.is_symlink() or not candidate.is_file():
        raise ValueError('file is missing or is a symlink: ' + path)
    return candidate


def _derived_cache(path, listed):
    parts = path.split('/')
    if len(parts) < 3 or parts[-2] != '__pycache__':
        return False
    match = re.fullmatch(r'(.+)\.cpython-\d+(?:\.opt-\d+)?\.pyc', parts[-1])
    return bool(match and '/'.join(parts[:-2] + [match.group(1) + '.py']) in listed)


def _read_directory(root):
    root = root.resolve()
    manifest_file = _contained_file(root, MANIFEST_NAME)
    manifest = load_manifest(manifest_file.read_bytes())
    listed = {row.get('path') for row in manifest['files'] if isinstance(row, dict)}
    payload = {}
    for directory, directories, files in os.walk(str(root), followlinks=False):
        base = Path(directory)
        for name in list(directories):
            child = base / name
            if child.is_symlink():
                raise ValueError('directory symlink is forbidden: ' + str(child))
            if base == root and name == 'data':
                directories.remove(name)  # User credentials/state are neither read nor hashed.
        for name in files:
            path = (base / name).relative_to(root).as_posix()
            validate_path(path)
            candidate = _contained_file(root, path)
            if _derived_cache(path, listed):
                continue  # Runtime generated; see the documented integrity limitation.
            if candidate.stat().st_size > MAX_FILE_BYTES:
                raise ValueError('file size limit exceeded: ' + path)
            payload[path] = candidate.read_bytes()
    return payload, manifest


def verify_package(path):
    path = Path(path)
    if path.is_dir():
        payload, manifest = _read_directory(path)
    else:
        archive = read_zip_files(path)
        roots = {name.split('/')[0] for name in archive}
        if len(roots) != 1 or any('/' not in name for name in archive):
            raise ValueError('ZIP must contain exactly one package root directory')
        package_root = next(iter(roots))
        payload = {name[len(package_root) + 1:]: content for name, content in archive.items()}
        if MANIFEST_NAME not in payload:
            raise ValueError('package manifest missing')
        manifest = load_manifest(payload[MANIFEST_NAME])
        if manifest.get('packageRoot') != package_root:
            raise ValueError('ZIP root differs from manifest')
        if any(name.split('/')[0].casefold() == 'data' for name in payload):
            raise ValueError('mutable data must not be included in ZIP')
    if manifest.get('schemaVersion') != 1 or manifest.get('manifestPath') != MANIFEST_NAME:
        raise ValueError('unsupported package manifest')
    count = validate_inventory(payload, manifest, MANIFEST_NAME)
    return {'verifiedFiles': count, 'packageRoot': manifest.get('packageRoot'),
            'publisherAuthenticated': False,
            'limits': 'Extracted data and derived bytecode caches are not hashed; hashes do not authenticate a publisher.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', nargs='?', default=str(Path(__file__).resolve().parent.parent))
    args = parser.parse_args(argv)
    try:
        result = verify_package(args.path)
    except (ValueError, OSError, zipfile.BadZipFile, RuntimeError) as error:
        print('VERIFY FAILED: ' + str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
