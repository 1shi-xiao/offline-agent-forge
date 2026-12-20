import http.client
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import subprocess

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from builder.catalog import catalog, selection
from builder.jobs import Jobs
from builder.server import make_server


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        (ROOT/'.superpowers').mkdir(exist_ok=True)
        self.ready=mock.patch('builder.jobs.readiness',side_effect=lambda target,scene,format:
                              dict(selection(target,scene,format),ready=True,dependencies=[]))
        self.ready.start();self.addCleanup(self.ready.stop)
        self.temp=tempfile.TemporaryDirectory(dir=str(ROOT/'.superpowers'))
        self.addCleanup(self.temp.cleanup)
        self.jobs=Jobs(Path(self.temp.name),runner=self.runner)
        self.addCleanup(lambda:self.jobs.close())

    @staticmethod
    def runner(job,directory,phase):
        phase('assembling','正在组装测试包')
        path=directory/'test.zip';path.write_bytes(b'fixture package')
        return [path]

    def wait(self,identity):
        end=time.monotonic()+5
        while time.monotonic()<end:
            value=self.jobs.get(identity)
            if value['state'] not in ('queued','running'):return value
            time.sleep(.01)
        self.fail('Build did not finish')

    def test_external_material_root_and_source_manifest_are_independent(self):
        from builder.catalog import readiness
        with tempfile.TemporaryDirectory(dir=str(ROOT/'.superpowers')) as directory:
            materials = Path(directory)
            for relative in ('artifacts/independent-backend-win7-python37-20261014-v2.zip',
                             'native/sandbox/inner-harness-sandbox.exe',
                             'packs/office-common/office-common-cp37-win_amd64.zip'):
                path = materials / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'fixture')
            result = readiness('win7-x64', 'office-common', 'portable', materials_root=materials)
            self.assertTrue(result['ready'], result)
            self.assertTrue(result['dependencies'])
            self.assertEqual(result['materialsRoot'], str(materials.resolve()))
            (materials / 'native/sandbox/inner-harness-sandbox.exe').unlink()
            self.assertFalse(readiness('win7-x64','office-common','portable', materials_root=materials)['ready'])

    def test_catalog_and_matrix_distinguish_unavailable_targets(self):
        data=catalog()
        self.assertIn('win7-x64',[r['id'] for r in data['targets']])
        self.assertEqual(selection('win7-x64','word-basic','portable')['scene'],'word-basic')
        for values in [('kylin-v10-x64','word-basic','archive'),('ubuntu-x64','office-common','archive'),
                       ('win7-x64','office-common','../../evil'),('kylin-v10-x64','office-common','installer')]:
            with self.assertRaises(ValueError):selection(*values)

    def test_completed_job_has_verified_hash_and_no_target_qualification_claim(self):
        job=self.jobs.submit('win7-x64','office-common','portable')
        self.assertRegex(job['id'],r'^BUILD-\d{8}-\d{4}$')
        done=self.wait(job['id']);self.assertEqual(done['state'],'completed')
        self.assertFalse(done['targetQualified'])
        self.assertEqual(len(done['artifacts'][0]['sha256']),64)
        self.assertEqual(self.jobs.artifact(done['id'],0).read_bytes(),b'fixture package')
        with self.assertRaises(ValueError):self.jobs.get('../outside')
        with self.assertRaises(ValueError):self.jobs.artifact(done['id'],-1)

    def test_failure_is_session_only_and_partial_files_are_not_downloadable(self):
        def broken(job,directory,phase):
            (directory/'partial.zip').write_bytes(b'partial');raise ValueError('input hash mismatch')
        self.jobs.runner=broken
        done=self.wait(self.jobs.submit('win7-x64','word-basic','portable')['id'])
        self.assertEqual(done['state'],'failed')
        with self.assertRaises(ValueError):self.jobs.artifact(done['id'],0)
        self.jobs.close();self.jobs=Jobs(Path(self.temp.name),runner=self.runner)
        self.assertIsNone(self.jobs.current()['job'])
        with self.assertRaises(ValueError):self.jobs.get(done['id'])

    def test_second_build_rejected_while_first_active(self):
        started=threading.Event();release=threading.Event()
        def slow(job,directory,phase):
            started.set();release.wait(3);return self.runner(job,directory,phase)
        self.jobs.runner=slow
        job=self.jobs.submit('win7-x64','word-basic','portable');self.assertTrue(started.wait(1))
        try:
            with self.assertRaises(RuntimeError):self.jobs.submit('win7-x64','word-basic','portable')
        finally:release.set()
        self.assertEqual(self.wait(job['id'])['state'],'completed')

    def test_external_or_linked_artifact_is_rejected(self):
        self.jobs.runner=lambda job,directory,phase:[ROOT/'README.md']
        done=self.wait(self.jobs.submit('win7-x64','word-basic','portable')['id'])
        self.assertEqual(done['state'],'failed')

    def test_no_history_is_written_or_loaded_and_old_files_are_preserved(self):
        with self.assertRaises(RuntimeError):Jobs(self.jobs.root,runner=self.runner)
        done=self.wait(self.jobs.submit('win7-x64','word-basic','portable')['id'])
        directory=self.jobs.root/done['id']
        self.assertFalse((directory/'job.json').exists())
        self.assertFalse((directory/'job.json.tmp').exists())
        legacy=directory/'job.json';legacy.write_bytes(b'{"state":"running","legacy":true}')
        self.jobs.close();self.jobs=Jobs(Path(self.temp.name),runner=self.runner)
        self.assertEqual(self.jobs.current(),{'activeId':None,'job':None})
        self.assertEqual(legacy.read_bytes(),b'{"state":"running","legacy":true}')
        self.assertEqual((directory/'test.zip').read_bytes(),b'fixture package')
        with self.assertRaises(ValueError):self.jobs.get(done['id'])
        new=self.wait(self.jobs.submit('win7-x64','word-basic','portable')['id'])
        self.assertNotEqual(new['id'],done['id'])

    def test_next_build_replaces_current_without_deleting_previous_package(self):
        first=self.wait(self.jobs.submit('win7-x64','word-basic','portable')['id'])
        second=self.wait(self.jobs.submit('win7-x64','office-common','portable')['id'])
        self.assertEqual(self.jobs.current()['job']['id'],second['id'])
        with self.assertRaises(ValueError):self.jobs.get(first['id'])
        with self.assertRaises(ValueError):self.jobs.artifact(first['id'],0)
        self.assertTrue((self.jobs.root/first['id']/'test.zip').is_file())

    def test_thread_start_failure_does_not_poison_build_admission(self):
        with mock.patch.object(threading.Thread,'start',side_effect=RuntimeError('cannot start')):
            with self.assertRaises(RuntimeError):self.jobs.submit('win7-x64','word-basic','portable')
        self.assertIsNone(self.jobs.current()['activeId'])
        self.assertEqual(self.wait(self.jobs.submit('win7-x64','word-basic','portable')['id'])['state'],'completed')

    def test_package_receipt_write_failure_never_publishes_success(self):
        original=Path.open
        def fail_receipt(path,*args,**kwargs):
            if path.name=='build-selection.json':raise OSError('disk unavailable')
            return original(path,*args,**kwargs)
        with mock.patch.object(Path,'open',fail_receipt):
            done=self.wait(self.jobs.submit('win7-x64','word-basic','portable')['id'])
            self.assertEqual(done['state'],'failed')
            with self.assertRaises(ValueError):self.jobs.artifact(done['id'],0)

    @unittest.skipUnless(os.name=='nt','Windows junction regression')
    def test_junction_replacement_is_rejected_for_download_and_reload(self):
        done=self.wait(self.jobs.submit('win7-x64','word-basic','portable')['id'])
        directory=self.jobs.root/done['id'];moved=self.jobs.root/'moved-output'
        self.assertEqual(directory.resolve().parent,self.jobs.root.resolve())
        self.assertEqual(moved.resolve().parent,self.jobs.root.resolve())
        directory.rename(moved)
        result=subprocess.run(['cmd','/c','mklink','/J',str(directory),str(moved)],capture_output=True)
        if result.returncode:self.skipTest('Directory junction could not be created')
        try:
            with self.assertRaises(ValueError):self.jobs.artifact(done['id'],0)
            self.jobs.close();self.jobs=Jobs(Path(self.temp.name),runner=self.runner)
            with self.assertRaises(ValueError):self.jobs.get(done['id'])
        finally:
            # Remove only the known junction itself, never its target tree.
            if os.path.lexists(str(directory)):os.rmdir(str(directory))

    def test_http_auth_origin_strict_body_and_download(self):
        server=make_server(self.jobs,port=0,token='fixture-token')
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        port=server.server_port
        def request(method,path,body=None,headers=None):
            connection=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
            connection.request(method,path,body=body,headers=headers or {})
            response=connection.getresponse();result=response.status,response.read();connection.close();return result
        auth={'Authorization':'Bearer fixture-token','Content-Type':'application/json'}
        self.assertEqual(request('GET','/api/catalog')[0],401)
        self.assertEqual(request('GET','/api/catalog',headers=auth)[0],200)
        self.assertEqual(request('GET','/api/jobs',headers=auth)[0],404)
        status,body=request('GET','/api/build/current',headers=auth)
        self.assertEqual(status,200);self.assertEqual(json.loads(body),{'activeId':None,'job':None})
        self.assertEqual(request('GET','/api/catalog',headers=dict(auth,Host='evil.test'))[0],403)
        self.assertEqual(request('POST','/api/build',b'{}',dict(auth,Origin='https://evil.test'))[0],403)
        self.assertEqual(request('POST','/api/build',json.dumps({'target':'win7-x64','scene':'word-basic','format':'portable','path':'C:/evil'}),auth)[0],400)
        status,body=request('POST','/api/build',json.dumps({'target':'win7-x64','scene':'word-basic','format':'portable'}),auth)
        self.assertEqual(status,202);job=json.loads(body);self.wait(job['id'])
        self.assertEqual(request('GET','/api/jobs/'+job['id']+'/artifacts/0',headers=auth),(200,b'fixture package'))
        self.assertEqual(request('GET','/api/jobs/'+job['id']+'/artifacts/../README.md',headers=auth)[0],404)

    def test_shutdown_requires_auth_empty_body_and_no_active_build(self):
        server=make_server(self.jobs,port=0,token='fixture-token')
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def stop(payload,authorized=True):
            connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
            headers={'Content-Type':'application/json'}
            if authorized:headers['Authorization']='Bearer fixture-token'
            connection.request('POST','/api/shutdown',json.dumps(payload),headers)
            response=connection.getresponse();status=response.status;response.read();connection.close();return status
        self.assertEqual(stop({},False),401);self.assertEqual(stop({'extra':True}),400)
        started=threading.Event();release=threading.Event()
        def slow(job,directory,phase):started.set();release.wait(3);return self.runner(job,directory,phase)
        self.jobs.runner=slow;job=self.jobs.submit('win7-x64','word-basic','portable');self.assertTrue(started.wait(1))
        try:self.assertEqual(stop({}),409)
        finally:release.set()
        self.wait(job['id']);self.assertEqual(stop({}),200);thread.join(2);self.assertFalse(thread.is_alive())
        with self.assertRaises(RuntimeError):self.jobs.submit('win7-x64','word-basic','portable')


if __name__=='__main__':unittest.main()
