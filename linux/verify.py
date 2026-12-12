"""Exact Linux package inventory verification; hashes are not publisher signatures."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import tarfile

MANIFEST='linux-package-manifest.json'


def safe_name(name):
    if not isinstance(name,str) or not name or '\\' in name or '\x00' in name:
        raise ValueError('Invalid package path')
    path=PurePosixPath(name)
    if path.is_absolute() or str(path)!=name or any(p in ('','.','..') for p in name.split('/')):
        raise ValueError('Unsafe package path: '+name)
    return name


def check(payload):
    manifest=json.loads(payload[MANIFEST].decode('utf-8'))
    if manifest.get('schemaVersion')!=1 or manifest.get('target')!='linux-x86_64':
        raise ValueError('Invalid Linux manifest')
    seen=set()
    for row in manifest['files']:
        name=safe_name(row['path'])
        if name in seen or name==MANIFEST:raise ValueError('Duplicate inventory entry')
        seen.add(name)
        data=payload.get(name)
        if data is None or len(data)!=row['bytes'] or hashlib.sha256(data).hexdigest()!=row['sha256']:
            raise ValueError('Content differs from inventory: '+name)
    if set(payload)!=seen|{MANIFEST}:raise ValueError('Unlisted package files')
    return {'verifiedFiles':len(seen),'target':manifest['target'],'publisherAuthenticated':False}


def verify_archive(path):
    payload={};prefix=None
    with tarfile.open(str(path),'r:gz') as archive:
        for row in archive:
            safe_name(row.name)
            if not row.isfile():raise ValueError('Archive must contain regular files only')
            top,sep,name=row.name.partition('/')
            if not sep or (prefix is not None and prefix!=top):raise ValueError('Invalid package root')
            prefix=top
            safe_name(name)
            if name in payload:raise ValueError('Duplicate archive member')
            payload[name]=archive.extractfile(row).read()
    return check(payload)


def verify_directory(root):
    root=Path(root)
    if root.is_symlink():raise ValueError('Package root must not be a symlink')
    payload={}
    for path in root.rglob('*'):
        relative=path.relative_to(root).as_posix()
        if relative=='data' or relative.startswith('data/'):continue
        if path.is_symlink():raise ValueError('Package links are forbidden')
        if path.is_file():
            if path.suffix=='.pyc' and path.parent.name=='__pycache__':
                source=path.parent.parent/(path.name.split('.')[0]+'.py')
                if source.is_file():continue
            safe_name(relative);payload[relative]=path.read_bytes()
    return check(payload)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('package');args=parser.parse_args()
    print(json.dumps(verify_directory(args.package) if Path(args.package).is_dir() else verify_archive(args.package),indent=2))
