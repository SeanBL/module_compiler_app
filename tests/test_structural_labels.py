"""Conservative structural recovery, native comments and package compatibility."""
import io
import json
from pathlib import Path
import sys
import unittest
import zipfile

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml.ns import qn

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'healthmap_module_compiler/src'))
from module_compiler.diagnostics import CompilationBlocked
from module_compiler.diagnostic_presentation import describe
from module_compiler.stage1.structural_extractor import extract_raw_slides
from module_compiler.stage2.normalize import normalize_slides
from module_compiler.runtime_builder import build_module
import test_build_isolation as isolation


class StructuralLabelTests(unittest.TestCase):
    def setUp(self):
        self.f = isolation.BuildIsolationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.doc = Document()
        self.doc.add_paragraph('Module title: Labels')
        self.doc.add_paragraph('Module id: 123')

    def panel(self, header='Header: Example', labels=('English', 'Image', 'Notes'),
              kind='panel', values=('Body',)):
        table = self.doc.add_table(rows=2 + len(values), cols=len(labels))
        table.cell(0, 0).text = header
        for cell, label in zip(table.rows[1].cells, labels):
            cell.text = label
        for row, value in zip(table.rows[2:], values):
            row.cells[0].text = value.split('\n')[0]
            for line in value.split('\n')[1:]:
                row.cells[0].add_paragraph(line)
            if len(labels) >= 3:
                row.cells[-1].text = 'Slide type = ' + kind
        return table

    def quiz(self, labels=('English question', 'English answer', 'Notes'), answer='Answer: A'):
        self.doc.add_paragraph('quiz_mcq_inline')
        table = self.doc.add_table(rows=2, cols=len(labels))
        for cell, label in zip(table.rows[0].cells, labels):
            cell.text = label
        table.cell(1, 0).text = 'Question?\nA. First\nB. Second'
        table.cell(1, 1).text = answer
        return table

    def build(self, name='test'):
        self.doc.save(self.f.docx)
        before = self.f.docx.read_bytes()
        try:
            return self.f.run_build(name)
        finally:
            self.assertEqual(before, self.f.docx.read_bytes())
            self.assertEqual(before, (self.f.builds / name / 'work/input/module.docx').read_bytes())

    def report(self, name='test'):
        return json.loads((self.f.builds / name / 'diagnostics.json').read_text(encoding='utf-8'))

    def extract(self):
        self.doc.save(self.f.docx)
        return extract_raw_slides(self.f.docx)

    def test_header_punctuation_and_spelling_preserve_title_and_menu(self):
        for i, prefix in enumerate(('Header-', 'Header \u2014', 'Header \u2013', 'Heder:', 'Haeder:')):
            table = self.panel(prefix + ' Mixed Case - Why: This?')
            table.cell(2, 2).text += ' menu_only'
        result = self.build()
        module = json.loads((result['output_dir'] / 'module.json').read_text(encoding='utf-8'))
        self.assertEqual([s['header'] for s in module['slides']], ['Mixed Case - Why: This?'] * 5)
        self.assertTrue(all(s['menu_header'] and not s['show_header'] for s in module['slides']))
        report = self.report()
        self.assertEqual(report['errors'], 0)
        self.assertEqual(report['warnings'], 5)
        self.assertTrue(all(d['code'] == 'STRUCTURAL_HEADER_RECOVERED' for d in report['diagnostics']))

    def test_capitalization_whitespace_and_equivalent_aliases_have_no_warning(self):
        self.panel('  HEADER \t:  Exact  Title: Case ',
                   ('  EnGLish\u00a0 text ', ' Images ', ' Notes & Instructions '))
        result = self.build()
        self.assertEqual(self.report()['diagnostics'], [])
        slide, = json.loads((result['output_dir'] / 'module.json').read_text())['slides']
        self.assertEqual(slide['header'], 'Exact Title: Case')

    def test_legacy_slide_header_alias_title_semantics_are_unchanged(self):
        for header in ('Slide Header: Alias', 'Slide (Header): Alias'):
            self.panel(header)
        normalized = normalize_slides(self.extract()['slides'])
        self.assertEqual([s.header for s in normalized], ['Slide Header: Alias', 'Slide (Header): Alias'])

    def test_column_typos_recover_with_exact_other_roles(self):
        for typo, column in [('Englsh Text', 0), ('Notes and Instrutions', 2), ('Imgae', 1)]:
            table = self.panel()
            table.cell(1, column).text = typo
        self.build()
        diagnostics = self.report()['diagnostics']
        self.assertEqual(len(diagnostics), 3)
        self.assertTrue(all(d['severity'] == 'warning' and d['code'] == 'STRUCTURAL_COLUMN_RECOVERED' for d in diagnostics))
        self.assertEqual({d['original'] for d in diagnostics}, {'Englsh Text', 'Notes and Instrutions', 'Imgae'})
        self.assertTrue(all('using the other recognized labels' in d['explanation'] for d in diagnostics))

    def test_joint_punctuation_and_column_recovery(self):
        self.panel('Header- Example', ('Englsh Text', 'Image', 'Notes'))
        self.build()
        self.assertEqual(self.report()['warnings'], 2)

    def test_weak_context_blocks_instead_of_assigning_column_by_position(self):
        self.panel(labels=('Englsh Text', 'Image'))
        with self.assertRaises(CompilationBlocked):
            self.build()
        self.assertEqual(self.report()['diagnostics'][0]['code'], 'STRUCTURAL_UNRECOGNIZED')
        self.assertFalse((self.f.builds / 'test/module_output.zip').exists())

    def test_unknown_english_role_blocks_and_is_not_silently_dropped(self):
        self.panel(labels=('Body copy', 'Image', 'Notes'))
        with self.assertRaises(CompilationBlocked):
            self.build()
        self.assertEqual(self.report()['errors'], 1)
        self.assertIn('Body copy', self.report()['diagnostics'][0]['explanation'])

    def test_missing_required_label_uses_containing_cell_without_range(self):
        self.panel(labels=('', 'Image', 'Notes'))
        with self.assertRaises(CompilationBlocked):
            self.build()
        diagnostic, = self.report()['diagnostics']
        self.assertEqual(diagnostic['code'], 'STRUCTURAL_MISSING')
        origin = diagnostic['provenance']['origins'][0]
        self.assertIsNone(origin['text_range'])
        self.assertIsNone(origin['paragraph'])
        self.assertEqual((origin['table'], origin['row'], origin['column']), (0, 1, 0))
        annotated = Document(self.f.builds / 'test/module_ANNOTATED.docx')
        self.assertEqual(len([c for c in annotated.comments if c.author == 'HealthMAP Module Compiler']), 1)
        anchor, = list(annotated.element.body.iter(qn('w:commentRangeStart')))
        self.assertEqual(anchor.getparent(), annotated.tables[0].cell(0, 0).paragraphs[0]._p)
        self.assertFalse(any(r.font.highlight_color for r in annotated.tables[0].cell(0, 0).paragraphs[0].runs))

    def test_duplicate_and_conflicting_roles_block(self):
        self.panel(labels=('English Text', 'English', 'Notes'))
        self.panel(labels=('English', 'Image and Notes', 'Notes'))
        with self.assertRaises(CompilationBlocked):
            self.build()
        report = self.report()
        self.assertTrue(all(d['code'] == 'STRUCTURAL_AMBIGUOUS' for d in report['diagnostics']))
        self.assertFalse((self.f.builds / 'test/module_output').exists())

    def test_two_similar_labels_cannot_both_recover_into_same_role(self):
        self.panel(labels=('English', 'Image', 'Nots', 'Notse'), values=('Body',))
        with self.assertRaises(CompilationBlocked):
            self.build()
        report = self.report()
        self.assertTrue(any(d['code'] == 'STRUCTURAL_AMBIGUOUS' for d in report['diagnostics']))
        self.assertFalse(any(d['code'] == 'STRUCTURAL_COLUMN_RECOVERED' for d in report['diagnostics']))

    def test_unknown_header_becomes_blocked_boundary_and_does_not_leak_to_previous_slide(self):
        self.panel('Header: Before')
        self.panel('Hedderz: Affected', kind='engage 1')
        self.panel('Header- After').cell(2, 1).text = 'missing-image'
        with self.assertRaises(CompilationBlocked):
            self.build()
        report = self.report()
        codes = [d['code'] for d in report['diagnostics']]
        self.assertIn('STRUCTURAL_UNRECOGNIZED', codes)
        self.assertIn('STRUCTURAL_HEADER_RECOVERED', codes)
        self.assertIn('ASSET_NOT_FOUND', codes)
        self.assertNotIn('SLIDE_STRUCTURE', codes)
        source = json.loads((self.f.builds / 'test/source_map.json').read_text(encoding='utf-8'))
        self.assertEqual(len(source['source_slides']), 3)
        affected = next(d for d in report['diagnostics'] if d['code'] == 'STRUCTURAL_UNRECOGNIZED')
        self.assertEqual(affected['provenance']['origins'][0]['table'], 1)

    def test_missing_header_row_and_missing_label_row_are_actionable(self):
        table = self.doc.add_table(rows=2, cols=3)
        for c, text in zip(table.rows[0].cells, ('English', 'Image', 'Notes')):
            c.text = text
        table.cell(1, 0).text = 'Authored body'
        last = self.doc.add_table(rows=1, cols=1)
        last.cell(0, 0).text = 'Header: Missing labels'
        with self.assertRaises(CompilationBlocked):
            self.build()
        report = self.report()
        self.assertEqual(report['errors'], 2)
        self.assertTrue(all(d['code'] == 'STRUCTURAL_MISSING' for d in report['diagnostics']))
        self.assertTrue(all(d['provenance']['origins'][0]['text_range'] is None for d in report['diagnostics']))

    def test_missing_english_with_dash_header_and_noisy_columns_cannot_disappear(self):
        self.panel('Header- Authored', ('Unknown role', 'Image', 'Notes'))
        with self.assertRaises(CompilationBlocked):
            self.build()
        self.assertIn('STRUCTURAL_UNRECOGNIZED', [d['code'] for d in self.report()['diagnostics']])

    def test_header_without_separator_highlights_label_without_title(self):
        self.panel('Header Actual Title')
        with self.assertRaises(CompilationBlocked):
            self.build()
        diagnostic, = self.report()['diagnostics']
        self.assertEqual(diagnostic['provenance']['origins'][0]['text_range'], [0, 6])

    def test_merged_column_label_alias_is_not_a_duplicate_role(self):
        table = self.panel(labels=('English', '', 'Image', 'Notes'))
        table.cell(1, 0).merge(table.cell(1, 1)).text = 'English Text'
        self.build()
        self.assertEqual(self.report()['diagnostics'], [])

    def test_fuzzy_header_with_insufficient_context_blocks_without_recovery(self):
        self.panel('Heder: Authored', ('English Text',))
        with self.assertRaises(CompilationBlocked):
            self.build()
        self.assertEqual(self.report()['warnings'], 0)
        self.assertEqual(self.report()['diagnostics'][0]['code'], 'STRUCTURAL_UNRECOGNIZED')

    def test_unrelated_tables_and_label_like_instructional_text_remain_unchanged(self):
        self.doc.add_table(rows=2, cols=2).cell(0, 0).text = 'Ordinary document material'
        table = self.panel(values=('Header- is an example, not a new slide', 'English Text is instructional content'))
        table.cell(2, 2).text += ' [[LOCKED]]'
        self.build()
        self.assertEqual(self.report()['diagnostics'], [])
        normalized = normalize_slides(self.extract()['slides'])
        self.assertEqual(len(normalized), 1)
        self.assertEqual(normalized[0].body[0].text, 'Header- is an example, not a new slide')

    def test_engage_and_decision_use_the_same_verified_label_row(self):
        self.panel('Heder: Engage One', ('Englsh Text', 'Images', 'Notes & Instructions'),
                   'engage 1', ('Intro', '1. Item', '[button] Reveal'))
        self.panel('Haeder: Engage Two', kind='engage 2', values=('Intro', 'Layer', '[button] Reveal'))
        self.panel('Header- Decision', kind='decision', values=('Body\n[button] Yes\n[button] No',))
        result = self.build()
        module = json.loads((result['output_dir'] / 'module.json').read_text())
        self.assertEqual([s['type'] for s in module['slides']], ['engage_1', 'engage_2', 'decision'])
        self.assertEqual(self.report()['errors'], 0)

    def test_quiz_column_typos_recover_with_marker_and_partner_label(self):
        self.quiz(labels=('English qustion', 'English answer', 'Notes'))
        self.build()
        diagnostic, = self.report()['diagnostics']
        self.assertEqual(diagnostic['code'], 'STRUCTURAL_COLUMN_RECOVERED')
        self.assertEqual(diagnostic['provenance']['origins'][0]['row'], 0)

    def test_uncertain_quiz_labels_and_reversed_roles_block(self):
        self.quiz(labels=('English qustion', 'English answr', 'Notes'))
        self.quiz(labels=('English answer', 'English question', 'Notes'))
        with self.assertRaises(CompilationBlocked):
            self.build()
        codes = [d['code'] for d in self.report()['diagnostics']]
        self.assertIn('STRUCTURAL_UNRECOGNIZED', codes)
        self.assertIn('STRUCTURAL_AMBIGUOUS', codes)
        self.assertFalse(any(code.startswith('QUIZ_') for code in codes))

    def test_quiz_answer_declarations_are_never_spell_corrected(self):
        self.quiz(answer='Anser: A')
        with self.assertRaises(CompilationBlocked):
            self.build()
        self.assertEqual([d['code'] for d in self.report()['diagnostics']], ['QUIZ_ANSWER_INVALID'])

    def test_quiz_instructional_english_does_not_create_false_header_boundary(self):
        table = self.quiz()
        table.cell(1, 0).text = 'Explain English notes?\nA. First\nB. Second'
        self.build()
        self.assertEqual(self.report()['diagnostics'], [])

    def test_legacy_translated_quiz_columns_remain_intentionally_ignored(self):
        table = self.quiz(labels=('English question', 'English answer', 'Translated question', 'Translated answer'))
        table.cell(1, 2).text = 'Translated authored question'
        table.cell(1, 3).text = 'Translated authored answer'
        self.build()
        self.assertEqual(self.report()['diagnostics'], [])

    def test_header_comment_highlights_only_original_prefix_and_preserves_author_content(self):
        table = self.panel('Heder: Visible Title')
        p = table.cell(0, 0).paragraphs[0]
        p.runs[0].bold = True
        self.doc.add_comment(p.runs[0], 'Author comment', author='Author')
        p.add_run().add_picture(str(self.f.assets / 'picture.png'))
        result = self.build()
        diagnostic, = self.report()['diagnostics']
        self.assertEqual(diagnostic['provenance']['origins'][0]['text_range'], [0, 6])
        annotated = Document(result['annotated_doc'])
        self.assertTrue(any(c.author == 'Author' for c in annotated.comments))
        compiler_comments = [c for c in annotated.comments if c.author == 'HealthMAP Module Compiler']
        self.assertEqual(len(compiler_comments), 1)
        self.assertIn('Header label recovered', compiler_comments[0].text)
        p = annotated.tables[0].cell(0, 0).paragraphs[0]
        highlighted = [r for r in p.runs if r.font.highlight_color == WD_COLOR_INDEX.YELLOW]
        self.assertEqual(''.join(r.text for r in highlighted), 'Heder:')
        self.assertTrue(all(r.bold for r in highlighted))
        with zipfile.ZipFile(self.f.docx) as source, zipfile.ZipFile(result['annotated_doc']) as output:
            self.assertEqual(source.read('word/media/image1.png'), output.read('word/media/image1.png'))

    def test_column_warning_and_blocking_error_have_native_word_comments(self):
        self.panel(labels=('Englsh Text', 'Image', 'Notes'))
        self.panel(labels=('Unknown role', 'Image', 'Notes'))
        with self.assertRaises(CompilationBlocked):
            self.build()
        annotated = Document(self.f.builds / 'test/module_ANNOTATED.docx')
        self.assertEqual(len([c for c in annotated.comments if c.author == 'HealthMAP Module Compiler']), 2)
        diagnostics = self.report()['diagnostics']
        self.assertEqual([describe(d)['title'] for d in diagnostics], ['Column label recovered', 'Unrecognized structural label'])
        self.assertTrue(all(d['provenance']['origins'][0]['text_range'] is not None for d in diagnostics))

    def test_thumbnail_context_and_original_labels_are_preserved(self):
        table = self.panel('Heder: Thumbnail', ('Englsh Text', 'Images', 'Notes'))
        cell = table.cell(2, 1)
        cell.text = 'picture'
        cell.add_paragraph().add_run().add_picture(str(self.f.assets / 'picture.png'))
        self.build()
        source = json.loads((self.f.builds / 'test/source_map.json').read_text(encoding='utf-8'))
        occurrence, = source['thumbnails']['occurrences']
        self.assertEqual((occurrence['origin']['table'], occurrence['origin']['row'], occurrence['origin']['column']), (0, 2, 1))
        cell, = [c for c in source['thumbnails']['image_cells'] if c['occurrence_ids']]
        self.assertEqual(cell['associations'][0]['state'], 'single_cell_pair')
        self.assertEqual(cell['owners'][0]['source_slide_id'], source['source_slides'][0]['source_slide_id'])
        self.assertTrue(any(o['text'] == 'Englsh Text' for o in source['document']))

    def test_warning_only_package_equals_canonical_and_flask_actions_work(self):
        table = self.panel()
        table.cell(2, 1).text = 'picture'
        canonical = self.build('canonical')
        table.cell(0, 0).text = 'Header- Example'
        table.cell(1, 0).text = 'Englsh Text'
        recovered = self.build('recovered')
        self.assertEqual(self.f.contents(canonical['output_dir']), self.f.contents(recovered['output_dir']))
        self.assertEqual(self.report('recovered')['warnings'], 2)
        import app
        from unittest.mock import patch
        with patch.object(app, 'BUILD_DIR', self.f.builds):
            client = app.app.test_client()
            response = client.get('/preview/recovered/')
            self.assertEqual(response.status_code, 200)
            response.close()
            response = client.get('/download/recovered')
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertIn('module.json', archive.namelist())
                self.assertFalse(any('thumbnail' in p or 'source_map' in p for p in archive.namelist()))
            response.close()
            payload = io.BytesIO()
            with zipfile.ZipFile(payload, 'w') as archive:
                archive.write(self.f.docx, 'module.docx')
                archive.write(self.f.assets / 'picture.png', 'assets/picture.png')
            response = client.post('/build', data={'zip_file': (io.BytesIO(payload.getvalue()), 'module.zip')})
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Header label recovered', response.data)
            self.assertIn(b'Column label recovered', response.data)
            self.assertIn(b'/preview/', response.data)
            self.assertIn(b'/download/', response.data)

    def test_blank_spacer_and_parallel_translation_columns_stay_ignored(self):
        self.panel(labels=('English / Spanish', 'Images', '', 'Notes and Instructions'))
        self.panel(labels=('English', 'Spanish', 'Notes')).cell(2, 1).text = 'Traduccion'
        self.build()
        self.assertEqual(self.report()['diagnostics'], [])

    def test_standalone_extraction_blocks_uncertain_labels(self):
        self.panel(labels=('Unknown role', 'Image', 'Notes'))
        with self.assertRaisesRegex(ValueError, 'Unrecognized structural column') as caught:
            self.extract()
        self.assertEqual(caught.exception.source_provenance.origins[0].row, 1)


if __name__ == '__main__':
    unittest.main()
