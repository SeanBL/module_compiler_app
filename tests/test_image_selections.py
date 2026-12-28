from urllib.parse import urlsplit
import json
import io
from pathlib import Path
from unittest.mock import patch
import unittest
import zipfile
from PIL import Image
from docx import Document
from copy import deepcopy
import test_visual_recovery as fixtures
import app
from module_compiler.image_selections import read_json
from module_compiler.diagnostics import CompilationBlocked


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.VisualRecoveryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f = self.fixture.f
        self.patch = patch.object(app, 'BUILD_DIR', self.f.builds)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.client = app.app.test_client()

    def build(self, reference='typo.png', duplicate=False, weak=False, extras=False, independent=False, collision=False):
        self.fixture.source(reference)
        if duplicate:
            doc = Document(self.f.docx)
            doc._element.body.insert(1, deepcopy(doc.tables[0]._tbl))
            doc.save(self.f.docx)
        if independent or collision:
            doc=Document(self.f.docx)
            table=deepcopy(doc.tables[0]._tbl)
            doc._element.body.append(table)
            cell=doc.tables[-1].cell(2,1)
            cell.text='picture.jpg' if collision else 'unrelated-missing.png'
            doc.save(self.f.docx)
        Image.new('RGB', (4,4), (235 if weak else 254,0,0)).save(self.f.assets / 'picture.png')
        if collision:
            Image.new('RGB',(4,4),'blue').save(self.f.assets/'picture.jpg')
        if extras:
            Image.new('RGB',(4,4),(235,0,0)).save(self.f.assets/'alternative.png')
        with self.assertRaises(CompilationBlocked):
            self.f.run_build('origin')
        self.root = self.f.builds / 'origin'
        return self.state()

    def state(self):
        return read_json(self.root, 'image_selections.json')

    def post(self, action, **fields):
        state = self.state()
        return self.client.post('/corrections/origin/' + action,
            data=dict(csrf=state['csrf'], revision=state['revision'], **fields))

    def choose(self, state=None):
        state = state or self.state()
        slot = next(iter(state['offers']))
        candidate = next(iter(state['offers'][slot]['candidates']))
        return slot,candidate

    def test_confirm_recompile_and_original_preservation(self):
        self.build()
        before = (self.f.docx.read_bytes(), (self.root/'diagnostics.json').read_bytes())
        slot,candidate = self.choose()
        self.assertEqual(self.post('confirm',slot=slot,candidate=candidate).status_code,302)
        response = self.post('recompile')
        self.assertEqual(response.status_code,302)
        target = self.f.builds / urlsplit(response.location).path.rsplit('/',1)[-1]
        report = read_json(target,'diagnostics.json')
        self.assertEqual(report['errors'],0)
        self.assertIn('IMAGE_USER_CONFIRMED',[d['code'] for d in report['diagnostics']])
        with zipfile.ZipFile(target/'module_output.zip') as z:
            self.assertEqual(json.loads(z.read('module.json'))['slides'][0]['image'],'picture.webp')
            self.assertFalse(any('selection' in n or 'confirmed' in n for n in z.namelist()))
        self.assertEqual(before,(self.f.docx.read_bytes(),(self.root/'diagnostics.json').read_bytes()))
        with zipfile.ZipFile(next(target.glob('*_ANNOTATED.docx'))) as z:
            self.assertIn(b'picture.png',z.read('word/comments.xml'))
        html=self.client.get(response.location).get_data(as_text=True)
        self.assertIn('Image corrections applied.',html)
        self.assertNotIn('Recompile Module',html)
        self.assertIn('Review or change',html)

    def test_missing_filename(self):
        self.build(reference='')
        slot,candidate = self.choose()
        self.post('confirm',slot=slot,candidate=candidate)
        response=self.post('recompile')
        target=self.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertEqual(read_json(target,'diagnostics.json')['errors'],0)

    def test_remove_change_stale_and_bad_ids(self):
        self.build()
        slot,candidate=self.choose()
        old=self.state()
        self.post('confirm',slot=slot,candidate=candidate)
        self.assertEqual(self.client.post('/corrections/origin/remove',data=dict(csrf=old['csrf'],revision=old['revision'],slot=slot)).status_code,409)
        self.assertEqual(self.post('confirm',slot=slot,candidate='unknown').status_code,409)
        self.assertEqual(self.post('remove',slot=slot).status_code,302)
        self.assertFalse(self.state()['confirmed'])
        self.assertEqual(self.post('recompile').status_code,400)

    def test_changed_candidate_and_csrf(self):
        self.build()
        slot,candidate=self.choose()
        path=Path(self.state()['offers'][slot]['candidates'][candidate]['path'])
        path.write_bytes(b'changed')
        self.assertEqual(self.post('confirm',slot=slot,candidate=candidate).status_code,409)
        self.assertEqual(self.client.post('/corrections/origin/confirm',data=dict(revision=0,slot=slot,candidate=candidate)).status_code,403)
        self.assertEqual(self.client.get('/corrections/origin/confirm').status_code,405)

    def test_multiple_same_reference_slots_independent(self):
        self.build(duplicate=True)
        state=self.state()
        self.assertEqual(len(state['offers']),2)
        for slot,offer in state['offers'].items():
            self.post('confirm',slot=slot,candidate=next(iter(offer['candidates'])))
        response=self.post('recompile')
        target=self.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertEqual(read_json(target,'diagnostics.json')['errors'],0)

    def test_weak_confirmation_and_change_candidate(self):
        self.build(weak=True,extras=True)
        slot,offer=next(iter(self.state()['offers'].items()))
        ids=list(offer['candidates'])
        self.assertEqual(len(ids),2)
        for candidate in ids:
            self.assertEqual(self.post('confirm',slot=slot,candidate=candidate).status_code,302)
            self.assertEqual(self.state()['confirmed'][slot]['candidate_id'],candidate)

    def test_duplicate_recompile_is_idempotent_and_retry_retains_state(self):
        self.build(independent=True)
        slot,candidate=self.choose()
        self.post('confirm',slot=slot,candidate=candidate)
        state=self.state()
        payload=dict(csrf=state['csrf'],revision=state['revision'])
        response=self.client.post('/corrections/origin/recompile',data=payload)
        duplicate=self.client.post('/corrections/origin/recompile',data=payload)
        self.assertEqual(response.location,duplicate.location)
        target=self.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertFalse((target/'module_output.zip').exists())
        self.assertIn('ASSET_NOT_FOUND',[d['code'] for d in read_json(target,'diagnostics.json')['diagnostics']])
        self.assertTrue(self.state()['confirmed'])
        self.assertNotEqual(self.post('recompile').location,response.location)

    def test_output_collision_stays_blocking(self):
        self.build(collision=True)
        slot,candidate=self.choose()
        self.post('confirm',slot=slot,candidate=candidate)
        response=self.post('recompile')
        target=self.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertIn('ASSET_OUTPUT_COLLISION',[d['code'] for d in read_json(target,'diagnostics.json')['diagnostics']])
        self.assertFalse((target/'module_output.zip').exists())

    def test_changed_source_snapshot_lock_and_origin_protection(self):
        self.build()
        slot,candidate=self.choose()
        state=self.state()
        response=self.client.post('/corrections/origin/confirm',data=dict(csrf=state['csrf'],revision=0,slot=slot,candidate=candidate),headers={'Origin':'https://evil.example'})
        self.assertEqual(response.status_code,403)
        (self.root/'selection.lock').write_text('busy')
        self.assertEqual(self.post('confirm',slot=slot,candidate=candidate).status_code,409)
        (self.root/'selection.lock').unlink()
        context=read_json(self.root,'selection_context.json')
        (self.root/context['document']).write_bytes(b'changed document')
        self.assertEqual(self.post('confirm',slot=slot,candidate=candidate).status_code,409)

    def test_refresh_from_retained_input_without_upload(self):
        self.build()
        response=self.post('refresh')
        self.assertEqual(response.status_code,302)
        target=self.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        state=read_json(target,'image_selections.json')
        self.assertTrue(state['offers'])
        self.assertFalse(state['confirmed'])
        self.assertEqual(read_json(target,'selection_parent.json')['origin'],'origin')

    def test_unsupported_layout_and_uncertain_source_not_offered(self):
        self.fixture.source()
        doc=Document(self.f.docx)
        doc.tables[0].cell(2,1).add_paragraph('other.png')
        doc.save(self.f.docx)
        with self.assertRaises(CompilationBlocked): self.f.run_build('uncertain')
        self.assertFalse((self.f.builds/'uncertain/image_selections.json').exists())

    def test_uploaded_archive_is_retained_unchanged_and_card_has_controls(self):
        self.fixture.source()
        Image.new('RGB',(4,4),(235,0,0)).save(self.f.assets/'picture.png')
        output=io.BytesIO()
        with zipfile.ZipFile(output,'w') as z:
            z.write(self.f.docx,'module.docx')
            z.write(self.f.assets/'picture.png','assets/picture.png')
            z.writestr('upload.zip',b'not the original archive')
        blob=output.getvalue()
        with patch.dict(app.app.config,LIBRARY_SETTINGS_PATH=self.f.root/'settings.json'):
            response=self.client.post('/build',data={'zip_file':(io.BytesIO(blob),'module.zip')})
        self.assertEqual(response.status_code,200)
        build=next(p for p in self.f.builds.iterdir() if p.name != '.storage')
        self.assertEqual((build/'upload/upload.zip').read_bytes(),blob)
        self.assertIn('Use this image',response.get_data(as_text=True))

    def test_newly_resolved_authored_filename_cannot_be_overridden(self):
        self.build()
        slot,candidate=self.choose()
        self.post('confirm',slot=slot,candidate=candidate)
        from module_compiler.asset_resolution import AssetIndex
        original=AssetIndex.choose
        with patch.object(AssetIndex,'choose',lambda index,ref: [('shared',Path('new.png'))] if ref=='typo.png' else original(index,ref)):
            response=self.post('recompile')
        target=self.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertGreater(read_json(target,'diagnostics.json')['errors'],0)
        self.assertFalse((target/'module_output.zip').exists())

    def test_automatic_exact_recovery_has_no_replacement_controls(self):
        self.fixture.source()
        self.f.run_build('origin')
        self.root=self.f.builds/'origin'
        self.assertFalse(self.state()['offers'])
        self.assertNotIn('Use this image',self.client.get('/corrections/origin').get_data(as_text=True))


if __name__ == '__main__': unittest.main()
