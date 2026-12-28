from copy import deepcopy
from dataclasses import asdict
from html.parser import HTMLParser
import importlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import unittest
import zipfile
from unittest.mock import patch

import test_source_provenance as sources
from module_compiler.diagnostics import Diagnostic, report_text
from module_compiler.models.provenance import Provenance, SourceLocation
from module_compiler.diagnostic_presentation import describe, present_report, comment_text


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.technical = False
        self.cards = []
        self.default_text = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'details' and attrs.get('class') == 'technical-details':
            self.technical = True
        if tag == 'details' and 'diagnostic ' in attrs.get('class', ''):
            self.cards.append(attrs)

    def handle_endtag(self, tag):
        if tag == 'details':
            self.technical = False

    def handle_data(self, text):
        if not self.technical:
            self.default_text.append(text)


class DiagnosticPresentationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = sources.SourceProvenanceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = Path(self.fixture.temp.name)
        self.app = importlib.import_module('app')

    def diagnostic(self, code='ASSET_NOT_FOUND', block=4, table=2, severity='error',
                   problem='Missing assets: Doc AAA', original='Doc AAA', kind='panel', context=()):
        origins = () if block is None else (SourceLocation(block, original or '', table, 't2:r1:c1' if table is not None else None,
                                                          1 if table is not None else None, 1 if table is not None else None,
                                                          paragraph=0, field='image' if code == 'ASSET_NOT_FOUND' else 'answer'),)
        header = 'quiz_2_inline' if code == 'QUIZ_ANSWER_INVALID' else 'Header: Repeated'
        return asdict(Diagnostic(code, severity, 'source document', 'normalization', problem,
                                 None, Provenance(origins, 'word:b4:t2:r0:c0', header, kind, context), original))

    def data(self, diagnostics):
        return {'build_id': 'example', 'diagnostics': diagnostics,
                'errors': sum(d['severity'] == 'error' for d in diagnostics),
                'warnings': sum(d['severity'] == 'warning' for d in diagnostics),
                'validation_complete': not any(d['severity'] == 'error' for d in diagnostics),
                'completed_stages': [], 'not_evaluated': ['Invalid content was not converted.'] if diagnostics else [],
                'annotation': {'status': 'available', 'comments': len(diagnostics)},
                'module': {'module_title': 'Psychological First Aid', 'module_id': '1558'}}

    def render(self, data, success=False):
        from flask import render_template
        with self.app.app.test_request_context('/'):
            return render_template('index.html', diagnostic_report=data, build_id='example',
                                   build_success=success, build_failed=not success, annotated_available=True)

    def test_confirmed_warning_requires_successful_publication_view(self):
        diagnostic=self.diagnostic(code='IMAGE_USER_CONFIRMED', severity='warning')
        diagnostic['correction']='The selected asset is included when this build succeeds. Permanently update the original Word filename to picture.png to avoid repeating this correction.'
        data=self.data([diagnostic])
        for success,errors,expected in [(False,0,False),(True,1,False),(True,0,True)]:
            data['errors']=errors
            view=present_report(data,success=success)
            correction=view['items'][0]['correction']
            self.assertEqual('has been included' in correction,expected)
            self.assertIn('Permanently update the original Word filename',correction)
        self.assertIn('included when this build succeeds',diagnostic['correction'])

    def test_titles_and_corrections_use_evidence(self):
        self.assertEqual(describe(self.diagnostic())['title'], 'Unresolved image reference')
        stray = describe(self.diagnostic(original='.'))
        self.assertIn('accidental', stray['correction'])
        self.assertIn('"."', stray['problem'])
        missing = describe(self.diagnostic(code='QUIZ_ANSWER_INVALID', problem="Quiz 'quiz_2_inline', question 1 is missing an Answer: declaration.", context=('quiz_questions', '0')))
        self.assertEqual(missing['title'], 'Missing correct answer')
        self.assertIn('Question 1 does not specify', missing['problem'])
        self.assertIn('English answer cell', missing['correction'])
        mismatch = describe(self.diagnostic(code='SLIDE_STRUCTURE', kind='engage1', problem='Engage1 slide slide_001 has 3 sections but 2 buttons.'))
        self.assertEqual(mismatch['title'], 'Engage 1 button mismatch')
        self.assertIn('appropriate order', mismatch['correction'])
        self.assertNotIn('3', mismatch['problem'])  # Counts are not inferred from exception text.
        question = self.diagnostic(code='QUIZ_QUESTION_INVALID', original='Question? ' + 'x'*1000)
        question['provenance']['origins'][0]['field'] = 'question'
        self.assertLessEqual(len(describe(question)['excerpt']), 243)
        self.assertTrue(describe(question)['excerpt'].endswith('...'))

    def test_document_order_and_technical_details_do_not_mutate_reports(self):
        asset = self.diagnostic(block=10)
        quiz = self.diagnostic(code='QUIZ_ANSWER_INVALID', block=3, table=None,
                               problem='missing an Answer:', context=('quiz_questions', '0'))
        unknown = self.diagnostic(code='COMPILER_FAILURE', block=None)
        data = self.data([asset, unknown, quiz])
        original = deepcopy(data)
        view = present_report(data)
        self.assertEqual([d['title'] for d in view['items']], ['Missing correct answer', 'Unresolved image reference', 'Invalid source content'])
        self.assertEqual(data, original)
        html = self.render(data)
        page = Page(html)
        text = ''.join(page.default_text)
        self.assertIn('Inline quiz 2', text)
        self.assertIn('Question 1', text)
        self.assertNotIn('word:b4', text)
        self.assertNotIn('quiz_questions', text)
        self.assertIn('word:b4', html)  # Still available inside collapsed technical details.
        self.assertIn('"stage": "normalization"', report_text(data))

    def test_equivalent_locations_deduplicate_but_distinct_locations_survive(self):
        diagnostic = self.diagnostic()
        origin = diagnostic['provenance']['origins'][0]
        diagnostic['provenance']['origins'] = [origin, deepcopy(origin)]
        view = present_report(self.data([diagnostic]))['items'][0]
        self.assertNotIn('2 source locations', view['context'])
        second = {**origin, 'row': 3, 'cell_id': 't2:r3:c1'}
        diagnostic['provenance']['origins'].append(second)
        view = present_report(self.data([diagnostic]))['items'][0]
        self.assertIn('2 source locations', view['context'])
        self.assertEqual(len(json.loads(view['technical'])['provenance']['origins']), 3)
        structural = self.diagnostic(code='SLIDE_STRUCTURE', kind='engage1')
        structural['provenance']['origins'] = diagnostic['provenance']['origins']
        self.assertNotIn('source locations', present_report(self.data([structural]))['items'][0]['context'])

    def test_collapsible_sections_grammar_and_controls(self):
        html = self.render(self.data([self.diagnostic()]))
        self.assertIn('1 blocking error &middot; 0 warnings', html)
        self.assertIn('Expand All', html)
        self.assertIn('Collapse All', html)
        self.assertIn('aria-controls="diagnostic-list"', html)
        self.assertIn('open', Page(html).cards[0])
        multiple = self.render(self.data([self.diagnostic(), self.diagnostic(block=6)]))
        self.assertEqual(['open' in card for card in Page(multiple).cards], [True, False])
        self.assertNotIn('Preview Diagnostic Copy',html)
        self.assertLess(html.index('Download Annotated Word Document'),html.index('id="diagnostic-list"'))
        self.assertIn('Review &rarr; Comments',html)
        self.assertIn('<summary>Technical report</summary>',html)
        self.assertNotIn('ERROR ?', html)

    def test_long_content_escapes_and_wraps_without_default_slide_dump(self):
        original = '<script>alert(1)</script>' + 'x'*4000
        diagnostic = self.diagnostic(original=original)
        html = self.render(self.data([diagnostic]))
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;', html)
        structural = self.diagnostic(code='SLIDE_STRUCTURE', kind='engage1', original='ENTIRE SLIDE '*1000)
        page = Page(self.render(self.data([structural])))
        self.assertNotIn('ENTIRE SLIDE', ''.join(page.default_text))
        css = (Path(__file__).resolve().parents[1] / 'static/styles.css').read_text()
        self.assertIn('overflow-wrap: anywhere', css)
        self.assertIn('white-space: pre-wrap', css)
        self.assertIn('min-width: 0', css)

    def test_clean_and_warning_success_have_one_status_and_correct_actions(self):
        clean = self.render(self.data([]), success=True)
        self.assertEqual(clean.count('Module built successfully'), 1)
        self.assertIn('Preview Module', clean)
        self.assertIn('Download ZIP', clean)
        self.assertNotIn('Preview Diagnostic Copy', clean)
        self.assertNotIn('Download Annotated Word Document', clean)
        self.assertNotIn('diagnostic-list', clean)
        warning = self.diagnostic(severity='warning')
        html = self.render(self.data([warning]), success=True)
        self.assertIn('successfully with warnings', html)
        self.assertIn('0 blocking errors &middot; 1 warning', html)
        self.assertIn('Preview Module', html)
        self.assertIn('Download Annotated Word Document', html)
        data = self.data([warning])
        data['annotation']['comments'] = 0
        self.assertNotIn('Preview Diagnostic Copy', self.render(data, success=True))

    def test_expand_collapse_script_controls_only_diagnostic_sections(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node is unavailable; native HTML controls still inspected')
        script = (Path(__file__).resolve().parents[1] / 'static/app.js').read_text(encoding='utf-8')
        harness = r'''
const vm = require('vm'); const callbacks = []; const sections = [{open:true},{open:false}];
const buttons = ['expand','collapse'].map(action => ({dataset:{diagnosticAction:action},addEventListener:(name,fn)=>callbacks.push(fn)}));
const events=[]; const document={addEventListener:(name,fn)=>events.push(fn),querySelector:()=>null,getElementById:()=>null,
querySelectorAll:selector=>selector==='[data-diagnostic-action]'?buttons:sections};
vm.runInNewContext(SOURCE,{document}); events.forEach(fn=>fn()); callbacks[0]();
if(!sections.every(s=>s.open))throw Error('expand failed'); callbacks[1]();
if(sections.some(s=>s.open))throw Error('collapse failed');
'''.replace('SOURCE', json.dumps(script))
        result = subprocess.run([node, '-e', harness], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_word_comment_uses_shared_title_correction_and_code(self):
        diagnostic = self.diagnostic(code='QUIZ_ANSWER_INVALID', problem='is missing an Answer:', context=('quiz_questions', '0'))
        text = comment_text(diagnostic)
        self.assertTrue(text.startswith('Error: Missing correct answer'))
        self.assertIn('How to fix:', text)
        self.assertIn('Code: QUIZ_ANSWER_INVALID', text)

    def test_repeated_headers_and_incomplete_validation_have_concise_context(self):
        data = self.data([self.diagnostic(table=21), self.diagnostic(block=8, table=22)])
        view = present_report(data)
        self.assertEqual(view['items'][0]['header'], view['items'][1]['header'])
        self.assertIn('Word table 22', view['items'][0]['context'])
        self.assertIn('Word table 23', view['items'][1]['context'])
        self.assertIn('Independent content was checked', view['incomplete'])
        data['diagnostics'].append(self.diagnostic(code='COMPILER_FAILURE', block=None))
        self.assertIn('unexpected failure', present_report(data)['incomplete'])

    def test_real_clean_and_warning_uploads_preserve_module_workflow(self):
        self.fixture.panel()
        self.fixture.doc.save(self.fixture.path)
        with patch.object(self.app, 'BUILD_DIR', self.root / 'builds'):
            client = self.app.app.test_client()
            for warning in (False, True):
                payload = io.BytesIO()
                with zipfile.ZipFile(payload, 'w') as archive:
                    archive.write(self.fixture.path, 'source.docx')
                    archive.writestr('assets/placeholder.txt', '')
                    if warning:
                        archive.writestr('assets/duplicate.svg', '<svg/>')
                        archive.writestr('assets/duplicate.webp', 'unused')
                response = client.post('/build', data={'zip_file': (io.BytesIO(payload.getvalue()), 'source.zip')})
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertEqual(html.count('Module built successfully'), 1)
                self.assertIn('Preview Module', html)
                self.assertIn('Download ZIP', html)
                self.assertIn('Module 123', html)
                self.assertNotIn('Preview Diagnostic Copy', html)  # Clean copy and unlocated warning.
                self.assertEqual(len(Page(html).cards), int(warning))
                if warning:
                    self.assertIn('1 warning', html)

    def test_real_flask_combined_errors_are_ordered_and_downloadable(self):
        self.fixture.panel(('Intro', '1. First', '2. Second', '3. Third', '[button] One\n[button] Two'), 'engage 1')
        for reference in ('Doc AAA', 'Doc BBB', 'Floood', '.'):
            self.fixture.panel().cell(2, 1).text = reference
        self.fixture.quiz()
        self.fixture.doc.tables[-1].cell(0, 1).text = 'Explanation retained'
        self.fixture.doc.save(self.fixture.path)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as package:
            package.write(self.fixture.path, 'source.docx')
            package.writestr('assets/placeholder.txt', '')
        with patch.object(self.app, 'BUILD_DIR', self.root / 'builds'):
            client = self.app.app.test_client()
            response = client.post('/build', data={'zip_file': (io.BytesIO(archive.getvalue()), 'source.zip')})
            self.assertEqual(response.status_code, 200)
            html = response.get_data(as_text=True)
            self.assertEqual(len(Page(html).cards), 6)
            self.assertIn('6 blocking errors', html)
            self.assertLess(html.index('Engage 1 button mismatch'), html.index('Unresolved image reference'))
            self.assertIn('Missing correct answer', html)
            build = next(p for p in (self.root / 'builds').iterdir() if p.name != '.storage')
            report = client.get('/diagnostics/' + build.name)
            self.assertEqual(report.status_code, 200)
            self.assertIn(b'Complete structured diagnostics', report.data)
            self.assertEqual(client.get('/diagnostics/missing').status_code, 404)
            self.assertFalse((build / 'module_output.zip').exists())


if __name__ == '__main__':
    unittest.main()
