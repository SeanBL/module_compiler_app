"""Compiler policy, diagnostics, private previews and publication regressions."""
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile

from docx import Document
from PIL import Image
import test_build_isolation as isolation
from module_compiler.diagnostics import CompilationBlocked
from module_compiler import visual_matching as vm
from module_compiler.visual_recovery import Recovery


class VisualRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.f = isolation.BuildIsolationTests()
        self.f.setUp()
        (self.f.assets / 'unused.svg').unlink()
        self.addCleanup(self.f.doCleanups)

    def source(self, reference='typo.png', transform=None):
        self.f.document(image=reference)
        doc = Document(self.f.docx)
        shape = doc.tables[0].cell(2, 1).paragraphs[0].add_run().add_picture(str(self.f.assets / 'picture.png'))
        if transform:
            transform(shape)
        doc.save(self.f.docx)

    def report(self, name='build'):
        return json.loads((self.f.builds / name / 'diagnostics.json').read_text())

    def blocked(self):
        with self.assertRaises(CompilationBlocked):
            self.f.run_build('build')
        return self.report()

    def test_binary_recovery_correct_target_and_private_artifacts(self):
        self.source()
        before = self.f.docx.read_bytes()
        result = self.f.run_build('build')
        data = self.report()
        self.assertEqual(data['errors'], 0)
        self.assertEqual([d['code'] for d in data['diagnostics']], ['IMAGE_EXACT_RECOVERED'])
        self.assertEqual(data['asset_summary']['uploaded'], 1)
        self.assertEqual(data['asset_summary']['unresolved'], 0)
        self.assertEqual(before, self.f.docx.read_bytes())
        with zipfile.ZipFile(result['zip_path']) as z:
            self.assertEqual(json.loads(z.read('module.json'))['slides'][0]['image'], 'picture.webp')
            self.assertFalse(any('visual' in n or 'source_map' in n for n in z.namelist()))
        with zipfile.ZipFile(result['annotated_doc']) as z:
            self.assertIn(b'picture.png', z.read('word/comments.xml'))

    def test_decoded_pixel_recovery(self):
        self.source()
        image = Image.open(self.f.assets / 'picture.png')
        from PIL.PngImagePlugin import PngInfo
        info = PngInfo()
        info.add_text('author', 'metadata change')
        image.save(self.f.assets / 'picture.png', pnginfo=info)
        self.f.run_build('build')
        self.assertIn('exact_decoded_pixels', self.report()['diagnostics'][0]['explanation'])

    def test_duplicate_prevents_recovery(self):
        self.source()
        (self.f.assets / 'duplicate.png').write_bytes((self.f.assets / 'picture.png').read_bytes())
        data = self.blocked()
        self.assertEqual(data['errors'], 1)
        self.assertEqual(data['visual_evidence']['typo.png']['classification'], 'Multiple competing candidates')

    def test_perceptual_strong_and_weak_remain_blocking(self):
        for value, expected in [(254, 'Strong visual candidate'), (235, 'Possible visual candidate')]:
            with self.subTest(value=value):
                Image.new('RGB', (4, 4), 'red').save(self.f.assets / 'picture.png')
                self.source()
                Image.new('RGB', (4, 4), (value, 0, 0)).save(self.f.assets / 'picture.png')
                name = str(value)
                with self.assertRaises(CompilationBlocked):
                    self.f.run_build(name)
                data = self.report(name)
                self.assertEqual(data['errors'], 1)
                self.assertIn(expected, data['visual_evidence']['typo.png']['classification'])
                self.assertIn('Visual evidence:', data['diagnostics'][0]['correction'])

    def test_shared_exact_recovery_uses_owned_snapshot(self):
        self.source()
        shared = self.f.root / 'shared'
        shared.mkdir()
        (self.f.assets / 'picture.png').replace(shared / 'picture.png')
        original = (shared / 'picture.png').read_bytes()
        isolation.bridge.run_compiler_pipeline(self.f.docx, self.f.builds, build_id='build',
            assets_dir=self.f.assets, resources_dir=self.f.resources, shared_assets_dir=shared)
        self.assertEqual(self.report()['asset_summary']['shared'], 1)
        self.assertEqual((shared / 'picture.png').read_bytes(), original)
        self.assertEqual(len(list((self.f.builds / 'build/work/recovered-assets').rglob('*.png'))), 1)

    def test_recovery_does_not_bypass_uploaded_filename_precedence(self):
        self.source()
        shared = self.f.root / 'shared'
        shared.mkdir()
        (self.f.assets / 'picture.png').replace(shared / 'picture.png')
        Image.new('RGB', (4, 4), 'blue').save(self.f.assets / 'picture.png')
        with self.assertRaises(CompilationBlocked):
            isolation.bridge.run_compiler_pipeline(self.f.docx, self.f.builds, build_id='build',
                assets_dir=self.f.assets, resources_dir=self.f.resources, shared_assets_dir=shared)
        self.assertEqual(self.report()['errors'], 1)
        self.assertIn('precedence', ' '.join(self.report()['visual_evidence']['typo.png']['limitations']))

    def test_one_session_multiple_unresolved_slots(self):
        self.source()
        doc = Document(self.f.docx)
        from copy import deepcopy
        table = deepcopy(doc.tables[0]._tbl)
        doc._element.body.insert(1, table)
        doc.tables[0].cell(2, 1).paragraphs[0].runs[0].text = 'another.png'
        doc.save(self.f.docx)
        original = vm.VisualMatcher
        with patch('module_compiler.visual_recovery.vm.VisualMatcher', wraps=original) as factory:
            self.f.run_build('build')
            self.assertEqual(factory.call_count, 1)
        self.assertEqual(self.report()['warnings'], 2)

    def test_unsupported_candidates_prevent_unique_claim(self):
        self.source()
        (self.f.assets / 'opaque.svg').write_text('<svg/>')
        self.assertEqual(self.blocked()['errors'], 1)

    def test_transparency_orientation_and_effects_require_manual_correction(self):
        self.source()
        doc = Document(self.f.docx)
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        blip = next(doc._element.iter(qn('a:blip')))
        blip.append(OxmlElement('a:grayscl'))
        doc.save(self.f.docx)
        self.assertEqual(self.blocked()['errors'], 1)

    def test_incomplete_prevents_recovery(self):
        self.source()
        with patch.object(vm, 'MAX_COMPARISONS', 0):
            self.assertEqual(self.blocked()['errors'], 1)

    def test_matching_session_failure_keeps_actionable_missing_asset(self):
        self.source()
        with patch('module_compiler.visual_recovery.vm.VisualMatcher', side_effect=OSError('unavailable')):
            self.assertEqual(self.blocked()['diagnostics'][0]['code'], 'ASSET_NOT_FOUND')

    def test_changed_retrieval_blocks(self):
        self.source()
        with patch.object(Recovery, 'retrieve', side_effect=OSError('disappeared')):
            self.assertEqual(self.blocked()['diagnostics'][0]['code'], 'ASSET_RETRIEVAL_FAILED')

    def test_crop_prevents_recovery(self):
        from docx.oxml import OxmlElement
        def crop(shape):
            node = OxmlElement('a:srcRect')
            node.set('l', '1000')
            shape._inline.graphic.graphicData.pic.blipFill.append(node)
        self.source(transform=crop)
        self.assertEqual(self.blocked()['errors'], 1)

    def test_missing_reference_requires_clarification_not_invented_target(self):
        self.source(reference='')
        data = self.blocked()
        self.assertEqual([d['code'] for d in data['diagnostics']], ['IMAGE_REFERENCE_MISSING'])
        self.assertEqual(data['asset_summary']['required'], 1)
        self.assertEqual(data['annotation']['status'], 'available')
        with zipfile.ZipFile(self.f.builds / 'build/module_ANNOTATED.docx') as z:
            self.assertIn(b'picture.png', z.read('word/comments.xml'))

    def test_clean_filename_never_decodes_library(self):
        self.source(reference='picture')
        with patch.object(vm, '_decode', side_effect=AssertionError('unnecessary visual work')):
            self.f.run_build('build')
        self.assertEqual(self.report()['visual_evidence'], {})

    def test_image_free_content_valid(self):
        self.f.document(image='')
        self.f.run_build('build')
        self.assertEqual(self.report()['errors'], 0)

    def test_uncertain_association_and_competing_authored_references(self):
        self.source()
        doc = Document(self.f.docx)
        doc.tables[0].cell(2, 1).add_paragraph('second.png')
        doc.save(self.f.docx)
        data = self.blocked()
        self.assertFalse(any(d['code'] == 'IMAGE_EXACT_RECOVERED' for d in data['diagnostics']))
        self.assertEqual(data['errors'], 1)

    def test_preview_routes_and_responsive_cards(self):
        self.source()
        self.f.run_build('build')
        data = self.report()
        artifact = data['visual_evidence']['typo.png']['thumbnail']
        import app
        with patch.object(app, 'BUILD_DIR', self.f.builds):
            client = app.app.test_client()
            response = client.get('/visual-preview/build/' + artifact)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, 'image/png')
            response.close()
            self.assertEqual(client.get('/visual-preview/other/' + artifact).status_code, 404)
            self.assertEqual(client.get('/visual-preview/build/not-an-id').status_code, 404)
            with app.app.test_request_context():
                from module_compiler.library_settings import LibrarySettings
                html = app.render_template('index.html', build_id='build', diagnostic_report=data,
                                          build_success=True, library_settings=LibrarySettings())
            self.assertIn('Original Word thumbnail', html)
            self.assertIn('visual-comparison', html)


if __name__ == '__main__':
    unittest.main()
