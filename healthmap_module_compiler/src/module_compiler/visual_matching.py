"""MC3.3A: local advisory evidence, deliberately outside compilation/selection.

One VisualMatcher belongs to one evaluation session. Scores are distances, never
probabilities. Pixel equality means equal EXIF-oriented dimensions and every
8-bit RGBA sample (including RGB beneath transparent pixels); no resampling or
ICC conversion is used for equality. Profiled/ambiguous color modes, animation
and vectors are excluded from decoded comparisons. Original byte identity is
still reported separately for unsupported media.
"""
from collections import Counter, OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter
import warnings

from PIL import Image, ImageChops, ImageOps, ImageStat

from .asset_resolution import MEDIA, linked
from .word_thumbnails import HEADER_FORMATS, MAX_MEDIA_BYTES
from .image_policy import MAX_MATCH_PIXELS, check_file_size, check_dimensions

MAX_PIXELS = MAX_MATCH_PIXELS
MAX_FILES = 20_000
MAX_COMPARISONS = 250_000
VERIFY_SIZE = 256
CACHE_BYTES = 32 * 1024 * 1024
IMAGE_SUFFIXES = MEDIA - {'.mp4', '.webm'}

# Conservative experimental cutoffs, serialized with every evaluation. They
# have no automatic recovery meaning; downsampling can erase clinical detail.
THRESHOLDS = dict(aspect=0.01, dhash=10, ahash=10, color_mae=12.0,
                  mae=3.0, rms=9.0, changed_fraction=0.025,
                  max_tile_mae=12.0, alpha_mae=0.5, alpha_max_tile_mae=2.0)


def safe_path(root, path):
    """Recheck every component, including junctions, before local retrieval."""
    root, path = Path(root).absolute(), Path(path).absolute()
    relative = path.relative_to(root)  # lexical AND resolved containment
    if '..' in relative.parts:
        raise ValueError('Parent traversal')
    for component in (root, *root.parents):
        if linked(component):
            raise ValueError('Linked root')
    current = root
    for part in relative.parts:
        current = current / part
        if linked(current):
            raise ValueError('Linked path')
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Outside boundary')
    return path


def read_local(root, path, limit=MAX_MEDIA_BYTES):
    path = safe_path(root, path)
    before = path.stat()
    if not path.is_file() or before.st_size > limit:
        raise ValueError('File size/type limit')
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    after = safe_path(root, path).stat()
    if (len(data) > limit or len(data) != before.st_size
            or (before.st_size, before.st_mtime_ns, before.st_ino)
            != (after.st_size, after.st_mtime_ns, after.st_ino)):
        raise ValueError('File changed during read')
    return data


@dataclass(frozen=True)
class Fingerprint:
    binary: str
    status: str
    reason: str = ''
    pixels: str | None = None
    size: tuple = ()
    dhash: int = 0
    ahash: int = 0
    color: bytes = b''


def _bits(values):
    result = 0
    for value in values:
        result = (result << 1) | bool(value)
    return result


def _decode(blob):
    check_file_size(len(blob))
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(BytesIO(blob), formats=HEADER_FORMATS) as original:
            check_dimensions(original.size)
            if original.width * original.height > MAX_PIXELS:
                raise ValueError('Visual matching is limited to 8 million pixels; '
                                 'normal compilation and static browsing accept up to '
                                 '20 million pixels within source safety limits.')
            if getattr(original, 'n_frames', 1) != 1:
                raise ValueError('Multiple frames are unsupported')
            if original.mode not in {'1', 'L', 'LA', 'P', 'RGB', 'RGBA'}:
                raise ValueError('Ambiguous or high precision color mode')
            if original.info.get('icc_profile'):
                raise ValueError('ICC profile requires color-managed evaluation')
            oriented = ImageOps.exif_transpose(original)
            return oriented.convert('RGBA')


def _fingerprint(blob):
    digest = sha256(blob).hexdigest()
    try:
        rgba = _decode(blob)
        dimensions = rgba.size
        pixel_hash = sha256(str(dimensions).encode('ascii'))
        pixel_hash.update(rgba.tobytes())
        sample = rgba.resize((VERIFY_SIZE, VERIFY_SIZE), Image.Resampling.LANCZOS)
        rgba.close()
        white = Image.new('RGBA', sample.size, 'white')
        white.alpha_composite(sample)
        rgb = white.convert('RGB')
        gray = rgb.convert('L')
        small = gray.resize((9, 8), Image.Resampling.LANCZOS).tobytes()
        dhash = _bits(small[y * 9 + x] > small[y * 9 + x + 1]
                      for y in range(8) for x in range(8))
        average = gray.resize((8, 8), Image.Resampling.LANCZOS).tobytes()
        mean = sum(average) / 64
        ahash = _bits(v > mean for v in average)
        color = rgb.resize((16, 16), Image.Resampling.BOX).tobytes()
        return Fingerprint(digest, 'readable', pixels=pixel_hash.hexdigest(),
                           size=dimensions, dhash=dhash, ahash=ahash, color=color), sample.tobytes()
    except Exception as error:
        # Image plugins can raise format-specific errors beyond OSError.
        # This observational evaluator must keep the remaining images usable.
        return Fingerprint(digest, 'unsupported_or_unreadable', reason=str(error)), None


def _difference(a, b):
    difference = ImageChops.difference(a, b)
    stats = ImageStat.Stat(difference)
    # Local means keep small labels/arrows from vanishing in a global average.
    tiles = difference.resize((16, 16), Image.Resampling.BOX)
    maximum = max(tiles.tobytes())
    channels = difference.split()
    largest = channels[0]
    for channel in channels[1:]:
        largest = ImageChops.lighter(largest, channel)
    histogram = largest.histogram()
    return dict(mae=sum(stats.mean) / len(stats.mean),
                rms=max(stats.rms), max_tile_mae=maximum,
                changed_fraction=sum(histogram[25:]) / (a.width * a.height))


def verify(a_bytes, b_bytes):
    a = Image.frombytes('RGBA', (VERIFY_SIZE, VERIFY_SIZE), a_bytes)
    b = Image.frombytes('RGBA', (VERIFY_SIZE, VERIFY_SIZE), b_bytes)
    alpha = _difference(a.getchannel('A'), b.getchannel('A'))
    backgrounds = []
    for color in ('white', 'black'):
        canvases = []
        for image in (a, b):
            canvas = Image.new('RGBA', image.size, color)
            canvas.alpha_composite(image)
            canvases.append(canvas.convert('RGB'))
        backgrounds.append(_difference(*canvases))
    return {key: max(item[key] for item in backgrounds) for key in backgrounds[0]} | {
        'alpha_mae': alpha['mae'], 'alpha_max_tile_mae': alpha['max_tile_mae']}


class VisualMatcher:
    """Reuse AssetIndex discovery without its filename selection/precedence."""
    def __init__(self, index, uploaded):
        self.index = index
        self.uploaded = Path(uploaded).absolute()
        self.cache = OrderedDict()
        self.fingerprints = {}
        self.candidates = []
        self.matches = {}
        self.signatures = {}
        self.stats = Counter()
        self.issues = []
        start = perf_counter()
        items = {(source, path) for entries in index.exact.values() for source, path in entries
                 if path.suffix.lower() in IMAGE_SUFFIXES}
        # Ordering is for reproducible reports only; it never selects a winner.
        for source, path in sorted(items, key=lambda item: (item[0], str(item[1]).casefold())):
            if len(self.candidates) >= MAX_FILES:
                self.issues.append('Candidate limit reached; evaluation is incomplete.')
                break
            root = index.shared if source == 'shared' else self.uploaded
            candidate = dict(source=source, filename=path.name,
                             relative_path=path.relative_to(root).as_posix())
            try:
                blob = read_local(root, path)
                fp = self.fingerprint(blob)
                self.signatures[path] = self._signature(root, path)
            except (OSError, ValueError, RuntimeError) as error:
                fp = Fingerprint('', 'unsupported_or_unreadable', reason=str(error))
            candidate.update(content_id=fp.binary, status=fp.status, reason=fp.reason)
            self.candidates.append((candidate, fp, root, path))
        self.stats['index_seconds'] = perf_counter() - start

    def _cache(self, digest, sample):
        if sample is None:
            return
        self.cache[digest] = sample
        self.cache.move_to_end(digest)
        while len(self.cache) * VERIFY_SIZE * VERIFY_SIZE * 4 > CACHE_BYTES:
            self.cache.popitem(last=False)
        self.stats['peak_sample_cache_bytes'] = max(self.stats['peak_sample_cache_bytes'],
                                                   len(self.cache) * VERIFY_SIZE * VERIFY_SIZE * 4)

    def fingerprint(self, blob):
        if len(blob) > MAX_MEDIA_BYTES:
            raise ValueError('Byte limit')
        digest = sha256(blob).hexdigest()
        if digest not in self.fingerprints:
            if len(self.fingerprints) >= MAX_FILES + 10_000:
                raise ValueError('Fingerprint limit')
            fp, sample = _fingerprint(blob)
            self.fingerprints[digest] = fp
            self._cache(digest, sample)
            self.stats['fingerprint_decodes'] += 1
        else:
            self.stats['fingerprint_cache_hits'] += 1
        return self.fingerprints[digest]

    def _sample(self, fp, loader):
        if fp.binary not in self.cache:
            blob = loader()
            if sha256(blob).hexdigest() != fp.binary:
                raise ValueError('Candidate changed since indexing')
            current, sample = _fingerprint(blob)
            self.stats['verification_redecodes'] += 1
            if current != fp or sample is None:
                raise ValueError('Image changed or cannot be verified')
            self._cache(fp.binary, sample)
        self.cache.move_to_end(fp.binary)
        return self.cache[fp.binary]

    @staticmethod
    def _signature(root, path):
        info = safe_path(root, path).stat()
        return info.st_size, info.st_mtime_ns, info.st_ino

    def _available(self, root, path):
        if self._signature(root, path) != self.signatures.get(path):
            raise ValueError('Candidate changed since indexing')

    def match(self, blob):
        """Return all comparisons, including rejections; never return a selection."""
        fp = self.fingerprint(blob)
        if fp.binary in self.matches:
            self.stats['thumbnail_result_cache_hits'] += 1
            return self.matches[fp.binary]
        if self.stats['candidate_comparisons'] + len(self.candidates) > MAX_COMPARISONS:
            self.issues.append('Comparison limit reached; evaluation is incomplete.')
            return dict(content_id=fp.binary, visual_classification='no_reliable_match',
                        status='evaluation_limit', reason=self.issues[-1],
                        candidates=[], competing_candidates=[])
        rows = []
        comparisons = {}
        for candidate, other, root, path in self.candidates:
            self.stats['candidate_comparisons'] += 1
            measurements = {}
            reasons = []
            method, classification = None, 'rejected'
            if other.binary and other.binary in comparisons:
                method, classification, measurements, reasons = comparisons[other.binary]
                reasons = reasons.copy()
                self.stats['comparison_cache_hits'] += 1
            elif other.binary and fp.binary == other.binary:
                method = 'exact_binary'
                classification = 'exact' if fp.status == 'readable' else 'unsupported'
            elif fp.status != 'readable' or other.status != 'readable':
                reasons.append(fp.reason or other.reason or 'Unavailable pixels')
            elif fp.pixels == other.pixels:
                method, classification = 'exact_decoded_pixels', 'exact'
            else:
                method = 'perceptual'
                measurements = dict(
                    aspect=abs((fp.size[0] / fp.size[1]) / (other.size[0] / other.size[1]) - 1),
                    dhash=(fp.dhash ^ other.dhash).bit_count(),
                    ahash=(fp.ahash ^ other.ahash).bit_count(),
                    color_mae=sum(abs(a - b) for a, b in zip(fp.color, other.color)) / len(fp.color))
                gates = ('aspect', 'dhash', 'ahash', 'color_mae')
                reasons = [key + ' exceeds cutoff' for key in gates
                           if measurements[key] > THRESHOLDS[key]]
                if not reasons:
                    try:
                        a = self._sample(fp, lambda: blob)
                        b = self._sample(other, lambda: read_local(root, path))
                        measurements.update(verify(a, b))
                        self.stats['verification_comparisons'] += 1
                        reasons = [key + ' exceeds cutoff' for key in measurements
                                   if measurements[key] > THRESHOLDS[key]]
                        classification = 'weak' if reasons else 'strong'
                    except (OSError, ValueError, RuntimeError) as error:
                        reasons.append(str(error))
                elif (measurements['aspect'] <= 0.05 and measurements['dhash'] <= 18
                      and measurements['ahash'] <= 18 and measurements['color_mae'] <= 25):
                    classification = 'weak'
            if other.binary and classification != 'rejected':
                comparisons[other.binary] = (method, classification, measurements, reasons.copy())
            if classification in {'exact', 'strong'}:
                try:
                    self._available(root, path)
                except (OSError, ValueError, RuntimeError) as error:
                    classification = 'rejected'
                    reasons.append(str(error))
            rows.append(candidate | dict(method=method, classification=classification,
                                         measurements=measurements, reasons=reasons))
        ranks = {'exact_binary': 0, 'exact_decoded_pixels': 1, 'perceptual': 2, None: 3}
        quality = {'exact': 0, 'strong': 1, 'weak': 2, 'unsupported': 3, 'rejected': 4}
        rows.sort(key=lambda c: (quality[c['classification']], ranks[c['method']],
                                c['measurements'].get('mae', float('inf')),
                                c['source'], c['relative_path'].casefold()))
        competitors = [c for c in rows if c['classification'] in {'exact', 'strong'}]
        if fp.status != 'readable':
            category = 'unsupported_or_unreadable'
        elif len(competitors) > 1:
            category = 'multiple_competing_candidates'
        elif competitors:
            category = {'exact_binary': 'unique_exact_binary',
                        'exact_decoded_pixels': 'unique_exact_decoded_pixels',
                        'perceptual': 'strong_perceptual_candidate'}[competitors[0]['method']]
        else:
            category = 'weak_candidate' if any(c['classification'] == 'weak' for c in rows) else 'no_reliable_match'
        result = dict(content_id=fp.binary, visual_classification=category,
                      status=fp.status, reason=fp.reason, candidates=rows,
                      competing_candidates=[dict(source=c['source'], relative_path=c['relative_path'])
                                            for c in competitors])
        self.matches[fp.binary] = result
        return result


def evaluate(inventory, blob_loader, matcher):
    """Join byte-level evidence to MC3.2 occurrence/association provenance.

    Candidate rows live once per content identity. Occurrences point to those
    rows, so repeated thumbnails do not multiply library-size JSON or work.
    """
    start = perf_counter()
    cells = {a['occurrence_id']: (cell, a) for cell in inventory['image_cells']
             for a in cell['associations']}
    results, occurrences = {}, []
    for occurrence in inventory['occurrences']:
        digest = occurrence.get('media_id')
        if digest not in results:
            try:
                if not digest:
                    raise ValueError(occurrence.get('status', 'No embedded content'))
                blob = blob_loader(digest)
                if sha256(blob).hexdigest() != digest:
                    raise ValueError('Thumbnail content identity mismatch')
                results[digest] = matcher.match(blob)
            except (OSError, ValueError, RuntimeError) as error:
                results[digest] = dict(content_id=digest, visual_classification='unsupported_or_unreadable',
                                       reason=str(error), candidates=[], competing_candidates=[])
        cell, association = cells.get(occurrence['id'], ({}, {}))
        state = association.get('state', 'outside_recognized_image_cell')
        safeguards = []
        if state not in {'same_paragraph', 'single_cell_pair'}:
            safeguards.append('uncertain_thumbnail_association')
        if not cell.get('semantic_assets'):
            safeguards.append('no_recognized_runtime_asset_target')
        if occurrence.get('presentation'):
            safeguards.append('word_presentation_not_applied')
        # Relationships, fallback structures and owners are retained intact;
        # visual strength never upgrades structural/runtime confidence.
        safeguards.append('word_rendering_and_fallback_selection_not_verified')
        visual = results[digest]['visual_classification']
        occurrences.append(dict(occurrence_id=occurrence['id'], content_id=digest,
                                origin=occurrence['origin'], source_occurrence=occurrence,
                                authored_references=association.get('reference_candidates', []),
                                association_status=state, owners=cell.get('owners', []),
                                semantic_assets=cell.get('semantic_assets', []),
                                semantic_content=cell.get('semantic_content', []),
                                classification=('uncertain_thumbnail_association'
                                                if 'uncertain_thumbnail_association' in safeguards else visual),
                                visual_classification=visual, safeguards=safeguards,
                                runtime_suitability='not_verified', automatic_recovery_eligible=False))
    return dict(schema_version=1, purpose='MC3.3A advisory evaluation only',
                document=inventory.get('document'), thresholds=THRESHOLDS.copy(),
                scores_are_probabilities=False, candidate_index_complete=not matcher.issues,
                issues=inventory.get('issues', []) + matcher.issues,
                content_results=results, occurrences=occurrences,
                candidate_inventory=[c for c, *_ in matcher.candidates],
                statistics=dict(matcher.stats) | dict(
                    evaluation_seconds=perf_counter() - start,
                    unique_thumbnail_contents=len(results), occurrences=len(occurrences),
                    visual_counts=dict(Counter(o['visual_classification'] for o in occurrences)),
                    association_counts=dict(Counter(o['association_status'] for o in occurrences))))


def main(argv=None):
    """Explicit read-only inputs; write exclusively into a newly owned build.

    python -m module_compiler.visual_matching --source-build BUILD --uploaded
    ASSETS [--shared ENABLED_LIBRARY] --evaluations-root PRIVATE_ROOT
    """
    import argparse
    from .asset_resolution import AssetIndex
    from .build_workspace import create_build
    from .compile_module import normalize_filename
    from .diagnostics import DiagnosticReport

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-build', required=True, type=Path)
    parser.add_argument('--uploaded', required=True, type=Path)
    parser.add_argument('--shared', type=Path, help='Explicitly enabled shared library; omitted means disabled')
    parser.add_argument('--evaluations-root', required=True, type=Path)
    args = parser.parse_args(argv)
    source = args.source_build.absolute()
    inventory = json.loads(read_local(source, source / 'source_map.json', 128 * 1024 * 1024))['thumbnails']
    # Guard destinations before creating an owned workspace. Never allow the
    # evaluator to write beneath a source build or a package output directory.
    destination = args.evaluations_root.absolute()
    input_roots = [source, args.uploaded] + ([args.shared] if args.shared else [])
    if any(destination.resolve().is_relative_to(root.resolve()) for root in input_roots):
        parser.error('Evaluation root must be outside source inputs')
    for component in (destination, *destination.parents):
        if component.exists() and linked(component):
            parser.error('Evaluation root cannot traverse links/junctions')
    if any(part.casefold() in {'module_output', 'package'} for part in destination.parts):
        parser.error('Evaluation root must be private, outside package trees')
    build = create_build(destination)
    report = DiagnosticReport(build)
    index = AssetIndex(args.uploaded, args.shared, normalize_filename, report)
    matcher = VisualMatcher(index, args.uploaded)

    def load(digest):
        relative = inventory['media'][digest].get('artifact')
        if not relative:
            raise ValueError('No persisted thumbnail bytes')
        return read_local(source, source / relative)

    result = evaluate(inventory, load, matcher)
    result['index_diagnostics'] = report.data()['diagnostics']
    if report.items:
        result['candidate_index_complete'] = False
    target = build / 'work' / 'visual-matching' / 'results.json'
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps(dict(result_path=str(target), statistics=result['statistics']), indent=2))
    return target


if __name__ == '__main__':
    main()
