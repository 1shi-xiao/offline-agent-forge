"""Export the reviewed source allowlist; never walk the development workspace."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import zipfile

if not __package__:sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from builder.jobs import is_link

ROOT=Path(__file__).resolve().parents[1]
PREFIX='InnerHarness-source/'
ALLOWED_ROOTS={'builder','backend','portable','installer','linux','native','packs','lab','tests','docs'}
ROOT_FILES={'LICENSE','README.md','.gitignore','.gitattributes','启动离线包构建台.cmd'}
SUFFIXES={'.py','.js','.cjs','.c','.html','.css','.json','.md','.txt','.cmd','.ps1','.sh','.in'}
FORBIDDEN={'research','artifacts','results','evidence','logs','raw','data','sessions','private','.private',
           '__pycache__','node_modules','.git','.codex','.agents','.superpowers','cache','machines'}


def _read(root,name):
    if not isinstance(name,str) or '\\' in name:raise ValueError('Invalid public source path')
    relative=PurePosixPath(name)
    if relative.is_absolute() or '..' in relative.parts or name!=relative.as_posix():raise ValueError('Invalid public source path')
    parts=relative.parts
    if not parts or any(p.casefold() in FORBIDDEN or ':' in p for p in parts):raise ValueError('Private or experimental path forbidden')
    if name not in ROOT_FILES:
        if parts[0] not in ALLOWED_ROOTS:raise ValueError('Source group not public')
        license_file=(name=='native/sandbox/LICENSE.deepseek' or
                      (parts[:3]==('packs','office-common','licenses') and relative.name in {'LICENSE','LICENCE.rst'}))
        if relative.suffix not in SUFFIXES and not license_file:raise ValueError('Not a source/configuration file')
    if any(p.casefold().startswith('.env') or p.casefold().endswith('.local.json') for p in parts):raise ValueError('Local configuration forbidden')
    if parts[-1].casefold() in {'job.json','acceptance-results.json'}:raise ValueError('Experimental record forbidden')
    path=root.joinpath(*parts)
    for ancestor in (path,)+tuple(path.parents):
        if ancestor==root:break
        if is_link(ancestor):raise ValueError('Linked source path forbidden')
    if not path.is_file():raise FileNotFoundError('Missing allowlisted source: '+name)
    if root not in path.resolve().parents:raise ValueError('Source escaped root')
    return path.read_bytes()


def export_source(output,root=ROOT):
    root=Path(root).resolve();output=Path(output)
    manifest=json.loads(_read(root,'builder/public-source.json').decode('utf-8'))
    if manifest.get('schemaVersion')!=1 or not isinstance(manifest.get('groups'),dict):raise ValueError('Invalid public source manifest')
    payload={}
    for names in manifest['groups'].values():
        if not isinstance(names,list):raise ValueError('Public groups must list exact files')
        for name in names:
            if name in payload:raise ValueError('Duplicate public source path')
            payload[name]=_read(root,name)
    inventory={'schemaVersion':1,'kind':'public-source-candidate','published':False,
               'projectLicense':'MIT','licenseStatus':'MIT for project-owned source; third-party licenses remain applicable.',
               'files':[{'path':name,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in sorted(payload.items())]}
    payload['source-inventory.json']=json.dumps(inventory,ensure_ascii=False,indent=2).encode('utf-8')
    # Validate every input before creating output, and never overwrite an existing export.
    with output.open('xb') as stream:
        with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            for name,data in sorted(payload.items()):archive.writestr(PREFIX+name,data)
    return inventory


if __name__=='__main__':
    parser=argparse.ArgumentParser(description='导出公开源码候选包，不包含成品二进制或实验记录。')
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    result=export_source(args.output)
    print('已导出 %d 个白名单源码文件；未对外发布。'%len(result['files']))
