import contextlib
import importlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from concurrent.futures import ThreadPoolExecutor
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'healthmap_module_compiler/src'))
from module_compiler.diagnostics import CompilationBlocked, CURRENT
import test_source_provenance as sources
import test_build_isolation as isolation
compiler = importlib.import_module('module_compiler.compile_module')
bridge = importlib.import_module('compiler_bridge')


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.fixture = sources.SourceProvenanceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = Path(self.fixture.temp.name)
        self.assets = self.root / 'assets'
        self.assets.mkdir()
        self.resources = self.root / 'resources'
        self.resources.mkdir()

    def run_build(self, name='attempt'):
        self.fixture.doc.save(self.fixture.path)
        self.original = self.fixture.path.read_bytes()
        return bridge.run_compiler_pipeline(self.fixture.path, self.root / 'builds', build_id=name,
                                            assets_dir=self.assets, resources_dir=self.resources)

    def data(self, name='attempt'):
        build = self.root / 'builds' / name
        return (json.loads((build / 'diagnostics.json').read_text(encoding='utf-8')),
                json.loads((build / 'source_map.json').read_text(encoding='utf-8')))

    def test_multiple_source_errors_recovery_and_independent_assets(self):
        self.fixture.panel(('Intro',), 'engage 1')
        self.fixture.panel(('Intro',), 'engage 2')
        self.fixture.panel(('Body',), 'decision')
        for reference in ('missing-one', 'missing-two'):
            table = self.fixture.panel()
            table.cell(2, 1).text = reference
        with self.assertRaises(CompilationBlocked):
            self.run_build()
        data, mapping = self.data()
        self.assertEqual(data['errors'], 5)
        self.assertEqual([d['code'] for d in data['diagnostics']].count('SLIDE_STRUCTURE'), 2)
        self.assertEqual([d['code'] for d in data['diagnostics']].count('SLIDE_INVALID'), 1)
        self.assertEqual([d['original'] for d in data['diagnostics'] if d['code'] == 'ASSET_NOT_FOUND'],
                         ['missing-one', 'missing-two'])
        origins = [d['provenance']['source_slide_id'] for d in data['diagnostics']]
        self.assertEqual(len(set(origins)), 5)
        self.assertFalse(data['validation_complete'])
        self.assertFalse(mapping['complete'])
        self.assertTrue(mapping['document'])
        self.assertEqual(len(mapping['source_slides']), 5)
        self.assertEqual(self.original, self.fixture.path.read_bytes())
        self.assertFalse((self.root / 'builds/attempt/module_output.zip').exists())

    def test_independent_bad_quiz_questions_without_cascades(self):
        self.fixture.quiz()
        table = self.fixture.doc.tables[0]
        table.cell(0, 0).text = 'First?\nA. Only one'
        table.cell(1, 0).text = 'Second?\nA. Yes\nB. No'
        table.cell(1, 1).text = 'Answer: C'
        with self.assertRaises(CompilationBlocked):
            self.run_build()
        data, _ = self.data()
        self.assertEqual(data['errors'], 2)
        self.assertTrue(all(d['code'] == 'QUIZ_QUESTION_INVALID' for d in data['diagnostics']))
        self.assertEqual({d['provenance']['context'][-1] for d in data['diagnostics']}, {'0', '1'})

    def test_shared_missing_asset_preserves_related_slide_locations(self):
        for _ in range(2):
            self.fixture.panel().cell(2, 1).text = 'shared-missing'
        with self.assertRaises(CompilationBlocked):
            self.run_build()
        data, _ = self.data()
        diagnostic, = data['diagnostics']
        self.assertEqual(diagnostic['code'], 'ASSET_NOT_FOUND')
        self.assertIsNone(diagnostic['provenance']['source_slide_id'])
        self.assertEqual(len({o['source_slide_id'] for o in diagnostic['provenance']['origins']}), 2)

    def test_unreadable_document_stops_with_private_report(self):
        self.fixture.panel()
        with patch.object(compiler, 'extract_raw_slides', side_effect=OSError('technical detail')):
            with self.assertRaisesRegex(RuntimeError, 'technical detail'):
                self.run_build()
        data, mapping = self.data()
        self.assertEqual(data['diagnostics'][0]['category'], 'file processing')
        self.assertNotIn('technical detail', json.dumps(data))
        self.assertFalse(mapping['complete'])
        self.assertTrue(data['not_evaluated'])
        self.assertIn('technical detail', (self.root / 'builds/attempt/failure.log').read_text(encoding='utf-8'))

    def test_extraction_inventory_retained_on_unsafe_stop(self):
        table = self.fixture.panel()
        table.cell(2, 0).text = 'Header: Last'
        with self.assertRaises(RuntimeError):
            self.run_build()
        data, mapping = self.data()
        self.assertTrue(mapping['document'])
        self.assertTrue(data['not_evaluated'])
        self.assertFalse(mapping['complete'])

    def test_late_internal_failure_has_runtime_source_context(self):
        self.fixture.panel()
        runtime = importlib.import_module('module_compiler.runtime_builder')
        with patch.object(runtime, 'convert_slide', side_effect=RuntimeError('developer-only detail')):
            with self.assertRaisesRegex(RuntimeError, 'developer-only detail'):
                self.run_build()
        data, mapping = self.data()
        self.assertEqual(data['diagnostics'][0]['category'], 'internal compiler failure')
        self.assertEqual(data['diagnostics'][0]['provenance']['source_slide_id'], 'word:b2:t0:r0:c0')
        self.assertTrue(mapping['source_slides'])
        self.assertNotIn('developer-only detail', json.dumps(data))

    def test_persistence_failure_preserves_primary(self):
        self.fixture.panel()
        write_text = Path.write_text
        def fail_report(path, *args, **kwargs):
            if path.name in ('diagnostics.json', 'source_map.json'):
                raise OSError('report write failed')
            return write_text(path, *args, **kwargs)
        open_file = Path.open
        def fail_log(path, *args, **kwargs):
            if path.name == 'failure.log':
                raise OSError('log failed')
            return open_file(path, *args, **kwargs)
        with (patch.object(compiler, 'build_final_quiz', side_effect=RuntimeError('primary failure')),
              patch.object(Path, 'write_text', fail_report),
              patch.object(Path, 'open', fail_log)):
            with self.assertRaisesRegex(RuntimeError, 'primary failure') as caught:
                self.run_build()
        self.assertEqual(caught.exception.diagnostic_report['diagnostics'][0]['category'], 'internal compiler failure')
        self.assertIsNone(CURRENT.get())

    def test_warning_only_success_and_private_metadata(self):
        self.fixture.panel()
        (self.assets / 'duplicate.svg').write_text('<svg/>')
        (self.assets / 'duplicate.webp').write_bytes(b'unused')
        result = self.run_build('good')
        data, mapping = self.data('good')
        self.assertEqual(data['errors'], 0)
        self.assertEqual(data['warnings'], 1)
        self.assertTrue(mapping['complete'])
        with zipfile.ZipFile(result['zip_path']) as archive:
            self.assertNotIn('source_map.json', archive.namelist())
            self.assertNotIn('diagnostics.json', archive.namelist())
        previous = isolation.BuildIsolationTests.contents(self.root / 'builds/good')
        self.fixture.doc.tables[0].cell(2, 1).text = 'missing'
        with self.assertRaises(CompilationBlocked):
            self.run_build('bad')
        self.assertEqual(previous, isolation.BuildIsolationTests.contents(self.root / 'builds/good'))

    def test_missing_metadata_collects_both_required_fields(self):
        from docx import Document
        self.fixture.doc = Document()
        with self.assertRaises(CompilationBlocked) as caught:
            self.run_build()
        data, mapping = self.data()
        self.assertEqual(data['errors'], 2)
        self.assertTrue(all(d['category'] == 'source document' for d in data['diagnostics']))
        self.assertTrue(all(d['provenance']['origins'] == [] for d in data['diagnostics']))
        self.assertIsNotNone(caught.exception.__cause__.source_index)

    def test_packaging_failure_keeps_partial_runtime_map(self):
        self.fixture.panel()
        with patch.object(compiler, 'package_runtime', side_effect=RuntimeError('private failure')):
            with self.assertRaisesRegex(RuntimeError, 'private failure'):
                self.run_build()
        data, mapping = self.data()
        self.assertEqual(data['diagnostics'][0]['stage'], 'packaging')
        self.assertTrue(mapping['runtime'])
        self.assertFalse(mapping['complete'])

    def test_archive_failure_updates_build_report(self):
        self.fixture.panel()
        with patch.object(bridge.shutil, 'make_archive', side_effect=OSError('archive failed')):
            with self.assertRaisesRegex(OSError, 'archive failed'):
                self.run_build()
        data, mapping = self.data()
        self.assertEqual(data['diagnostics'][0]['stage'], 'archive publication')
        self.assertFalse(mapping['complete'])
        self.assertFalse((self.root / 'builds/attempt/module_output.zip').exists())

    def test_overlapping_diagnostics_do_not_leak_between_builds(self):
        self.fixture.panel()
        good_source = self.root / 'good.docx'
        self.fixture.doc.save(good_source)
        self.fixture.doc.tables[0].cell(2, 1).text = 'missing'
        bad_source = self.root / 'bad.docx'
        self.fixture.doc.save(bad_source)
        barrier = threading.Barrier(2)
        build = compiler.build_module
        def overlap(*args, **kwargs):
            barrier.wait(timeout=15)
            return build(*args, **kwargs)
        def run(source, name):
            return bridge.run_compiler_pipeline(source, self.root / 'builds', build_id=name,
                                                assets_dir=self.assets, resources_dir=self.resources)
        with patch.object(compiler, 'build_module', side_effect=overlap):
            with ThreadPoolExecutor(max_workers=2) as pool:
                good = pool.submit(run, good_source, 'good')
                bad = pool.submit(run, bad_source, 'bad')
                good.result(timeout=20)
                with self.assertRaises(CompilationBlocked):
                    bad.result(timeout=20)
        good, _ = self.data('good')
        bad, _ = self.data('bad')
        self.assertEqual((good['build_id'], good['errors']), ('good', 0))
        self.assertEqual((bad['build_id'], bad['errors']), ('bad', 1))

    def test_flask_consolidation_escapes_source_and_text_download(self):
        app = importlib.import_module('app')
        table = self.fixture.panel()
        table.cell(2, 1).text = '<script>alert(1)</script>'
        self.fixture.doc.save(self.fixture.path)
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, 'w') as archive:
            archive.write(self.fixture.path, 'source.docx')
            archive.writestr('assets/placeholder.txt', '')
        with patch.object(app, 'BUILD_DIR', self.root / 'builds'):
            client = app.app.test_client()
            response = client.post('/build', data={'zip_file': (io.BytesIO(payload.getvalue()), 'module.zip')})
            self.assertIn(b'Compilation is blocked', response.data)
            self.assertIn(b'&lt;script&gt;', response.data)
            self.assertNotIn(b'<script>alert(1)</script>', response.data)
            build = next(p for p in (self.root / 'builds').iterdir() if p.name != '.storage')
            download = client.get('/diagnostics/' + build.name)
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download.mimetype, 'text/plain')
            self.assertIn(b'ASSET_NOT_FOUND', download.data)


if __name__ == '__main__':
    unittest.main()
