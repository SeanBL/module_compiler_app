"""Internal Word origins. All indexes are zero-based; ranges are half-open.

Table indexes cover top-level body tables; nested tables, headers/footers,
text boxes and tracked-change containers are not traversed by this parser.
Block positions count original body XML children (including non-content children).
Paragraph indexes are cell-local (zero for a top-level paragraph). Run ranges do
not imply character correspondence after normalization.

Cell IDs identify the merge origin XML cell, never an alias grid slot. Row/column
are origin row/layout-grid column (including omitted leading grid positions).
Paragraphs include empty paragraphs. Text is captured before normalization; run
ranges are supplied only when concatenated run text equals paragraph text.
"""
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass, replace, asdict
from pydantic import BaseModel, PrivateAttr


@dataclass(frozen=True)
class SourceLocation:
    block: int
    text: str
    table: int | None = None
    cell_id: str | None = None
    row: int | None = None
    column: int | None = None
    row_span: int = 1
    column_span: int = 1
    paragraph: int | None = None
    # (run position, start, end) in original paragraph text, when reliable.
    runs: tuple[tuple[int, int, int], ...] = ()
    field: str | None = None
    source_slide_id: str | None = None
    # Optional verified range in original paragraph text, never normalized text.
    text_range: tuple[int, int] | None = None


@dataclass(frozen=True)
class Provenance:
    origins: tuple[SourceLocation, ...] = ()
    source_slide_id: str | None = None
    header: str | None = None
    slide_type: str | None = None
    context: tuple[str, ...] = ()
    generated: bool = False


class SourceModel(BaseModel):
    _provenance: Provenance = PrivateAttr(default_factory=Provenance)

    def __init__(self, **data):
        super().__init__(**data)
        capture = ACTIVE.get()
        if capture is not None:
            self._provenance = capture.current

    @property
    def provenance(self) -> Provenance:
        return self._provenance


def derived(original, cls, **data):
    result = cls(**data)
    result._provenance = original.provenance
    return result


def union_origins(values):
    return tuple(dict.fromkeys(o for value in values for o in value.provenance.origins))


class WordSourceIndex:
    def __init__(self, doc):
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        from ..word_thumbnails import WordThumbnails
        self.thumbnails = WordThumbnails(doc)
        self.paragraphs = {}
        self.cells = {}
        self.locations = []
        table_index = 0
        for block_index, element in enumerate(doc.element.body.iterchildren()):
            if element.tag.endswith('}p'):
                self._paragraph(Paragraph(element, doc), SourceLocation(block_index, '', paragraph=0))
            elif element.tag.endswith('}tbl'):
                table = Table(element, doc)
                cells = {}
                for row_index, row in enumerate(table.rows):
                    for offset, cell in enumerate(row.cells):
                        column = row.grid_cols_before + offset
                        key = cell._tc
                        if key not in cells:
                            physical = row._tr.tc_lst.index(key)
                            cells[key] = [cell, row_index, column, row_index, physical]
                        cells[key][3] = row_index
                for key, (cell, row, column, last_row, physical) in cells.items():
                    location = SourceLocation(block_index, cell.text, table_index,
                        f't{table_index}:r{row}:c{physical}', row, column,
                        last_row-row+1, cell.grid_span)
                    self.cells[key] = location
                    self.locations.append(location)
                    for paragraph_index, paragraph in enumerate(cell.paragraphs):
                        self._paragraph(paragraph, replace(location, paragraph=paragraph_index))
                table_index += 1

    def _paragraph(self, paragraph, location):
        text = paragraph.text
        runs = []
        if ''.join(r.text for r in paragraph.runs) == text:
            offset = 0
            for index, run in enumerate(paragraph.runs):
                runs.append((index, offset, offset+len(run.text)))
                offset += len(run.text)
        location = replace(location, text=text, runs=tuple(runs))
        self.paragraphs[paragraph._p] = location
        self.locations.append(location)
        try:
            self.thumbnails.paragraph(paragraph, location)
        except Exception as error:
            self.thumbnails.issues.append('Paragraph inspection unavailable: ' + type(error).__name__)

    def row_origins(self, row, labels=()):
        result = []
        seen = set()
        for column, cell in enumerate(row.cells):
            if cell._tc in seen:
                continue
            seen.add(cell._tc)
            field = labels[column] if column < len(labels) else None
            for p in cell.paragraphs:
                result.append(replace(self.paragraphs[p._p], field=field))
        return tuple(result)


class Capture:
    def __init__(self):
        self.invalid_slides = set()
        self.recognized_slides = []
        self.index = None
        self.current = Provenance()

    def start_slide(self, slide):
        self.recognized_slides.append(slide)
        origins = self.current.origins
        first = origins[0] if origins else None
        sid = f'word:b{first.block}:{first.cell_id or "paragraph"}' if first else None
        origins = tuple(replace(o, source_slide_id=sid) for o in origins)
        slide._provenance = Provenance(origins, sid, slide.header, slide.slide_type)
        self.current = slide.provenance

    def row(self, row, labels, slide):
        origins = tuple(replace(o, source_slide_id=slide.provenance.source_slide_id if slide else None)
                        for o in self.index.row_origins(row, labels))
        self.current = replace(slide.provenance if slide else Provenance(), origins=origins)
        if slide:
            slide._provenance = replace(slide.provenance,
                origins=tuple(dict.fromkeys((*slide.provenance.origins, *origins))))

    def paragraph(self, paragraph):
        origin = self.index.paragraphs[paragraph._p]
        self.current = replace(self.current, origins=(replace(origin, source_slide_id=self.current.source_slide_id),))


ACTIVE = ContextVar('word_source_capture', default=None)


@contextmanager
def finalizing_slide(slide):
    """Validate against the owner slide, restoring lookahead only on success.

    Missing content is located at the containing slide, not an invented text
    range. On failure the extraction handler must still see this owner context.
    """
    capture = ACTIVE.get()
    if capture is None:
        yield
        return
    lookahead = capture.current
    capture.current = replace(slide.provenance, header=slide.header,
                              slide_type=slide.slide_type)
    try:
        yield
    except ValueError as error:
        if id(slide) in capture.invalid_slides:
            # A blocked label structure already explains why this slide cannot
            # be interpreted; suppress dependent button/body validation cascades.
            capture.current = lookahead
            return
        from ..diagnostics import CURRENT
        report = CURRENT.get()
        if report is None:
            raise
        report.source_error(error, capture.current, 'SLIDE_STRUCTURE')
        report.skipped.append('Invalid source slide ' + str(capture.current.source_slide_id) +
                              ' excluded from later validation.')
        capture.invalid_slides.add(id(slide))
        capture.current = lookahead
    else:
        capture.current = lookahead


def finish_slide(slide):
    """Add semantic context after recognition; retain each object's physical origins."""
    root = slide.provenance
    slide._provenance = replace(root, header=slide.header, slide_type=slide.slide_type)
    def visit(value, path):
        if isinstance(value, list):
            for i, item in enumerate(value):
                visit(item, (*path, str(i)))
        elif isinstance(value, SourceModel):
            origins = value.provenance.origins
            if hasattr(value, 'body') and value.body:
                origins = union_origins([b for b in value.body if isinstance(b, SourceModel)]) or origins
            value._provenance = replace(value.provenance, origins=origins,
                source_slide_id=root.source_slide_id, header=slide.header,
                slide_type=slide.slide_type, context=path)
            for name in type(value).model_fields:
                visit(getattr(value, name), (*path, name))
    for name in type(slide).model_fields:
        visit(getattr(slide, name), (name,))


def runtime_source_map(raw_slides):
    entries = []
    assets = {}
    for slide in raw_slides:
        values = slide.quiz_questions if slide.slide_type == 'quiz' else [slide]
        for value in values or []:
            entries.append({'runtime_position': len(entries), **asdict(value.provenance)})
        # Retain nested semantic paths independently of runtime JSON conversion.
        def fields(value, path=()):
            if isinstance(value, list):
                return [entry for i, item in enumerate(value) for entry in fields(item, (*path, str(i)))]
            if isinstance(value, SourceModel):
                return [{'path': path, **asdict(value.provenance)}] + [
                    entry for name in type(value).model_fields
                    for entry in fields(getattr(value, name), (*path, name))]
            return []
        for entry in entries[-len(values or []):] if values else []:
            entry['fields'] = fields(slide)
        # Inventory image/PDF references with their containing source fields.
        def visit(value, path=()):
            if isinstance(value, list):
                for i, item in enumerate(value):
                    visit(item, (*path, str(i)))
            elif isinstance(value, SourceModel):
                for name in type(value).model_fields:
                    item = getattr(value, name)
                    if item and isinstance(item, str) and (name in ('image', 'pdf') or name.endswith(('_image', '_pdf'))):
                        candidates = tuple(o for o in slide.provenance.origins
                                           if o.field == 'image')
                        exact = tuple(o for o in candidates if ' '.join(o.text.replace('\u00a0', ' ').split()) == item)
                        origins = exact or value.provenance.origins
                        assets.setdefault(item, []).append({'runtime_positions': list(range(
                            len(entries)-len(values or []), len(entries))),
                            'path': (*path, name), 'precision': 'paragraph' if exact else 'containing_content',
                            **asdict(replace(value.provenance,
                            origins=origins or value.provenance.origins))})
                    else:
                        visit(item, (*path, name))
        visit(slide)
    return {'runtime': entries, 'assets': assets}
