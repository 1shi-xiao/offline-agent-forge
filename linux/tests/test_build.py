import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
import zipfile

ROOT=Path(__file__).resolve().parents[2]


class LinuxBuildTests(unittest.TestCase):
    def setUp(self):
        spec=importlib.util.spec_from_file_location('linux_builder',ROOT/'linux/build.py')
        self.assertTrue((ROOT/'linux/build.py').is_file(),'Offline Linux builder is missing')
        self.builder=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.builder)
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.inputs=self.root/'inputs';self.inputs.mkdir()
        self.runtime({'python/bin/python3.11':b'fake interpreter','python/LICENSE':b'test license'},link=True)
        with zipfile.ZipFile(str(self.inputs/'office.whl'),'w') as archive:
            archive.writestr('example/__init__.py',b'value=1\n')
            archive.writestr('example-1.0.dist-info/METADATA',b'Name: example\nVersion: 1.0\n')
        (self.inputs/'bwrap').write_bytes(b'fake native binary')
        (self.inputs/'bwrap-copyright').write_bytes(b'license notice')
        (self.inputs/'model-key.txt').write_bytes(b'synthetic private file must not ship')
        self.lock()

    def runtime(self,files,link=False):
        with tarfile.open(str(self.inputs/'python.tar.gz'),'w:gz') as archive:
            for name,content in files.items():
                row=tarfile.TarInfo(name);row.size=len(content);row.mode=0o755
                archive.addfile(row,io.BytesIO(content))
            if link:
                row=tarfile.TarInfo('python/bin/python3');row.type=tarfile.SYMTYPE;row.linkname='python3.11'
                archive.addfile(row)

    def lock(self):
        def row(name):return {'file':name,'sha256':hashlib.sha256((self.inputs/name).read_bytes()).hexdigest()}
        data={'schemaVersion':1,'target':'linux-x86_64','pythonVersion':'3.11.17',
              'runtime':row('python.tar.gz'),'wheels':[row('office.whl')],
              'sandbox':row('bwrap'),'sandboxLicense':row('bwrap-copyright'),
              'modules':[{'name':'example'}]}
        (self.inputs/'inputs.lock.json').write_text(json.dumps(data),encoding='utf-8')

    def test_archive_is_deterministic_exact_and_flattens_internal_runtime_links(self):
        first=self.root/'one.tar.gz';second=self.root/'two.tar.gz'
        self.builder.build(self.inputs,first)
        self.builder.build(self.inputs,second)
        self.assertEqual(first.read_bytes(),second.read_bytes())
        result=self.builder.verify.verify_archive(first)
        self.assertGreater(result['verifiedFiles'],40)
        with tarfile.open(str(first)) as archive:
            names=archive.getnames();prefix=self.builder.PACKAGE_ROOT+'/'
            runtime=archive.getmember(prefix+'runtime-python/bin/python3')
            self.assertTrue(runtime.isfile())
            self.assertEqual(archive.extractfile(runtime).read(),b'fake interpreter')
            self.assertTrue(archive.getmember(prefix+'start.sh').mode & 0o111)
            self.assertIn(prefix+'runtime-python/lib/python3.11/site-packages/example/__init__.py',names)
            self.assertFalse(any('model-key' in n or n.endswith('.exe') or '/data/' in n for n in names))
        with self.assertRaises(FileExistsError):self.builder.build(self.inputs,first)

    def test_changed_frozen_input_is_rejected_before_output(self):
        (self.inputs/'office.whl').write_bytes(b'tampered')
        target=self.root/'bad.tar.gz'
        with self.assertRaises(ValueError):self.builder.build(self.inputs,target)
        self.assertFalse(target.exists())

    def test_runtime_derived_caches_and_package_installers_are_not_shipped(self):
        self.runtime({'python/bin/python3.11':b'interpreter',
                      'python/bin/pip3':b'upstream installer',
                      'python/lib/python3.11/encodings/__pycache__/aliases.cpython-311.pyc':b'derived',
                      'python/lib/python3.11/site-packages/pip/_vendor/distlib/t64.exe':b'Windows helper'},link=True)
        self.lock()
        archive=self.root/'clean-runtime.tar.gz'
        self.builder.build(self.inputs,archive)
        with tarfile.open(str(archive)) as stream:
            self.assertFalse(any('/__pycache__/' in row.name or '/bin/pip' in row.name or row.name.endswith('.exe') for row in stream))

    def test_runtime_traversal_and_escaping_link_are_rejected(self):
        for kind in ('path','link'):
            if kind=='path':self.runtime({'python/../../escape':b'bad'})
            else:
                with tarfile.open(str(self.inputs/'python.tar.gz'),'w:gz') as archive:
                    row=tarfile.TarInfo('python/bin/python3');row.type=tarfile.SYMTYPE;row.linkname='../../../outside'
                    archive.addfile(row)
            self.lock()
            with self.assertRaises(ValueError):self.builder.build(self.inputs,self.root/(kind+'.tar.gz'))

    def test_wheel_link_and_parent_path_are_rejected(self):
        for name in ('../escape','example/link'):
            with zipfile.ZipFile(str(self.inputs/'office.whl'),'w') as archive:
                row=zipfile.ZipInfo(name);row.create_system=3
                row.external_attr=(0o120777<<16) if 'link' in name else (0o100644<<16)
                archive.writestr(row,b'/outside')
            self.lock()
            with self.assertRaises(ValueError):self.builder.build(self.inputs,self.root/('bad-'+str(len(name))+'.tar.gz'))

    def test_optional_wheel_scripts_are_omitted_but_library_data_is_preserved(self):
        with zipfile.ZipFile(str(self.inputs/'office.whl'),'w') as archive:
            archive.writestr('example/data/template.xml',b'library resource')
            archive.writestr('example-1.0.data/scripts/extract.py',b'optional CLI')
            archive.writestr('example-1.0.data/purelib/extra/__init__.py',b'pure library')
        self.lock()
        target=self.root/'wheel-scheme.tar.gz'
        self.builder.build(self.inputs,target)
        with tarfile.open(str(target)) as archive:
            names=archive.getnames();prefix=self.builder.PACKAGE_ROOT+'/runtime-python/lib/python3.11/site-packages/'
            self.assertIn(prefix+'example/data/template.xml',names)
            self.assertIn(prefix+'extra/__init__.py',names)
            self.assertFalse(any('extract.py' in name for name in names))


if __name__=='__main__':unittest.main()
