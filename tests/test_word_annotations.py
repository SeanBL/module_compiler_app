from dataclasses import replace
import importlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zipfile
from concurrent.futures import ThreadPoolExecutor
import threading

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
from lxml import etree
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'healthmap_module_compiler/src'))
from module_compiler.models.provenance import Provenance, WordSourceIndex
from module_compiler.diagnostics import Diagnostic, CompilationBlocked
from module_compiler.utils.annotate_doc import generate_annotated_doc, range_runs, AUTHOR
import test_source_provenance as sources
import test_build_isolation as isolation


class WordAnnotationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = sources.SourceProvenanceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = Path(self.fixture.temp.name)
        self.output = self.root / 'diagnostic.docx'

    def diagnostic(self, origins, code='ASSET_NOT_FOUND', severity='error'):
        return Diagnostic(code, severity, 'source document', 'validation', 'Problem <text>',
                          'Check the referenced content.', Provenance(tuple(origins)))

    def generate(self, diagnostics, **kwargs):
        self.fixture.doc.save(self.fixture.path)
        original = self.fixture.path.read_bytes()
        result = generate_annotated_doc(self.fixture.path, self.output, diagnostics=diagnostics, **kwargs)
        self.assertEqual(original, self.fixture.path.read_bytes())
        return result

    @staticmethod
    def anchors(doc):
        return [node.getparent() for node in doc.element.body.iter(qn('w:commentRangeStart'))]

    def test_multiple_unnumbered_repeated_headers_anchor_to_actual_cells(self):
        self.fixture.panel().cell(2, 1).text = 'first.png'
        self.fixture.panel().cell(2, 1).text = 'second.png'
        slides = self.fixture.extract()['slides']
        origins = [next(o for o in s.provenance.origins if o.field == 'image' and o.text) for s in slides]
        result = self.generate([self.diagnostic([origin]) for origin in origins])
        doc = Document(self.output)
        self.assertEqual(result.comments, 2)
        self.assertEqual([p.text for p in self.anchors(doc)], ['first.png', 'second.png'])
        self.assertTrue(all(c.author == AUTHOR and 'ASSET_NOT_FOUND' in c.text for c in doc.comments))
        self.assertTrue(all('[SLIDE_' not in c.text for t in doc.tables for r in t.rows for c in r.cells))

    def test_exact_range_preserves_images_styles_and_author_comments(self):
        paragraph = self.fixture.doc.add_paragraph()
        run = paragraph.add_run('before TARGET after')
        run.bold = True
        run.italic = True
        self.fixture.doc.add_comment(run, 'Existing author comment', author='Author')
        image = self.root / 'embedded.png'
        Image.new('RGB', (4, 4), 'blue').save(image)
        paragraph.add_run().add_picture(str(image))
        index = WordSourceIndex(self.fixture.doc)
        origin = replace(index.paragraphs[paragraph._p], text_range=(7, 13))
        self.generate([self.diagnostic([origin])])
        doc = Document(self.output)
        p = doc.paragraphs[-1]
        self.assertEqual(p.text, paragraph.text)
        highlighted = [r for r in p.runs if r.font.highlight_color == WD_COLOR_INDEX.PINK]
        self.assertEqual(''.join(r.text for r in highlighted), 'TARGET')
        self.assertTrue(all(r.bold and r.italic for r in highlighted))
        self.assertEqual([c.text for c in doc.comments if c.author == 'Author'], ['Existing author comment'])
        self.assertEqual(len(doc.inline_shapes), 1)
        with zipfile.ZipFile(self.fixture.path) as original, zipfile.ZipFile(self.output) as annotated:
            for name in original.namelist():
                if name.startswith('word/media/') or name == 'word/styles.xml':
                    self.assertEqual(original.read(name), annotated.read(name))

    @staticmethod
    def original_events(paragraph, author_id):
        """Original text/non-text ordering, omitting only new compiler anchors/rPr."""
        result = []
        for child in paragraph._p:
            if child.tag in (qn('w:commentRangeStart'), qn('w:commentRangeEnd')):
                if child.get(qn('w:id')) == str(author_id):
                    result.append((child.tag, str(author_id)))
            elif child.tag == qn('w:r'):
                for item in child:
                    if item.tag == qn('w:rPr'):
                        continue
                    if item.tag == qn('w:commentReference') and item.get(qn('w:id')) != str(author_id):
                        continue
                    result.append((item.tag, etree.tostring(item)))
        return result

    def assert_nontext_preserved(self, author_id, image_count, select=None):
        original, annotated = Document(self.fixture.path), Document(self.output)
        select = select or (lambda doc: doc.paragraphs[-1])
        self.assertEqual(select(original).text, select(annotated).text)
        self.assertEqual(len(annotated.inline_shapes), image_count)
        self.assertEqual(self.original_events(select(original), author_id),
                         self.original_events(select(annotated), author_id))
        for tag in ('w:commentRangeStart', 'w:commentRangeEnd', 'w:commentReference'):
            self.assertEqual(sum(node.get(qn('w:id')) == str(author_id)
                                 for node in annotated.element.body.iter(qn(tag))), 1)
        self.assertEqual([c.text for c in annotated.comments if c.comment_id == author_id], ['Keep author reference'])
        compiler_comments = [c for c in annotated.comments if c.author == AUTHOR]
        self.assertEqual(len(compiler_comments), 1)
        self.assertNotEqual(compiler_comments[0].comment_id, author_id)
        self.assertTrue(any(node.get(qn('w:id')) == str(compiler_comments[0].comment_id)
                            for node in annotated.element.body.iter(qn('w:commentReference'))))
        image_rels = lambda doc: {key: rel.target_ref for key, rel in doc.part.rels.items()
                                  if rel.reltype.endswith('/image')}
        self.assertEqual(image_rels(original), image_rels(annotated))
        with zipfile.ZipFile(self.fixture.path) as source, zipfile.ZipFile(self.output) as output:
            media = [n for n in source.namelist() if n.startswith('word/media/')]
            self.assertTrue(media)
            for name in media:
                self.assertEqual(source.read(name), output.read(name))

    def preservation_image(self):
        image = self.root / 'inline.png'
        Image.new('RGB', (4, 4), 'green').save(image)
        return image

    def test_zero_text_image_and_author_reference_inside_selected_range(self):
        p = self.fixture.doc.add_paragraph()
        before = p.add_run('before ')
        author = self.fixture.doc.add_comment(before, 'Keep author reference', author='Author')
        p.add_run().add_picture(str(self.preservation_image()))
        p.add_run()._r.append(OxmlElement('w:lastRenderedPageBreak'))
        p.add_run('after')
        origin = replace(WordSourceIndex(self.fixture.doc).paragraphs[p._p], text_range=(0, len(p.text)))
        self.generate([self.diagnostic([origin])])
        self.assert_nontext_preserved(author.comment_id, 1)
        self.assertEqual(''.join(r.text for r in Document(self.output).paragraphs[-1].runs
                                 if r.font.highlight_color == WD_COLOR_INDEX.PINK), 'before after')

    def test_nontext_runs_at_both_range_boundaries_remain_ordered(self):
        p = self.fixture.doc.add_paragraph()
        p.add_run('before ')
        p.add_run().add_picture(str(self.preservation_image()))
        target = p.add_run('TARGET')
        author = self.fixture.doc.add_comment(target, 'Keep author reference', author='Author')
        p.add_run().add_picture(str(self.preservation_image()))
        p.add_run(' after')
        origin = replace(WordSourceIndex(self.fixture.doc).paragraphs[p._p], text_range=(7, 13))
        self.generate([self.diagnostic([origin])])
        self.assert_nontext_preserved(author.comment_id, 2)
        self.assertEqual(''.join(r.text for r in Document(self.output).paragraphs[-1].runs
                                 if r.font.highlight_color == WD_COLOR_INDEX.PINK), 'TARGET')

    def test_mixed_content_rejects_plan_before_any_run_is_changed(self):
        p = self.fixture.doc.add_paragraph()
        p.add_run('prefix ')
        mixed = p.add_run('MIDDLE suffix')
        mixed.add_picture(str(self.preservation_image()))
        author = self.fixture.doc.add_comment(mixed, 'Keep author reference', author='Author')
        original_xml = etree.tostring(p._p)
        self.assertIsNone(range_runs(p, 2, len(p.text)-2))
        self.assertEqual(original_xml, etree.tostring(p._p))
        origin = replace(WordSourceIndex(self.fixture.doc).paragraphs[p._p], text_range=(2, len(p.text)-2))
        self.generate([self.diagnostic([origin])])
        self.assert_nontext_preserved(author.comment_id, 1)
        self.assertTrue(all(r.font.highlight_color is None for r in Document(self.output).paragraphs[-1].runs))
        self.assertIn('containing paragraph', next(c.text for c in Document(self.output).comments if c.author == AUTHOR))

    def test_fully_selected_mixed_run_falls_back_without_rewriting_xml(self):
        p = self.fixture.doc.add_paragraph()
        mixed = p.add_run('Text with image')
        mixed.add_picture(str(self.preservation_image()))
        author = self.fixture.doc.add_comment(mixed, 'Keep author reference', author='Author')
        original_xml = etree.tostring(p._p)
        self.assertIsNone(range_runs(p, 0, len(p.text)))
        self.assertEqual(original_xml, etree.tostring(p._p))
        origin = replace(WordSourceIndex(self.fixture.doc).paragraphs[p._p], text_range=(0, len(p.text)))
        self.generate([self.diagnostic([origin])])
        self.assert_nontext_preserved(author.comment_id, 1)

    def test_failed_build_preserves_snapshot_and_embedded_image_cell(self):
        table = self.fixture.panel()
        p = table.cell(2, 1).paragraphs[0]
        before = p.add_run('before ')
        author = self.fixture.doc.add_comment(before, 'Keep author reference', author='Author')
        p.add_run().add_picture(str(self.preservation_image()))
        p.add_run('after')
        self.fixture.doc.save(self.fixture.path)
        original = self.fixture.path.read_bytes()
        bridge = importlib.import_module('compiler_bridge')
        with self.assertRaises(CompilationBlocked):
            bridge.run_compiler_pipeline(self.fixture.path, self.root / 'builds', build_id='embedded')
        build = self.root / 'builds/embedded'
        self.assertEqual(self.fixture.path.read_bytes(), original)
        self.assertEqual((build / 'work/input/source.docx').read_bytes(), original)
        self.output = next(build.glob('*_ANNOTATED.docx'))
        self.assert_nontext_preserved(author.comment_id, 1, lambda doc: doc.tables[0].cell(2, 1).paragraphs[0])

    def test_missing_content_uses_preceding_slide_and_no_precise_highlight(self):
        self.fixture.panel(('Intro',), 'engage 1')
        self.fixture.panel()
        bridge = importlib.import_module('compiler_bridge')
        self.fixture.doc.save(self.fixture.path)
        original = self.fixture.path.read_bytes()
        with self.assertRaises(CompilationBlocked):
            bridge.run_compiler_pipeline(self.fixture.path, self.root / 'builds', build_id='bad')
        build = self.root / 'builds/bad'
        doc = Document(next(build.glob('*_ANNOTATED.docx')))
        anchor, = self.anchors(doc)
        self.assertEqual(anchor.text, 'Header: Repeated')
        self.assertIs(anchor.getparent().getparent().getparent(), doc.tables[0]._tbl)
        self.assertTrue(all(r.font.highlight_color is None for t in doc.tables for row in t.rows
                            for cell in row.cells for p in cell.paragraphs for r in p.runs))
        self.assertEqual(original, self.fixture.path.read_bytes())
        self.assertEqual(original, (build / 'work/input/source.docx').read_bytes())
        self.assertIn('containing slide/section', list(doc.comments)[0].text)

    def test_merged_cell_aliases_deduplicate_and_warning_color(self):
        table = self.fixture.panel(('Alpha', 'Beta'))
        table.cell(2, 0).merge(table.cell(3, 1))
        index = WordSourceIndex(self.fixture.doc)
        origin = index.paragraphs[table.cell(2, 0).paragraphs[0]._p]
        self.generate([self.diagnostic([origin, origin], severity='warning')])
        doc = Document(self.output)
        self.assertEqual(len(doc.comments), 1)
        self.assertEqual(doc.tables[0].cell(2, 0)._tc, doc.tables[0].cell(3, 1)._tc)
        self.assertEqual(doc.tables[0].cell(2, 0).paragraphs[0].runs[0].font.highlight_color, WD_COLOR_INDEX.YELLOW)

    def test_quiz_and_engage_context_targets_original_paragraphs(self):
        self.fixture.panel(('Intro', '1. Item', '[button] One'), 'engage 1')
        self.fixture.panel(('Intro', 'Layer', '[button] Reveal'), 'engage 2')
        self.fixture.quiz()
        slides = self.fixture.extract()['slides']
        origins = [slides[0].engage1_items[0].body[0].provenance.origins[0],
                   slides[1].engage2_layers[0][0].provenance.origins[0],
                   slides[2].quiz_questions[0].options[0].provenance.origins[0]]
        self.generate([self.diagnostic([o]) for o in origins])
        doc = Document(self.output)
        self.assertEqual([p.text for p in self.anchors(doc)], ['1. Item', 'Layer', 'Question?\nA. Yes\nB. No'])

    def test_cell_fallback_and_unlocatable_internal_error(self):
        table = self.fixture.panel()
        index = WordSourceIndex(self.fixture.doc)
        cell_origin = index.cells[table.cell(2, 0)._tc]
        internal = Diagnostic('COMPILER_FAILURE', 'error', 'internal compiler failure', 'runtime',
                              'Developer investigation needed.')
        result = self.generate([self.diagnostic([cell_origin]), internal])
        self.assertEqual((result.comments, result.unlocated), (1, 1))
        self.assertIn('containing cell', list(Document(self.output).comments)[0].text)
        self.output.unlink()
        result = self.generate([internal], require_annotations=True)
        self.assertEqual(result.status, 'no_verified_locations')
        self.assertFalse(self.output.exists())

    def test_mismatched_provenance_never_matches_by_header_title(self):
        self.fixture.panel()
        slide, = self.fixture.extract()['slides']
        origin = replace(slide.provenance.origins[0], text='Different header')
        result = self.generate([self.diagnostic([origin])], require_annotations=True)
        self.assertEqual(result.status, 'no_verified_locations')
        self.assertFalse(self.output.exists())

    def test_original_cannot_be_used_as_annotation_output(self):
        self.fixture.doc.save(self.fixture.path)
        original = self.fixture.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'separate'):
            generate_annotated_doc(self.fixture.path, self.fixture.path)
        self.assertEqual(original, self.fixture.path.read_bytes())

    def test_empty_paragraph_falls_back_within_verified_cell(self):
        table = self.fixture.panel()
        blank = table.cell(2, 0).add_paragraph()
        origin = WordSourceIndex(self.fixture.doc).paragraphs[blank._p]
        result = self.generate([self.diagnostic([origin])])
        self.assertEqual(result.comments, 1)
        doc = Document(self.output)
        self.assertEqual(self.anchors(doc)[0].text, 'Body')
        self.assertIn('containing cell', list(doc.comments)[0].text)

    def test_failed_annotation_keeps_primary_report_and_no_corrupt_artifact(self):
        bridge = importlib.import_module('compiler_bridge')
        self.fixture.panel(('Intro',), 'engage 1')
        self.fixture.doc.save(self.fixture.path)
        with patch('module_compiler.utils.annotate_doc.Document', side_effect=OSError('cannot annotate')):
            with self.assertRaises(CompilationBlocked):
                bridge.run_compiler_pipeline(self.fixture.path, self.root / 'builds', build_id='bad')
        build = self.root / 'builds/bad'
        data = json.loads((build / 'diagnostics.json').read_text(encoding='utf-8'))
        self.assertEqual(data['annotation']['status'], 'unavailable')
        self.assertEqual(data['diagnostics'][0]['code'], 'SLIDE_STRUCTURE')
        self.assertEqual(list(build.glob('*_ANNOTATED.docx')), [])
        with patch('module_compiler.utils.annotate_doc.Document') as factory:
            factory.return_value.save.side_effect = OSError('save failed')
            with self.assertRaises(OSError):
                self.generate([])
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.root.glob('tmp*.docx')), [])

    def test_flask_annotations_are_build_owned_and_private(self):
        app = importlib.import_module('app')
        bridge = importlib.import_module('compiler_bridge')
        self.fixture.panel().cell(2, 1).text = 'first-missing'
        self.fixture.doc.save(self.fixture.path)
        first_source = self.root / 'first.docx'
        first_source.write_bytes(self.fixture.path.read_bytes())
        self.fixture.doc.tables[0].cell(2, 1).text = 'second-missing'
        self.fixture.doc.save(self.fixture.path)
        second_source = self.root / 'second.docx'
        second_source.write_bytes(self.fixture.path.read_bytes())
        barrier = threading.Barrier(2)
        def overlapping_annotation(*args, **kwargs):
            barrier.wait(timeout=15)
            return generate_annotated_doc(*args, **kwargs)
        def run(source, name):
            return bridge.run_compiler_pipeline(source, self.root / 'builds', build_id=name)
        with patch('module_compiler.compile_module.generate_annotated_doc', side_effect=overlapping_annotation):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(run, first_source, 'first'), pool.submit(run, second_source, 'second')]
                for future in futures:
                    with self.assertRaises(CompilationBlocked):
                        future.result(timeout=20)
        with patch.object(app, 'BUILD_DIR', self.root / 'builds'):
            client = app.app.test_client()
            for name in ('first', 'second'):
                response = client.get('/download-annotated/' + name)
                self.assertEqual(response.status_code, 200)
                doc = Document(io.BytesIO(response.data))
                self.assertEqual(self.anchors(doc)[0].text, name + '-missing')
                response.close()
            missing=client.get('/download-annotated/unknown')
            self.assertEqual(missing.status_code, 404)
            self.assertIn('no longer available',missing.get_data(as_text=True))
            self.assertEqual(client.get('/download-annotated/..').status_code, 404)
        fixture = isolation.BuildIsolationTests()
        fixture.setUp()
        try:
            result = fixture.run_build('successful')
            with zipfile.ZipFile(result['zip_path']) as archive:
                self.assertFalse(any(name.endswith('.docx') or 'diagnostics' in name or 'source_map' in name
                                     or name.endswith('.log') for name in archive.namelist()))
        finally:
            fixture.doCleanups()


if __name__ == '__main__':
    unittest.main()
