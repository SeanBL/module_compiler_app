"""Real Word -> source corrections -> normal runtime/ZIP for Engage roles."""
import json
from pathlib import Path
import unittest
import zipfile
from PIL import Image
from docx import Document
import test_image_selections as fixtures
from module_compiler.diagnostics import CompilationBlocked
from module_compiler.image_selections import read_json


class AdditionalSlotTests(unittest.TestCase):
    def setUp(self):
        self.c=fixtures.SelectionTests();self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.f=self.c.f
        self.doc=Document()
        self.doc.add_paragraph('Module title: Roles')
        self.doc.add_paragraph('Module id: 123')
        Image.new('RGB',(4,4),'blue').save(self.f.assets/'known.png')

    def table(self,kind,missing=False,selected=(0,1,2),mode='append'):
        contents={'engage 1':['Intro','1. Item A','2. Item B','[button] First','[button] Second'],
                  'engage 2':['Intro','Layer A','Layer B','[button] Reveal'],
                  'decision':['Prompt','[button] Yes','[button] No'],
                  'panel':['First row','Second row']}[kind]
        t=self.doc.add_table(rows=2+len(contents),cols=3)
        t.cell(0,0).text='Header: Repeated'
        for cell,label in zip(t.rows[1].cells,['English','Image','Notes']):cell.text=label
        for n,content in enumerate(contents):
            t.cell(n+2,0).text=content
            t.cell(n+2,2).text='Slide type = '+kind+ ('\nMode = replace' if mode=='replace' else '')
            if n<3 and not content.startswith('[button]'):
                cell=t.cell(n+2,1)
                if n in selected:
                    cell.text='' if missing else 'typo.png'
                    cell.paragraphs[0].add_run().add_picture(str(self.f.assets/'picture.png'))
                else:cell.text='known.png'
        return t

    def build(self):
        self.doc.save(self.f.docx)
        self.before=self.f.docx.read_bytes()
        Image.new('RGB',(4,4),(235,0,0)).save(self.f.assets/'picture.png')
        with self.assertRaises(CompilationBlocked):self.f.run_build('origin')
        self.c.root=self.f.builds/'origin'
        return self.c.state() if (self.c.root/'image_selections.json').exists() else dict(offers={})

    def confirm_all(self):
        for slot,offer in self.c.state()['offers'].items():
            self.assertEqual(self.c.post('confirm',slot=slot,candidate=next(iter(offer['candidates']))).status_code,302)
        response=self.c.post('recompile')
        target=self.f.builds/response.location.rsplit('/',1)[-1]
        report=read_json(target,'diagnostics.json')
        self.assertEqual(report['errors'],0,report['diagnostics'])
        self.assertEqual(self.before,self.f.docx.read_bytes())
        with zipfile.ZipFile(target/'module_output.zip') as z:
            self.assertFalse(any('selection' in n or 'source_slots' in n for n in z.namelist()))
            module=json.loads(z.read('module.json'))
        return module,report,target

    def test_engage1_intro_items_same_filename_independent(self):
        self.table('engage 1')
        state=self.build()
        self.assertEqual(len(state['offers']),3)
        self.assertEqual({o['semantic_role']['kind'] for o in state['offers'].values()},{'engage1_intro','engage1_item'})
        html=self.c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('Engage 1 introduction',html)
        self.assertIn('Engage 1 item: First',html)
        module,report,target=self.confirm_all()
        slide=module['slides'][0]
        self.assertEqual(slide['intro_image'],'picture.webp')
        self.assertEqual([i['image'] for i in slide['items']],['picture.webp']*2)
        self.assertEqual([i['label'] for i in slide['items']],['First','Second'])
        self.assertEqual(report['warnings'],3)
        expected={o['cell_id'] for o in state['offers'].values()}
        actual=[{o['cell_id'] for o in d['provenance']['origins']} for d in report['diagnostics'] if d['code']=='IMAGE_USER_CONFIRMED']
        self.assertEqual({next(iter(cells)) for cells in actual},expected)
        self.assertTrue(all(len(cells)==1 for cells in actual))
        with zipfile.ZipFile(next(target.glob('*_ANNOTATED.docx'))) as z:
            self.assertIn(b'picture.png',z.read('word/comments.xml'))

    def test_engage1_missing_item_preserves_other_images(self):
        self.table('engage 1',missing=True,selected=(1,))
        self.assertEqual(len(self.build()['offers']),1)
        module,_,_=self.confirm_all();slide=module['slides'][0]
        self.assertEqual(slide['intro_image'],'known.webp')
        self.assertEqual([i['image'] for i in slide['items']],['picture.webp','known.webp'])

    def test_engage2_intro_layers_append(self):
        self.table('engage 2')
        self.assertEqual(len(self.build()['offers']),3)
        module,_,_=self.confirm_all();slide=module['slides'][0]
        self.assertEqual(slide['intro_image'],'picture.webp')
        self.assertEqual([l['image'] for l in slide['layers']],['picture.webp']*2)

    def test_engage1_missing_introduction(self):
        self.table('engage 1',missing=True,selected=(0,))
        self.assertEqual(len(self.build()['offers']),1)
        module,_,_=self.confirm_all()
        self.assertEqual(module['slides'][0]['intro_image'],'picture.webp')
        self.assertEqual([i['image'] for i in module['slides'][0]['items']],['known.webp']*2)

    def test_engage2_missing_introduction(self):
        self.table('engage 2',missing=True,selected=(0,))
        self.assertEqual(len(self.build()['offers']),1)
        module,_,_=self.confirm_all()
        self.assertEqual(module['slides'][0]['intro_image'],'picture.webp')
        self.assertEqual([i['image'] for i in module['slides'][0]['layers']],['known.webp']*2)

    def test_multiple_image_rows_in_one_engage1_item_require_clarification(self):
        t=self.table('engage 1',selected=(1,2))
        # Removing the second numbered boundary makes it a continuation of
        # item one. One button preserves a valid slide with two image cells.
        t.cell(4,0).text='Continuation'
        t.cell(6,0).text=''
        state=self.build()
        self.assertFalse(state['offers'])

    def test_merged_image_cell_is_not_selectable(self):
        t=self.table('engage 2',selected=(1,))
        t.cell(3,1).merge(t.cell(4,1))
        state=self.build()
        self.assertFalse(state['offers'])

    def test_engage2_missing_layer_replace_mode(self):
        self.table('engage 2',missing=True,selected=(2,),mode='replace')
        self.assertEqual(len(self.build()['offers']),1)
        module,_,_=self.confirm_all();slide=module['slides'][0]
        self.assertEqual(slide['mode'],'replace')
        self.assertEqual(slide['intro_image'],'known.webp')
        self.assertEqual([l['image'] for l in slide['layers']],['known.webp','picture.webp'])

    def test_mixed_slide_types_repeated_headers(self):
        self.table('panel',selected=(0,))
        # Panel has one rendered field; make the second row image-free.
        self.doc.tables[0].cell(3,1).text=''
        self.table('engage 1',selected=(1,))
        self.table('engage 2',selected=(2,))
        self.assertEqual(len(self.build()['offers']),3)
        module,report,_=self.confirm_all()
        self.assertEqual(len(module['slides']),3)
        self.assertEqual(report['warnings'],3)

    def test_decision_is_not_a_runtime_image_target(self):
        self.table('decision',selected=(0,))
        state=self.build()
        self.assertFalse(state['offers'])
        self.assertIn('IMAGE_SLOT_UNSUPPORTED',[d['code'] for d in read_json(self.c.root,'diagnostics.json')['diagnostics']])
        html=self.c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('A filename alone cannot add an unsupported runtime image role',html)
        self.assertNotIn('Use this image',html)

    def test_panel_multiple_image_rows_are_not_independent_slots(self):
        self.table('panel',selected=(0,1))
        self.assertFalse(self.build()['offers'])

    def test_accepted_panel_manifest_without_new_role_metadata(self):
        self.table('panel',selected=(0,))
        self.doc.tables[0].cell(3,1).text=''
        state=self.build()
        from module_compiler.image_selections import write_json
        for offer in state['offers'].values():
            del offer['semantic_role'];del offer['role_label']
        write_json(self.c.root,'image_selections.json',state)
        module,_,_=self.confirm_all()
        self.assertEqual(module['slides'][0]['image'],'picture.webp')


if __name__=='__main__':unittest.main()
