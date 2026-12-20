"""Offline Linux x86_64 builder: frozen inputs, explicit product sources, no downloads."""
import argparse
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path, PurePosixPath
import posixpath
import stat
import tarfile
import zipfile

ROOT=Path(__file__).resolve().parents[1]
PACKAGE_ROOT='InnerHarness-offline-0.1.0-linux-x86_64'
spec=importlib.util.spec_from_file_location('linux_package_verify',Path(__file__).with_name('verify.py'))
verify=importlib.util.module_from_spec(spec);spec.loader.exec_module(verify)
BACKEND=('__init__.py','context.py','errors.py','executor.py','http_server.py','journal.py','loop.py',
         'model.py','service.py','stopping.py','task_catalog.py','tools.py','workspace_files.py','skills.py','knowledge.py','sandbox/__init__.py',
         'platforms/__init__.py','platforms/base.py','platforms/file_lock.py','platforms/linux.py',
         'platforms/linux_file_lock.py','platforms/win7.py','platforms/win10.py','platforms/windows.py','platforms/win_file_lock.py')
CORE_TESTS=('context','executor','http','integration','journal','loop','model','sandbox','sandbox_errors','service','stopping','streaming','task_catalog','workspace')
APP_FILES=('app.py','desktop.py','build.py','verify.py','ui/index.html','ui/app.js','ui/markdown.js','ui/styles.css',
           'tests/test_app.py','tests/test_build.py','tests/test_context_settings.py','tests/test_desktop.py',
           'tests/test_linux_layout.py','tests/test_office_overlay.py','tests/test_workspace_settings.py')


def read_plain(root,name):
    verify.safe_name(name)
    root=Path(root).resolve();path=root.joinpath(*name.split('/'))
    for entry in (path,)+tuple(path.parents):
        if entry==root:break
        if entry.is_symlink():raise ValueError('Linked build input forbidden')
    if not path.is_file() or root not in path.resolve().parents:raise ValueError('Missing or unsafe input: '+name)
    return path.read_bytes()


def build(inputs,output,lock_file=None):
    inputs=Path(inputs);output=Path(output)
    sidecar=Path(str(output)+'.sha256')
    if output.exists() or sidecar.exists():raise FileExistsError('Versioned output already exists')
    lock=json.loads(Path(lock_file).read_text(encoding='utf-8') if lock_file else read_plain(inputs,'inputs.lock.json').decode('utf-8'))
    if lock.get('schemaVersion')!=1 or lock.get('target')!='linux-x86_64' or not lock.get('pythonVersion','').startswith('3.11.'):
        raise ValueError('Unsupported frozen input identity')
    def frozen(row):
        data=read_plain(inputs,row['file'])
        if hashlib.sha256(data).hexdigest()!=row['sha256']:raise ValueError('Frozen input SHA256 mismatch')
        return data
    payload={};modes={}
    def add(name,data,mode=0o644):
        verify.safe_name(name)
        if name in payload:raise ValueError('Duplicate output path: '+name)
        if name=='data' or name.startswith('data/') or name.endswith(('.pyc','.pyo','.exe')):
            raise ValueError('Forbidden runtime output path')
        payload[name]=data;modes[name]=mode
    with tarfile.open(fileobj=io.BytesIO(frozen(lock['runtime'])),mode='r:gz') as archive:
        members={}
        for row in archive:
            verify.safe_name(row.name)
            if row.name!='python' and not row.name.startswith('python/'):raise ValueError('Unexpected Python archive root')
            if row.name in members:raise ValueError('Duplicate runtime member')
            if not (row.isfile() or row.isdir() or row.issym() or row.islnk()):raise ValueError('Unsupported runtime member')
            members[row.name]=row
        def content(row,seen):
            if row.name in seen:raise ValueError('Cyclic runtime link')
            if row.isfile():return archive.extractfile(row).read()
            if not (row.issym() or row.islnk()):raise ValueError('Runtime link target not a file')
            target=posixpath.normpath(posixpath.join(posixpath.dirname(row.name),row.linkname) if row.issym() else row.linkname)
            verify.safe_name(target)
            if not target.startswith('python/') or target not in members:raise ValueError('Runtime link escapes input')
            return content(members[target],seen|{row.name})
        for name,row in members.items():
            if (name.startswith('python/lib/python3.11/site-packages/') or name.startswith('python/bin/pip')
                    or name.endswith(('.pyc','.pyo')) or '/__pycache__/' in name):
                continue
            if not row.isdir():add('runtime-python/'+name[len('python/'):],content(row,set()),0o755 if row.mode&0o111 or '/bin/' in name else 0o644)
    for row in lock['wheels']:
        with zipfile.ZipFile(io.BytesIO(frozen(row))) as archive:
            for entry in archive.infolist():
                if entry.is_dir():continue
                name=verify.safe_name(entry.filename)
                kind=stat.S_IFMT(entry.external_attr>>16)
                if kind not in (0,stat.S_IFREG):raise ValueError('Wheel links/devices forbidden')
                parts=name.split('/')
                if parts[0].endswith('.data'):
                    if len(parts)<3:raise ValueError('Invalid wheel install scheme')
                    if parts[1]=='scripts':continue
                    if parts[1] not in ('purelib','platlib'):raise ValueError('Unsupported wheel install scheme')
                    name=verify.safe_name('/'.join(parts[2:]))
                add('runtime-python/lib/python3.11/site-packages/'+name,archive.read(entry))
    add('app/native/bwrap',frozen(lock['sandbox']),0o755)
    add('licenses/bubblewrap-copyright',frozen(lock['sandboxLicense']))
    for name in BACKEND:add('backend/inner_harness/'+name,read_plain(ROOT/'backend/inner_harness',name))
    for name in CORE_TESTS:add('backend/tests/test_'+name+'.py',read_plain(ROOT/'backend/tests','test_'+name+'.py'))
    for name in ('run.py','demo.py'):add('backend/'+name,read_plain(ROOT/'backend',name))
    add('backend/tests/run_tests.py',read_plain(ROOT/'backend/tests','run_tests.py'))
    for name in APP_FILES:add('app/'+name,read_plain(ROOT/'portable',name))
    for name in ('start.sh','install-desktop.py','verify.py','README.zh.md'):
        add('verify-linux.py' if name=='verify.py' else name,read_plain(ROOT/'linux',name),0o755 if name.endswith(('.sh','install-desktop.py')) else 0o644)
    add('packs/office-common/base-acceptance.py',read_plain(ROOT/'packs/office-common','acceptance.py'))
    add('packs/office-common/acceptance.py',read_plain(ROOT/'linux','office-acceptance.py'))
    capability={'schemaVersion':1,'id':'office-common','version':'linux-0.1.0','python':{'version':lock['pythonVersion'],'platform':'linux-x86_64'},'modules':lock['modules']}
    add('packs/office-common/manifest.json',(json.dumps(capability,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode('utf-8'))
    add('dependencies.lock.json',(json.dumps(lock,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode('utf-8'))
    manifest={'schemaVersion':1,'target':'linux-x86_64','version':'0.1.0','pythonVersion':lock['pythonVersion'],
              'scope':'Kylin V10SP1 2503 x86_64; exact acceptance report qualifies artifact, not all Linux',
              'prerequisites':['Target glibc/libcap/libselinux/libpcre2, X11 desktop/browser; kernel user namespace support',
                               'No Python, pip, Node or network package installation needed after extraction'],
              'limits':['Reads and network not isolated; no hostile-code containment claim',
                        'Third-party binary/source redistribution review pending; local test artifact'],
              'files':[{'path':n,'bytes':len(d),'sha256':hashlib.sha256(d).hexdigest()} for n,d in sorted(payload.items())]}
    payload[verify.MANIFEST]=(json.dumps(manifest,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode('utf-8')
    modes[verify.MANIFEST]=0o644
    verify.check(payload)
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('xb') as raw,gzip.GzipFile(filename='',fileobj=raw,mode='wb',mtime=0,compresslevel=9) as compressed:
        with tarfile.open(fileobj=compressed,mode='w') as archive:
            for name,data in sorted(payload.items()):
                entry=tarfile.TarInfo(PACKAGE_ROOT+'/'+name);entry.size=len(data);entry.mode=modes[name];entry.mtime=0
                archive.addfile(entry,io.BytesIO(data))
    result=verify.verify_archive(output)
    digest=hashlib.sha256(output.read_bytes()).hexdigest()
    with sidecar.open('x',encoding='ascii') as stream:stream.write(digest+'  '+output.name+'\n')
    return dict(result,path=str(output),sha256=digest)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--inputs',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();print(json.dumps(build(args.inputs,args.output),indent=2))
