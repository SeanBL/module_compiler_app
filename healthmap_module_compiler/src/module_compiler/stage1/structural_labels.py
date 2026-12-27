"""Contextual Word labels. Never rewrite authored content or infer column positions."""
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
import re

from ..diagnostics import CURRENT
from ..models.provenance import Provenance


def clean(text):
    return ' '.join(text.replace('\u00a0', ' ').split()).lower()


ALIASES = {
    'english': ('english', 'english text'),
    'image': ('image', 'images'),
    'notes': ('notes', 'notes and instructions', 'notes & instructions'),
    'button_labels': ('button', 'buttons', 'button label', 'button labels'),
}
QUIZ_ALIASES = {
    'question': ('english question', 'english questions'),
    'answer': ('english answer', 'english answers'),
    'notes': ALIASES['notes'],
}
DISPLAY = {'english': 'English Text', 'image': 'Image', 'notes': 'Notes and Instructions',
           'button_labels': 'Button Labels', 'question': 'English question', 'answer': 'English answer'}
# Previously ignored, legitimate parallel-language and unused answer columns.
IGNORED = {'answer', 'spanish', 'spanish text', 'translation', 'translations',
           'translated text', 'translated question', 'translated answer'}


def exact_roles(raw, quiz=False):
    text = clean(raw).split('/', 1)[0].strip()  # Existing bilingual-label convention.
    aliases = QUIZ_ALIASES if quiz else ALIASES
    exact = {role for role, values in aliases.items() if text in values}
    if exact or quiz:
        return exact
    if fuzzy_roles(text):
        return set()  # A misspelling of a known alias needs contextual recovery.
    # Keep legacy keyword-bearing labels, but refuse conflicting keywords.
    words = set(re.findall(r'[a-z]+', text))
    return {role for role, tokens in (('english', {'english'}), ('image', {'image', 'images'}),
            ('notes', {'notes'}), ('button_labels', {'button', 'buttons'})) if words & tokens}


def canonical_column(raw):
    roles = exact_roles(raw)
    return next(iter(roles)) if len(roles) == 1 else clean(raw).split('/', 1)[0].strip()


def label_evidence(row):
    # Boundary inference needs actual label aliases, not a keyword appearing in
    # an instructional sentence. Legacy keyword aliases remain valid once a
    # header has independently established the label-row context.
    return {role for cell in row.cells for role, aliases in ALIASES.items()
            if clean(cell.text).split('/', 1)[0].strip() in aliases}


def one_typo(text, expected):
    """One edit or adjacent transposition, with a similarity floor for short labels."""
    if len(text) < 4 or SequenceMatcher(None, text, expected).ratio() < .80:
        return False
    if len(text) == len(expected):
        differing = [i for i, (a, b) in enumerate(zip(text, expected)) if a != b]
        return (len(differing) == 1 or (len(differing) == 2
                and differing[1] == differing[0] + 1
                and text[differing[0]:differing[1]+1] == expected[differing[0]:differing[1]+1][::-1]))
    short, long = sorted((text, expected), key=len)
    return len(long) == len(short)+1 and any(long[:i]+long[i+1:] == short for i in range(len(long)))


def fuzzy_roles(raw, quiz=False):
    text = clean(raw).replace('&', 'and')
    aliases = QUIZ_ALIASES if quiz else ALIASES
    return {role for role, values in aliases.items() if any(
        one_typo(text, value.replace('&', 'and')) for value in values)}


@dataclass(frozen=True)
class HeaderPlan:
    header: str
    labels_at: int | None
    code: str | None = None
    prefix_end: int | None = None
    original: str | None = None


def header_plans(table):
    """Locate boundaries before consuming rows; uncertain structures never leak backwards."""
    plans = {}
    slide_hint = any(re.search(r'(?:^|\n)\s*slide type\s*=', c.text, re.I)
                     for row in table.rows for c in row.cells)
    for i, row in enumerate(table.rows):
        raw = row.cells[0].text
        text = ' '.join(raw.replace('\u00a0', ' ').split())
        next_row = table.rows[i+1] if i+1 < len(table.rows) else None
        roles = label_evidence(next_row) if next_row else set()
        supported = 'english' in roles or len(roles) >= 2
        # Preserve accepted Slide Header / Slide (Header) title semantics.
        if text.lower().startswith(('slide header', 'slide (header)')):
            plans[i] = HeaderPlan(text, i+1 if next_row else None)
            continue
        match = re.match(r'^\s*([A-Za-z]+)\s*([:\-\u2013\u2014])', raw)
        if match and match[1].lower() == 'header' and (match[2] == ':' or supported or
                                                     (i == 0 and (roles or slide_hint))):
            code = 'STRUCTURAL_HEADER_RECOVERED' if match[2] != ':' else None
            plans[i] = HeaderPlan('Header: ' + ' '.join(raw[match.end():].split()),
                                  i+1 if next_row else None, code, match.end(), match[0].strip())
        elif (match and len(roles) >= 2 and one_typo(match[1].lower(), 'header')
              and ('english' in roles or any(fuzzy_roles(c.text) == {'english'} for c in next_row.cells))):
            plans[i] = HeaderPlan('Header: ' + ' '.join(raw[match.end():].split()),
                                  i+1, 'STRUCTURAL_HEADER_RECOVERED', match.end(), match[0].strip())
        elif match and match[1].lower() == 'header' and i == 0:
            plans[i] = HeaderPlan(text, i+1 if next_row else None, 'STRUCTURAL_UNRECOGNIZED',
                                  match.end(), match[0].strip())
        elif (supported or (i == 0 and slide_hint)) and ((i == 0) or text.lower().startswith(('header', 'heder', 'haeder'))):
            # Evidence establishes a slide-shaped table, not an intended prefix.
            word = re.match(r'^\s*(?:header|heder|haeder)\b', raw, re.I)
            prefix = match or word
            plans[i] = HeaderPlan(text, i+1 if next_row else None,
                                  'STRUCTURAL_UNRECOGNIZED' if text else 'STRUCTURAL_MISSING',
                                  prefix.end() if prefix else None, prefix[0].strip() if prefix else text)
    if 0 not in plans and table.rows:
        first = table.rows[0]
        roles = label_evidence(first)
        if 'english' in roles and len(roles) >= 2:
            plans[0] = HeaderPlan('', 0, 'STRUCTURAL_MISSING', original='Header:')
    return plans


def label_provenance(cell, capture, slide=None, prefix_end=None, precise=True):
    source = slide.provenance if slide else Provenance()
    if precise and (len(cell.paragraphs) == 1 or prefix_end is not None):
        p = cell.paragraphs[0]
        origin = capture.index.paragraphs[p._p]
        if prefix_end is not None and prefix_end <= len(p.text):
            origin = replace(origin, text_range=(0, prefix_end))
        elif prefix_end is None and p.text.strip():
            origin = replace(origin, text_range=(0, len(p.text)))
    else:
        origin = capture.index.cells[cell._tc]
    origin = replace(origin, field='structural_label', source_slide_id=source.source_slide_id)
    return replace(source, origins=(origin,))


def diagnostic(code, text, cell, capture, slide=None, *, canonical=None, prefix_end=None, original=None):
    provenance = label_provenance(cell, capture, slide, prefix_end, precise=code != 'STRUCTURAL_MISSING')
    if code == 'STRUCTURAL_MISSING' and slide and not cell.text.strip() and not cell._tc.xpath('.//w:drawing | .//w:pict'):
        # An empty label cell has no Word comment anchor. Retain it as the
        # primary location and add its verified source header as a containing
        # structure, with no invented label text or character range.
        fallback = next((o for o in slide.provenance.origins if o.text.strip()), None)
        if fallback is not None:
            provenance = replace(provenance, origins=(*provenance.origins,
                replace(fallback, field='structural_label', text_range=None, runs=())))
    correction = ('Replace the original structural label with "' + canonical + '"; keep authored content unchanged.'
                  if canonical else 'Review the structural row. Use one unambiguous label per role: English Text, Image, Notes and Instructions; for quiz columns use English question and English answer.')
    warning = code.endswith('_RECOVERED')
    report = CURRENT.get()
    if report is None:
        if not warning:
            capture.current = provenance
            raise ValueError(text + ' ' + correction)
        return
    report.add(code, text, severity='warning' if warning else 'error', category='source document',
               correction=correction, provenance=provenance, original=original if original is not None else cell.text)
    if not warning and slide:
        if id(slide) not in capture.invalid_slides:
            report.skipped.append('Content in source slide ' + str(slide.provenance.source_slide_id)
                                  + ' could not be validated because its structural labels are invalid.')
        capture.invalid_slides.add(id(slide))


def header_diagnostic(plan, cell, capture, slide):
    if plan.code == 'STRUCTURAL_HEADER_RECOVERED':
        diagnostic(plan.code, f'Recovered header label "{plan.original}" as "Header:" using the following column-label row.',
                   cell, capture, slide, canonical='Header:', prefix_end=plan.prefix_end, original=plan.original)
    elif plan.code:
        diagnostic(plan.code, 'Missing Header: label before the column-label row.' if plan.code == 'STRUCTURAL_MISSING'
                   else f'Unrecognized structural header label "{plan.original}"; the following labels identify a slide-shaped table.',
                   cell, capture, slide, canonical='Header:', prefix_end=plan.prefix_end, original=plan.original)


def resolve_columns(row, content_rows, capture, slide, *, quiz=False):
    """Resolve only a verified label row. Unknown roles are never assigned by position."""
    physical = {}
    for i, cell in enumerate(row.cells):
        physical.setdefault(cell._tc, (i, cell))
    roles = {key: exact_roles(cell.text, quiz) for key, (_, cell) in physical.items()}
    anchors = {next(iter(value)) for value in roles.values() if len(value) == 1}
    required = {'question', 'answer'} if quiz else {'english'}
    recovered = {}
    unknown = []
    for key, (i, cell) in physical.items():
        if roles[key]:
            continue
        raw = clean(cell.text)
        if not raw and not any(i < len(r.cells) and (r.cells[i].text.strip() or
                r.cells[i]._tc.xpath('.//w:drawing | .//w:pict')) for r in content_rows):
            continue  # Existing empty spacer columns are intentionally ignored.
        if raw in IGNORED and (not quiz or i >= 2):
            continue
        candidates = fuzzy_roles(cell.text, quiz)
        sufficient = (len(anchors) >= 2 if not quiz else bool(anchors & {'question', 'answer'}))
        if len(candidates) == 1 and sufficient and not candidates & anchors:
            roles[key] = candidates
            recovered[key] = next(iter(candidates))
        else:
            unknown.append((key, candidates))
    occupied = {}
    for key, values in roles.items():
        for role in values:
            occupied.setdefault(role, []).append(key)
    conflicting = {key for keys in occupied.values() if len(keys) > 1 for key in keys}
    for key, values in roles.items():
        if len(values) > 1:
            conflicting.add(key)
    for key in conflicting:
        diagnostic('STRUCTURAL_AMBIGUOUS', f'Ambiguous or duplicate column label "{physical[key][1].text}"; roles must be unique.',
                   physical[key][1], capture, slide)
    for key, candidates in unknown:
        cell = physical[key][1]
        suggestions = ', '.join(DISPLAY[r] for r in sorted(candidates))
        diagnostic('STRUCTURAL_UNRECOGNIZED' if cell.text.strip() else 'STRUCTURAL_MISSING',
                   f'Unrecognized structural column label "{cell.text}".' + (f' Possible correction: {suggestions}.' if suggestions else '')
                   if cell.text.strip() else 'Missing structural label above authored content.', cell, capture, slide)
    missing = required - set(occupied)
    if missing and not unknown:
        diagnostic('STRUCTURAL_MISSING', 'Missing required structural label: ' + ', '.join(DISPLAY[r] for r in sorted(missing)) + '.',
                   row.cells[0], capture, slide)
    for key, role in recovered.items():
        if key not in conflicting:
            cell = physical[key][1]
            diagnostic('STRUCTURAL_COLUMN_RECOVERED', f'Recovered column label "{cell.text}" as "{DISPLAY[role]}" using the other recognized labels.',
                       cell, capture, slide, canonical=DISPLAY[role])
    result = [next(iter(roles[c._tc])) if len(roles[c._tc]) == 1 and c._tc not in conflicting else '' for c in row.cells]
    if quiz and (len(result) < 2 or result[:2] != ['question', 'answer']) and not (unknown or conflicting or missing):
        diagnostic('STRUCTURAL_AMBIGUOUS', 'Quiz labels conflict with the supported question/answer layout. Place English question first and English answer second.',
                   row.cells[0], capture, slide)
    return result


def quiz_label_row(row):
    texts = [c.text for c in row.cells]
    if any('\n' in t or '?' in t or re.search(r'answer\s*:', t, re.I) for t in texts[:2]):
        return False  # Authored questions and answer declarations are never corrected.
    return (any(exact_roles(t, True) & {'question', 'answer'} for t in texts[:2])
            or (len(texts) >= 2 and fuzzy_roles(texts[0], True) == {'question'}
                and fuzzy_roles(texts[1], True) == {'answer'}))
