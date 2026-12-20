"""Fixed recipe registry. Never accept arbitrary package names or build paths."""
import json
import os
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
REGISTRY=json.loads((Path(__file__).with_name('recipes')/'catalog.json').read_text(encoding='utf-8'))
TARGETS=REGISTRY['targets']
SCENES=REGISTRY['scenes']


def _read(relative, root=ROOT):
    path=Path(root)/relative
    if path.is_symlink() or not path.is_file():return None
    return json.loads(path.read_text(encoding='utf-8'))


def _present(relative, root=ROOT):
    path=Path(root)/relative
    return path.is_file() and not path.is_symlink()


def selection(target,scene,format):
    if not all(isinstance(x,str) for x in (target,scene,format)):raise ValueError('请选择有效的平台、场景与交付格式。')
    platform=next((p for p in TARGETS if p['id']==target and p['enabled']),None)
    scenario=next((s for s in SCENES if s['id']==scene and target in s['targets']),None)
    formats=('portable','installer') if target=='win7-x64' else ('archive',)
    if platform is None or scenario is None or format not in formats:raise ValueError('这个平台、场景和格式的配方尚未提供。')
    if format=='installer' and os.name!='nt':raise ValueError('Windows 安装器需要在 Windows 构建机上生成。')
    return {'target':target,'scene':scene,'format':format,'targetName':platform['name']+' '+platform['detail'],
            'sceneName':scenario['name'],'runtime':platform['runtime'],'limits':scenario['limits']}


def _dependencies(target,scene):
    if target=='win7-x64':
        manifest=_read('packs/office-common/manifest.json') or {}
        rows=manifest.get('frozenBase',[])+(manifest.get('packages',[]) if scene=='office-common' else [])
        return [{'name':r['name'],'version':r['version']} for r in rows]
    lock=_read('builder/recipes/kylin-inputs.lock.json') or {}
    return [{'name':r['distribution'],'version':r['version']} for r in lock.get('wheels',[])]


def readiness(target,scene,format,materials_root=None):
    materials = Path(materials_root or ROOT).resolve()
    chosen=selection(target,scene,format);required=[]
    source_required=[]
    if target=='win7-x64':
        required=['artifacts/independent-backend-win7-python37-20261014-v2.zip',
                  'native/sandbox/inner-harness-sandbox.exe']
        source_required += ['native/sandbox/LICENSE.deepseek', 'native/sandbox/README.md']
        if scene=='office-common':
            source_required += ['packs/office-common/manifest.json']
            required += ['packs/office-common/office-common-cp37-win_amd64.zip']
        if format=='installer':source_required+=['builder/recipes/nsis.lock.json']
    else:
        lock=_read('builder/recipes/kylin-inputs.lock.json')
        source_required += ['builder/recipes/kylin-inputs.lock.json']
        if lock:
            for row in [lock['runtime'],lock['sandbox'],lock['sandboxLicense']]+lock['wheels']:
                name=row['file']
                if not isinstance(name,str) or Path(name).is_absolute() or '..' in Path(name).parts:raise ValueError('构建素材清单包含不安全路径。')
                required.append('research/.local/linux-x86_64-inputs/'+name)
    if format=='installer':
        lock=_read('builder/recipes/nsis.lock.json')
        if lock:required += [lock['archivePath'],lock['extractedRoot']+'/makensis.exe']
    missing=[p for p in required if not _present(p, materials)]
    missing += [p for p in source_required if not _present(p)]
    return dict(chosen,ready=not missing,missing=missing,dependencies=_dependencies(target,scene),
                materialsRoot=str(materials),
                validation='构建时逐项核对冻结输入和文件哈希；此处仅检查素材是否存在。')


def catalog(materials_root=None):
    recipes=[]
    for target in TARGETS:
        if not target['enabled']:continue
        for scene in SCENES:
            if target['id'] not in scene['targets']:continue
            for format in (('portable','installer') if target['id']=='win7-x64' else ('archive',)):
                if format=='installer' and os.name!='nt':continue
                recipes.append(readiness(target['id'],scene['id'],format,materials_root))
    return {'targets':TARGETS,'scenes':SCENES,'recipes':recipes,
            'formats':{'portable':'便携包 · ZIP','installer':'安装包 · EXE（附便携包）','archive':'离线包 · TAR.GZ'},
            'qualification':'构建成功表示文件和清单校验通过，不表示新包已通过目标机验收。'}
