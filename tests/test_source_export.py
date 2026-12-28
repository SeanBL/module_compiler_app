import io
import json
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
import unittest
from unittest.mock import patch
from docx import Document
from module_compiler.image_selections import read_json
from module_compiler.source_export import export, access, revise, download_filename
import test_image_selections as fixtures


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.c=fixtures.SelectionTests();self.c.setUp();self.addCleanup(self.c.doCleanups)

    def save(self):
        c=self.c;slot,candidate=c.choose();c.post('confirm',slot=slot,candidate=candidate)
        return slot

    def package(self, build=None):
        c=self.c;build=build or c.root
        identity=export(build,lambda name:c.f.builds/name)
        return build/'source_exports'/identity/'revised_source.zip'

    def test_blocked_export_reupload_and_original_preservation(self):
        c=self.c;c.build(independent=True);self.save()
        original=(c.f.docx.read_bytes(),(c.root/'diagnostics.json').read_bytes())
        package=self.package()
        with zipfile.ZipFile(package) as z:
            self.assertEqual(Document(io.BytesIO(z.read('source.docx'))).tables[0].cell(2,1).text,'picture.png')
            self.assertEqual(z.read('assets/picture.png'),(c.f.assets/'picture.png').read_bytes())
            self.assertFalse(any('record' in n or 'preview' in n or 'confirmed' in n for n in z.namelist()))
        self.assertEqual(original,(c.f.docx.read_bytes(),(c.root/'diagnostics.json').read_bytes()))
        response=c.client.post('/build',data={'zip_file':(io.BytesIO(package.read_bytes()),'revised.zip')})
        self.assertIn('Compilation is blocked',response.get_data(as_text=True))
        self.assertNotIn('Use this image',response.get_data(as_text=True))

    def test_missing_filename_and_immutable_child(self):
        c=self.c;c.build(reference='');slot=self.save();package=self.package()
        with zipfile.ZipFile(package) as z,zipfile.ZipFile(c.f.docx) as original:
            doc=Document(io.BytesIO(z.read('source.docx')))
            self.assertEqual(doc.tables[0].cell(2,1).text,'picture.png')
            self.assertEqual(len(doc.inline_shapes),1)
            with zipfile.ZipFile(io.BytesIO(z.read('source.docx'))) as revised:
                for n in original.namelist():
                    if n!='word/document.xml':self.assertEqual(original.read(n),revised.read(n))
        response=c.post('recompile');child=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        c.post('remove',slot=slot)
        self.assertIsNone(access(c.root))
        self.assertTrue(self.package(child).is_file())

    def test_stale_request_snapshot_failure_and_previous_export(self):
        c=self.c;c.build();slot=self.save();old=self.package();before=old.read_bytes()
        state=c.state();response=c.client.post('/source-export/origin',data={'csrf':'bad','revision':state['revision']})
        self.assertEqual(response.status_code,409)
        selected=state['confirmed'][slot];(c.root/selected['snapshot']).write_bytes(b'changed')
        with self.assertRaises(ValueError):self.package()
        self.assertEqual(old.read_bytes(),before)
        self.assertEqual(c.state()['confirmed'],state['confirmed'])

    def test_export_post_download_and_failed_atomic_publication(self):
        c=self.c;c.build();self.save();state=c.state()
        response=c.client.post('/source-export/origin',data=dict(csrf=state['csrf'],revision=state['revision']))
        self.assertEqual(response.status_code,302)
        self.assertIn('/source-export/origin/',response.location)
        self.assertEqual(c.client.get(response.location).status_code,200)
        with patch('module_compiler.source_export.revise',side_effect=ValueError('Unsupported Word structure')):
            response=c.client.post('/source-export/origin',data=dict(csrf=state['csrf'],revision=state['revision']))
        self.assertIn('/corrections/origin',response.location)
        self.assertFalse(list((c.root/'source_exports').glob('.pending-*')))

    def test_split_run_comments_drawing_and_complex_content(self):
        from dataclasses import asdict
        from docx.oxml import OxmlElement
        from module_compiler.models.provenance import WordSourceIndex
        c=self.c;c.fixture.source();doc=Document(c.f.docx)
        cell=doc.tables[0].cell(2,1);cell.text=''
        p=cell.paragraphs[0];a=p.add_run('ty');a.bold=True
        b=p.add_run('po.png');b.italic=True
        doc.add_comment([a,b],'Original author comment',author='Author')
        p.add_run().add_picture(str(c.f.assets/'picture.png'))
        blob=io.BytesIO();doc.save(blob)
        origin=next(loc for loc in WordSourceIndex(doc).cells.values() if loc.cell_id=='t0:r2:c1')
        correction=dict(cell_id=origin.cell_id,origin=asdict(origin),reference='typo.png',export_name='selected.png')
        revised=revise(blob.getvalue(),[correction]);result=Document(io.BytesIO(revised))
        self.assertEqual(result.tables[0].cell(2,1).text,'selected.png')
        self.assertEqual(len(result.inline_shapes),1)
        self.assertTrue(next(r for r in result.tables[0].cell(2,1).paragraphs[0].runs if r.text).bold)
        with zipfile.ZipFile(io.BytesIO(blob.getvalue())) as old,zipfile.ZipFile(io.BytesIO(revised)) as new:
            self.assertEqual(old.read('word/comments.xml'),new.read('word/comments.xml'))
        a._r.append(OxmlElement('w:fldChar'));bad=io.BytesIO();doc.save(bad)
        with self.assertRaisesRegex(ValueError,'Fields'):revise(bad.getvalue(),[correction])

    def test_mixed_engage_references_deduplicate_and_reupload(self):
        import test_additional_image_slots as roles
        fixture=roles.AdditionalSlotTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.table('engage 1');fixture.table('engage 2',missing=True)
        state=fixture.build();c=fixture.c
        for slot,offer in state['offers'].items():
            c.post('confirm',slot=slot,candidate=next(iter(offer['candidates'])))
        identity=export(c.root,lambda name:c.f.builds/name)
        path=c.root/'source_exports'/identity/'revised_source.zip'
        with zipfile.ZipFile(path) as z:
            self.assertEqual(z.namelist().count('assets/picture.png'),1)
            self.assertEqual(len(Document(io.BytesIO(z.read('source.docx'))).inline_shapes),6)
        response=c.client.post('/build',data={'zip_file':(io.BytesIO(path.read_bytes()),'revised.zip')})
        self.assertIn('Module built successfully',response.get_data(as_text=True))
        self.assertNotIn('Use this image',response.get_data(as_text=True))

    def test_archive_layout_extras_preserved_and_uploaded_precedence(self):
        from PIL import Image
        import app
        c=self.c;c.fixture.source()
        Image.new('RGB',(4,4),(235,0,0)).save(c.f.assets/'picture.png')
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w') as z:
            z.write(c.f.docx,'module/source.docx');z.write(c.f.assets/'picture.png','module/assets/picture.png')
            z.writestr('module/resources/notes.pdf',b'original resource');z.writestr('README.txt',b'author instructions')
        with patch.dict(app.app.config,LIBRARY_SETTINGS_PATH=c.f.root/'disabled-settings.json'):
            c.client.post('/build',data={'zip_file':(io.BytesIO(data.getvalue()),'original.zip')})
        c.root=next(p for p in c.f.builds.iterdir() if p.name != '.storage');state=c.state();slot=next(iter(state['offers']))
        candidate=next(iter(state['offers'][slot]['candidates']))
        c.client.post('/corrections/'+c.root.name+'/confirm',data=dict(csrf=state['csrf'],revision=state['revision'],slot=slot,candidate=candidate))
        path=self.package()
        with zipfile.ZipFile(path) as z:
            self.assertIn('module/source.docx',z.namelist());self.assertEqual(z.read('README.txt'),b'author instructions')
            self.assertEqual(z.read('module/resources/notes.pdf'),b'original resource')
        current=c.state()
        response=c.client.post('/corrections/'+c.root.name+'/recompile',data=dict(csrf=current['csrf'],revision=current['revision']))
        child=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        with zipfile.ZipFile(self.package(child)) as z:
            self.assertIn('module/source.docx',z.namelist())
            self.assertEqual(z.read('README.txt'),b'author instructions')

    def test_shared_collision_adds_snapshot_only_and_preserves_unselected(self):
        from PIL import Image
        from compiler_bridge import run_compiler_pipeline
        from module_compiler.diagnostics import CompilationBlocked
        c=self.c;c.fixture.source();doc=Document(c.f.docx)
        from copy import deepcopy
        doc._element.body.insert(1,deepcopy(doc.tables[0]._tbl))
        doc.tables[1].cell(2,1).text='PICTURE.png';doc.save(c.f.docx)
        Image.new('RGB',(4,4),'blue').save(c.f.assets/'picture.png')
        shared=c.f.root/'shared';shared.mkdir()
        Image.new('RGB',(4,4),(235,0,0)).save(shared/'Picture.png')
        Image.new('RGB',(4,4),'green').save(shared/'not-selected.png')
        with self.assertRaises(CompilationBlocked):run_compiler_pipeline(c.f.docx,c.f.builds,build_id='origin',assets_dir=c.f.assets,resources_dir=c.f.resources,shared_assets_dir=shared)
        c.root=c.f.builds/'origin';state=c.state();slot=next(iter(state['offers']))
        candidate=next(k for k,e in state['offers'][slot]['candidates'].items() if e['source']=='shared')
        c.post('confirm',slot=slot,candidate=candidate)
        path=self.package()
        with zipfile.ZipFile(path) as z:
            names=[n for n in z.namelist() if 'selected_' in n]
            self.assertEqual(len(names),1)
            self.assertNotIn('assets/not-selected.png',z.namelist())
            self.assertEqual(z.read(names[0]),(shared/'Picture.png').read_bytes())
            revised=Document(io.BytesIO(z.read('source.docx')))
            self.assertEqual(revised.tables[1].cell(2,1).text,'PICTURE.png')

    def test_filename_only_browser_selection_exports_without_thumbnail(self):
        import test_asset_browser as browsers
        helper=browsers.BrowserTests();helper.setUp();self.addCleanup(helper.doCleanups)
        slot=helper.build(False);c=helper.c
        entry=next(e for e in helper.entries(slot) if e['filename']=='outside.png')
        candidate=helper.inspect(slot,entry['id']).get_json()['candidate']
        c.post('confirm',slot=slot,candidate=candidate)
        identity=export(c.root,lambda name:c.f.builds/name)
        path=c.root/'source_exports'/identity/'revised_source.zip'
        with zipfile.ZipFile(path) as z:
            doc=Document(io.BytesIO(z.read('source.docx')))
            self.assertEqual(len(doc.inline_shapes),0)
            self.assertEqual(doc.tables[0].cell(2,1).text,'outside.png')

    def test_archive_failure_preserves_previous_export_and_validates_download(self):
        c=self.c;c.build();self.save();previous=self.package();blob=previous.read_bytes()
        state=c.state()
        self.assertEqual(c.client.post('/source-export/origin',data=dict(csrf=state['csrf'],revision=-1)).status_code,409)
        with patch('module_compiler.source_export.zipfile.ZipFile.write',side_effect=OSError('disk failure')):
            with self.assertRaises(OSError):self.package()
        self.assertEqual(previous.read_bytes(),blob)
        self.assertFalse(list((c.root/'source_exports').glob('.pending-*')))
        self.assertEqual(c.client.get('/source-export/origin/invalid').status_code,404)
        identity=previous.parent.name
        previous.write_bytes(b'changed output')
        self.assertEqual(c.client.get('/source-export/origin/'+identity).status_code,404)

    def test_action_hierarchy_and_download_names(self):
        from module_compiler.image_selections import write_json
        c=self.c;c.build(independent=True)
        report=read_json(c.root,'diagnostics.json')
        for d in report['diagnostics']:
            if d.get('original')=='unrelated-missing.png':d['code']='ASSET_OUTPUT_COLLISION'
        write_json(c.root,'diagnostics.json',report)
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertNotIn('>Download Revised Source Package</button>',html)
        self.save()
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('class="primary-btn">Download Revised Source Package</button>',html)
        self.assertIn('update its asset folder',html)
        self.assertIn('class="secondary-btn">Recompile Module</button>',html)
        data=read_json(c.root,'diagnostics.json')
        data['diagnostics']=[d for d in data['diagnostics'] if d.get('original')!='unrelated-missing.png']
        data['diagnostics'].append(dict(code='QUIZ_QUESTION_INVALID',severity='error',category='source document',
            explanation='Fix quiz',provenance={}))
        data['module']=dict(module_id=1558,module_title='Psychological First Aid')
        write_json(c.root,'diagnostics.json',data)
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('fix the remaining errors in Word',html)
        state=c.state();response=c.client.post('/source-export/origin',data=dict(csrf=state['csrf'],revision=state['revision']))
        download=c.client.get(response.location)
        self.assertIn('REVISED_SOURCE_NOT_FOR_RELEASE_1558_Psychological_First_Aid.zip',download.headers['Content-Disposition'])

    def test_ready_and_success_export_stays_secondary(self):
        c=self.c;c.build();self.save()
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('class="primary-btn">Recompile Module</button>',html)
        self.assertIn('class="secondary-btn">Download Revised Source Package</button>',html)
        response=c.post('recompile');child=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        html=c.client.get(response.location).get_data(as_text=True)
        self.assertIn('class="secondary-btn">Download Revised Source Package</button>',html)
        self.assertIn('class="primary-btn" href="/download/'+child.name,html)
        self.assertIn('class="primary-btn" href="/preview/'+child.name,html)
        self.assertIn('isolation_123.zip',c.client.get('/download/'+child.name).headers['Content-Disposition'])
        permission=access(child)
        response=c.client.post('/source-export/'+child.name,data=dict(csrf=permission['csrf'],revision=permission['revision']))
        self.assertIn('REVISED_SOURCE_NOT_FOR_RELEASE_123_Isolation.zip',c.client.get(response.location).headers['Content-Disposition'])


class DownloadFilenameTests(unittest.TestCase):
    def test_safe_recognizable_names_and_limits(self):
        prefix='REVISED_SOURCE_NOT_FOR_RELEASE_'
        self.assertEqual(download_filename(dict(module_id=1558,module_title='Psychological First Aid')),
                         prefix+'1558_Psychological_First_Aid.zip')
        self.assertEqual(download_filename(),prefix+'Unknown_ID_Untitled_Module.zip')
        for value in ['CON','LPT1.txt','A<>:"/\\|?*B','.. ', 'Title\twith\nspaces', '\u65e5\u672c\u8a9e \u00e9', '\U0001f600'*300]:
            result=download_filename(dict(module_id=value,module_title=value))
            self.assertTrue(result.startswith(prefix));self.assertTrue(result.endswith('.zip'))
            self.assertLessEqual(len(result.encode('utf-16-le'))//2,180)
            self.assertFalse(any(ch in result for ch in '<>:"/\\|?*\r\n\t'))
        self.assertIn('\u65e5\u672c\u8a9e_\u00e9',download_filename(dict(module_title='\u65e5\u672c\u8a9e \u00e9')))


if __name__=='__main__':unittest.main()
