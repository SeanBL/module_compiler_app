"""MC3.1 recovery and suggestion tests, entirely synthetic and temporary."""
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile
from docx import Document
from PIL import Image
import test_hybrid_assets as hybrid
from module_compiler.diagnostics import CompilationBlocked


class ImageRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.h = hybrid.HybridAssetsTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)

    def cell(self, texts):
        doc = Document(self.h.f.docx)
        cell = doc.tables[0].cell(2, 1)
        cell.text = ''
        for text in texts:
            cell.add_paragraph(text)
        doc.save(self.h.f.docx)
        return self.h.f.docx.read_bytes()

    def test_period_above_below_letter_warning_zip_and_original_locations(self):
        for i, texts in enumerate([['.', 'picture'], ['picture', '!'], ['x', 'picture']]):
            with self.subTest(texts=texts):
                before = self.cell(texts)
                assets = hybrid.isolation.BuildIsolationTests.contents(self.h.f.assets)
                result = self.h.build(str(i))
                report = self.h.report(str(i))
                warnings = [d for d in report['diagnostics'] if d['code'] == 'IMAGE_STRAY_TEXT_IGNORED']
                self.assertEqual(len(warnings), 1)
                self.assertEqual(warnings[0]['provenance']['origins'][0]['text'], texts[0] if texts[0] != 'picture' else texts[1])
                self.assertEqual(self.h.f.docx.read_bytes(), before)
                self.assertEqual(assets, hybrid.isolation.BuildIsolationTests.contents(self.h.f.assets))
                with zipfile.ZipFile(result['zip_path']) as z:
                    self.assertIn('assets/picture.webp', z.namelist())
                    self.assertNotIn('image_cells', z.read('module.json').decode())
                with zipfile.ZipFile(result['annotated_doc']) as z:
                    self.assertIn(b'Ignored accidental', z.read('word/comments.xml'))
                    self.assertIn(b'w:highlight', z.read('word/document.xml'))

    def test_meaningful_words_and_competing_letter_block(self):
        Image.new('RGB', (4,4)).save(self.h.f.assets / 'x.png')
        for i, texts in enumerate([['unexpected word', 'picture'], ['x','picture'], ['missing','another']]):
            self.cell(texts)
            with self.assertRaises(CompilationBlocked):
                self.h.build(str(i))
            self.assertIn('IMAGE_CELL_COMPETING' if i == 1 else 'IMAGE_CELL_UNCLEAR', [d['code'] for d in self.h.report(str(i))['diagnostics']])

    def test_single_letter_asset_is_preserved(self):
        Image.new('RGB', (4,4)).save(self.h.f.assets / 'x.png')
        self.cell(['x'])
        result = self.h.build()
        self.assertTrue((result['output_dir'] / 'assets/x.webp').exists())
        self.assertEqual(self.h.report()['warnings'], 0)

    def test_shared_recovery_and_independent_missing_error(self):
        self.h.image('shared.png')
        self.h.document('shared', 'missing')
        self.cell(['.', 'shared'])
        with self.assertRaises(CompilationBlocked):
            self.h.build()
        codes = [d['code'] for d in self.h.report()['diagnostics']]
        self.assertIn('IMAGE_STRAY_TEXT_IGNORED', codes)
        self.assertIn('ASSET_NOT_FOUND', codes)

    def test_filename_suggestions_are_deterministic_not_substitutions(self):
        for i, typo in enumerate(['pictre', 'pictture', 'pictxre', 'pictrue']):
            self.h.document(typo)
            with self.assertRaises(CompilationBlocked):
                self.h.build(str(i))
            diagnostic = next(d for d in self.h.report(str(i))['diagnostics'] if d['code']=='ASSET_NOT_FOUND')
            self.assertIn('uploaded: picture.png', diagnostic['correction'])
            self.assertIn('suggestions only', diagnostic['correction'])
        self.h.image('unusual-shared-name.png')
        chosen, report = self.h.resolve(['unusual-shared-nam'])
        self.assertIn('shared:', report.items[-1].correction)
        self.assertFalse(chosen)
        self.h.document('zzzzzzzzzz')
        with self.assertRaises(CompilationBlocked): self.h.build('weak')
        self.assertNotIn('Possible filenames', self.h.report('weak')['diagnostics'][-1]['correction'])

    def test_disabled_library_has_no_shared_suggestions(self):
        self.h.image('special-name.png')
        self.h.document('special-nam')
        with self.assertRaises(CompilationBlocked): self.h.build(shared=False)
        self.assertNotIn('shared:', self.h.report()['diagnostics'][-1]['correction'])

    def test_warning_only_flask_actions_and_report(self):
        import app
        before = self.cell(['.', 'picture'])
        payload = io.BytesIO()
        with zipfile.ZipFile(payload,'w') as z:
            z.writestr('module.docx',before)
            z.write(self.h.f.assets/'picture.png','assets/picture.png')
        with patch.dict(app.app.config, LIBRARY_SETTINGS_PATH=self.h.root/'settings.json'), patch.object(app,'BUILD_DIR',self.h.f.builds):
            client=app.app.test_client()
            response=client.post('/build',data={'zip_file':(io.BytesIO(payload.getvalue()),'module.zip')})
            html=response.get_data(as_text=True)
            for text in ['1 warning', 'Preview Module','Download ZIP','Download Annotated Word Document','Resolved assets: 1 / 1']:
                self.assertIn(text,html)
            build=next(p for p in self.h.f.builds.iterdir() if p.name != '.storage')
            response=client.get('/diagnostics/'+build.name)
            self.assertIn(b'IMAGE_STRAY_TEXT_IGNORED',response.data)

    def test_existing_multirow_images_commands_and_valid_output(self):
        self.h.image('second.png')
        self.h.document('picture','second')
        doc=Document(self.h.f.docx)
        doc.tables[0].cell(2,2).text += ' [[LOCKED]]'
        doc.save(self.h.f.docx)
        self.h.build()
        self.assertEqual(self.h.report()['asset_summary']['required'],2)
        self.h.f.document()
        self.h.f.builds = self.h.root / 'compatibility-builds'
        self.h.test_zip_only_matches_accepted_baseline_bytes()

    def test_engage_cells_with_thumbnail_and_commands(self):
        import test_source_provenance as source
        for i, (kind, values) in enumerate([
                ('engage 1', ('Intro', '1. Item', '[button] One')),
                ('engage 2', ('Intro', 'Layer', '[button] Reveal'))]):
            fixture = source.SourceProvenanceTests()
            fixture.setUp()
            try:
                table = fixture.panel(values, kind)
                cell = table.cell(2, 1)
                cell.text = '.'
                cell.add_paragraph().add_run().add_picture(str(self.h.f.assets / 'picture.png'))
                cell.add_paragraph('picture')
                fixture.doc.save(self.h.f.docx)
                self.h.build(str(i))
                data = self.h.report(str(i))
                self.assertEqual(data['asset_summary']['uploaded'], 1)
                self.assertIn('IMAGE_STRAY_TEXT_IGNORED', [d['code'] for d in data['diagnostics']])
            finally:
                fixture.doCleanups()

    def test_legacy_trailing_text_warning_zip_and_annotation(self):
        for i, (reference, description) in enumerate([
                ('Standard', 'Conclusion image'), ('picture', 'Closing illustration')]):
            self.h.f.document()
            if reference == 'Standard':
                Image.new('RGB', (4, 4)).save(self.h.f.assets / 'Standard.png')
            before = self.cell([reference, description])
            doc = Document(self.h.f.docx)
            if reference == 'Standard':
                table = doc.tables[0]
                body = table.cell(2, 0).text
                table.cell(1, 0).text = 'Image'
                table.cell(1, 1).text = 'English Text'
                table.cell(2, 0).text = reference
                table.cell(2, 0).add_paragraph(description)
                table.cell(2, 1).text = body
            doc.tables[0].cell(0, 0).text = 'Header: Conclusions (continued)'
            doc.tables[0].cell(2, 2).text = 'Slide Type = Panel [[LOCKED]]'
            doc.save(self.h.f.docx)
            before = self.h.f.docx.read_bytes()
            result = self.h.build(str(i))
            data = self.h.report(str(i))
            self.assertEqual(data['errors'], 0)
            warnings = [d for d in data['diagnostics'] if d['code'] == 'IMAGE_UNUSED_TRAILING_TEXT']
            self.assertEqual(len(warnings), 1)
            warning = warnings[0]
            self.assertEqual(warning['original'], description)
            self.assertIn(reference + '.png', warning['explanation'])
            self.assertNotIn('accidental', warning['explanation'])
            origin = warning['provenance']['origins'][0]
            self.assertEqual((origin['table'], origin['row'], origin['column'], origin['paragraph']), (0, 2, 0, 1) if reference == 'Standard' else (0, 2, 1, 2))
            self.assertEqual(self.h.f.docx.read_bytes(), before)
            with zipfile.ZipFile(result['annotated_doc']) as z:
                comments = z.read('word/comments.xml').decode()
                self.assertIn('was unused', comments)
                self.assertIn(description, comments)
                self.assertIn(b'w:highlight', z.read('word/document.xml'))
            with zipfile.ZipFile(result['zip_path']) as z:
                self.assertIn('assets/' + reference.lower() + '.webp', z.namelist())

    def test_trailing_competitors_and_uncertain_syntax_still_block(self):
        Image.new('RGB', (4, 4)).save(self.h.f.assets / 'other.png')
        self.h.image('one/duplicate.png')
        self.h.image('two/duplicate.png')
        for i, trailing in enumerate(['other.png', 'duplicate', 'pictrue', 'absent.png',
                'folder/missing', r'C:\images\absent', '[[UNKNOWN]]', '[button] Unknown', 'Layout = mystery']):
            with self.subTest(trailing=trailing):
                self.cell(['picture', trailing])
                with self.assertRaises(CompilationBlocked): self.h.build(str(i))
                errors = [d for d in self.h.report(str(i))['diagnostics'] if d['severity'] == 'error']
                self.assertTrue(errors)
                self.assertTrue(all(d['original'] == trailing or d['code'] == 'IMAGE_CELL_COMPETING' for d in errors))
                self.assertFalse(any(d['code'] == 'IMAGE_CELL_UNCLEAR' and d['original'] == 'picture' for d in errors))
                self.assertNotIn('IMAGE_UNUSED_TRAILING_TEXT', [d['code'] for d in self.h.report(str(i))['diagnostics']])

    def test_merged_image_aliases_keep_one_warning(self):
        doc = Document(self.h.f.docx)
        table = doc.tables[0]
        table.add_row()
        table.cell(3, 0).text = 'Continuation'
        table.cell(3, 2).text = 'Slide Type = Panel [[LOCKED]]'
        merged = table.cell(2, 1).merge(table.cell(3, 1))
        merged.text = 'picture'
        merged.add_paragraph('Closing illustration')
        doc.save(self.h.f.docx)
        self.h.build()
        data = self.h.report()
        self.assertEqual(data['errors'], 0)
        warnings = [d for d in data['diagnostics'] if d['code'] == 'IMAGE_UNUSED_TRAILING_TEXT']
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]['provenance']['origins'][0]['cell_id'], 't0:r2:c1')

    def test_legacy_unused_text_package_matches_mc22_baseline(self):
        self.cell(['picture', 'Closing illustration'])
        self.h.test_zip_only_matches_accepted_baseline_bytes()

    def test_competing_cell_single_primary_error_and_slot_summary(self):
        from xml.etree import ElementTree as ET
        Image.new('RGB', (4, 4)).save(self.h.f.assets / 'other.png')
        for i, leading in enumerate([[], ['.']]):
            self.h.f.document()
            self.cell(leading + ['picture', 'other'])
            with self.assertRaises(CompilationBlocked): self.h.build(str(i))
            data = self.h.report(str(i))
            errors = [d for d in data['diagnostics'] if d['severity'] == 'error']
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0]['code'], 'IMAGE_CELL_COMPETING')
            self.assertEqual({o['text'] for o in errors[0]['provenance']['origins']}, {'picture', 'other'})
            self.assertEqual({o['cell_id'] for o in errors[0]['provenance']['origins']}, {'t0:r2:c1'})
            self.assertEqual(data['asset_summary'], dict(required=1, uploaded=0, shared=0, unresolved=0, ambiguous=1))
            build = self.h.f.builds / str(i)
            mapping = json.loads((build / 'source_map.json').read_text(encoding='utf-8'))
            slot = next(iter(mapping['rejected_image_cells'].values()))
            self.assertEqual(slot['references'], leading + ['picture', 'other'])
            self.assertEqual(json.loads((build / 'asset_selections.json').read_text()), [])
            annotated = next(build.glob('*ANNOTATED.docx'))
            with zipfile.ZipFile(annotated) as z:
                comments = ET.fromstring(z.read('word/comments.xml'))
                self.assertEqual(len(comments), 1)
                content = ''.join(comments.itertext())
                self.assertIn('picture; other', content)
            self.assertFalse((build / 'module_output.zip').exists())

    def test_competing_cell_preserves_independent_error_and_warnings(self):
        Image.new('RGB', (4, 4)).save(self.h.f.assets / 'other.png')
        self.h.document('picture', 'missing-independent', 'picture', 'picture')
        doc = Document(self.h.f.docx)
        for table, texts in zip(doc.tables, [ ['.', 'picture', 'other'], ['missing-independent'], ['x','picture'], ['picture','Closing illustration'] ]):
            cell = table.cell(2,1)
            cell.text = texts[0]
            for text in texts[1:]: cell.add_paragraph(text)
        doc.save(self.h.f.docx)
        with self.assertRaises(CompilationBlocked): self.h.build()
        data = self.h.report()
        errors = [d for d in data['diagnostics'] if d['severity'] == 'error']
        self.assertEqual([d['code'] for d in errors], ['IMAGE_CELL_COMPETING', 'ASSET_NOT_FOUND'])
        self.assertEqual(errors[-1]['original'], 'missing-independent')
        self.assertEqual(data['warnings'], 2)
        self.assertEqual(data['asset_summary'], dict(required=3, uploaded=1, shared=0, unresolved=1, ambiguous=1))
        self.assertNotIn('.', [d['original'] for d in errors])
