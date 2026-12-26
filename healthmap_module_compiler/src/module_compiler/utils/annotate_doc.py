"""Native Word comments on a separate copy, resolved only by verified provenance."""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import tempfile
import zipfile

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from docx.oxml.ns import qn

from ..models.provenance import WordSourceIndex

AUTHOR = 'HealthMAP Module Compiler'


@dataclass(frozen=True)
class AnnotationResult:
    status: str
    comments: int = 0
    unlocated: int = 0


class SourceResolver:
    def __init__(self, doc):
        self.doc = doc
        self.index = WordSourceIndex(doc)
        self.paragraphs = {}
        self.cells = {}
        for element, location in self.index.paragraphs.items():
            key = (location.block, location.cell_id, location.paragraph)
            self.paragraphs[key] = (Paragraph(element, doc), location)
            self.cells.setdefault((location.block, location.cell_id), []).append((Paragraph(element, doc), location))

    def resolve(self, origin):
        key = (origin.block, origin.cell_id, origin.paragraph)
        candidate = self.paragraphs.get(key)
        if candidate:
            paragraph, actual = candidate
            # Verify against the untouched inventory, even after runs are split.
            if (actual.text != origin.text or actual.table != origin.table or
                actual.row != origin.row or actual.column != origin.column or
                actual.row_span != origin.row_span or actual.column_span != origin.column_span):
                return None
            if paragraph_runs(paragraph):
                return paragraph, actual, 'paragraph'
            for parent_paragraph, parent_location in self.cells.get((origin.block, origin.cell_id), []):
                if paragraph_runs(parent_paragraph):
                    return parent_paragraph, parent_location, 'cell'
            return None
        # Cell-only provenance must verify the whole original cell text and geometry.
        if origin.cell_id and origin.paragraph is None:
            for element, actual in self.index.cells.items():
                if (actual.table == origin.table and (actual.block, actual.cell_id, actual.text, actual.row, actual.column,
                    actual.row_span, actual.column_span) == (origin.block, origin.cell_id, origin.text,
                    origin.row, origin.column, origin.row_span, origin.column_span)):
                    for paragraph, location in self.cells.get((origin.block, origin.cell_id), []):
                        if paragraph_runs(paragraph):
                            return paragraph, location, 'cell'
        return None


def paragraph_runs(paragraph):
    """Include hyperlink runs without traversing drawings or nested text boxes."""
    result = []
    for item in paragraph.iter_inner_content():
        if isinstance(item, Run):
            result.append(item)
        else:
            result.extend(item.runs)
    return [run for run in result if run.text or run._r.xpath('./w:drawing | ./w:pict')]


def range_runs(paragraph, start, end):
    """Split text-only runs; preserve rPr and surrounding author comment anchors.

    Complex runs are never rewritten. If an exact split cannot be made safely,
    the caller uses a containing-paragraph comment without exact highlighting.
    """
    runs = paragraph.runs
    if (not 0 <= start < end <= len(paragraph.text) or
            ''.join(r.text for r in runs) != paragraph.text):
        return None
    offsets = []
    offset = 0
    for run in runs:
        offsets.append((run, offset, offset+len(run.text)))
        offset += len(run.text)
    # Zero-text runs have no text interval. They may carry drawings, author
    # comment references, field markers, or other XML and must remain untouched.
    overlapping = [(r, a, b) for r, a, b in offsets if b > a and a < end and b > start]
    # Only text-only runs can participate in exact highlighting. A mixed-content
    # run makes this range unsuitable, even if its text is fully selected.
    for run, a, b in overlapping:
        if (run._r.getparent() is not paragraph._p or any(
                child.tag not in (qn('w:rPr'), qn('w:t')) for child in run._r)):
            return None
    selected = []
    replacements = []
    for run, a, b in overlapping:
        cuts = sorted({0, len(run.text), max(0, start-a), min(len(run.text), end-a)})
        if len(cuts) == 2:
            selected.append(run)
            continue
        if len(cuts) < 2:
            return None
        text = run.text
        fragments = []
        for left, right in zip(cuts, cuts[1:]):
            if not left < right:
                return None
            clone = deepcopy(run._r)
            replacement = Run(clone, paragraph)
            replacement.text = text[left:right]
            fragments.append(replacement)
            if a+left >= start and a+right <= end:
                selected.append(replacement)
        if not fragments or ''.join(r.text for r in fragments) != text:
            return None
        replacements.append((run, fragments))
    # All fragments are prepared off-document before the first mutation. An
    # unsafe or empty plan above cannot leave earlier runs partially replaced.
    for run, fragments in replacements:
        for replacement in fragments:
            run._r.addprevious(replacement._r)
        run._r.getparent().remove(run._r)
    return selected or None


def generate_annotated_doc(input_path: Path, output_path: Path, error_slide_id=None, *,
                           diagnostics=(), require_annotations=False) -> AnnotationResult:
    """No legacy numbering or header-text lookup. All indexes refer to the original.

    Structure/missing-content errors receive one containing-source comment per
    source slide. Other diagnostics receive one comment per distinct paragraph.
    Unknown locations remain exclusively in the diagnostic text report.
    """
    input_path, output_path = Path(input_path), Path(output_path)
    if input_path.resolve() == output_path.resolve():
        raise ValueError("Annotation output must be separate from the original document")
    doc = Document(str(input_path))
    resolver = SourceResolver(doc)
    count = 0
    unlocated = 0
    seen = set()
    for diagnostic in diagnostics:
        found = False
        broad = diagnostic.code in ('SLIDE_STRUCTURE', 'SLIDE_INVALID', 'COMPILER_FAILURE')
        groups = set()
        for origin in diagnostic.provenance.origins:
            target = resolver.resolve(origin)
            if target is None:
                continue
            paragraph, actual, precision = target
            runs = paragraph_runs(paragraph)
            if not runs:
                continue
            group = (origin.source_slide_id, origin.block) if broad else (actual.block, actual.cell_id, actual.paragraph)
            if diagnostic.code == 'IMAGE_CELL_COMPETING':
                group = (actual.block, actual.cell_id)  # One primary comment per physical cell.
            if group in groups:
                continue
            groups.add(group)
            selected = None
            if not broad and precision == 'paragraph':
                text_range = origin.text_range
                if text_range is None and origin.runs and tuple(origin.runs) == actual.runs and actual.text:
                    text_range = (0, len(actual.text))
                if text_range is not None:
                    start, end = text_range
                    if 0 <= start < end <= len(actual.text):
                        selected = range_runs(paragraph, start, end)
            anchor = selected or runs
            location_note = 'verified original text range' if selected else 'containing ' + ('slide/section' if broad else precision)
            identity = (diagnostic.code, diagnostic.severity, diagnostic.explanation,
                        diagnostic.correction, id(paragraph._p), tuple(origin.text_range) if origin.text_range is not None else None)
            if identity in seen:
                found = True
                continue
            seen.add(identity)
            from ..diagnostic_presentation import comment_text
            text = comment_text(diagnostic)
            text += '\nLocation: ' + location_note + '.'
            doc.add_comment(anchor, text=text, author=AUTHOR, initials='MC')
            if selected:
                color = WD_COLOR_INDEX.PINK if diagnostic.severity == 'error' else WD_COLOR_INDEX.YELLOW
                for run in selected:
                    # An overlapping error must not be downgraded by a later warning.
                    if run.font.highlight_color != WD_COLOR_INDEX.PINK:
                        run.font.highlight_color = color
            count += 1
            found = True
        if not found:
            unlocated += 1
    if require_annotations and not count:
        return AnnotationResult('no_verified_locations', 0, unlocated)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output_path.parent, suffix='.docx', delete=False) as file:
            temporary = Path(file.name)
        doc.save(temporary)
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ValueError('Invalid annotation archive')
        Document(str(temporary))
        temporary.replace(output_path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return AnnotationResult('available', count, unlocated)
