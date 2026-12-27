"""Build-local diagnostics; technical exceptions stay in failure.log."""
from contextvars import ContextVar
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Literal
import json
from .models.provenance import Provenance
from .build_workspace import record_failure

Severity = Literal['error', 'warning', 'information']
Category = Literal['source document', 'asset', 'configuration', 'file processing', 'internal compiler failure']


@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: Severity
    category: Category
    stage: str
    explanation: str
    correction: str | None = None
    provenance: Provenance = Provenance()
    original: str | None = None


class CompilationBlocked(RuntimeError):
    pass


CURRENT = ContextVar('compilation_diagnostics', default=None)


class DiagnosticReport:
    def __init__(self, build_dir: Path):
        self.build_dir = build_dir
        self.stage = 'input'
        self.items = []
        self.skipped = []
        self.source_map = {'complete': False, 'document': [], 'source_slides': []}
        self.completed = []
        self.context = Provenance()
        self.primary = None
        self.inventory = None
        self.annotation = {"status": "not_generated"}
        self.module = {}

    def add(self, code, explanation, *, severity='error', category='source document',
            correction=None, provenance=None, original=None):
        item = Diagnostic(code, severity, category, self.stage, explanation,
                          correction, provenance or Provenance(), original)
        if not any((d.code, d.explanation, d.provenance, d.original, d.severity) ==
                   (item.code, item.explanation, item.provenance, item.original, item.severity) for d in self.items):
            self.items.append(item)

    def source_error(self, error, provenance, code='SOURCE_INVALID'):
        error.source_provenance = provenance
        if self.primary is None:
            self.primary = error
        message = str(error)
        corrections = (
            ('missing an Answer:', 'Restore Answer: followed by the correct authored option letter, or True/False for an option-free True/False question.'),
            ('empty Answer:', 'Supply the correct authored option letter after Answer:, or True/False where applicable.'),
            ('invalid Answer:', 'Use Answer: followed by the correct option letter or True/False; keep explanation text on a separate line.'),
            ('conflicting Answer:', 'Keep one unambiguous correct-answer declaration; resolve the conflicting values.'),
            ('does not match an authored option letter', 'Set Answer: to an option letter present in this question.'),
            ('Module title:', 'Add the required Module title: field to the document.'),
            ('Module id:', 'Add the required Module id: field to the document.'),
            ('no buttons', 'Add the required [button] labels for the content sections.'),
            ('exactly 2 buttons', 'Provide exactly two [button] entries on this Decision slide.'),
            ('no content blocks', 'Add the required body content to this slide.'),
            ('missing intro', 'Add introductory content before the reveal layers.'),
            ('reveal layer', 'Provide at least one reveal layer after the introduction.'),
            ('at least 2 options', 'Provide at least two answer options with distinct option letters.'),
            ('duplicate option id', 'Give each answer option a distinct letter.'),
            ('correct_option_id not found', 'Set Answer: to one of the option letters present in this question.'),
        )
        correction = next((action for trigger, action in corrections if trigger in message), None)
        self.add(code, message, provenance=provenance,
                 correction=correction,
                 original='\n'.join(o.text for o in provenance.origins) or None)

    def block(self):
        if any(d.severity == 'error' for d in self.items):
            if self.primary is not None:
                self.primary.source_index = self.inventory
            raise CompilationBlocked('Compilation blocked: ' + '; '.join(
                d.explanation for d in self.items if d.severity == 'error')) from self.primary

    def snapshot(self, inventory=None, slides=None, mapping=None):
        if inventory is not None:
            self.inventory = inventory
            self.source_map['document'] = [asdict(o) for o in inventory.locations]
        if slides is not None:
            self.source_map['source_slides'] = [asdict(s.provenance) for s in slides]
        if mapping is not None:
            self.source_map.update(mapping)

    def failure(self, error):
        # Follow explicit exception chaining, preserving extraction inventory.
        cause = error
        root_error = error
        while cause is not None:
            root_error = cause
            self.snapshot(getattr(cause, 'source_index', None))
            if hasattr(cause, 'source_provenance'):
                origin = cause.source_provenance
                break
            cause = cause.__cause__
        else:
            origin = self.context
        if not isinstance(error, CompilationBlocked):
            if self.stage == 'extraction' and isinstance(root_error, ValueError):
                self.source_error(root_error, origin, 'DOCUMENT_INVALID')
            else:
                category = 'file processing' if isinstance(root_error, OSError) else 'internal compiler failure'
                self.add('COMPILER_FAILURE', 'The build could not complete during ' + self.stage + '.',
                         category=category, provenance=origin,
                         correction='Review the build failure.log; developer investigation may be required.')
        self.source_map['complete'] = False
        self.skipped.append('Validation/output after ' + self.stage + ' could not be completed.')
        error.diagnostic_report = self.data()
        self.persist()

    def data(self):
        return {'visual_evidence': getattr(self, 'visual_evidence', {}), 'asset_summary': getattr(self, 'asset_summary', None), 'build_id': self.build_dir.name, 'annotation': self.annotation, 'module': self.module, 'diagnostics': [asdict(d) for d in self.items],
                'errors': sum(d.severity == 'error' for d in self.items),
                'warnings': sum(d.severity == 'warning' for d in self.items),
                'validation_complete': not self.skipped,
                'completed_stages': self.completed, 'not_evaluated': self.skipped}

    def persist(self):
        # JSON is the one report representation; the web route renders a text download.
        if self.inventory is not None:
            try:
                self.source_map['thumbnails'] = self.inventory.thumbnails.persist(self.build_dir, self.source_map)
            except Exception:
                record_failure(self.build_dir, 'thumbnail persistence')
        for name, data in (('diagnostics.json', self.data()), ('source_map.json', self.source_map)):
            try:
                (self.build_dir / name).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
            except Exception:
                record_failure(self.build_dir, 'diagnostic persistence: ' + name)


def load_report(build_dir):
    try:
        return json.loads((build_dir / 'diagnostics.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def report_text(data):
    lines = [f"Build {data['build_id']}: {data['errors']} errors, {data['warnings']} warnings",
             'Validation complete: ' + str(data['validation_complete'])]
    annotation = data.get('annotation', {})
    if annotation.get('status') in ('unavailable', 'no_verified_locations'):
        lines.append('An annotated Word document could not be generated safely; use this text report.')
    if annotation.get('unlocated'):
        lines.append(str(annotation['unlocated']) + ' diagnostic(s) have no verified Word annotation location.')
    for item in data['diagnostics']:
        from .diagnostic_presentation import describe
        p = item['provenance']
        lines.append(describe(item)['title'])
        lines.extend(['', f"{item['severity'].upper()} {item['code']} ({item['stage']})",
                      ' / '.join(str(x) for x in (p['header'], p['source_slide_id'], *p['context']) if x),
                      item['explanation']])
        for location in p['origins']:
            lines.append('Source: ' + str(location['source_slide_id'] or 'document') +
                         (f"; table {location['table']+1}, row {location['row']+1}, column {location['column']+1}"
                          if location['table'] is not None else f"; block {location['block']+1}"))
        if item['original']:
            lines.append('Original: ' + item['original'])
        if item['correction']:
            lines.append('Correction: ' + item['correction'])
    lines.extend(['', 'Complete structured diagnostics:', json.dumps(data, indent=2, ensure_ascii=False)])
    return '\n'.join([*lines, *data['not_evaluated']])


def external_failure(build_dir, stage, error):
    """Archive failures occur after the compiler's scoped report has closed."""
    report = DiagnosticReport(build_dir)
    try:
        from .models.provenance import SourceLocation
        data = load_report(build_dir)
        if data:
            report.annotation = data.get('annotation', {'status': 'not_generated'})
            report.module = data.get('module', {})
            report.completed = data['completed_stages']
            report.skipped = data['not_evaluated']
            for item in data['diagnostics']:
                p = item['provenance']
                p['origins'] = tuple(SourceLocation(**o) for o in p['origins'])
                item['provenance'] = Provenance(**p)
                report.items.append(Diagnostic(**item))
        path = build_dir / 'source_map.json'
        if path.exists():
            report.source_map = json.loads(path.read_text(encoding='utf-8'))
        report.stage = stage
        report.failure(error)
    except Exception:
        record_failure(build_dir, 'external diagnostic persistence')
