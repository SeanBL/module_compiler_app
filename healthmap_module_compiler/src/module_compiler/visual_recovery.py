"""Build-scoped recovery policy and private diagnostic previews (MC3.3B)."""
from hashlib import sha256
from io import BytesIO
import json

from PIL import Image
from docx.oxml.ns import qn

from . import visual_matching as vm
from .models.provenance import Provenance, SourceLocation

LABELS = {'unique_exact_binary': 'Exact image match — manual correction required',
          'unique_exact_decoded_pixels': 'Exact image match — manual correction required',
          'strong_perceptual_candidate': 'Strong visual candidate — not verified',
          'weak_candidate': 'Possible visual candidate — not verified',
          'multiple_competing_candidates': 'Multiple competing candidates'}


class Recovery:
    def __init__(self, report, index, uploaded):
        self.report, self.index = report, index
        self.thumbnails = report.inventory.thumbnails
        self.inventory = self.thumbnails.data(report.source_map)
        from .source_image_slots import inventory_slots
        self.slots = inventory_slots(self.inventory, report.selection_module) if hasattr(report, 'selection_module') else {}
        self.matcher = vm.VisualMatcher(index, uploaded)
        self.records = {}
        self.expected = {}

    def preview(self, blob):
        digest = sha256(blob).hexdigest()
        directory = self.report.build_dir / 'work' / 'visual-previews'
        if (directory / (digest + '.png')).is_file():
            return digest
        rgba = vm._decode(blob)
        rgba.thumbnail((320, 240), Image.Resampling.LANCZOS)
        directory.mkdir(parents=True, exist_ok=True)
        rgba.save(directory / (digest + '.png'), 'PNG')
        return digest

    def inspect(self, cell):
        occurrences = [o for o in self.inventory['occurrences'] if o['id'] in cell['occurrence_ids']]
        evidence = dict(classification='No reliable visual match', candidates=[], additional=0,
                        limitations=[], thumbnail=None, eligible=False, cell_id=cell['origin']['cell_id'])
        try:
            occurrence = occurrences[0]
            blob = self.thumbnails._bytes[occurrence['media_id']]
            evidence['thumbnail'] = self.preview(blob)
            result = self.matcher.match(blob)
            evidence['classification'] = LABELS.get(result['visual_classification'], 'No reliable visual match')
            useful = [c for c in result['candidates'] if c['classification'] in {'exact', 'strong', 'weak'}]
            evidence['additional'] = max(0, len(useful) - 3)
            for candidate in useful[:3]:
                row = candidate.copy()
                row['label'] = ('Exact image match — manual correction required' if row['classification'] == 'exact'
                                else 'Strong visual candidate — not verified' if row['classification'] == 'strong'
                                else 'Possible visual candidate — not verified')
                row['preview'] = None
                try:
                    _, _, root, path = next(c for c in self.matcher.candidates
                                           if c[0]['source'] == row['source'] and c[0]['relative_path'] == row['relative_path'])
                    data = vm.read_local(root, path)
                    if sha256(data).hexdigest() != row['content_id']:
                        raise ValueError('Candidate changed')
                    row['preview'] = self.preview(data)
                except (OSError, ValueError, RuntimeError) as error:
                    evidence['limitations'].append(str(error))
                evidence['candidates'].append(row)
            complete = (not self.matcher.issues and not self.inventory['issues']
                        and all(c[0]['status'] == 'readable' for c in self.matcher.candidates)
                        and not any(d.code == 'SHARED_LIBRARY_UNAVAILABLE' for d in self.report.items))
            if not complete:
                evidence['limitations'].append('Candidate discovery/evaluation is incomplete or includes unsupported images.')
            associations = cell['associations']
            targets = [target for target in cell['semantic_assets'] if target['path'][0] in {
                'image', 'intro_image', 'engage1_items', 'engage2_layers'}]
            certain = (len(occurrences) == len(associations) == len(cell['references']) == len(cell['owners']) == 1
                       and associations[0]['state'] in {'same_paragraph', 'single_cell_pair'}
                       and cell['origin']['row_span'] == cell['origin']['column_span'] == 1
                       and len(targets) == 1 and len(targets[0]['runtime_positions']) == 1)
            if not certain:
                evidence['limitations'].append('A single verified source association and runtime image target is not established.')
            neutral = occurrence['structure'] == qn('a:blip') and len(occurrence['relationships']) == 1
            dimensions = self.inventory['media'][occurrence['media_id']].get('dimensions')
            for item in occurrence['presentation']:
                attributes = item['attributes']
                if item['tag'].endswith('}ext') and 'cx' in attributes and 'cy' in attributes:
                    ratio = int(attributes['cx']) / int(attributes['cy'])
                    if not dimensions or abs(ratio / (dimensions[0] / dimensions[1]) - 1) > 0.01:
                        neutral = False
                if item['tag'].endswith('srcRect') and any(int(v) for v in attributes.values()):
                    neutral = False
                if any(attributes.get(k, '0') not in {'0', 'false'} for k in ('rot', 'flipH', 'flipV')):
                    neutral = False
            # Inspect the actual original paragraph for Word fallback containers
            # and effects; inventory presence alone cannot prove their absence.
            paragraphs = [p for p, origin in self.report.inventory.paragraphs.items()
                          if origin.cell_id == occurrence['origin']['cell_id']
                          and origin.paragraph == occurrence['origin']['paragraph']]
            if len(paragraphs) != 1:
                neutral = False
            else:
                allowed = {'blip', 'stretch', 'fillRect', 'xfrm', 'off', 'ext', 'prstGeom', 'avLst',
                           'nvPicPr', 'cNvPr', 'cNvPicPr', 'pic', 'blipFill', 'spPr',
                           'graphic', 'graphicData', 'graphicFrameLocks', 'picLocks'}
                for node in paragraphs[0].iter():
                    if node.tag.endswith('}prstGeom') and node.get('prst') != 'rect':
                        neutral = False
                    if node.tag.endswith('}fillRect') and any(int(v) for v in node.attrib.values()):
                        neutral = False
                    if node.tag.endswith('}AlternateContent') or node.tag.endswith('}anchor'):
                        neutral = False
                    if node.tag.startswith(('{http://schemas.openxmlformats.org/drawingml/2006/main}',
                                            '{http://schemas.openxmlformats.org/drawingml/2006/picture}')):
                        if node.tag.rsplit('}', 1)[-1] not in allowed:
                            neutral = False
            if not neutral:
                evidence['limitations'].append('Word crop, transform, fallback or rendering is not verified.')
            if complete and certain and neutral and result['visual_classification'] in {
                    'unique_exact_binary', 'unique_exact_decoded_pixels'}:
                candidate = useful[0]
                _, _, root, path = next(c for c in self.matcher.candidates
                                       if c[0]['source'] == candidate['source'] and c[0]['relative_path'] == candidate['relative_path'])
                data = vm.read_local(root, path)
                if sha256(data).hexdigest() != candidate['content_id']:
                    raise ValueError('Candidate changed before retrieval')
                for content in (blob, data):
                    with Image.open(BytesIO(content)) as image:
                        if (image.mode not in {'RGB', 'L'} or image.getexif().get(274, 1) != 1
                                or image.info.get('icc_profile') or image.info.get('transparency') is not None):
                            raise ValueError('Orientation, transparency or runtime color compatibility is not established')
                if path.suffix.lower() not in {'.png', '.jpg', '.jpeg'}:
                    raise ValueError('Candidate runtime format is not eligible')
                if self.index.choose(path.name) != [(candidate['source'], path)]:
                    raise ValueError('Candidate filename conflicts with existing filename precedence or ambiguity protections')
                evidence['eligible'] = True
                evidence['selected'] = dict(source=candidate['source'], relative_path=candidate['relative_path'],
                                            content_id=candidate['content_id'], method=candidate['method'])
                return evidence, (candidate['source'], path)
        except (OSError, ValueError, RuntimeError, KeyError, IndexError) as error:
            evidence['limitations'].append(str(error))
        return evidence, None

    def suggest(self, reference):
        cells = [cell for cell in self.inventory['image_cells']
                 if any(r['candidate'] == reference for r in cell['references'])]
        if len(cells) != 1:
            for cell in cells:
                evidence, _ = self.inspect(cell)
                self.records['cell:' + cell['origin']['cell_id']] = evidence
                self.records[reference] = evidence
                self.persist()
            return None
        evidence, selected = self.inspect(cells[0])
        self.records[reference] = evidence
        if selected:
            self.expected[reference] = evidence['selected']
        self.persist()
        return selected

    def retrieve(self, reference, source, path):
        expected = self.expected[reference]
        root = self.index.shared if source == 'shared' else self.matcher.uploaded
        data = vm.read_local(root, path)
        if sha256(data).hexdigest() != expected['content_id']:
            raise OSError('Recovered candidate changed before retrieval')
        directory = self.report.build_dir / 'work' / 'recovered-assets' / str(len(self.expected))
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / path.name
        target.write_bytes(data)
        self.records[reference]['retrieved'] = True
        self.persist()
        return target

    def correction(self, reference):
        evidence = self.records.get(reference, {})
        names = [c['filename'] + ' (' + c['source'] + ': ' + c['relative_path'] + ')'
                 for c in evidence.get('candidates', [])]
        return (' Visual evidence: ' + evidence.get('classification', 'unavailable') + '. '
                + ('Suggested filenames: ' + '; '.join(names) + '. ' if names else '')
                + 'Correct the image filename in the original Word document and rebuild. '
                + ' '.join(evidence.get('limitations', [])))

    def persist(self):
        self.report.visual_evidence = self.records
        from .image_selections import publish_offers
        publish_offers(self)
        directory = self.report.build_dir / 'work' / 'visual-matching'
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'results.json').write_text(json.dumps(dict(records=self.records,
            content_results=self.matcher.matches, issues=self.matcher.issues,
            statistics=dict(self.matcher.stats)), indent=2), encoding='utf-8')
        (directory / 'source_slots.json').write_text(json.dumps(self.slots, indent=2), encoding='utf-8')


def missing_references(report, index, uploaded):
    if report.inventory is None:
        return
    inventory = report.inventory.thumbnails.data(report.source_map)
    for cell in inventory['image_cells']:
        if cell['origin']['cell_id'] in getattr(report, 'source_corrections', {}):
            continue
        if cell['references'] and cell['occurrence_ids'] and len(cell['owners']) == 1:
            from .compile_module import collect_image_references
            references = [r['candidate'] for r in cell['references']]
            unused = [r for r in references if not index.choose(r) and
                      r not in collect_image_references(report.selection_module)] if hasattr(report, 'selection_module') else []
            explained = any(o.cell_id == cell['origin']['cell_id'] for d in report.items
                            if d.severity == 'error' for o in d.provenance.origins)
            if unused and not explained and not any(index.choose(r) for r in references):
                owner = cell['owners'][0]
                key = 'unsupported:' + cell['origin']['cell_id']
                recovery = session(report, index, uploaded)
                evidence, _ = recovery.inspect(cell)
                recovery.records[key] = evidence
                recovery.persist()
                report.add('IMAGE_SLOT_UNSUPPORTED', 'This image cannot be assigned to an existing rendered image slot.',
                    category='asset', original=key,
                    provenance=Provenance((SourceLocation(**cell['origin']),), owner['source_slide_id'], owner['header'], owner['slide_type']),
                    correction='Clarify the image location in Word. This source structure does not establish an independent runtime image field.')
                report.source_map.setdefault('rejected_image_cells', {})[key] = dict(kind='unresolved')
        if not cell['missing_reference'] or not cell['occurrence_ids'] or not cell['owners']:
            continue
        key = 'missing:' + cell['origin']['cell_id']
        try:
            recovery = session(report, index, uploaded)
            evidence, _ = recovery.inspect(cell)
            recovery.records[key] = evidence
            recovery.persist()
            correction = recovery.correction(key)
        except Exception:
            from .build_workspace import record_failure
            record_failure(report.build_dir, 'missing image visual evaluation')
            correction = ' Visual matching was unavailable; correct the filename manually.'
        owner = cell['owners'][0]
        origin = SourceLocation(**cell['origin'])
        report.add('IMAGE_REFERENCE_MISSING', 'An embedded image in a recognized image cell needs a filename or clarification.',
                   category='asset', original=key,
                   provenance=Provenance((origin,), owner['source_slide_id'], owner['header'], owner['slide_type']),
                   correction='Supply the intended filename in this Word image cell, or clarify/remove an optional decorative image.'
                   + correction)
        report.source_map.setdefault('rejected_image_cells', {})[key] = dict(kind='unresolved')


def session(report, index, uploaded):
    if not hasattr(report, 'visual_recovery'):
        report.visual_recovery = Recovery(report, index, uploaded)
    return report.visual_recovery


def has_thumbnail(report, reference):
    return any(cell['occurrence_ids'] and any(r['candidate'] == reference for r in cell['references'])
               for cell in report.inventory.thumbnails.data(report.source_map)['image_cells'])
