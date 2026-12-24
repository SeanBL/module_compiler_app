import importlib
import json
from pathlib import Path
import unittest
import zipfile

from docx import Document
from docx.oxml.ns import qn

import test_source_provenance as sources
import test_build_isolation as isolation
from module_compiler.diagnostics import CompilationBlocked
from module_compiler.stage1.structural_extractor import extract_raw_slides

bridge = importlib.import_module('compiler_bridge')
OPTIONS = '\nA. First\nB. Second\nC. Third'


class QuizValidationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = sources.SourceProvenanceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = Path(self.fixture.temp.name)
        self.assets = self.root / 'assets'
        self.assets.mkdir()
        self.fixture.doc.paragraphs[0].text = 'Module title: Synthetic PFA'
        self.fixture.doc.paragraphs[1].text = 'Module id: 1558'

    def quiz(self, rows, scope='inline', header=True, cols=4):
        self.fixture.doc.add_paragraph('quiz_2_' + scope)
        table = self.fixture.doc.add_table(rows=len(rows)+int(header), cols=cols)
        if header:
            table.cell(0, 0).text = 'English question'
            if cols > 1:
                table.cell(0, 1).text = 'English answer'
        for row, (question, answer) in zip(table.rows[int(header):], rows):
            row.cells[0].text = question
            if cols > 1:
                row.cells[1].text = answer
        return table

    def run_build(self, name='bad'):
        self.fixture.doc.save(self.fixture.path)
        before = self.fixture.path.read_bytes()
        try:
            return bridge.run_compiler_pipeline(self.fixture.path, self.root / 'builds', build_id=name,
                                                assets_dir=self.assets)
        finally:
            self.assertEqual(self.fixture.path.read_bytes(), before)
            self.assertEqual((self.root / 'builds' / name / 'work/input/source.docx').read_bytes(), before)

    def report(self, name='bad'):
        return json.loads((self.root / 'builds' / name / 'diagnostics.json').read_text(encoding='utf-8'))

    def test_manual_reproduction_retains_bad_row_and_blocks_with_answer_cell_comment(self):
        self.quiz([('Affected question?' + OPTIONS, 'Explanation retained'),
                   ('Good question?' + OPTIONS, 'Answer: C\nExplanation')])
        self.fixture.doc.save(self.fixture.path)
        raw = extract_raw_slides(self.fixture.path)['slides']
        self.assertEqual([q.prompt for q in raw[0].quiz_questions], ['Affected question?', 'Good question?'])
        with self.assertRaises(CompilationBlocked):
            self.run_build()
        report = self.report()
        diagnostic, = report['diagnostics']
        self.assertEqual(diagnostic['code'], 'QUIZ_ANSWER_INVALID')
        self.assertIn("quiz_2_inline", diagnostic['explanation'])
        self.assertIn('question 1', diagnostic['explanation'])
        self.assertTrue(diagnostic['correction'])
        self.assertEqual(diagnostic['provenance']['context'], ['quiz_questions', '0'])
        origin, = diagnostic['provenance']['origins']
        self.assertEqual((origin['table'], origin['row'], origin['column'], origin['paragraph']), (0, 1, 1, None))
        self.assertIsNone(origin['text_range'])
        build = self.root / 'builds/bad'
        doc = Document(next(build.glob('*_ANNOTATED.docx')))
        comment, = [c for c in doc.comments if c.author == 'HealthMAP Module Compiler']
        self.assertIn('Error: Missing correct answer', comment.text)
        self.assertIn('Question 1 does not specify which answer is correct.', comment.text)
        self.assertIn('containing cell', comment.text)
        anchor, = list(doc.element.body.iter(qn('w:commentRangeStart')))
        self.assertEqual(anchor.getparent().getparent(), doc.tables[0].cell(1, 1)._tc)
        self.assertFalse((build / 'module_output.zip').exists())

    def test_empty_invalid_conflicting_answers_across_quiz_scopes(self):
        for scope in ('inline', 'application', 'final'):
            self.quiz([(scope + str(i) + OPTIONS, answer) for i, answer in enumerate((
                '', 'Explanation retained', 'Answer:', 'Answer: Z', 'Answer: C: extra',
                'Answer: A\nAnswer: B'))], scope=scope)
        with self.assertRaises(CompilationBlocked):
            self.run_build()
        report = self.report()
        self.assertEqual(report['errors'], 18)
        self.assertEqual(len(report['diagnostics']), 18)
        self.assertTrue(all('QUIZ_' in d['code'] for d in report['diagnostics']))
        self.assertEqual(len({d['provenance']['source_slide_id'] for d in report['diagnostics']}), 3)

    def test_missing_prompt_options_and_empty_option_are_not_silently_dropped(self):
        self.quiz([('', 'Answer: A'), (OPTIONS, 'Answer: A'), ('No options?', 'Answer: A'),
                   ('Empty option?\nA.\nB. Other\nC. Third', 'Answer: B')])
        with self.assertRaises(CompilationBlocked):
            self.run_build()
        report = self.report()
        self.assertEqual(report['errors'], 4)
        self.assertTrue(all(d['code'] == 'QUIZ_QUESTION_INVALID' for d in report['diagnostics']))

    def test_combined_errors_include_quiz_without_cascades(self):
        self.fixture.panel(('Intro',), 'engage 1')
        for reference in ('Doc AAA', 'Doc BBB', 'Floood', '.'):
            self.fixture.panel().cell(2, 1).text = reference
        self.quiz([('Missing answer?' + OPTIONS, 'Explanation retained'),
                   ('Good?' + OPTIONS, 'Answer: C')])
        with self.assertRaises(CompilationBlocked):
            self.run_build()
        report = self.report()
        self.assertEqual(report['errors'], 6)
        self.assertEqual([d['code'] for d in report['diagnostics']].count('QUIZ_ANSWER_INVALID'), 1)
        self.assertEqual([d['code'] for d in report['diagnostics']].count('ASSET_NOT_FOUND'), 4)
        self.assertEqual([d['code'] for d in report['diagnostics']].count('SLIDE_STRUCTURE'), 1)

    def test_valid_questions_survive_around_bad_row_and_previous_build_is_unchanged(self):
        table = self.quiz([('Before?' + OPTIONS, 'Answer: C'), ('Middle?' + OPTIONS, 'Answer: A'),
                           ('After?' + OPTIONS, 'Answer: B')])
        result = self.run_build('good')
        before = isolation.BuildIsolationTests.contents(self.root / 'builds/good')
        data = json.loads((result['output_dir'] / 'module.json').read_text(encoding='utf-8'))
        self.assertEqual([s['questions'][0]['prompt'] for s in data['slides'] if s['type'] == 'quiz'],
                         ['Before?', 'Middle?', 'After?'] * 2)
        table.cell(2, 1).text = 'Explanation retained'
        self.fixture.doc.save(self.fixture.path)
        raw = extract_raw_slides(self.fixture.path)['slides']
        self.assertEqual([q.prompt for q in raw[0].quiz_questions], ['Before?', 'Middle?', 'After?'])
        with self.assertRaises(CompilationBlocked):
            self.run_build('bad')
        self.assertEqual(before, isolation.BuildIsolationTests.contents(self.root / 'builds/good'))
        self.assertIn('question 2', self.report()['diagnostics'][0]['explanation'])
        self.assertFalse((self.root / 'builds/bad/module_output.zip').exists())

    def test_true_false_handling_valid_and_malformed(self):
        self.quiz([('True statement?', 'Answer: True\nExplanation'),
                   ('False statement?', 'Answer: False\nExplanation')])
        result = self.run_build('good')
        module = json.loads((result['output_dir'] / 'module.json').read_text(encoding='utf-8'))
        self.assertEqual([s['questions'][0]['correct_option_id'] for s in module['slides']], ['A', 'B', 'A', 'B'])
        self.quiz([('No answer?', 'Explanation retained'), ('Bad answer?', 'Answer: Maybe')], scope='application')
        with self.assertRaises(CompilationBlocked):
            self.run_build('bad')
        self.assertEqual(self.report()['errors'], 2)

    def test_one_row_and_missing_answer_column_are_validated(self):
        self.quiz([('Single row?' + OPTIONS, 'Answer: C')], header=False)
        result = self.run_build('good')
        self.assertTrue(result['zip_path'].exists())
        self.quiz([('No answer cell?' + OPTIONS, '')], scope='application', header=False, cols=1)
        with self.assertRaises(CompilationBlocked):
            self.run_build('bad')
        origin, = self.report()['diagnostics'][0]['provenance']['origins']
        self.assertEqual(origin['column'], 0)
        self.assertIsNone(origin['paragraph'])

    def test_valid_deduplication_and_no_final_quiz_remain_intentional(self):
        panel = self.fixture.panel()
        panel.cell(2, 2).text += ' [[NO_FINAL_QUIZ]]'
        self.quiz([('Same question?' + OPTIONS, 'Answer: C'),
                   ('Same question?' + OPTIONS, 'Answer: C')])
        result = self.run_build('suppressed')
        module = json.loads((result['output_dir'] / 'module.json').read_text(encoding='utf-8'))
        self.assertEqual([s['quiz_scope'] for s in module['slides'] if s['type'] == 'quiz'], ['inline', 'inline'])
        panel.cell(2, 2).text = 'Slide type = panel'
        result = self.run_build('automatic')
        module = json.loads((result['output_dir'] / 'module.json').read_text(encoding='utf-8'))
        self.assertEqual([s['quiz_scope'] for s in module['slides'] if s['type'] == 'quiz'], ['inline', 'inline', 'final'])
        with zipfile.ZipFile(result['zip_path']) as archive:
            self.assertFalse(any('diagnostics' in name or name.endswith('.docx') for name in archive.namelist()))


if __name__ == '__main__':
    unittest.main()
