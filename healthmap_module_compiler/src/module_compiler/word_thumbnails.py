"""Private, observational inventory of original Word image occurrences.

No asset selection or image decoding belongs here. Locations use the existing
WordSourceIndex traversal (body paragraphs and direct paragraphs of table cells).
"""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
import warnings

from docx.oxml.ns import qn
from PIL import Image
from .image_policy import MAX_SOURCE_BYTES as MAX_MEDIA_BYTES


MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_OCCURRENCES = 10000
VML_IMAGE = '{urn:schemas-microsoft-com:vml}imagedata'
SVG_BLIP = '{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip'
HEADER_FORMATS = ('PNG', 'JPEG', 'GIF', 'BMP', 'TIFF', 'WEBP', 'ICO')


class WordThumbnails:
    def __init__(self, doc):
        self.part = doc.part
        self.document_part = str(doc.part.partname)
        self.document = None
        self.media = {}
        self.occurrences = []
        self.cells = {}
        self.issues = []
        self._parts = {}
        self._bytes = {}
        self._total = 0
        self._truncated = False

    def paragraph(self, paragraph, location):
        """Scan once per physical paragraph, including empty image paragraphs."""
        ordinal = 0
        for element in paragraph._p.iter():
            if element.tag not in (qn('a:blip'), VML_IMAGE, SVG_BLIP):
                continue
            if len(self.occurrences) >= MAX_OCCURRENCES:
                if not self._truncated:
                    self.issues.append('Occurrence limit reached; remaining drawings were not inventoried.')
                    self._truncated = True
                return
            presentation = []
            for parent in element.iterancestors():
                if parent is paragraph._p:
                    break
                if parent.tag in (qn('pic:pic'), qn('w:drawing')) or parent.tag.endswith('}shape'):
                    for node in parent.iter():
                        if node.tag in (qn('a:srcRect'), qn('a:xfrm'), qn('wp:extent'),
                                        qn('a:ext')) or node.tag.endswith('}shape'):
                            presentation.append({'tag': node.tag, 'attributes': dict(node.attrib)})
                    break
            attrs = [('embed', element.get(qn('r:embed'))),
                     ('link', element.get(qn('r:link')))]
            if element.tag == VML_IMAGE:
                attrs = [('id', element.get(qn('r:id')))]
            attrs = [(kind, rid) for kind, rid in attrs if rid] or [('missing', None)]
            # The inventory ordinal is stable within this original paragraph;
            # repeated relationships remain independent occurrences.
            relationships = []
            for attribute, rid in attrs:
                relationship = {'relationship_id': rid, 'relationship_attribute': attribute,
                                'media_id': None}
                try:
                    self._relationship(relationship, rid)
                except Exception as error:
                    relationship.update(status='unavailable', detail=type(error).__name__)
                relationships.append(relationship)
            # A cached linked picture can have both r:embed and r:link on one
            # drawing. Preserve both sources without duplicating its occurrence.
            occurrence = {'id': f'b{location.block}:{location.cell_id or "body"}:p{location.paragraph}:i{ordinal}',
                          'origin': asdict(location), 'image_index': ordinal,
                          'structure': element.tag, 'drawing_attributes': dict(element.attrib),
                          'document_part': self.document_part, 'presentation': presentation,
                          'relationships': relationships, **relationships[0]}
            ordinal += 1
            self.occurrences.append(occurrence)

    def _relationship(self, occurrence, rid):
        rel = self.part.rels.get(rid)
        if rel is None:
            occurrence['status'] = 'missing_relationship'
            return
        occurrence.update(relationship_type=rel.reltype, target=rel.target_ref,
                          external=rel.is_external)
        if rel.is_external:
            occurrence['status'] = 'external'
            return  # Never dereference an external target, even with r:embed.
        if not rel.reltype.endswith('/image'):
            occurrence['status'] = 'unsupported_relationship'
            return
        part = rel.target_part
        key = str(part.partname)
        occurrence.update(media_part=key, content_type=part.content_type)
        if key not in self._parts:
            blob = part.blob
            if not blob:
                self._parts[key] = (None, 'empty_media')
            elif len(blob) > MAX_MEDIA_BYTES:
                self._parts[key] = (None, 'size_limit')
            else:
                digest = sha256(blob).hexdigest()
                if digest not in self.media and self._total + len(blob) > MAX_TOTAL_BYTES:
                    self._parts[key] = (None, 'size_limit')
                    occurrence['media_id'], occurrence['status'] = self._parts[key]
                    return
                self._parts[key] = (digest, 'embedded')
                if digest not in self.media:
                    self._total += len(blob)
                    self._bytes[digest] = blob
                    metadata = {'size_bytes': len(blob), 'dimensions': None,
                                'format': None, 'inspection': 'unsupported_format'}
                    # Restrict header inspection; do not load pixels, render vectors,
                    # decompress frames, or relax Pillow's bomb protections.
                    if part.content_type in ('image/png', 'image/jpeg', 'image/gif', 'image/bmp',
                                             'image/tiff', 'image/webp', 'image/x-icon'):
                        try:
                            with warnings.catch_warnings():
                                warnings.simplefilter('error', Image.DecompressionBombWarning)
                                with Image.open(BytesIO(blob), formats=HEADER_FORMATS) as image:
                                    metadata.update(dimensions=list(image.size), format=image.format,
                                                    inspection='header_only')
                        except Exception as error:
                            metadata.update(inspection='unavailable', detail=type(error).__name__)
                    self.media[digest] = metadata
        occurrence['media_id'], occurrence['status'] = self._parts[key]

    def image_cell(self, cell, capture, slide, normalize):
        physical = capture.index.cells[cell._tc]
        if physical.cell_id in self.cells:
            entry = self.cells[physical.cell_id]
            if all(owner is not slide for owner in entry['_owners']):
                entry['_owners'].append(slide)
            return
        references = []
        for paragraph in cell.paragraphs:
            text = normalize(paragraph.text)
            if text:
                references.append({'text': paragraph.text, 'candidate': text,
                                   'origin': asdict(replace(capture.index.paragraphs[paragraph._p], field='image'))})
        self.cells[physical.cell_id] = {'origin': asdict(replace(physical, field='image')),
                                       'references': references, '_owners': [slide]}

    def data(self, mapping=None):
        cells = []
        for cell_id, entry in self.cells.items():
            occurrences = [o for o in self.occurrences if o['origin']['cell_id'] == cell_id]
            refs = entry['references']
            owners = [{'source_slide_id': s.provenance.source_slide_id,
                       'header': s.header, 'slide_type': s.slide_type}
                      for s in entry['_owners'] if s is not None]
            associations = []
            for occurrence in occurrences:
                same = [r for r in refs if r['origin']['paragraph'] == occurrence['origin']['paragraph']]
                peers = [o for o in occurrences if o['origin']['paragraph'] == occurrence['origin']['paragraph']]
                if len(same) == 1 and len(peers) == 1:
                    state, candidates = 'same_paragraph', same
                elif len(refs) == 1 and len(occurrences) == 1:
                    state, candidates = 'single_cell_pair', refs
                elif not refs:
                    state, candidates = 'missing_reference', []
                else:
                    state, candidates = 'uncertain', same or refs
                associations.append({'occurrence_id': occurrence['id'], 'state': state,
                                     'reference_candidates': candidates})
            semantic = []
            # These are containing-cell candidates, not proof of a unique slot:
            # repeated authored references can have several runtime paths.
            for reference, entries in (mapping or {}).get('assets', {}).items():
                for asset in entries:
                    if any(o['cell_id'] == cell_id and o['field'] == 'image' for o in asset['origins']):
                        semantic.append({'reference': reference, 'path': asset['path'],
                                         'association': 'containing_image_cell',
                                         'source_slide_id': asset['source_slide_id'],
                                         'runtime_positions': asset['runtime_positions']})
            content = []
            content_cells = {o.cell_id for s in entry['_owners'] if s is not None
                             for o in s.provenance.origins if o.field == 'english'
                             and o.table == entry['origin']['table']
                             and o.row == entry['origin']['row']}
            for runtime in (mapping or {}).get('runtime', []):
                for field in runtime.get('fields', []):
                    if field['path'] and any(o['cell_id'] in content_cells for o in field['origins']):
                        content.append({'path': field['path'],
                                        'runtime_position': runtime['runtime_position'],
                                        'source_slide_id': field['source_slide_id'],
                                        'association': 'containing_content_row'})
            cells.append({k: v for k, v in entry.items() if k != '_owners'} | {
                'owners': owners, 'occurrence_ids': [o['id'] for o in occurrences],
                'associations': associations, 'semantic_assets': semantic,
                'semantic_content': content,
                'context': 'recognized_image_cell', 'missing_reference': not refs})
        return {'schema_version': 1, 'document': self.document, 'document_part': self.document_part,
                'media': self.media, 'occurrences': self.occurrences,
                'image_cells': cells, 'issues': self.issues}

    def persist(self, build_dir, mapping):
        """Write only beneath the owning build; failures are secondary artifacts."""
        directory = build_dir / 'work' / 'thumbnails'
        directory.mkdir(parents=True, exist_ok=True)
        data = self.data(mapping)
        for digest, blob in self._bytes.items():
            relative = f'work/thumbnails/{digest}.bin'
            try:
                target = build_dir / relative
                if not target.exists():
                    target.write_bytes(blob)
                data['media'][digest]['artifact'] = relative
            except OSError as error:
                data['media'][digest]['artifact_error'] = type(error).__name__
        return data
