import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from module_compiler.build_workspace import create_build
from module_compiler.build_storage import summary,review,cleanup,save_retention,retention
from module_compiler.storage_coord import Lease,gate


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'builds';self.now=time.time()

    def build(self,name,age=60,**files):
        path=create_build(self.root,name)
        for filename,data in files.items():(path/filename).write_text(json.dumps(data))
        (path/'payload').write_bytes(b'test payload')
        metadata=json.loads((path/'build_storage.json').read_text())
        metadata.update(created=self.now-age*86400,activity=self.now-age*86400)
        (path/'build_storage.json').write_text(json.dumps(metadata))
        for file in path.iterdir():os.utime(file,(self.now-age*86400,self.now-age*86400))
        os.utime(path,(self.now-age*86400,self.now-age*86400))
        return path

    def test_inventory_retention_and_no_automatic_delete(self):
        old=self.build('old');recent=self.build('recent',age=1)
        config=Path(self.tmp.name)/'settings.json';self.assertEqual(retention(config),7)
        save_retention(config,90);self.assertEqual(retention(config),90)
        save_retention(config,30);self.assertEqual(retention(config),30)
        data=summary(self.root,30);self.assertEqual(data['builds'],2);self.assertEqual(data['eligible'],1)
        self.assertGreaterEqual(data['files'],4);self.assertGreater(data['bytes'],20)
        self.assertTrue(old.exists() and recent.exists())

    def test_pending_active_and_transitive_dependencies(self):
        self.build('parent');self.build('middle',**{'selection_parent.json':dict(origin='parent')})
        self.build('child',age=1,**{'confirmed_corrections.json':dict(origin='middle',corrections={'c':dict(origin_build='middle')})})
        self.build('pending',**{'image_selections.json':dict(origin='pending',confirmed={'c':{}},attempts={})})
        self.build('old')
        self.assertEqual(summary(self.root,30)['eligible'],1)
        lease=Lease(self.root,'old')
        try:self.assertEqual(summary(self.root,30)['eligible'],0)
        finally:lease.close()
        self.assertEqual(summary(self.root,30)['eligible'],0) # Activity protects the accessed build.

    def test_review_revalidation_and_expired_family_removal(self):
        self.build('parent',**{'image_selections.json':dict(origin='parent',confirmed={},attempts={'1':'child'})})
        self.build('child',**{'selection_parent.json':dict(origin='parent')})
        id,token,data=review(self.root,30);self.assertEqual(data['eligible'],2)
        self.assertTrue((self.root/'parent').exists()) # Review/Cancel cannot delete.
        lease=Lease(self.root,'child');lease.close()
        result=cleanup(self.root,id,token,30);self.assertEqual(result['removed'],0)
        self.assertTrue((self.root/'parent').exists())
        self.build('independent')
        id,token,_=review(self.root,30)
        result=cleanup(self.root,id,token,30);self.assertEqual(result['removed'],1)
        self.assertFalse((self.root/'independent').exists())

    def test_whole_old_family_and_permissions_failure(self):
        self.build('a',**{'selection_parent.json':dict(origin='b')});self.build('b')
        id,token,_=review(self.root,30)
        with patch('module_compiler.build_storage.shutil.rmtree',side_effect=PermissionError('locked')):
            result=cleanup(self.root,id,token,30)
        self.assertEqual(result['removed'],0);self.assertTrue(result['failures'])
        self.assertTrue((self.root/'b').exists())
        self.assertTrue(list((self.root/'.storage/trash').glob('*/a')))

    def test_old_family_success_and_external_files_preserved(self):
        self.build('a',**{'image_selections.json':dict(origin='a',confirmed={},attempts={'0':'b'})})
        self.build('b',**{'confirmed_corrections.json':dict(origin='a',corrections={})})
        outside=Path(self.tmp.name)/'shared.png';outside.write_bytes(b'original')
        id,token,data=review(self.root,30);result=cleanup(self.root,id,token,30)
        self.assertEqual(result['removed'],2);self.assertEqual(result['bytes'],data['reclaimable'])
        self.assertEqual(outside.read_bytes(),b'original')

    def test_unknown_metadata_locks_paths_and_stale_reviews(self):
        self.build('known');legacy=self.root/'legacy';legacy.mkdir();(legacy/'file').write_text('preserve')
        self.assertEqual(summary(self.root,30)['eligible'],1)
        (legacy/'image_selections.json').write_text('bad json')
        self.assertEqual(summary(self.root,30)['eligible'],0)
        (legacy/'image_selections.json').unlink()
        id,token,_=review(self.root,30)
        with self.assertRaises(ValueError):cleanup(self.root,'../known',token,30)
        with self.assertRaises(ValueError):cleanup(self.root,id,'wrong',30)
        with self.assertRaises(ValueError):cleanup(self.root,id,token,60)
        config=Path(self.tmp.name)/'storage-settings.json';save_retention(config,90)
        with self.assertRaises(ValueError):cleanup(self.root,id,token,30,settings=config)
        with patch('module_compiler.build_storage.time.time',return_value=time.time()+601):
            with self.assertRaises(ValueError):cleanup(self.root,id,token,30)
        lock=self.root/'known/selection.lock';lock.write_text('old but not safe to delete')
        self.assertEqual(summary(self.root,30)['eligible'],0)

    def test_symlink_is_protected_without_external_reads_or_deletion(self):
        self.build('old');outside=Path(self.tmp.name)/'external';outside.mkdir();(outside/'keep').write_text('safe')
        try:(self.root/'old/link').symlink_to(outside,target_is_directory=True)
        except OSError:self.skipTest('Symlink privilege unavailable')
        self.assertEqual(summary(self.root,30)['eligible'],0)
        self.assertEqual((outside/'keep').read_text(),'safe')

    def test_active_cleanup_review_skips_newly_active_operation(self):
        self.build('old');id,token,_=review(self.root,30)
        lease=Lease(self.root)
        try:self.assertEqual(cleanup(self.root,id,token,30)['removed'],0)
        finally:lease.close()

    def test_http_review_cancel_delete_and_removed_build_message(self):
        import app
        self.build('expired')
        with patch.object(app,'BUILD_DIR',self.root),patch.dict(app.app.config,STORAGE_SETTINGS_PATH=Path(self.tmp.name)/'storage.json'):
            client=app.app.test_client();response=client.get('/storage')
            self.assertEqual(response.status_code,200)
            self.assertIn('temporary working files',response.get_data(as_text=True))
            self.assertIn('Save completed modules separately',response.get_data(as_text=True))
            self.assertIn('value="7" selected',response.get_data(as_text=True))
            with client.session_transaction() as session:token=session['storage_csrf']
            response=client.post('/storage/review',data={'csrf':token})
            self.assertEqual(response.status_code,200)
            self.assertTrue((self.root/'expired').exists())
            import re
            html=response.get_data(as_text=True)
            identity=re.search(r'/storage/delete/([a-f0-9]+)',html).group(1)
            nonce=re.search(r'name="review_token" value="([a-f0-9]+)"',html).group(1)
            self.assertEqual(client.post('/storage/delete/'+identity,data={'csrf':'bad'}).status_code,403)
            response=client.post('/storage/delete/'+identity,data={'csrf':token,'review_token':nonce})
            self.assertEqual(response.status_code,302)
            self.assertFalse((self.root/'expired').exists())
            response=client.get('/download/expired')
            self.assertEqual(response.status_code,404)
            self.assertIn('no longer available',response.get_data(as_text=True))

    def test_streamed_download_lease_protects_until_close(self):
        import app
        old=self.build('old');(old/'module_output.zip').write_bytes(b'archive')
        # Download activity should protect even a synthetically expired workspace.
        with patch.object(app,'BUILD_DIR',self.root):
            client=app.app.test_client();response=client.get('/download/old',buffered=False)
            self.assertEqual(response.status_code,200)
            self.assertTrue(summary(self.root,30)['active'])
            response.close()
            self.assertFalse(summary(self.root,30)['active'])

    def test_operation_registration_waits_for_root_gate(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as pool:
            with gate(self.root):
                future=pool.submit(Lease,self.root,'later')
                time.sleep(.03);self.assertFalse(future.done())
            lease=future.result(timeout=2);lease.close()

    def test_generated_git_exclusions_are_narrow(self):
        import subprocess
        root=Path(__file__).resolve().parents[1]
        git=['git','-c','safe.directory='+root.as_posix()]
        self.assertEqual(subprocess.run(git+['check-ignore','builds/generated-placeholder'],cwd=root,capture_output=True).returncode,0)
        for path in ['MC4_1_IMPLEMENTATION.md','tests/test_build_storage.py','healthmap_module_compiler/src/module_compiler/build_storage.py']:
            self.assertEqual(subprocess.run(git+['check-ignore','--no-index',path],cwd=root,capture_output=True).returncode,1)

    def crashed(self, body):
        import subprocess,sys
        code='from pathlib import Path; import os; from module_compiler.storage_coord import gate,Lease; root=Path('+repr(str(self.root))+'); '+body
        result=subprocess.run([sys.executable,'-c',code],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,17,result.stderr)

    def test_terminated_gate_releases_os_ownership_and_allows_new_compilation(self):
        self.build('old')
        self.crashed('lock=gate(root); lock.__enter__(); os._exit(17)')
        with gate(self.root):pass
        import test_build_isolation as fixtures
        f=fixtures.BuildIsolationTests();f.setUp();self.addCleanup(f.doCleanups)
        from compiler_bridge import run_compiler_pipeline
        result=run_compiler_pipeline(f.docx,self.root,build_id='restarted',assets_dir=f.assets,resources_dir=f.resources)
        self.assertTrue(Path(result['zip_path']).is_file())

    def test_terminated_lease_protects_affected_family_but_not_admission(self):
        self.build('interrupted');self.build('unrelated')
        self.crashed("lease=Lease(root,'interrupted'); os._exit(17)")
        data=summary(self.root,7)
        self.assertIn('Interrupted',data['records']['interrupted']['reason'])
        self.assertIsNone(data['records']['unrelated']['reason'])
        lease=Lease(self.root,'new-work');lease.close()
        id,token,_=review(self.root,7);result=cleanup(self.root,id,token,7)
        self.assertEqual(result['removed'],1)
        self.assertTrue((self.root/'interrupted').exists())

    def test_legacy_markers_and_interrupted_cleanup_block_only_deletion(self):
        self.build('old');state=self.root/'.storage'
        (state/'coord.lock').write_text('unknown old protocol')
        self.assertEqual(summary(self.root,7)['eligible'],0)
        lease=Lease(self.root,'new');lease.close()
        (state/'coord.lock').unlink()
        self.crashed("lock=gate(root); lock.__enter__(); (root/'.storage/trash/partial').mkdir(parents=True); os._exit(17)")
        self.assertEqual(summary(self.root,7)['eligible'],0)
        create_build(self.root,'after-interruption')

    def test_live_process_gate_contention_is_not_mistaken_for_abandonment(self):
        import subprocess,sys
        self.build('old')
        code='from pathlib import Path; import time; from module_compiler.storage_coord import gate; lock=gate(Path('+repr(str(self.root))+')); lock.__enter__(); print("ready",flush=True); time.sleep(30)'
        process=subprocess.Popen([sys.executable,'-c',code],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertEqual(process.stdout.readline().strip(),'ready')
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(Lease,self.root,'waiting')
                time.sleep(.05);self.assertFalse(future.done())
                process.terminate();process.wait(timeout=5)
                lease=future.result(timeout=5);lease.close()
        finally:
            if process.poll() is None:process.kill();process.wait()
            process.stdout.close();process.stderr.close()


if __name__=='__main__':unittest.main()
