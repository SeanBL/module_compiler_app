"""Build-local, boundary-limited media discovery and deterministic selection."""
from collections import defaultdict
import json
import os
from pathlib import Path
import shutil
import stat

MEDIA = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.mp4', '.webm'}
RASTER = {'.png', '.jpg', '.jpeg', '.gif'}


def linked(path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


class AssetIndex:
    def __init__(self, uploaded, shared, normalize, report):
        self.normalize = normalize
        self.report = report
        self.exact = defaultdict(list)
        self.stems = defaultdict(list)
        self.normal = defaultdict(list)
        self.shared = None
        self.scan(Path(uploaded), 'uploaded', recursive=False)
        for key, items in self.normal.items():
            if len(items) > 1:
                report.add('ASSET_DUPLICATE_STEM', 'Multiple uploaded assets share the normalized stem ' + key + '.',
                           severity='warning', category='asset',
                           correction='Use distinct asset stems or unique exact filenames including extensions.')
        if shared is not None:
            try:
                root = Path(shared).resolve()
                self.shared = root
                if not root.is_dir() or not os.access(root, os.R_OK | os.X_OK):
                    raise OSError('Shared directory unavailable')
                self.scan(root, 'shared', recursive=True)
            except (OSError, ValueError):
                self.unavailable()

    def unavailable(self):
        self.report.add('SHARED_LIBRARY_UNAVAILABLE',
                        'The shared asset library is unavailable or could not be fully read. Uploaded assets remain available.',
                        severity='warning', category='configuration',
                        correction='Reconnect the library or update/disable its directory setting and rebuild.')

    def scan(self, root, source, recursive):
        def failed(error):
            self.unavailable()
        for folder, dirs, files in os.walk(root, followlinks=False, onerror=failed):
            safe = []
            for name in dirs:
                try:
                    if not linked(Path(folder) / name):
                        safe.append(name)
                except OSError:
                    self.unavailable()
            dirs[:] = safe if recursive else []
            for name in sorted(files):
                path = Path(folder) / name
                if path.suffix.lower() not in MEDIA:
                    continue
                try:
                    if linked(path) or (source == 'shared' and not path.resolve().is_relative_to(self.shared)):
                        continue
                except OSError:
                    self.unavailable()
                    continue
                item = (source, path)
                self.exact[path.name.casefold()].append(item)
                self.stems[path.stem.casefold()].append(item)
                self.normal[self.normalize(path.stem)].append(item)

    def choose(self, reference):
        key = reference.strip().casefold()
        candidates = self.exact.get(key, []) or self.stems.get(key, [])
        if candidates:
            uploaded = [c for c in candidates if c[0] == 'uploaded']
            return uploaded or candidates
        name = Path(reference)
        stem = name.stem if name.suffix.lower() in MEDIA else reference
        return self.normal.get(self.normalize(stem), [])

    def suggestions(self, reference):
        from difflib import SequenceMatcher
        key = self.normalize(Path(reference).stem if Path(reference).suffix.lower() in MEDIA else reference)
        if len(key) < 4:
            return ''
        ranked = []
        for name, candidates in self.normal.items():
            if abs(len(key) - len(name)) > max(2, len(key) // 4):
                continue
            score = SequenceMatcher(None, key, name, autojunk=False).ratio()
            if score < 0.78:
                continue
            for source, path in candidates:
                label = source + ': ' + str(path.relative_to(self.shared) if source == 'shared' else path.name)
                ranked.append((-score, label.casefold(), label))
        labels = list(dict.fromkeys(item[2] for item in sorted(ranked)))[:3]
        return (' Possible filenames (suggestions only; correct the Word reference): ' + '; '.join(labels)) if labels else ''



def resolve_assets(references, uploaded, shared, build_dir, report, normalize, provenance):
    index = getattr(report, 'asset_index', None) or AssetIndex(uploaded, shared, normalize, report)
    selected = {}
    records = []
    summary = dict(required=len(references), uploaded=0, shared=0, unresolved=0, ambiguous=0)
    destinations = {}
    staged = {}
    from .visual_recovery import missing_references, session, has_thumbnail
    missing_references(report, index, uploaded)
    for reference in sorted(references):
        confirmed = getattr(report, 'applied_corrections', {}).get(reference)
        candidates = [(confirmed['source'], Path(confirmed['path']))] if confirmed else index.choose(reference)
        recovered = False
        recovery = None
        if not candidates and report.inventory is not None and has_thumbnail(report, reference):
            try:
                recovery = session(report, index, uploaded)
                match = recovery.suggest(reference)
                if match:
                    candidates = [match]
                    recovered = True
            except Exception:
                # Observational failures must not replace actionable asset errors.
                from .build_workspace import record_failure
                record_failure(build_dir, 'visual recovery evaluation')
        origin = provenance(reference)
        if confirmed:
            from .models.provenance import Provenance, SourceLocation
            owner = confirmed['owner']
            origin = Provenance((SourceLocation(**confirmed['origin']),), owner['source_slide_id'],
                                owner['header'], owner['slide_type'])
        def error(code, message, correction):
            report.add(code, message, category='asset', original=reference,
                       provenance=origin, correction=correction)
        if not candidates:
            summary['unresolved'] += 1
            suggestions = index.suggestions(reference)
            error('ASSET_NOT_FOUND', 'Missing assets: ' + reference,
                  ('Include the asset in the ZIP assets folder or enable the shared library and place it there.' if shared is None else
                   'Include the asset in the ZIP assets folder or available shared library; check the reference and library availability.') + suggestions
                  + (recovery.correction(reference) if recovery else ''))
            continue
        if len(candidates) > 1:
            summary['ambiguous'] += 1
            labels = [source + ': ' + str(path.relative_to(index.shared) if source == 'shared' else path.name)
                      for source, path in candidates]
            error('ASSET_AMBIGUOUS', 'Ambiguous asset reference ' + reference + ': ' + '; '.join(sorted(labels)),
                  'Give competing files unique names and update the Word reference, or include the intended asset in the uploaded package. Adding an extension alone cannot distinguish files with identical names and extensions.')
            continue
        source, path = candidates[0]
        summary[source] += 1
        record = dict(reference=reference, source=source, path=str(path), retrieved=False)
        records.append(record)
        output = normalize(path.stem) + '.webp' if path.suffix.lower() in RASTER else normalize(path.name)
        outputs = [output]
        collision = False
        if path.suffix.lower() in {'.mp4', '.webm'}:
            outputs.append(Path(output).stem + '_poster.jpg')
        for name in outputs:
            if name in destinations and destinations[name] != path:
                collision = True
                error('ASSET_OUTPUT_COLLISION', 'Selected assets would overwrite output ' + name + '.',
                      'Rename the selected files and update their references so their normalized output names differ.')
            destinations[name] = path
        if recovered and collision:
            summary['unresolved'] += 1
            continue
        try:
            if confirmed:
                from .visual_matching import read_local
                from hashlib import sha256
                if sha256(read_local(build_dir, path)).hexdigest() != confirmed['content_id']:
                    raise OSError('Confirmed asset changed')
                selected[reference] = path
            elif recovered:
                selected[reference] = recovery.retrieve(reference, source, path)
            elif source == 'shared':
                if path not in staged:
                    # Recheck links/boundary at retrieval, then stage only selected media.
                    if (linked(path) or not path.resolve().is_relative_to(index.shared)
                            or not os.access(path, os.R_OK)):
                        raise OSError('Selected asset escaped library boundary')
                    target = build_dir / 'work' / 'shared-assets' / str(len(staged)) / path.name
                    target.parent.mkdir(parents=True)
                    shutil.copy2(path, target)
                    staged[path] = target
                selected[reference] = staged[path]
            else:
                with path.open('rb'):
                    pass
                selected[reference] = path
            record['retrieved'] = True
            if confirmed:
                report.add('IMAGE_USER_CONFIRMED', 'Image reference corrected by user selection: '
                           + (confirmed['reference'] or '(missing filename)') + ' to ' + confirmed['filename']
                           + ' (' + source + ', explicit user confirmation).', severity='warning', category='asset',
                           original=confirmed['reference'], provenance=origin,
                           correction='The selected asset is included when this build succeeds. Permanently update the original Word filename to '
                           + confirmed['filename'] + ' to avoid repeating this correction. Visual or medical identity was not independently verified.')
            if recovered:
                report.add('IMAGE_EXACT_RECOVERED', 'Recovered unresolved image reference ' + reference
                           + ' using ' + path.name + ' (' + source + ', '
                           + recovery.expected[reference]['method'] + ').', severity='warning', category='asset',
                           original=reference, provenance=origin,
                           correction='Replace the original Word image reference with ' + path.name + ' and rebuild.')
        except (OSError, ValueError, RuntimeError):
            summary['unresolved'] += 1
            error('ASSET_RETRIEVAL_FAILED', 'Selected asset could not be read or staged: ' + reference,
                  'Check file availability and read permissions, then rebuild. This is a file-processing failure, not a spelling correction.')
    # Multiple spellings/aliases selecting one physical candidate count once.
    summary['uploaded'] = len({r['path'] for r in records if r['source'] == 'uploaded' and r['retrieved']})
    summary['shared'] = len({r['path'] for r in records if r['source'] == 'shared' and r['retrieved']})
    for slot in report.source_map.get('rejected_image_cells', {}).values():
        summary[slot['kind']] += 1
    summary['required'] = summary['uploaded'] + summary['shared'] + summary['unresolved'] + summary['ambiguous']
    report.asset_summary = summary
    (build_dir / 'asset_selections.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    from .asset_browser import publish_slots
    publish_slots(report, index)
    return selected
