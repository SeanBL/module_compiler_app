"""Browser selections use ordinary source-bound confirmation and publication."""
import json
import re
from pathlib import Path
from urllib.parse import urlsplit
import unittest
from unittest.mock import patch
from docx import Document
from PIL import Image
import test_image_selections as fixtures
from module_compiler.image_selections import read_json, write_json
from module_compiler.asset_browser import catalogue
from module_compiler.diagnostics import CompilationBlocked


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.SelectionTests(); self.c.setUp(); self.addCleanup(self.c.doCleanups)

    def build(self, thumbnail=True):
        c = self.c
        c.fixture.source()
        if not thumbnail:
            doc = Document(c.f.docx); doc.tables[0].cell(2,1).text = 'typo.png'; doc.save(c.f.docx)
        Image.new('RGB',(256,256),'blue').save(c.f.assets/'outside.png')
        Image.new('RGB',(4,4),(235,0,0)).save(c.f.assets/'picture.png')
        with self.assertRaises(CompilationBlocked): c.f.run_build('origin')
        c.root=c.f.builds/'origin'
        return next(iter(c.state()['offers']))

    def entries(self, slot):
        response=self.c.client.get('/assets/origin/'+slot)
        self.assertEqual(response.status_code,200)
        return json.loads(re.search(r'id="asset-data" type="application/json">(.*?)</script>',response.get_data(as_text=True)).group(1))

    def inspect(self, slot, entry, **extra):
        state=self.c.state()
        return self.c.client.post('/assets/origin/'+slot+'/inspect/'+entry,
            data=dict(csrf=state['csrf'],revision=state['revision'],large='1',**extra))

    def test_no_thumbnail_outside_suggestions_confirm_recompile(self):
        c=self.c;slot=self.build(False)
        self.assertIsNone(c.state()['offers'][slot]['thumbnail'])
        self.assertIn('Browse Assets',c.client.get('/corrections/origin').get_data(as_text=True))
        before=c.state()['confirmed']
        rows=self.entries(slot); self.assertEqual(c.state()['confirmed'],before)
        self.assertFalse((c.root/'work/browser-previews').exists())
        entry=next(e for e in rows if e['filename']=='outside.png')
        response=self.inspect(slot,entry['id']);self.assertEqual(response.status_code,200)
        result=response.get_json()
        self.assertEqual(c.client.get(result['url']).mimetype,'image/png')
        self.assertFalse(c.state()['confirmed'])
        self.assertEqual(c.post('confirm',slot=slot,candidate=result['candidate']).status_code,302)
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('Authored reference: typo.png',html)
        self.assertNotIn('alt="Original Word thumbnail"',html)
        self.assertIn('Selected by you &mdash; awaiting recompilation',html)
        response=c.post('recompile');child=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertEqual(read_json(child,'diagnostics.json')['errors'],0)
        import zipfile
        with zipfile.ZipFile(child/'module_output.zip') as z:
            self.assertEqual(json.loads(z.read('module.json'))['slides'][0]['image'],'outside.webp')
            self.assertFalse(any('browser' in n for n in z.namelist()))
        with zipfile.ZipFile(next(child.glob('*_ANNOTATED.docx'))) as z:
            self.assertIn(b'outside.png',z.read('word/comments.xml'))

    def test_changed_disappearing_candidate_revision_csrf_and_invalid_ids(self):
        c=self.c;slot=self.build();entry=next(e for e in self.entries(slot) if e['filename']=='outside.png')
        result=self.inspect(slot,entry['id']).get_json()
        Image.new('RGB',(256,256),'green').save(c.f.assets/'outside.png')
        # The retained uploaded copy, rather than the external source, is authoritative.
        (c.root/'work/input/assets/outside.png').write_bytes(b'changed')
        self.assertEqual(c.post('confirm',slot=slot,candidate=result['candidate']).status_code,409)
        self.assertFalse(c.state()['confirmed'])
        self.assertEqual(self.inspect(slot,'bad').status_code,409)
        state=c.state()
        self.assertEqual(c.client.post('/assets/origin/'+slot+'/inspect/'+entry['id'],data={'csrf':'bad','revision':state['revision']}).status_code,409)
        self.assertEqual(c.client.get('/assets/origin/not-a-slot').status_code,404)
        self.assertEqual(c.client.get('/asset-preview/origin/'+'f'*32+'-192').status_code,404)

    def test_cache_reuse_unsafe_manifest_and_refresh_retention(self):
        c=self.c;slot=self.build();entry=next(e for e in self.entries(slot) if e['filename']=='outside.png')
        result=self.inspect(slot,entry['id']).get_json()
        with patch('module_compiler.asset_browser._decode',side_effect=AssertionError('cache decoded')):
            self.assertEqual(self.inspect(slot,entry['id']).status_code,200)
        c.post('confirm',slot=slot,candidate=result['candidate'])
        response=c.post('refresh');child=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertEqual(len(read_json(child,'image_selections.json')['confirmed']),1)
        records=read_json(c.root,'browser_catalogue.json');records[entry['id']]['path']=str(c.f.docx)
        write_json(c.root,'browser_catalogue.json',records)
        self.assertEqual(self.inspect(slot,entry['id']).status_code,409)

    def test_thousand_metadata_entries_no_eager_decode_nested_and_stable(self):
        c=self.c;slot=self.build(False)
        folder=c.root/'work/input/assets/nested';folder.mkdir()
        for n in range(1000): (folder/('asset-%04d.png'%n)).write_bytes(b'metadata-only')
        with patch('module_compiler.asset_browser._decode',side_effect=AssertionError('metadata decoded')):
            first=catalogue(c.root);second=catalogue(c.root)
        self.assertEqual(first,second)
        self.assertGreaterEqual(len(first),1002)
        self.assertEqual(sum(e['folder']=='nested' for e in first.values()),1000)
        self.assertFalse((c.root/'work/browser-previews').exists())

    def test_gallery_previews_do_not_create_correction_cards(self):
        c=self.c;slot=self.build(False);entry=self.entries(slot)[0];before=c.state()
        response=c.client.post('/assets/origin/'+slot+'/inspect/'+entry['id'],
            data=dict(csrf=before['csrf'],revision=before['revision'],large='0'))
        self.assertEqual(response.status_code,200)
        self.assertEqual(c.state(),before)

    def test_compact_header_labels_and_disabled_confirmation(self):
        c=self.c;slot=self.build()
        html=c.client.get('/assets/origin/'+slot).get_data(as_text=True)
        self.assertIn('class="browser-header"',html)
        self.assertIn('class="secondary-btn browser-close"',html)
        self.assertIn('<figcaption>Original Word thumbnail</figcaption>',html)
        for name in ['search','source','folder','sort','size']:
            self.assertIn('for="asset-'+name+'"',html)
        self.assertIn('id="asset-use" class="primary-btn" disabled',html)

    def test_browser_save_returns_to_heading_and_exposes_next_step(self):
        c=self.c;slot=self.build(False);entry=self.entries(slot)[0]
        candidate=self.inspect(slot,entry['id']).get_json()['candidate']
        response=c.post('confirm',slot=slot,candidate=candidate,confirmation_origin='browser')
        self.assertTrue(urlsplit(response.location).fragment.startswith('diagnostic-'))
        html=c.client.get(response.location).get_data(as_text=True)
        self.assertIn('Selection saved. Awaiting recompilation.',html)
        self.assertIn('href="#correction-review">Review and recompile',html)
        data=read_json(c.root,'diagnostics.json')
        data['diagnostics'].append(dict(code='STRUCTURAL_UNRECOGNIZED',severity='error',
            category='source document',explanation='Fix Word',provenance={}))
        data['errors']+=1;write_json(c.root,'diagnostics.json',data)
        response=c.post('confirm',slot=slot,candidate=candidate,confirmation_origin='browser')
        html=c.client.get(response.location).get_data(as_text=True)
        self.assertIn('class="primary-btn" data-next-unresolved',html)
        self.assertNotIn('Review and recompile',html)
        rejected=c.post('confirm',slot=slot,candidate='invalid',confirmation_origin='browser')
        self.assertEqual(rejected.status_code,409)
        self.assertNotIn('Selection saved. Awaiting recompilation.',rejected.get_data(as_text=True))

    def test_confirmed_visual_and_browsed_candidates_have_collapsed_alternatives(self):
        c=self.c;slot=self.build();offer=c.state()['offers'][slot]
        suggested=next(iter(offer['candidates']))
        c.post('confirm',slot=slot,candidate=suggested)
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('Selected by you &mdash; awaiting recompilation',html)
        c.post('remove',slot=slot)
        entry=next(e for e in self.entries(slot) if e['filename']=='outside.png')
        selected=self.inspect(slot,entry['id']).get_json()['candidate']
        c.post('confirm',slot=slot,candidate=selected)
        before=c.state()
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        primary,other=html.split('<details class="other-suggestions">',1)
        self.assertIn('Other suggested images (1)',other)
        self.assertIn('<strong>outside.png</strong>',primary)
        self.assertNotIn('<strong>outside.png</strong>',other)
        self.assertIn('Browse Assets',html);self.assertIn('Remove selection',html)
        self.assertEqual(c.state(),before)
        c.post('remove',slot=slot)
        self.assertNotIn('<details class="other-suggestions">',c.client.get('/corrections/origin').get_data(as_text=True))

    def test_scanning_previews_do_not_wait_for_manifest_write_lock(self):
        c=self.c;slot=self.build(False);entry=self.entries(slot)[0];before=c.state()
        (c.root/'selection.lock').write_text('busy')
        try:
            response=c.client.post('/assets/origin/'+slot+'/inspect/'+entry['id'],
                data=dict(csrf=before['csrf'],revision=before['revision'],large='0'))
            self.assertEqual(response.status_code,200)
            self.assertEqual(self.inspect(slot,entry['id']).status_code,409)
            self.assertEqual(c.state(),before)
        finally:
            (c.root/'selection.lock').unlink()

    def test_browser_confirmation_does_not_bypass_independent_blocker(self):
        c=self.c;slot=self.build(False);entry=self.entries(slot)[0]
        candidate=self.inspect(slot,entry['id']).get_json()['candidate']
        data=read_json(c.root,'diagnostics.json')
        data['diagnostics'].append(dict(code='STRUCTURAL_UNRECOGNIZED',severity='error',
            category='source document',explanation='Clarify Word heading',provenance={}))
        data['errors']+=1;write_json(c.root,'diagnostics.json',data)
        response=c.post('confirm',slot=slot,candidate=candidate)
        self.assertNotEqual(urlsplit(response.location).fragment,'recompile-module')
        html=c.client.get(response.location).get_data(as_text=True)
        self.assertNotIn('Ready to recompile.',html)
        self.assertTrue(c.state()['confirmed'])

    def test_mixed_engage_browser_without_thumbnail_and_suggested_selection(self):
        import test_additional_image_slots as roles
        fixture=roles.AdditionalSlotTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        first=fixture.table('engage 1',selected=(1,));first.cell(3,1).text='typo.png'
        fixture.table('engage 2',selected=(2,))
        Image.new('RGB',(256,256),'green').save(fixture.f.assets/'manual.png')
        state=fixture.build();self.assertEqual(len(state['offers']),2)
        c=fixture.c
        for slot,offer in state['offers'].items():
            if offer['thumbnail']:
                candidate=next(iter(offer['candidates']))
            else:
                response=c.client.get('/assets/origin/'+slot);self.assertEqual(response.status_code,200)
                entry=next(e for e in catalogue(c.root).values() if e['filename']=='manual.png')
                current=c.state()
                response=c.client.post('/assets/origin/'+slot+'/inspect/'+entry['id'],
                    data=dict(csrf=current['csrf'],revision=current['revision'],large='1'))
                candidate=response.get_json()['candidate']
            self.assertEqual(c.post('confirm',slot=slot,candidate=candidate).status_code,302)
        response=c.post('recompile');child=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertEqual(read_json(child,'diagnostics.json')['errors'],0)
        import zipfile
        with zipfile.ZipFile(child/'module_output.zip') as z: module=json.loads(z.read('module.json'))
        self.assertEqual(module['slides'][0]['items'][0]['image'],'manual.webp')
        self.assertEqual(module['slides'][0]['intro_image'],'known.webp')
        self.assertEqual(module['slides'][1]['layers'][1]['image'],'picture.webp')
        self.assertEqual(fixture.before,fixture.f.docx.read_bytes())


if __name__=='__main__': unittest.main()
