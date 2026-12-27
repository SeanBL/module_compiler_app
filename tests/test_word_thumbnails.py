"""MC3.2: original bytes and physical occurrences, without asset substitution."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, PropertyMock
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from lxml import etree
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'healthmap_module_compiler/src'))
from module_compiler.stage1.structural_extractor import extract_raw_slides
from module_compiler.stage2.normalize import normalize_slides
from module_compiler.runtime_builder import build_module
from module_compiler.models.provenance import WordSourceIndex
from module_compiler import word_thumbnails as thumbnails
import test_build_isolation as isolation


class WordThumbnailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'source.docx'
        self.png = self.root / 'original.png'
        Image.new('RGB', (7, 5), 'blue').save(self.png)
        self.doc = Document()
        self.doc.add_paragraph('Module title: Thumbnails')
        self.doc.add_paragraph('Module id: 123')
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def panel(self, kind='panel', values=('Body',)):
        table = self.doc.add_table(rows=2 + len(values), cols=3)
        table.cell(0, 0).text = 'Header: Example'
        for c, text in zip(table.rows[1].cells, ('English', 'Image', 'Notes')):
            c.text = text
        for row, value in zip(table.rows[2:], values):
            lines = value.split('\n')
            row.cells[0].text = lines[0]
            for line in lines[1:]:
                row.cells[0].add_paragraph(line)
            row.cells[2].text = 'Slide type = ' + kind
        return table

    def picture(self, cell, reference=None, new_paragraph=False):
        p = cell.add_paragraph() if new_paragraph else cell.paragraphs[0]
        shape = p.add_run().add_picture(str(self.png))
        if reference is not None:
            p.add_run(reference)
        return shape

    def extract(self):
        self.doc.save(self.path)
        before = self.path.read_bytes()
        result = extract_raw_slides(self.path, auto_word_formatting=True)
        self.assertEqual(before, self.path.read_bytes())
        return result, result['source_index'].thumbnails.data()

    def test_panel_correct_and_misspelled_reference_are_only_observed(self):
        for reference in ('picture.png', 'picutre.png'):
            with self.subTest(reference=reference):
                cell = self.panel().cell(2, 1)
                self.picture(cell, reference)
                result, data = self.extract()
                occurrence = data['occurrences'][-1]
                self.assertEqual(occurrence['origin']['paragraph'], 0)
                self.assertEqual(occurrence['origin']['column'], 1)
                self.assertEqual(occurrence['status'], 'embedded')
                media = data['media'][occurrence['media_id']]
                self.assertEqual(media['dimensions'], [7, 5])
                self.assertEqual(media['format'], 'PNG')
                self.assertEqual(occurrence['content_type'], 'image/png')
                self.assertEqual(result['slides'][-1].image, reference)
                association = data['image_cells'][-1]['associations'][0]
                self.assertEqual(association['state'], 'same_paragraph')
                self.assertEqual(association['reference_candidates'][0]['candidate'], reference)
                self.assertEqual(result['source_index'].thumbnails._bytes[occurrence['media_id']], self.png.read_bytes())

    def test_separate_thumbnail_paragraph_single_cell_pair(self):
        cell = self.panel().cell(2, 1)
        self.picture(cell)
        cell.add_paragraph('picture')
        _, data = self.extract()
        self.assertEqual(data['image_cells'][0]['associations'][0]['state'], 'single_cell_pair')

    def test_thumbnail_only_retained_without_runtime_reference(self):
        self.picture(self.panel().cell(2, 1))
        result, data = self.extract()
        self.assertIsNone(result['slides'][0].image)
        cell = data['image_cells'][0]
        self.assertTrue(cell['missing_reference'])
        self.assertEqual(cell['associations'][0]['state'], 'missing_reference')
        self.assertEqual(cell['owners'][0]['slide_type'], 'panel')
        self.assertEqual(cell['context'], 'recognized_image_cell')

    def test_reference_only_is_retained(self):
        self.panel().cell(2, 1).text = 'picture'
        _, data = self.extract()
        self.assertEqual(data['occurrences'], [])
        self.assertFalse(data['image_cells'][0]['missing_reference'])
        self.assertEqual(data['image_cells'][0]['occurrence_ids'], [])

    def test_multiple_images_distinct_paragraphs_and_uncertain_same_paragraph(self):
        cell = self.panel().cell(2, 1)
        self.picture(cell, 'first.png')
        self.picture(cell, 'second.png', new_paragraph=True)
        _, data = self.extract()
        associations = data['image_cells'][0]['associations']
        self.assertEqual([a['state'] for a in associations], ['same_paragraph', 'same_paragraph'])
        self.assertEqual([a['reference_candidates'][0]['candidate'] for a in associations], ['first.png', 'second.png'])
        self.picture(cell)
        _, data = self.extract()
        self.assertEqual(data['image_cells'][0]['associations'][0]['state'], 'uncertain')

    def test_multiple_text_candidates_do_not_assume_nearest(self):
        cell = self.panel().cell(2, 1)
        self.picture(cell)
        cell.add_paragraph('first.png')
        cell.add_paragraph('second.png')
        _, data = self.extract()
        association = data['image_cells'][0]['associations'][0]
        self.assertEqual(association['state'], 'uncertain')
        self.assertEqual(len(association['reference_candidates']), 2)

    def test_repeated_media_merged_aliases_and_original_locations(self):
        table = self.panel(values=('First', 'Second', 'Third'))
        cell = table.cell(2, 1).merge(table.cell(3, 1))
        self.picture(cell, 'picture')
        self.picture(table.cell(4, 1), 'picture')
        result, data = self.extract()
        self.assertEqual(len(data['occurrences']), 2)
        self.assertEqual(len(data['media']), 1)
        self.assertEqual(len(data['image_cells']), 2)
        self.assertEqual([o['origin']['row'] for o in data['occurrences']], [2, 4])
        self.assertEqual(data['occurrences'][0]['origin']['row_span'], 2)
        self.assertNotEqual(data['occurrences'][0]['id'], data['occurrences'][1]['id'])
        self.assertEqual(len(result['source_index'].thumbnails._bytes), 1)

    def test_engage_rows_through_normalization_and_runtime_paths(self):
        for kind in ('engage 1', 'engage 2'):
            values = ('Intro', '1. Item' if kind == 'engage 1' else 'Layer', '[button] Reveal')
            table = self.panel(kind, values)
            self.picture(table.cell(2, 1), 'intro')
            self.picture(table.cell(3, 1), 'layer')
        result, _ = self.extract()
        runtime = build_module('123', normalize_slides(result['slides']))
        data = result['source_index'].thumbnails.data(runtime._source_map)
        filled = [c for c in data['image_cells'] if c['occurrence_ids']]
        self.assertEqual([c['owners'][0]['slide_type'] for c in filled], ['engage1'] * 2 + ['engage2'] * 2)
        self.assertTrue(all(c['semantic_assets'] for c in filled))
        self.assertTrue(any(a['path'] == ('engage1_items', '0', 'image') for c in filled for a in c['semantic_assets']))
        self.assertTrue(any(a['path'] == ('engage2_layers', '0', '0', 'image') for c in filled for a in c['semantic_assets']))
        self.assertNotIn('thumbnails', runtime.model_dump_json())

    def test_missing_reference_has_content_context_after_reindex(self):
        self.panel(values=('',))
        table = self.panel('engage 2', ('Intro', 'Layer', '[button] Reveal'))
        self.picture(table.cell(3, 1))
        result, _ = self.extract()
        runtime = build_module('123', normalize_slides(result['slides']))
        data = result['source_index'].thumbnails.data(runtime._source_map)
        cell = next(c for c in data['image_cells'] if c['occurrence_ids'])
        self.assertEqual(cell['owners'][0]['source_slide_id'], result['slides'][1].provenance.source_slide_id)
        self.assertTrue(any(c['path'] == ('engage2_layers', '0', '0') for c in cell['semantic_content']))
        self.assertEqual(cell['origin']['table'], 1)
        self.assertEqual(cell['semantic_assets'], [])

    def test_external_and_missing_relationships_do_not_fetch(self):
        cell = self.panel().cell(2, 1)
        self.picture(cell)
        blip = next(cell._tc.iter(qn('a:blip')))
        blip.attrib.pop(qn('r:embed'))
        blip.set(qn('r:link'), self.doc.part.relate_to('https://invalid.example/image.png', RT.IMAGE, is_external=True))
        self.picture(cell, new_paragraph=True)
        list(cell._tc.iter(qn('a:blip')))[1].set(qn('r:embed'), 'rIdMissing')
        _, data = self.extract()
        self.assertEqual([o['status'] for o in data['occurrences']], ['external', 'missing_relationship'])
        self.assertEqual(data['media'], {})

    def test_cached_external_picture_is_one_occurrence_with_both_relationships(self):
        cell = self.panel().cell(2, 1)
        self.picture(cell, 'picture')
        blip = next(cell._tc.iter(qn('a:blip')))
        blip.set(qn('r:link'), self.doc.part.relate_to('https://invalid.example/image.png', RT.IMAGE, is_external=True))
        _, data = self.extract()
        occurrence, = data['occurrences']
        self.assertEqual(occurrence['status'], 'embedded')
        self.assertEqual([r['status'] for r in occurrence['relationships']], ['embedded', 'external'])
        self.assertEqual(data['image_cells'][0]['associations'][0]['state'], 'same_paragraph')

    def test_vml_and_unknown_vector_bytes_are_preserved(self):
        cell = self.panel().cell(2, 1)
        self.picture(cell, 'vector')
        blip = next(cell._tc.iter(qn('a:blip')))
        rid = blip.get(qn('r:embed'))
        part = self.doc.part.rels[rid].target_part
        part._blob = b'opaque vector data'
        part._content_type = 'image/x-emf'
        blip.getparent().remove(blip)
        pict = OxmlElement('w:pict')
        shape = etree.SubElement(pict, '{urn:schemas-microsoft-com:vml}shape', style='rotation:20')
        etree.SubElement(shape, thumbnails.VML_IMAGE, {qn('r:id'): rid, 'cropleft': '100f'})
        cell.paragraphs[0].add_run()._r.append(pict)
        _, data = self.extract()
        occurrence, = data['occurrences']
        self.assertEqual(occurrence['structure'], thumbnails.VML_IMAGE)
        self.assertEqual(occurrence['content_type'], 'image/x-emf')
        self.assertEqual(next(iter(data['media'].values()))['inspection'], 'unsupported_format')
        self.assertTrue(occurrence['presentation'])
        self.assertEqual(occurrence['drawing_attributes']['cropleft'], '100f')

    def test_header_formats_without_pixel_loading(self):
        for format, expected in [('JPEG', 'JPEG'), ('GIF', 'GIF'), ('BMP', 'BMP'),
                                 ('TIFF', 'TIFF'), ('WEBP', 'WEBP')]:
            with self.subTest(format=format):
                stream = io.BytesIO()
                Image.new('RGB', (9, 6)).save(stream, format=format)
                doc = Document()
                # Word's authoring library doesn't insert WebP, but existing
                # relationships can carry it, as with legacy vector media.
                doc.add_paragraph().add_run().add_picture(str(self.png))
                rid = next(doc.element.body.iter(qn('a:blip'))).get(qn('r:embed'))
                part = doc.part.rels[rid].target_part
                part._blob = stream.getvalue()
                part._content_type = Image.MIME[format]
                with patch.object(Image.Image, 'load', side_effect=AssertionError('pixel load')):
                    media, = WordSourceIndex(doc).thumbnails.data()['media'].values()
                self.assertEqual(media['dimensions'], [9, 6])
                self.assertEqual(media['format'], expected)

    def test_anchored_svg_relationship_is_preserved_as_unsupported_bytes(self):
        self.picture(self.panel().cell(2, 1), 'picture')
        inline = next(self.doc.element.body.iter(qn('wp:inline')))
        inline.tag = qn('wp:anchor')
        blip = next(inline.iter(qn('a:blip')))
        blip.tag = thumbnails.SVG_BLIP
        part = self.doc.part.rels[blip.get(qn('r:embed'))].target_part
        part._content_type = 'image/svg+xml'
        part._blob = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
        _, data = self.extract()
        occurrence, = data['occurrences']
        self.assertEqual(occurrence['structure'], thumbnails.SVG_BLIP)
        self.assertEqual(next(iter(data['media'].values()))['inspection'], 'unsupported_format')

    def test_unavailable_blob_and_wrong_relationship_type(self):
        cell = self.panel().cell(2, 1)
        self.picture(cell)
        rid = next(cell._tc.iter(qn('a:blip'))).get(qn('r:embed'))
        part = self.doc.part.rels[rid].target_part
        with patch.object(type(part), 'blob', new_callable=PropertyMock, side_effect=OSError('unavailable')):
            occurrence, = WordSourceIndex(self.doc).thumbnails.data()['occurrences']
        self.assertEqual(occurrence['status'], 'unavailable')
        self.assertEqual(occurrence['content_type'], 'image/png')
        self.doc.part.rels[rid]._reltype = RT.HYPERLINK
        occurrence, = WordSourceIndex(self.doc).thumbnails.data()['occurrences']
        self.assertEqual(occurrence['status'], 'unsupported_relationship')

    def test_decision_context_and_decorative_body_occurrences(self):
        self.doc.add_paragraph().add_run().add_picture(str(self.png))
        self.picture(self.panel('decision', ('Body\n[button] Yes\n[button] No',)).cell(2, 1), 'picture')
        _, data = self.extract()
        self.assertEqual(len(data['occurrences']), 2)
        self.assertIsNone(data['occurrences'][0]['origin']['cell_id'])
        self.assertEqual(data['image_cells'][0]['owners'][0]['slide_type'], 'decision')
        self.assertEqual(len(data['image_cells'][0]['occurrence_ids']), 1)

    def test_horizontal_merge_has_one_physical_occurrence(self):
        table = self.panel()
        cell = table.cell(2, 1).merge(table.cell(2, 2))
        self.picture(cell, 'picture')
        _, data = self.extract()
        occurrence, = data['occurrences']
        self.assertEqual(occurrence['origin']['column_span'], 2)
        self.assertEqual(len(data['image_cells']), 1)

    def test_media_and_occurrence_budgets_and_bomb_header(self):
        self.picture(self.panel().cell(2, 1))
        with patch.object(thumbnails, 'MAX_TOTAL_BYTES', 1):
            occurrence, = WordSourceIndex(self.doc).thumbnails.data()['occurrences']
            self.assertEqual(occurrence['status'], 'size_limit')
        self.picture(self.panel().cell(2, 1))
        with patch.object(thumbnails, 'MAX_OCCURRENCES', 1):
            data = WordSourceIndex(self.doc).thumbnails.data()
            self.assertEqual(len(data['occurrences']), 1)
            self.assertTrue(data['issues'])
        with patch.object(Image, 'open', side_effect=Image.DecompressionBombError('too large')):
            media, = WordSourceIndex(self.doc).thumbnails.data()['media'].values()
            self.assertIsNone(media['dimensions'])
            self.assertEqual(media['inspection'], 'unavailable')

    def test_bad_empty_and_oversized_data_are_nonblocking(self):
        for blob, expected in ((b'bad png', 'embedded'), (b'', 'empty_media')):
            with self.subTest(expected=expected):
                cell = self.panel().cell(2, 1)
                self.picture(cell, 'picture')
                rid = next(cell._tc.iter(qn('a:blip'))).get(qn('r:embed'))
                self.doc.part.rels[rid].target_part._blob = blob
                data = WordSourceIndex(self.doc).thumbnails.data()
                self.assertEqual(data['occurrences'][-1]['status'], expected)
                if blob:
                    self.assertEqual(next(iter(data['media'].values()))['inspection'], 'unavailable')
        with patch.object(thumbnails, 'MAX_MEDIA_BYTES', 1):
            self.picture(self.panel().cell(2, 1))
            data = WordSourceIndex(self.doc).thumbnails.data()
            self.assertEqual(data['occurrences'][-1]['status'], 'size_limit')

    def test_crop_rotation_and_original_document_media_are_unchanged(self):
        shape = self.picture(self.panel().cell(2, 1), 'picture')
        shape._inline.graphic.graphicData.pic.spPr.xfrm.set('rot', '120000')
        fill = shape._inline.graphic.graphicData.pic.blipFill
        crop = OxmlElement('a:srcRect')
        crop.set('l', '10000')
        fill.append(crop)
        result, data = self.extract()
        self.assertTrue(any(p['attributes'].get('rot') == '120000' for p in data['occurrences'][0]['presentation']))
        self.assertTrue(any(p['attributes'].get('l') == '10000' for p in data['occurrences'][0]['presentation']))
        with zipfile.ZipFile(self.path) as archive:
            media = archive.read('word/media/image1.png')
        self.assertEqual(media, self.png.read_bytes())
        self.assertEqual(next(iter(result['source_index'].thumbnails._bytes.values())), media)

    def fixture(self):
        fixture = isolation.BuildIsolationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def add_fixture_thumbnail(self, fixture, reference=None):
        doc = Document(fixture.docx)
        cell = doc.tables[0].cell(2, 1)
        if reference is not None:
            cell.text = reference
        cell.add_paragraph().add_run().add_picture(str(self.png))
        doc.save(fixture.docx)

    def test_build_owned_private_artifacts_and_identical_successful_package(self):
        fixture = self.fixture()
        plain = fixture.run_build('plain')
        self.add_fixture_thumbnail(fixture)
        original = fixture.docx.read_bytes()
        one = fixture.run_build('one')
        two = fixture.run_build('two')
        self.assertEqual(fixture.contents(plain['output_dir']), fixture.contents(one['output_dir']))
        self.assertEqual(fixture.contents(one['output_dir']), fixture.contents(two['output_dir']))
        self.assertEqual(original, fixture.docx.read_bytes())
        for name, result in [('one', one), ('two', two)]:
            data = json.loads((fixture.builds / name / 'source_map.json').read_text(encoding='utf-8'))['thumbnails']
            item, = data['media'].values()
            self.assertEqual((fixture.builds / name / item['artifact']).read_bytes(), self.png.read_bytes())
            self.assertEqual(len(list((fixture.builds / name / 'work/thumbnails').iterdir())), 1)
            with zipfile.ZipFile(result['zip_path']) as archive:
                self.assertFalse(any('thumbnail' in p or p.endswith('.bin') or 'source_map' in p for p in archive.namelist()))

    def test_failure_preserves_thumbnail_and_primary_asset_error(self):
        fixture = self.fixture()
        self.add_fixture_thumbnail(fixture, 'picutre')
        with self.assertRaisesRegex(RuntimeError, 'Missing assets'):
            fixture.run_build('bad')
        data = json.loads((fixture.builds / 'bad/source_map.json').read_text(encoding='utf-8'))['thumbnails']
        item, = data['media'].values()
        self.assertEqual((fixture.builds / 'bad' / item['artifact']).read_bytes(), self.png.read_bytes())
        self.assertEqual(data['image_cells'][0]['references'][0]['candidate'], 'picutre')

    def test_overlapping_builds_own_their_thumbnail_files(self):
        fixture = self.fixture()
        self.add_fixture_thumbnail(fixture)
        barrier = threading.Barrier(2)
        package = isolation.compiler.package_runtime
        def overlap(*args, **kwargs):
            barrier.wait(timeout=15)
            return package(*args, **kwargs)
        with patch.object(isolation.compiler, 'package_runtime', side_effect=overlap):
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(fixture.run_build, ('one', 'two')))
        artifacts = []
        for name in ('one', 'two'):
            data = json.loads((fixture.builds / name / 'source_map.json').read_text(encoding='utf-8'))['thumbnails']
            media, = data['media'].values()
            artifact = fixture.builds / name / media['artifact']
            self.assertEqual(artifact.read_bytes(), self.png.read_bytes())
            artifacts.append(artifact.resolve())
        self.assertNotEqual(*artifacts)

    def test_recoverable_structure_failure_keeps_all_thumbnail_contexts(self):
        fixture = self.fixture()
        doc = Document(fixture.docx)
        doc.tables[0].cell(2, 2).text = 'Slide type = engage 1'
        doc.tables[0].cell(2, 1).add_paragraph().add_run().add_picture(str(self.png))
        doc.save(fixture.docx)
        with self.assertRaisesRegex(RuntimeError, 'no buttons'):
            fixture.run_build('bad')
        data = json.loads((fixture.builds / 'bad/source_map.json').read_text(encoding='utf-8'))['thumbnails']
        self.assertEqual(data['image_cells'][0]['owners'][0]['slide_type'], 'engage1')
        self.assertEqual(len(data['media']), 1)

    def test_thumbnail_persistence_failure_does_not_hide_primary_error(self):
        fixture = self.fixture()
        self.add_fixture_thumbnail(fixture, 'missing')
        with patch.object(thumbnails.WordThumbnails, 'persist', side_effect=OSError('thumbnail failure')):
            with self.assertRaisesRegex(RuntimeError, 'Missing assets'):
                fixture.run_build('bad')
        self.assertIn('thumbnail persistence', (fixture.builds / 'bad/failure.log').read_text(encoding='utf-8'))

    def test_metadata_failure_keeps_original_occurrence_inventory(self):
        self.picture(self.panel().cell(2, 1))
        self.doc.paragraphs[0].text = ''
        self.doc.save(self.path)
        with self.assertRaisesRegex(ValueError, 'Module title') as caught:
            extract_raw_slides(self.path)
        data = caught.exception.source_index.thumbnails.data()
        self.assertEqual(len(data['occurrences']), 1)
        self.assertEqual(data['image_cells'], [])  # Recognition never ran; no invented owner.


if __name__ == '__main__':
    unittest.main()
