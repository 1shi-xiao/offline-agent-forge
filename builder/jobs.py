"""Serialized builds with volatile current status and verified package inventories."""
import copy
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import threading

from .catalog import ROOT,readiness,selection

ID=re.compile(r'^BUILD-[0-9]{8}-[0-9]{4}$')


def is_link(path):
    try:
        info=os.lstat(str(path))
    except FileNotFoundError:return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,'st_file_attributes',0)&0x400)


def load_builder(relative):
    path=ROOT/relative
    spec=importlib.util.spec_from_file_location('build_console_'+path.parent.name,path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


def run_recipe(job,directory,phase):
    materials = Path(job.get('materialsRoot', ROOT))
    chosen=readiness(job['target'],job['scene'],job['format'],materials)
    if not chosen['ready']:raise ValueError('本机缺少构建素材：'+', '.join(chosen['missing']))
    phase('assembling','校验冻结输入并组装离线包')
    name='InnerHarness-'+job['target']+'-'+job['scene']+'-'+job['id']
    if job['target']=='win7-x64':
        module=load_builder('portable/build.py');path=directory/(name+'.zip')
        module.build_package(materials/'artifacts/independent-backend-win7-python37-20261014-v2.zip',path,
                             office_pack=ROOT/'packs/office-common' if job['scene']=='office-common' else None,
                             sandbox_runner=materials/'native/sandbox/inner-harness-sandbox.exe',
                             office_materials=materials/'packs/office-common', sandbox_source=ROOT/'native/sandbox')
        phase('verifying','核对便携包完整清单');module.verify.verify_package(path)
        paths=[path,Path(str(path)+'.sha256')]
        if job['format']=='installer':
            phase('installer','生成 Windows 安装器')
            installer=load_builder('installer/build.py');exe=directory/(name+'-Setup.exe')
            installer.build_installer(path,exe,materials_root=materials)
            paths=[exe,Path(str(exe)+'.sha256'),Path(str(exe)+'.build.json')]+paths
    else:
        module=load_builder('linux/build.py');path=directory/(name+'.tar.gz')
        module.build(materials/'research/.local/linux-x86_64-inputs',path,lock_file=ROOT/'builder/recipes/kylin-inputs.lock.json')
        phase('verifying','核对 Linux 离线包完整清单');module.verify.verify_archive(path)
        paths=[path,Path(str(path)+'.sha256')]
    return paths


class Jobs:
    def __init__(self,root,runner=None,materials_root=None):
        self.materials_root = Path(materials_root).resolve() if materials_root is not None else None
        self.root=Path(root).absolute()
        for path in (self.root,)+tuple(self.root.parents):
            if is_link(path):raise ValueError('构建输出路径不能使用符号链接或目录连接。')
        self.root.mkdir(parents=True,exist_ok=True)
        self._canonical=self.root.resolve()
        if is_link(self.root/'.server.lock'):raise ValueError('构建锁不能是链接。')
        self._guard=(self.root/'.server.lock').open('a+b');self._guard.seek(0)
        if os.fstat(self._guard.fileno()).st_size==0:self._guard.write(b'0');self._guard.flush()
        self._guard.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self._guard.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self._guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self._guard.close();raise RuntimeError('此构建目录已有构建台运行。') from None
        self.runner=runner or run_recipe;self._lock=threading.RLock();self._active=None;self._thread=None;self._closed=False
        self._current=None

    def _directory(self,directory):
        if self.root.resolve()!=self._canonical or is_link(self.root) or is_link(directory) or directory.resolve().parent!=self._canonical:
            raise ValueError('构建目录包含链接或已移出输出根目录。')

    def submit(self,target,scene,format):
        chosen=selection(target,scene,format)
        ready=readiness(target,scene,format,materials_root=self.materials_root) if self.materials_root else readiness(target,scene,format)
        if not ready['ready']:raise ValueError('构建素材未准备完整，请查看依赖方案。')
        with self._lock:
            if self._closed:raise RuntimeError('构建台正在关闭。')
            if self._active:raise RuntimeError('已有构建进行中，请等待它完成。')
            date=datetime.now().strftime('%Y%m%d')
            for number in range(1,10000):
                identity='BUILD-%s-%04d'%(date,number);directory=self.root/identity
                try:directory.mkdir()
                except FileExistsError:continue
                break
            else:raise RuntimeError('今日构建编号已用完。')
            job=dict(chosen,id=identity,state='queued',phase='queued',phaseLabel='等待构建',createdAt=datetime.now().astimezone().isoformat(),
                     targetQualified=False,artifacts=[],events=[],error=None,dependencies=ready['dependencies'],
                     materialsRoot=ready.get('materialsRoot',str(ROOT)))
            self._current=job;self._active=identity
            self._thread=threading.Thread(target=self._run,args=(identity,),name='offline-package-build',daemon=False)
            try:self._thread.start()
            except RuntimeError:
                self._active=None;self._thread=None
                job.update(state='failed',phase='failed',error='构建线程无法启动，请重试。')
                raise
            return copy.deepcopy(job)

    def _run(self,identity):
        completed=None
        def phase(name,label):
            with self._lock:
                job=self._current;job.update(state='running',phase=name,phaseLabel=label)
                job['events'].append({'at':datetime.now().astimezone().isoformat(),'phase':name,'label':label})
        try:
            phase('inputs','检查场景配方与构建素材')
            directory=self.root/identity
            self._directory(directory)
            paths=self.runner(copy.deepcopy(self._current),directory,phase)
            phase('inventory','生成交付清单与 SHA256')
            record=directory/'build-selection.json'
            with record.open('x',encoding='utf-8') as stream:stream.write(json.dumps({'selection':{k:self._current[k] for k in ('target','scene','format','runtime','dependencies')},
                                          'targetQualified':False,'qualification':'This new build has not been accepted on a target machine.',
                                          'limits':self._current['limits']},ensure_ascii=False,indent=2))
            rows=[]
            for path in list(paths)+[record]:
                path=Path(path)
                self._directory(directory)
                if is_link(path) or not path.is_file() or path.resolve().parent!=directory.resolve():raise ValueError('构建产物不在本次输出目录中。')
                if not re.fullmatch(r'[A-Za-z0-9_.-]+',path.name):raise ValueError('产物文件名不安全。')
                rows.append({'name':path.name,'bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
            completed=rows
        except Exception as error:
            message=str(error) if isinstance(error,(ValueError,FileNotFoundError,RuntimeError)) else '构建未完成，请检查本机素材和构建环境。'
            with self._lock:self._current.update(state='failed',phase='failed',phaseLabel='构建失败',error=message[:1800],artifacts=[])
        finally:
            with self._lock:
                job=self._current
                if completed is not None:job.update(state='completed',phase='completed',phaseLabel='构建完成 · 文件已校验',artifacts=completed)
                job['finishedAt']=datetime.now().astimezone().isoformat()
                self._active=None

    def get(self,identity):
        if not isinstance(identity,str) or not ID.fullmatch(identity):raise ValueError('当前构建不存在。')
        with self._lock:
            if self._current is None or identity!=self._current['id']:raise ValueError('当前构建不存在。')
            return copy.deepcopy(self._current)

    def current(self):
        with self._lock:return {'activeId':self._active,'job':copy.deepcopy(self._current)}

    def request_shutdown(self):
        with self._lock:
            if self._active:raise RuntimeError('正在构建，请等待完成后退出。')
            self._closed=True

    def artifact(self,identity,index):
        job=self.get(identity)
        if job['state']!='completed' or not isinstance(index,int) or index<0 or index>=len(job['artifacts']):raise ValueError('产物尚不可下载。')
        row=job['artifacts'][index];name=row.get('name')
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_.-]+',name):raise ValueError('产物路径无效。')
        directory=self.root/identity;path=directory/name
        self._directory(directory)
        if is_link(path) or not path.is_file() or path.resolve().parent!=directory.resolve():raise ValueError('产物路径无效。')
        if path.stat().st_size!=row['bytes'] or hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']:raise ValueError('产物校验失败，请重新构建。')
        return path

    def close(self):
        with self._lock:self._closed=True;thread=self._thread
        if thread and thread is not threading.current_thread():thread.join()
        if self._guard is not None:
            guard,self._guard=self._guard,None
            if os.name=='nt':
                import msvcrt
                guard.seek(0);msvcrt.locking(guard.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                fcntl.flock(guard,fcntl.LOCK_UN)
            guard.close()
