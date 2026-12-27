"""MC3.3A evidence and isolation tests; no automatic recovery policy."""
import contextlib
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image, ImageDraw, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'healthmap_module_compiler/src'))
from module_compiler.asset_resolution import AssetIndex
from module_compiler.compile_module import normalize_filename
from module_compiler.diagnostics import DiagnosticReport, CompilationBlocked
from module_compiler import visual_matching as vm
import test_build_isolation as isolation


def encoded(image, fmt='PNG', **kwargs):
    output = io.BytesIO()
    image.save(output, fmt, **kwargs)
    return output.getvalue()


def illustration(size=(320, 240)):
    image = Image.new('RGB', size, 'white')
    draw = ImageDraw.Draw(image)
    draw.ellipse((40, 35, 135, 155), fill=(35, 100, 175), outline='black', width=3)
    draw.rectangle((160, 60, 280, 190), fill=(200, 110, 70), outline='black', width=3)
    draw.line((10, 220, 300, 20), fill=(10, 80, 40), width=7)
    return image


class VisualMatchingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.uploaded = self.root / 'uploaded'
        self.shared = self.root / 'shared'
        self.uploaded.mkdir()
        self.shared.mkdir()
        self.image = illustration()
        self.blob = encoded(self.image)

    def candidate(self, blob=None, name='image.png', shared=False):
        path = (self.shared if shared else self.uploaded) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.blob if blob is None else blob)
        return path

    def matcher(self, shared=True):
        index = AssetIndex(self.uploaded, self.shared if shared else None, normalize_filename,
                           DiagnosticReport(self.root))
        return vm.VisualMatcher(index, self.uploaded)

    def match(self, blob=None):
        return self.matcher().match(self.blob if blob is None else blob)

    def test_identical_binary(self):
        self.candidate()
        result = self.match()
        self.assertEqual(result['visual_classification'], 'unique_exact_binary')
        self.assertEqual(result['candidates'][0]['method'], 'exact_binary')

    def test_lossless_format_and_metadata(self):
        for blob in (encoded(self.image, 'BMP'), encoded(self.image, pnginfo=self.metadata())):
            with self.subTest(size=len(blob)):
                self.candidate(blob)
                self.assertEqual(self.match()['visual_classification'], 'unique_exact_decoded_pixels')

    @staticmethod
    def metadata():
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text('Author', 'Different metadata')
        return metadata

    def test_mode_equivalence_and_hidden_transparency_are_precise(self):
        self.candidate(encoded(self.image.convert('RGBA')))
        self.assertEqual(self.match()['visual_classification'], 'unique_exact_decoded_pixels')
        a = Image.new('RGBA', (32, 24), (255, 0, 0, 0))
        b = Image.new('RGBA', (32, 24), (0, 0, 0, 0))
        self.candidate(encoded(b))
        result = self.match(encoded(a))
        self.assertNotEqual(result['visual_classification'], 'unique_exact_decoded_pixels')

    def test_orientation_is_applied_to_exact_samples(self):
        rotated = self.image.transpose(Image.Transpose.ROTATE_90)
        exif = Image.Exif()
        exif[274] = 6
        self.candidate(encoded(rotated, exif=exif))
        self.assertEqual(self.match()['visual_classification'], 'unique_exact_decoded_pixels')

    def test_resizing_and_jpeg(self):
        for blob in (encoded(self.image.resize((640, 480), Image.Resampling.LANCZOS)),
                     encoded(self.image, 'JPEG', quality=90)):
            with self.subTest(size=len(blob)):
                self.candidate(blob)
                result = self.match()
                self.assertEqual(result['visual_classification'], 'strong_perceptual_candidate', result)
                self.assertIn('max_tile_mae', result['candidates'][0]['measurements'])

    def test_unrelated_and_aspect_mismatch(self):
        self.candidate(encoded(Image.new('RGB', self.image.size, 'green')))
        self.assertEqual(self.match()['visual_classification'], 'no_reliable_match')
        self.candidate(encoded(self.image.resize((320, 120))))
        self.assertEqual(self.match()['visual_classification'], 'no_reliable_match')
        self.assertIn('aspect exceeds cutoff', self.match()['candidates'][0]['reasons'])

    def test_crops_rotations_and_mirroring_are_not_recovered(self):
        for image in (self.image.crop((30, 10, 300, 230)),
                      self.image.transpose(Image.Transpose.ROTATE_180),
                      self.image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)):
            self.candidate(encoded(image))
            self.assertNotIn(self.match()['visual_classification'],
                             {'unique_exact_binary', 'unique_exact_decoded_pixels', 'strong_perceptual_candidate'})

    def test_small_meaningful_labels_arrows_and_colors(self):
        variants = []
        for kind in ('label', 'arrow', 'color'):
            image = self.image.copy()
            draw = ImageDraw.Draw(image)
            if kind == 'label':
                draw.text((175, 95), 'DANGER 10 mg', fill='black', stroke_width=1)
            elif kind == 'arrow':
                draw.line((170, 100, 195, 115), fill='black', width=4)
                draw.polygon([(195, 115), (181, 111), (191, 102)], fill='black')
            else:
                draw.rectangle((180, 90, 200, 110), fill='red')
            variants.append((kind, image))
        for kind, image in variants:
            with self.subTest(kind=kind):
                self.candidate(encoded(image))
                self.assertNotEqual(self.match()['visual_classification'], 'strong_perceptual_candidate')

    def test_subsampled_mark_documents_a_perceptual_false_positive(self):
        # A clinically meaningful tiny dot can disappear during resizing. This
        # deliberately demonstrates why "strong" is advisory, never identity.
        image = self.image.resize((1600, 1200))
        altered = image.copy()
        ImageDraw.Draw(altered).rectangle((900, 450, 902, 452), fill='red')
        self.candidate(encoded(altered))
        original = encoded(image)
        self.assertNotEqual(original, encoded(altered))
        result = self.match(original)
        self.assertEqual(result['visual_classification'], 'strong_perceptual_candidate')

    def test_hash_collision_needs_complementary_verification(self):
        self.candidate(encoded(Image.new('RGB', (320, 240), 'red')))
        result = self.match(encoded(Image.new('RGB', (320, 240), 'blue')))
        evidence = result['candidates'][0]['measurements']
        self.assertEqual(evidence['dhash'], 0)
        self.assertEqual(evidence['ahash'], 0)
        self.assertEqual(result['visual_classification'], 'no_reliable_match')

    def test_forced_hash_collision_cannot_hide_detail(self):
        altered = self.image.copy()
        ImageDraw.Draw(altered).rectangle((150, 50, 210, 140), fill='black')
        self.candidate(encoded(altered))
        matcher = self.matcher()
        original = vm._fingerprint(self.blob)[0]
        candidate, fp, root, path = matcher.candidates[0]
        from dataclasses import replace
        matcher.candidates[0] = (candidate, replace(fp, dhash=original.dhash, ahash=original.ahash,
                                                   color=original.color), root, path)
        self.assertEqual(matcher.match(self.blob)['visual_classification'], 'weak_candidate')

    def test_duplicate_and_equivalent_files_are_competitors(self):
        self.candidate(name='first.png')
        self.candidate(name='nested/second.png', shared=True)
        self.candidate(encoded(self.image, 'BMP'), name='third.png')
        result = self.match()
        self.assertEqual(result['visual_classification'], 'multiple_competing_candidates')
        self.assertEqual(len(result['competing_candidates']), 3)
        self.assertIn(dict(source='shared', relative_path='nested/second.png'), result['competing_candidates'])
        self.assertEqual(len({c['content_id'] for c in result['candidates']}), 2)

    def test_multiple_strong_matches_and_no_filename_tiebreak(self):
        self.candidate(encoded(self.image, 'JPEG', quality=90), name='z.jpg')
        self.candidate(encoded(self.image.resize((640, 480))), name='a.png', shared=True)
        result = self.match()
        self.assertEqual(result['visual_classification'], 'multiple_competing_candidates')
        self.assertEqual(len(result['competing_candidates']), 2)

    def test_transparency_and_background_are_not_interchangeable(self):
        transparent = self.image.convert('RGBA')
        transparent.putalpha(0)
        self.candidate(encoded(transparent))
        self.assertEqual(self.match()['visual_classification'], 'no_reliable_match')
        semi = self.image.convert('RGBA')
        semi.putalpha(128)
        white = Image.new('RGBA', semi.size, 'white')
        white.alpha_composite(semi)
        self.candidate(encoded(white.convert('RGB')))
        self.assertNotEqual(self.match(encoded(semi))['visual_classification'], 'strong_perceptual_candidate')

    def test_corrupt_vector_animated_profiled_and_limits(self):
        animated = io.BytesIO()
        self.image.save(animated, 'GIF', save_all=True, append_images=[Image.new('RGB', self.image.size, 'red')])
        for blob in (b'bad PNG', b'<svg/>', animated.getvalue(),
                     encoded(self.image, icc_profile=b'unknown profile')):
            self.candidate(blob)
            result = self.match(blob)
            self.assertEqual(result['visual_classification'], 'unsupported_or_unreadable')
            self.assertEqual(result['candidates'][0]['method'], 'exact_binary')
        with patch.object(vm, 'MAX_PIXELS', 100):
            self.assertEqual(self.match()['visual_classification'], 'unsupported_or_unreadable')
        with patch.object(vm, 'MAX_MEDIA_BYTES', 10):
            with self.assertRaises(ValueError):
                self.matcher().match(self.blob)

    def test_missing_changed_and_unreadable_candidates(self):
        path = self.candidate()
        index = AssetIndex(self.uploaded, None, normalize_filename, DiagnosticReport(self.root))
        path.unlink()
        matcher = vm.VisualMatcher(index, self.uploaded)
        self.assertEqual(matcher.match(self.blob)['visual_classification'], 'no_reliable_match')
        self.assertEqual(matcher.candidates[0][0]['status'], 'unsupported_or_unreadable')
        path = self.candidate(encoded(self.image, 'JPEG', quality=90))
        matcher = self.matcher()
        matcher.cache.clear()
        path.write_bytes(b'changed')
        result = matcher.match(self.blob)
        self.assertEqual(result['visual_classification'], 'no_reliable_match')
        self.assertIn('Candidate changed since indexing', result['candidates'][0]['reasons'])
        with patch.object(Path, 'open', side_effect=PermissionError('denied')):
            self.assertEqual(self.matcher().candidates[0][0]['status'], 'unsupported_or_unreadable')

    def test_exact_candidate_disappears_after_index_and_comparison_budget(self):
        path = self.candidate()
        matcher = self.matcher()
        path.unlink()
        self.assertEqual(matcher.match(self.blob)['visual_classification'], 'no_reliable_match')
        self.candidate()
        matcher = self.matcher()
        with patch.object(vm, 'MAX_COMPARISONS', 0):
            result = matcher.match(self.blob)
            self.assertEqual(result['status'], 'evaluation_limit')
            self.assertTrue(matcher.issues)

    def test_disabled_shared_and_candidate_limit(self):
        self.candidate(shared=True)
        self.assertEqual(self.matcher(shared=False).match(self.blob)['visual_classification'], 'no_reliable_match')
        self.candidate(name='two.png')
        with patch.object(vm, 'MAX_FILES', 1):
            matcher = self.matcher()
            self.assertTrue(matcher.issues)

    def test_safe_paths_reject_parent_absolute_and_link_ancestors(self):
        path = self.candidate()
        with self.assertRaises(ValueError):
            vm.read_local(self.uploaded, self.shared / 'image.png')
        with self.assertRaises(ValueError):
            vm.read_local(self.uploaded, self.uploaded / '../shared/image.png')
        actual = vm.linked
        with patch.object(vm, 'linked', side_effect=lambda p: p == self.uploaded or actual(p)):
            with self.assertRaisesRegex(ValueError, 'Linked root'):
                vm.read_local(self.uploaded, path)

    def inventory(self, states=('same_paragraph', 'uncertain', 'missing_reference')):
        digest = sha256(self.blob).hexdigest()
        occurrences = [dict(id=str(n), media_id=digest, origin={}, status='embedded', presentation=[])
                       for n in range(len(states))]
        cells = [dict(associations=[dict(occurrence_id=str(n), state=state, reference_candidates=[])],
                      semantic_assets=[] if state == 'missing_reference' else [dict(reference='typo.png')])
                 for n, state in enumerate(states)]
        return dict(document='original.docx', occurrences=occurrences, image_cells=cells, issues=[], media={})

    def test_repeated_thumbnails_separate_visual_structural_runtime_confidence(self):
        self.candidate()
        matcher = self.matcher()
        loader_calls = []
        def loader(digest):
            loader_calls.append(digest)
            return self.blob
        result = vm.evaluate(self.inventory(), loader, matcher)
        self.assertEqual(len(loader_calls), 1)
        self.assertEqual(len(result['content_results']), 1)
        self.assertEqual(result['occurrences'][1]['classification'], 'uncertain_thumbnail_association')
        self.assertEqual(result['occurrences'][1]['visual_classification'], 'unique_exact_binary')
        self.assertIn('no_recognized_runtime_asset_target', result['occurrences'][2]['safeguards'])
        self.assertTrue(all(not o['automatic_recovery_eligible'] for o in result['occurrences']))
        self.assertFalse(result['scores_are_probabilities'])
        matcher.match(self.blob)
        self.assertEqual(matcher.stats['thumbnail_result_cache_hits'], 1)

    def test_presentation_missing_relationship_and_bad_blob_identity(self):
        self.candidate()
        inventory = self.inventory(('single_cell_pair',))
        inventory['occurrences'][0]['presentation'] = [{'tag': 'crop'}]
        result = vm.evaluate(inventory, lambda _: self.blob, self.matcher())
        self.assertIn('word_presentation_not_applied', result['occurrences'][0]['safeguards'])
        result = vm.evaluate(inventory, lambda _: b'bad', self.matcher())
        self.assertEqual(result['occurrences'][0]['visual_classification'], 'unsupported_or_unreadable')
        inventory['occurrences'][0]['media_id'] = None
        result = vm.evaluate(inventory, lambda _: self.blob, self.matcher())
        self.assertEqual(result['occurrences'][0]['visual_classification'], 'unsupported_or_unreadable')

    def test_thousand_file_session_reuses_content_and_bounds_samples(self):
        # 1,000 real directory entries, 50 distinct contents, tiny generated
        # images. No committed binary fixtures or whole-library staging.
        for n in range(1000):
            self.candidate(encoded(Image.new('RGB', (32, 24), (n % 50, 50, 90))),
                           name=f'folder/{n}.png', shared=True)
        start = time.perf_counter()
        matcher = self.matcher()
        blob = encoded(Image.new('RGB', (32, 24), (0, 50, 90)))
        matcher.match(blob)
        decodes = matcher.stats['fingerprint_decodes']
        matcher.match(blob)
        self.assertEqual(len(matcher.candidates), 1000)
        self.assertEqual(decodes, 50)
        self.assertGreaterEqual(matcher.stats['fingerprint_cache_hits'], 950)
        self.assertLessEqual(matcher.stats['peak_sample_cache_bytes'], vm.CACHE_BYTES)
        self.assertEqual(matcher.stats['fingerprint_decodes'], decodes)
        self.assertLess(time.perf_counter() - start, 30)  # generous regression guard


class VisualMatchingCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = isolation.BuildIsolationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f = self.fixture

    def embed(self, reference='picture', extra=None):
        from docx import Document
        self.f.document(image=reference)
        doc = Document(self.f.docx)
        cell = doc.tables[0].cell(2, 1)
        cell.paragraphs[0].add_run().add_picture(str(self.f.assets / 'picture.png'))
        if extra:
            cell.add_paragraph(extra)
        doc.save(self.f.docx)

    def evaluate_build(self, build):
        with contextlib.redirect_stdout(io.StringIO()):
            return vm.main(['--source-build', str(build), '--uploaded', str(self.f.assets),
                            '--evaluations-root', str(self.f.root / 'evaluations')])

    def test_package_source_and_manual_build_unchanged_and_private_results(self):
        self.embed()
        original = (self.f.docx.read_bytes(), self.f.contents(self.f.assets))
        result = self.f.run_build('success')
        before = self.f.contents(self.f.builds / 'success')
        target = self.evaluate_build(self.f.builds / 'success')
        data = json.loads(target.read_text())
        self.assertEqual(data['statistics']['visual_counts'], {'unique_exact_binary': 1})
        self.assertEqual(before, self.f.contents(self.f.builds / 'success'))
        self.assertEqual(original, (self.f.docx.read_bytes(), self.f.contents(self.f.assets)))
        second = self.f.run_build('second')
        with zipfile.ZipFile(result['zip_path']) as a, zipfile.ZipFile(second['zip_path']) as b:
            self.assertEqual({n: a.read(n) for n in a.namelist()}, {n: b.read(n) for n in b.namelist()})
            self.assertFalse(any('visual' in n or 'thumbnails' in n for n in a.namelist()))

    def test_unresolved_stays_blocked_despite_exact_visual_match(self):
        self.embed('misspelled.png')
        with self.assertRaises(CompilationBlocked):
            self.f.run_build('blocked')
        target = self.evaluate_build(self.f.builds / 'blocked')
        self.assertEqual(json.loads(target.read_text())['statistics']['visual_counts'], {'unique_exact_binary': 1})
        with self.assertRaises(CompilationBlocked):
            self.f.run_build('still-blocked')
        self.assertFalse((self.f.builds / 'still-blocked/module_output.zip').exists())

    def test_warning_only_and_uploaded_precedence_remain_unchanged(self):
        self.embed('picture', extra='unused description')
        self.f.run_build('warning')
        before = json.loads((self.f.builds / 'warning/diagnostics.json').read_text())
        self.assertGreater(before['warnings'], 0)
        self.evaluate_build(self.f.builds / 'warning')
        self.f.run_build('after')
        after = json.loads((self.f.builds / 'after/diagnostics.json').read_text())
        self.assertEqual(before['diagnostics'], after['diagnostics'])
        shared = self.f.root / 'shared'
        shared.mkdir()
        (shared / 'picture.png').write_bytes((self.f.assets / 'picture.png').read_bytes())
        index = AssetIndex(self.f.assets, shared, normalize_filename, DiagnosticReport(self.f.root))
        self.assertEqual(index.choose('picture.png'), [('uploaded', self.f.assets / 'picture.png')])
        self.assertEqual(vm.VisualMatcher(index, self.f.assets).match((shared / 'picture.png').read_bytes())[
            'visual_classification'], 'multiple_competing_candidates')
        self.assertEqual(index.choose('picture.png'), [('uploaded', self.f.assets / 'picture.png')])

    def test_cli_refuses_source_or_package_destinations(self):
        self.embed()
        self.f.run_build('success')
        build = self.f.builds / 'success'
        for destination in (build / 'evaluations', self.f.root / 'module_output'):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                vm.main(['--source-build', str(build), '--uploaded', str(self.f.assets),
                         '--evaluations-root', str(destination)])


if __name__ == '__main__':
    unittest.main()
