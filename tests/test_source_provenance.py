import contextlib
from dataclasses import FrozenInstanceError
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from docx import Document

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'healthmap_module_compiler/src'))
from module_compiler.stage1.structural_extractor import extract_raw_slides
from module_compiler.stage2.normalize import normalize_slides
from module_compiler.stage2_5.final_quiz_builder import build_final_quiz
from module_compiler.runtime_builder import build_module
from module_compiler.models.provenance import WordSourceIndex, ACTIVE
import test_build_isolation as isolation_tests


class SourceProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'source.docx'
        self.doc = Document()
        self.doc.add_paragraph('Module title: Provenance')
        self.doc.add_paragraph('Module id: 123')
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def panel(self, values=('Body',), kind='panel'):
        table = self.doc.add_table(rows=2+len(values), cols=3)
        table.cell(0, 0).text = 'Header: Repeated'
        for cell, text in zip(table.rows[1].cells, ('English', 'Image', 'Notes')):
            cell.text = text
        for row, value in zip(table.rows[2:], values):
            lines = value.split('\n')
            row.cells[0].text = lines[0]
            for line in lines[1:]:
                row.cells[0].add_paragraph(line)
            row.cells[2].text = f'Slide type = {kind}'
        return table

    def quiz(self):
        self.doc.add_paragraph('quiz_mcq_inline')
        table = self.doc.add_table(rows=2, cols=3)
        table.cell(0, 0).text = 'Question?\nA. Yes\nB. No'
        table.cell(0, 1).text = 'Answer: A\nExplanation'

    def extract(self, formatted=False):
        self.doc.save(self.path)
        before = self.path.read_bytes()
        result = extract_raw_slides(self.path, auto_word_formatting=formatted)
        self.assertEqual(before, self.path.read_bytes())
        self.assertIsNone(ACTIVE.get())
        return result

    def test_repeated_headers_reindexing_and_original_paragraph(self):
        self.panel(('',))
        table = self.panel(('  [ITALIC]Body[/ITALIC]  ',))
        table.cell(2, 0).add_paragraph('Second paragraph')
        result = self.extract(True)
        first, second = result['slides']
        self.assertNotEqual(first.provenance.source_slide_id, second.provenance.source_slide_id)
        normalized, = normalize_slides(result['slides'])
        self.assertEqual(normalized.slide_id, 'slide_001')
        self.assertEqual(normalized.provenance.source_slide_id, second.provenance.source_slide_id)
        body = normalized.body[0]
        self.assertEqual(body.text, 'Body')
        origin, = body.provenance.origins
        self.assertEqual((origin.table, origin.row, origin.column, origin.paragraph), (1, 2, 0, 0))
        self.assertEqual(origin.text, '  [ITALIC]Body[/ITALIC]  ')
        self.assertEqual(normalized.body[1].provenance.origins[0].paragraph, 1)
        with self.assertRaises(FrozenInstanceError):
            origin.row = 9

    def test_merged_cells_and_grid_aliases(self):
        table = self.panel(('first', 'second'))
        table.cell(2, 0).merge(table.cell(3, 1))
        result = self.extract()
        index = result['source_index']
        merged = [o for o in index.locations if o.cell_id == 't0:r2:c0' and o.paragraph is None]
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0].row_span, merged[0].column_span, merged[0].column), (2, 2, 0))
        self.assertEqual({o.cell_id for o in index.locations if o.text.startswith('first')}, {'t0:r2:c0'})

    def test_image_stray_text_and_notes_keep_existing_semantics(self):
        table = self.panel()
        table.cell(2, 1).text = '.'
        table.cell(2, 1).add_paragraph('picture')
        slide, = self.extract()['slides']
        self.assertEqual(slide.image, '.')
        normalized = normalize_slides([slide])
        runtime = build_module('123', normalized)
        asset = runtime._source_map['assets']['.'][0]
        self.assertEqual(asset['origins'][0]['paragraph'], 0)
        self.assertEqual(asset['origins'][0]['text'], '.')
        self.assertTrue(any(o.field == 'notes' for o in slide.provenance.origins))
        self.assertNotIn('provenance', runtime.model_dump_json())
        self.assertNotIn('_source_map', runtime.model_json_schema()['properties'])

    def test_engage_and_decision_context(self):
        for kind, values in [('engage 1', ('Intro', '1. Item', '[button] One')),
                             ('engage 2', ('Intro', 'Layer', '[button] Reveal')),
                             ('decision', ('Body\n[button] Yes\n[button] No',))]:
            self.panel(values, kind)
        slides = normalize_slides(self.extract(True)['slides'])
        item = slides[0].engage1_items[0]
        self.assertIn('engage1_items', item.provenance.context)
        self.assertEqual(item.body[0].provenance.origins[0].row, 3)
        layer = slides[1].engage2_layers[0][0]
        self.assertIn('engage2_layers', layer.provenance.context)
        self.assertEqual(layer.provenance.origins[0].table, 1)
        self.assertEqual(slides[2].body[0].provenance.origins[0].table, 2)

    def test_quiz_deduplication_and_runtime_expansion(self):
        self.quiz()
        self.quiz()
        slides = normalize_slides(self.extract()['slides'])
        original = slides[0].quiz_questions[0].provenance
        self.assertEqual({o.field for o in original.origins}, {'question', 'answer', 'notes'})
        assembled = build_final_quiz(slides, include_inline=True)
        final = assembled[-1]
        self.assertTrue(final.provenance.generated)
        self.assertEqual(final.provenance.origins, ())
        question, = final.quiz_questions
        self.assertEqual({o.table for o in question.provenance.origins}, {0, 1})
        self.assertEqual(slides[0].quiz_questions[0].provenance, original)
        option = question.options[0]
        self.assertEqual({o.table for o in option.provenance.origins}, {0, 1})
        runtime = build_module('123', assembled)
        self.assertEqual(len(runtime.slides), 3)
        self.assertEqual({o['table'] for o in runtime._source_map['runtime'][2]['origins']}, {0, 1})

    def test_missing_metadata_and_unrecognized_header_inventory(self):
        self.doc = Document()
        self.doc.add_table(rows=2, cols=2).cell(0, 0).text = 'No header'
        self.doc.save(self.path)
        with self.assertRaisesRegex(ValueError, 'Module title') as caught:
            extract_raw_slides(self.path)
        self.assertTrue(any(o.text == 'No header' for o in caught.exception.source_index.locations))
        self.assertEqual(caught.exception.source_provenance.origins, ())
        self.assertIsNone(ACTIVE.get())

    def test_generated_true_false_options_have_no_invented_locations(self):
        self.doc.add_paragraph('quiz_mcq_inline')
        table = self.doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = 'True or false?'
        table.cell(0, 1).text = 'Answer: True'
        slide, = self.extract()['slides']
        question, = slide.quiz_questions
        self.assertFalse(question.provenance.generated)
        for option in question.options:
            self.assertTrue(option.provenance.generated)
            self.assertEqual(option.provenance.origins, ())

    def test_unrecognized_slide_still_has_source_inventory(self):
        self.doc.add_table(rows=2, cols=2).cell(0, 0).text = 'Missing header'
        result = self.extract()
        self.assertEqual(result['slides'], [])
        self.assertTrue(any(o.text == 'Missing header' for o in result['source_index'].locations))

    def assert_finalization_owner(self, kind, next_text=None):
        self.doc.save(self.path)
        original = self.path.read_bytes()
        with self.assertRaises(ValueError) as caught:
            extract_raw_slides(self.path)
        error = caught.exception
        self.assertIn('slide_001', str(error))
        source = error.source_provenance
        self.assertEqual(source.source_slide_id, 'word:b2:t0:r0:c0')
        self.assertEqual(source.slide_type, kind)
        self.assertEqual(source.header, 'Header: Repeated')
        self.assertTrue(source.origins)
        self.assertEqual({o.table for o in source.origins}, {0})
        self.assertEqual({o.block for o in source.origins}, {2})
        self.assertEqual({o.source_slide_id for o in source.origins}, {source.source_slide_id})
        self.assertIsNotNone(error.source_index)
        self.assertTrue(any(o.text == 'Intro' for o in error.source_index.locations))
        if next_text:
            self.assertTrue(any(o.text == next_text for o in error.source_index.locations))
            self.assertFalse(any(o.text == next_text for o in source.origins))
        self.assertEqual(original, self.path.read_bytes())
        self.assertIsNone(ACTIVE.get())

    def test_invalid_slide_before_table_header_keeps_owner(self):
        self.panel(('Intro',), 'engage 1')
        following = self.panel()
        following.cell(0, 0).text = 'Header: Next valid slide'
        self.assert_finalization_owner('engage1', 'Header: Next valid slide')

    def test_invalid_slide_before_quiz_marker_keeps_owner(self):
        for authored, recognized in [('engage 1', 'engage1'), ('engage 2', 'engage2')]:
            with self.subTest(kind=recognized):
                self.doc = Document()
                self.doc.add_paragraph('Module title: Provenance')
                self.doc.add_paragraph('Module id: 123')
                self.panel(('Intro',), authored)
                self.quiz()
                self.assert_finalization_owner(recognized, 'quiz_mcq_inline')

    def test_invalid_final_slide_keeps_owner_after_unrelated_paragraph(self):
        for authored, recognized in [('engage 1', 'engage1'), ('engage 2', 'engage2'),
                                     ('decision', 'decision')]:
            with self.subTest(kind=recognized):
                self.doc = Document()
                self.doc.add_paragraph('Module title: Provenance')
                self.doc.add_paragraph('Module id: 123')
                self.panel(('Intro',), authored)
                self.doc.add_paragraph('Unrelated trailing paragraph')
                self.assert_finalization_owner(recognized, 'Unrelated trailing paragraph')

    def test_successful_transitions_restore_next_header_and_marker(self):
        self.panel(('Intro', '1. Item', '[button] One'), 'engage 1')
        self.panel(('Intro', 'Layer', '[button] Reveal'), 'engage 2')
        self.quiz()
        self.panel()
        raw = self.extract()['slides']
        self.assertEqual([s.slide_type for s in raw], ['engage1', 'engage2', 'quiz', 'panel'])
        self.assertEqual(len({s.provenance.source_slide_id for s in raw}), 4)
        self.assertEqual([s.provenance.origins[0].block for s in raw], [2, 3, 4, 6])
        self.assertEqual([s.provenance.origins[0].table for s in raw], [0, 1, None, 3])
        module = build_module('123', normalize_slides(raw))
        self.assertEqual([s.type for s in module.slides], ['engage_1', 'engage_2', 'quiz', 'panel'])
        self.assertEqual(module.slides[3].body[0]['text'], 'Body')

    def test_compilation_preserves_failure_chain_and_inventory(self):
        from module_compiler.compile_module import compile_module
        self.panel(('Intro',), 'engage 1')
        self.quiz()
        self.doc.save(self.path)
        with self.assertRaises(RuntimeError) as caught:
            compile_module(self.path, Path(self.temp.name) / 'out.json')
        cause = caught.exception.__cause__
        self.assertIsInstance(cause, ValueError)
        self.assertEqual(cause.source_provenance.source_slide_id, 'word:b2:t0:r0:c0')
        self.assertTrue(cause.source_index.locations)

    def test_real_package_keeps_source_sidecar_private(self):
        fixture = isolation_tests.BuildIsolationTests()
        fixture.setUp()
        try:
            result = fixture.run_build('provenance')
            source_map = json.loads((fixture.builds / 'provenance/source_map.json').read_text(encoding='utf-8'))
            self.assertTrue(source_map['document'])
            self.assertTrue(source_map['source_slides'][0]['source_slide_id'])
            self.assertIn('picture.webp', source_map['resolved_assets'])
            self.assertEqual(source_map['runtime'][0]['runtime_position'], 0)
            self.assertNotIn('source_map.json', fixture.contents(result['output_dir']))
            self.assertNotIn('source_slide_id', (result['output_dir'] / 'module.json').read_text())
        finally:
            fixture.doCleanups()


if __name__ == '__main__':
    unittest.main()
