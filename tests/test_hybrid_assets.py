"""Hybrid resolution regressions with synthetic libraries and real ZIP packaging."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from PIL import Image
from docx import Document
import test_build_isolation as isolation
from module_compiler.asset_resolution import AssetIndex, resolve_assets
from module_compiler.compile_module import normalize_filename
from module_compiler.diagnostics import DiagnosticReport, CompilationBlocked
from module_compiler.models.provenance import Provenance
import compiler_bridge


class HybridAssetsTests(unittest.TestCase):
    def setUp(self):
        self.f = isolation.BuildIsolationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.root = self.f.root
        self.shared = self.root / 'Shared 日本語 library'
        self.shared.mkdir()

    def image(self, name, color='blue'):
        p = self.shared / name
        p.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (4, 4), color).save(p)
        return p

    def document(self, *refs):
        doc = Document()
        doc.add_paragraph('Module title: Hybrid')
        doc.add_paragraph('Module id: 123')
        for index, ref in enumerate(refs):
            t = doc.add_table(rows=3, cols=3)
            t.cell(0, 0).text = 'Header: Example ' + str(index)
            for c, text in zip(t.rows[1].cells, ('English', 'Image', 'Notes')):
                c.text = text
            t.cell(2, 0).text = 'Content'
            t.cell(2, 1).text = ref
            t.cell(2, 2).text = 'Slide type = panel'
        doc.save(self.f.docx)

    def build(self, name='test', shared=True):
        return compiler_bridge.run_compiler_pipeline(self.f.docx, self.f.builds, build_id=name,
                assets_dir=self.f.assets, resources_dir=self.f.resources,
                shared_assets_dir=self.shared if shared else None)

    def report(self, name='test'):
        return json.loads((self.f.builds / name / 'diagnostics.json').read_text())

    def resolve(self, refs):
        build = self.root / 'resolve'
        build.mkdir(exist_ok=True)
        report = DiagnosticReport(build)
        chosen = resolve_assets(set(refs), self.f.assets, self.shared, build, report,
                                normalize_filename, lambda ref: Provenance())
        return chosen, report

    def test_hybrid_nested_packaging_independent_and_unchanged(self):
        self.image('nested/deep/Shared image.png')
        self.image('unused.png')
        self.document('picture', 'Shared image', 'Shared image')
        original = isolation.BuildIsolationTests.contents(self.shared)
        doc = self.f.docx.read_bytes()
        result = self.build()
        summary = self.report()['asset_summary']
        self.assertEqual(summary, dict(required=2, uploaded=1, shared=1, unresolved=0, ambiguous=0))
        self.assertEqual(self.report()['warnings'], 0)
        self.assertEqual(original, isolation.BuildIsolationTests.contents(self.shared))
        self.assertEqual(doc, self.f.docx.read_bytes())
        self.assertTrue((self.f.assets / 'picture.png').exists())
        staged = list((self.f.builds / 'test/work/shared-assets').rglob('*.png'))
        self.assertEqual(len(staged), 1)
        shutil.rmtree(self.shared)
        with zipfile.ZipFile(result['zip_path']) as z:
            self.assertIn('assets/shared-image.webp', z.namelist())
            self.assertNotIn('assets/unused.webp', z.namelist())
            module = json.loads(z.read('module.json'))
            for slide in module['slides']:
                self.assertIn('assets/' + slide['image'], z.namelist())
            self.assertIn('assets/resources/handout.pdf', z.namelist())
            for name in z.namelist():
                self.assertNotIn(str(self.shared).encode(), z.read(name))
            self.assertNotIn('asset_selections.json', z.namelist())

    def test_uploaded_exact_priority_and_shared_exact_over_normalized(self):
        self.image('picture.png')
        chosen, report = self.resolve(['picture.png'])
        self.assertEqual(chosen['picture.png'], self.f.assets / 'picture.png')
        self.image('Some name.png')
        Image.new('RGB', (4, 4)).save(self.f.assets / 'some-name.png')
        chosen, report = self.resolve(['Some name'])
        self.assertIn('shared-assets', str(chosen['Some name']))
        self.assertEqual(report.asset_summary['shared'], 1)

    def test_normalization_extension_and_alias_counts(self):
        self.image('nested/A & B.png')
        chosen, report = self.resolve(['a-and-b', 'A & B.png'])
        self.assertEqual(len(chosen), 2)
        self.assertEqual(report.asset_summary['required'], 1)

    def test_ambiguity_normalization_and_multiple_missing_annotations(self):
        self.image('one/duplicate.png')
        self.image('two/duplicate.png')
        self.image('A B.png')
        self.image('A-B.png')
        self.document('duplicate', 'a b!', 'missing1', 'missing2')
        with self.assertRaises(CompilationBlocked):
            self.build()
        data = self.report()
        errors = [d for d in data['diagnostics'] if d['severity'] == 'error']
        self.assertEqual(len(errors), 4)
        for error in errors:
            self.assertTrue(error['provenance']['origins'])
        self.assertEqual(data['asset_summary']['ambiguous'], 2)
        annotated = next((self.f.builds / 'test').glob('*ANNOTATED.docx'))
        with zipfile.ZipFile(annotated) as z:
            comments = z.read('word/comments.xml')
            self.assertIn(b'duplicate', comments)
            self.assertIn(b'missing1', comments)
        self.assertFalse((self.f.builds / 'test/module_output.zip').exists())

    def test_output_collisions_block(self):
        self.image('same.png')
        self.image('same.jpg')
        self.document('same.png', 'same.jpg')
        with self.assertRaises(CompilationBlocked):
            self.build()
        self.assertIn('ASSET_OUTPUT_COLLISION', [d['code'] for d in self.report()['diagnostics']])

    def test_unavailable_complete_package_warning_and_missing_block(self):
        self.shared = self.root / 'unavailable'
        self.build('complete')
        self.assertEqual(self.report('complete')['warnings'], 1)
        self.document('missing1', 'missing2')
        with self.assertRaises(CompilationBlocked):
            self.build('missing')
        self.assertEqual(self.report('missing')['asset_summary']['unresolved'], 2)
        self.assertIn('SHARED_LIBRARY_UNAVAILABLE', [d['code'] for d in self.report('missing')['diagnostics']])

    def test_disappearing_and_unreadable_selected_files(self):
        path = self.image('selected.png')
        original = AssetIndex.choose
        def removed(index, ref):
            result = original(index, ref)
            path.unlink()
            return result
        with patch.object(AssetIndex, 'choose', removed):
            chosen, report = self.resolve(['selected'])
        self.assertIn('ASSET_RETRIEVAL_FAILED', [d.code for d in report.items])
        self.assertEqual(report.asset_summary['shared'], 0)
        self.assertEqual(report.asset_summary['unresolved'], 1)
        path = self.image('selected.png')
        with patch('module_compiler.asset_resolution.shutil.copy2', side_effect=PermissionError):
            chosen, report = self.resolve(['selected'])
        self.assertIn('ASSET_RETRIEVAL_FAILED', [d.code for d in report.items])
        self.assertEqual(report.asset_summary['shared'], 0)
        self.assertEqual(report.asset_summary['unresolved'], 1)

    def test_conversion_failure_is_file_processing(self):
        (self.shared / 'broken.png').write_bytes(b'not an image')
        self.document('broken')
        with self.assertRaises(Exception):
            self.build()
        self.assertIn('ASSET_PROCESSING_FAILED', [d['code'] for d in self.report()['diagnostics']])
        self.assertFalse((self.f.builds / 'test/module_output.zip').exists())

    def test_index_once_refresh_and_thousand_unused_files(self):
        for i in range(1005):
            (self.shared / (str(i) + '.svg')).write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"/>')
        self.document('1000', '1000', 'picture')
        real_walk = os.walk
        with patch('module_compiler.asset_resolution.os.walk', wraps=real_walk) as walk:
            self.build('first')
            self.assertEqual(sum(Path(c.args[0]) == self.shared for c in walk.call_args_list), 1)
        self.assertEqual(len(list((self.f.builds / 'first/work/shared-assets').rglob('*.svg'))), 1)
        (self.shared / '1000.svg').rename(self.shared / 'renamed.svg')
        with self.assertRaises(CompilationBlocked):
            self.build('second')
        self.document('renamed')
        self.build('third')

    def test_links_outside_boundary_not_discovered(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'secret.svg').write_text('<svg/>')
        try:
            (self.shared / 'link').symlink_to(outside, target_is_directory=True)
        except OSError:
            # Windows junctions exercise the same boundary when symlinks require privileges.
            import subprocess
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(self.shared / 'link'), str(outside)], check=True, capture_output=True)
        chosen, report = self.resolve(['secret'])
        self.assertFalse(chosen)
        self.assertEqual(report.asset_summary['unresolved'], 1)
        (self.shared / 'link').rmdir() if not (self.shared / 'link').is_symlink() else (self.shared / 'link').unlink()

    def test_shared_only_flask_snapshot_with_no_assets_directory(self):
        import app
        from module_compiler.library_settings import SettingsStore, LibrarySettings
        self.image('picture.png')
        config = self.root / 'settings.json'
        store = SettingsStore(config)
        store.save(LibrarySettings(True, str(self.shared)))
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, 'w') as z:
            z.write(self.f.docx, 'module.docx')
        real = app.run_compiler_pipeline
        def changed(*args, **kwargs):
            store.save(LibrarySettings(False, ''))
            self.assertEqual(kwargs['shared_assets_dir'], self.shared)
            return real(*args, **kwargs)
        with patch.dict(app.app.config, LIBRARY_SETTINGS_PATH=config), patch.object(app, 'BUILD_DIR', self.f.builds), patch.object(app, 'run_compiler_pipeline', changed):
            response = app.app.test_client().post('/build', data={'zip_file': (io.BytesIO(payload.getvalue()), 'module.zip')})
        self.assertIn(b'Module built successfully', response.data)
        build = next(p for p in self.f.builds.iterdir() if p.name != '.storage')
        self.assertEqual(json.loads((build / 'diagnostics.json').read_text())['asset_summary']['shared'], 1)

    def test_zip_only_matches_accepted_baseline_bytes(self):
        baseline = {'index.html': '21aa1501aa6f5722a00e7d2523cd30c24f05e676da79ab975d537820edac837f', 'module.json': '1597e231310797d79b58f41c46cc3a7e4039d97c51051f51f4576f40f34f0121', 'runtime.js': '130dd48cb6520ed0baf2055f14e548bd0d5235f398a4e8ce62121f728f5f077b', 'runtime_bridge.js': 'ec563972085938aa37a7e1bb81e817d1f668e0d2d2ce3f27d212a60e87d3d99e', 'runtime_core.js': '6b3710c50bba0671a205280a09cdb7edc94cccce0cbd0bc0c0ddf91fadb295da', 'runtime_drawer.js': '6b28df17de8da750d218fdb1dd5e3206644da345925825055bcfd6cc241cf237', 'runtime_engage.js': '7f4de467c55c36aac5a263abad8c3a5a6720c57fb0f22ce382860ce97064eea8', 'runtime_quiz.js': '272c982dd77c81b8a228585dbd391769facb0ce148210720a5abc17548c98f72', 'runtime_resume.js': '0db8a1a7ccce2ed8195133d7cc195fa68065e7c58d4d5145db3021adb4ba6b53', 'runtime_state.js': '91b9718f027831362380c3b64cb1f7bb05c04d7243eb2a5a49d8220affbe5a7a', 'styles.css': '0b40e8c2dfb8855b2910337d061eb4c602d0c14eeecc91c785ba2faf5d49cd94', 'assets\\picture.webp': '2d0936e4151ace545abbd9457a64ac84ce9ecaf40966d2ad1ea833014db590f0', 'assets\\resources\\handout.pdf': 'a01de6a6a86f3503b20a3a18ba0e5cca91f7ab089e7ab0d2e559297331b7294b'}
        result = self.build(shared=False)
        hashes = {str(p.relative_to(result['output_dir'])): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in result['output_dir'].rglob('*') if p.is_file()}
        self.assertEqual(hashes, baseline)

    def test_unreadable_subdirectory_warns_and_normalized_cross_source_competes(self):
        from module_compiler import asset_resolution
        real_walk = os.walk
        def unreadable(root, **kwargs):
            if Path(root) == self.shared:
                kwargs['onerror'](PermissionError('unreadable nested directory'))
            return real_walk(root, **kwargs)
        with patch.object(asset_resolution.os, 'walk', unreadable):
            chosen, report = self.resolve(['picture'])
        self.assertIn('SHARED_LIBRARY_UNAVAILABLE', [d.code for d in report.items])
        self.assertEqual(len(chosen), 1)
        self.image('A B.png')
        Image.new('RGB', (4, 4)).save(self.f.assets / 'A-B.png')
        chosen, report = self.resolve(['a b!'])
        self.assertEqual(report.asset_summary['ambiguous'], 1)

    def test_shared_selection_is_build_local_across_overlapping_builds(self):
        from concurrent.futures import ThreadPoolExecutor
        second = self.root / 'second-library'
        second.mkdir()
        self.image('picture.png', 'blue')
        Image.new('RGB', (4, 4), 'green').save(second / 'picture.png')
        empty = self.root / 'empty-uploaded'
        empty.mkdir()
        def run(name, shared):
            return compiler_bridge.run_compiler_pipeline(self.f.docx, self.f.builds,
                build_id=name, assets_dir=empty, resources_dir=self.f.resources,
                shared_assets_dir=shared)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(run, 'one', self.shared)
            other = pool.submit(run, 'two', second)
            a, b = first.result(), other.result()
        self.assertNotEqual((a['output_dir'] / 'assets/picture.webp').read_bytes(),
                            (b['output_dir'] / 'assets/picture.webp').read_bytes())
        for name, shared in [('one', self.shared), ('two', second)]:
            records = json.loads((self.f.builds / name / 'asset_selections.json').read_text(encoding='utf-8'))
            self.assertEqual(Path(records[0]['path']).parent, shared)

    def test_explicit_cli_shared_input(self):
        import sys
        import module_compiler.compile_module as compiler
        self.image('cli.png')
        self.document('cli')
        output = self.root / 'cli-output.json'
        with patch.object(sys, 'argv', ['compile_module', '--in', str(self.f.docx),
                '--out', str(output), '--shared-assets-dir', str(self.shared)]):
            compiler.main()
        self.assertTrue(output.is_file())
        package = next((self.root / 'builds').glob('*/module_output'))
        self.assertTrue((package / 'assets/cli.webp').is_file())

    def test_cross_extension_exact_stem_uploaded_priority(self):
        self.image('picture.jpg', 'blue')
        chosen, report = self.resolve(['picture'])
        self.assertEqual(chosen['picture'], self.f.assets / 'picture.png')
        self.assertEqual(report.asset_summary['uploaded'], 1)
        self.assertEqual(report.asset_summary['shared'], 0)

    def test_missing_and_ambiguous_correction_wording(self):
        build = self.root / 'wording'
        build.mkdir()
        report = DiagnosticReport(build)
        resolve_assets({'missing'}, self.f.assets, None, build, report,
                       normalize_filename, lambda ref: Provenance())
        correction = next(d.correction for d in report.items if d.code == 'ASSET_NOT_FOUND')
        self.assertIn('ZIP', correction)
        self.assertIn('enable the shared library', correction)
        self.image('one/same.png')
        self.image('two/same.png')
        chosen, report = self.resolve(['same'])
        correction = next(d.correction for d in report.items if d.code == 'ASSET_AMBIGUOUS')
        self.assertIn('Adding an extension alone cannot', correction)
        self.assertIn('uploaded package', correction)

    def test_summary_and_collapsed_status_presentation(self):
        import app
        from flask import render_template
        config = self.root / 'settings.json'
        from module_compiler.library_settings import SettingsStore, LibrarySettings
        for enabled in (False, True):
            SettingsStore(config).save(LibrarySettings(enabled, str(self.shared)))
            with patch.dict(app.app.config, LIBRARY_SETTINGS_PATH=config), app.app.test_request_context('/'):
                for unresolved, ambiguous in [(0, 0), (1, 2)]:
                    data = DiagnosticReport(self.root).data()
                    data['asset_summary'] = dict(required=55, uploaded=52, shared=3-unresolved-ambiguous,
                                                  unresolved=unresolved, ambiguous=ambiguous)
                    html = render_template('index.html', build_success=True, build_id='test', diagnostic_report=data)
                    self.assertIn('Resolved assets: ' + str(55-unresolved-ambiguous) + ' / 55', html)
                    self.assertIn('Uploaded package: 52', html)
                    self.assertEqual('Unresolved:' in html, bool(unresolved))
                    self.assertEqual('Ambiguous:' in html, bool(ambiguous))
                    self.assertIn('library-status">' + ('Enabled' if enabled else 'Disabled'), html)
                    self.assertNotIn('settings ?', html)
