"""Read-only presentation of diagnostics; never changes collection or source data."""
from dataclasses import asdict, is_dataclass
import json
import re


def record(value):
    return asdict(value) if is_dataclass(value) else value


def question_number(provenance):
    path = provenance.get('context', ())
    if 'quiz_questions' in path:
        index = path.index('quiz_questions') + 1
        if index < len(path) and str(path[index]).isdigit():
            return int(path[index]) + 1
    return None


def describe(diagnostic):
    d = record(diagnostic)
    p = d.get('provenance', {})
    code, problem = d['code'], d['explanation']
    correction = d.get('correction')
    lower = problem.lower()
    title = {'source document': 'Invalid source content', 'asset': 'Asset problem',
             'configuration': 'Configuration problem', 'file processing': 'File processing error',
             'internal compiler failure': 'Internal compiler error'}.get(d['category'], 'Compilation diagnostic')
    excerpt = None
    if code in ('STRUCTURAL_HEADER_RECOVERED', 'STRUCTURAL_COLUMN_RECOVERED',
                'STRUCTURAL_UNRECOGNIZED', 'STRUCTURAL_AMBIGUOUS', 'STRUCTURAL_MISSING'):
        title = {'STRUCTURAL_HEADER_RECOVERED': 'Header label recovered',
                 'STRUCTURAL_COLUMN_RECOVERED': 'Column label recovered',
                 'STRUCTURAL_UNRECOGNIZED': 'Unrecognized structural label',
                 'STRUCTURAL_AMBIGUOUS': 'Ambiguous column labels',
                 'STRUCTURAL_MISSING': 'Missing required structural label'}[code]
        excerpt = d.get('original')
    elif code == 'IMAGE_SLOT_UNSUPPORTED':
        title = 'Image location needs Word clarification'
    elif code == 'IMAGE_USER_CONFIRMED':
        title = 'Image reference corrected by user selection'
    elif code == 'IMAGE_EXACT_RECOVERED':
        title = 'Exact image reference recovered'
        problem = 'Image recovered successfully. No further correction is required for this build.'
        correction = (correction or '').replace('Replace the original Word image reference with ',
                     'To prevent this warning in future compilations, update the original Word filename to ')
    elif code == 'IMAGE_REFERENCE_MISSING':
        title = 'Missing image filename'
        problem = 'This image has a thumbnail but no filename.'
        correction = 'Enter the correct filename in the original Word image cell and recompile. Clarify the intended role of the image if needed.'
        if 'Suggested filenames:' in (d.get('correction') or ''):
            correction += ' Suggested filenames: ' + d['correction'].split('Suggested filenames:', 1)[1].split('. Correct the image filename', 1)[0].strip()
    elif code == 'ASSET_NOT_FOUND':
        title = 'Unresolved image reference'
        if ' Visual evidence:' in (correction or ''):
            suggestions = ''
            if 'Suggested filenames:' in correction:
                suggestions = correction.split('Suggested filenames:', 1)[1].split('. Correct the image filename', 1)[0].strip()
            correction = ('Compare the embedded thumbnail with the suggested assets. '
                          + ('Suggested filenames: ' + suggestions + '. ' if suggestions else '')
                          + 'Enter the correct filename in the original Word document and recompile. Suggestions require author verification.')
        reference = d.get('original')
        if reference is not None:
            problem = 'Image reference "' + reference + '" could not be found.'
            excerpt = reference
            correction = correction or 'Check the image reference, uploaded assets folder, and shared library availability.'
            if reference and not any(c.isalnum() for c in reference):
                title = 'Unresolved punctuation in image column'
                correction = 'Review whether this character is accidental text or an intended image reference. Correct the Word cell or include the intended asset.'
    elif code == 'IMAGE_STRAY_TEXT_IGNORED':
        title = 'Accidental image-cell text ignored'
    elif code == 'IMAGE_UNUSED_TRAILING_TEXT':
        title = 'Unused trailing image-cell text'
    elif code == 'IMAGE_CELL_COMPETING':
        title = 'Competing image references'
    elif code == 'IMAGE_CELL_UNCLEAR':
        title = 'Image cell needs clarification'
    elif code == 'ASSET_AMBIGUOUS':
        title = 'Ambiguous asset reference'
    elif code == 'ASSET_OUTPUT_COLLISION':
        title = 'Asset output filename collision'
    elif code == 'ASSET_RETRIEVAL_FAILED':
        title = 'Asset could not be retrieved'
    elif code in ('SHARED_LIBRARY_UNAVAILABLE', 'SHARED_SETTINGS_UNREADABLE'):
        title = 'Shared asset library unavailable'
    elif code == 'QUIZ_ANSWER_INVALID':
        number = question_number(p)
        subject = f'Question {number}' if number else 'This question'
        title = 'Invalid quiz answer'
        if 'missing an answer:' in lower:
            title, problem = 'Missing correct answer', subject + ' does not specify which answer is correct.'
        elif 'empty answer:' in lower:
            problem = subject + ' has an empty correct-answer declaration.'
        elif 'conflicting answer:' in lower:
            problem = subject + ' specifies conflicting correct answers.'
        elif 'invalid answer:' in lower:
            problem = subject + ' has a malformed correct-answer declaration.'
        correction = correction or 'Check the Answer: declaration against the authored answer options.'
        if title == 'Missing correct answer':
            correction = 'Add Answer: followed by the correct authored option letter in the English answer cell. For an option-free True/False question, use True or False.'
    elif code in ('SLIDE_STRUCTURE', 'SLIDE_INVALID'):
        kind = p.get('slide_type')
        if kind == 'engage1':
            title, problem = 'Invalid Engage 1 structure', 'The content sections and buttons on this Engage 1 slide need review.'
            correction = 'Ensure each content section has a corresponding [Button] entry in the appropriate order. Do not guess which label is missing.'
            if 'no buttons' in lower:
                title, problem = 'Missing Engage 1 button', 'This Engage 1 slide has no button labels.'
            elif ('sections' in lower and 'buttons' in lower) or 'mismatch' in lower:
                title = 'Engage 1 button mismatch'
            elif 'no content' in lower:
                problem, correction = 'This Engage 1 slide has no required content.', 'Add the introduction and content sections required by the authored slide.'
        elif kind == 'engage2':
            title, problem = 'Invalid Engage 2 structure', 'This Engage 2 slide needs introductory content and at least one reveal layer.'
            correction = 'Check the introduction and add the required reveal-layer content in Word.'
        elif kind == 'decision':
            title, problem = 'Invalid Decision slide', 'This Decision slide does not have the required content or two buttons.'
            correction = 'Provide the required body content and exactly two [Button] entries.'
    elif code == 'QUIZ_QUESTION_INVALID':
        title, problem = 'Invalid quiz question', 'This question does not meet the required quiz structure.'
        if 'empty prompt' in lower:
            title, problem = 'Missing question text', 'This question has no prompt.'
            correction = 'Add the authored question text before the answer options.'
        elif 'has no questions' in lower:
            title, problem = 'Missing quiz questions', 'This quiz has no readable authored questions.'
            correction = 'Check the question and English answer columns in the quiz table.'
        elif 'at least 2 options' in lower:
            title, problem = 'Missing answer options', 'This question needs at least two answer options.'
        elif 'invalid option' in lower:
            title, problem = 'Invalid answer option', 'An answer option is empty or lacks a valid option letter.'
        elif 'duplicate option id' in lower:
            title, problem = 'Repeated option letter', 'More than one answer option uses the same letter.'
        elif 'does not match an authored option letter' in lower:
            title, problem = 'Invalid quiz answer', 'The correct-answer declaration does not match an available option letter.'
        correction = correction or 'Check that the question has a prompt, at least two nonempty options with distinct letters, and a matching Answer: declaration.'
    elif code == 'QUIZ_COMMAND_CONFLICT':
        title = 'Conflicting final quiz instructions'
    elif code == 'ASSET_DUPLICATE_STEM':
        title = 'Ambiguous asset names'
        excerpt = d.get('original')
    elif code == 'ASSET_PROCESSING_FAILED':
        title = 'Image processing error'
        excerpt = d.get('original')
    elif code in ('IMAGE_INPUT_LIMIT', 'IMAGE_ANIMATION_LIMIT',
                  'IMAGE_ANIMATION_UNSUPPORTED', 'SVG_UNSAFE'):
        title = {'IMAGE_INPUT_LIMIT': 'Image exceeds source safety limits',
                 'IMAGE_ANIMATION_LIMIT': 'Animation exceeds safety limits',
                 'IMAGE_ANIMATION_UNSUPPORTED': 'Animation cannot be preserved',
                 'SVG_UNSAFE': 'Unsafe or unsupported SVG image'}[code]
        excerpt = d.get('original')
    if code in ('QUIZ_QUESTION_INVALID', 'QUIZ_ANSWER_INVALID') and title != 'Missing correct answer':
        desired = 'answer' if code == 'QUIZ_ANSWER_INVALID' else 'question'
        source = next((o.get('text') for o in p.get('origins', ())
                       if o.get('field') == desired and o.get('text')), None)
        if source:
            excerpt = source[:240] + ('...' if len(source) > 240 else '')
    return {'title': title, 'problem': problem, 'correction': correction, 'excerpt': excerpt}


def position(d):
    positions = []
    for o in d.get('provenance', {}).get('origins', ()):
        block = o.get('block')
        if isinstance(block, int) and block >= 0:
            positions.append((block, *(o.get(key) if isinstance(o.get(key), int) else -1
                                       for key in ('row', 'column', 'paragraph'))))
    return min(positions) if positions else (float('inf'), 0, 0, 0)


def location(d):
    p = d.get('provenance', {})
    header = p.get('header') or 'Source location unavailable'
    match = re.fullmatch(r'quiz_(.+)_(inline|application|final)', header, re.IGNORECASE)
    if match:
        middle, scope = match.groups()
        header = scope.capitalize() + ' quiz' + (' ' + middle if middle.isdigit() else '')
    elif header.lower().startswith('header:'):
        header = header.split(':', 1)[1].strip()
    origins = p.get('origins', ())
    # Display only equivalent containing locations once. Full original locations
    # remain intact in technical details, including paragraph/run coordinates.
    structural = d['code'] in ('SLIDE_STRUCTURE', 'SLIDE_INVALID', 'COMPILER_FAILURE')
    unique = {}
    for o in origins:
        key = (o.get('block'), o.get('cell_id'), o.get('paragraph'))
        if structural:
            key = (o.get('block'), o.get('source_slide_id'))
        unique.setdefault(key, o)
    fields = {o.get('field') for o in unique.values()}
    number = question_number(p)
    context = [f'Question {number}'] if number else []
    labels = {'image': 'Image column', 'answer': 'English answer column', 'question': 'English question column', 'notes': 'Notes column'}
    if len(fields) == 1 and next(iter(fields), None) in labels:
        context.append(labels[next(iter(fields))])
    elif structural and p.get('slide_type') in ('engage1', 'engage2', 'decision'):
        context.append({'engage1': 'Engage 1 slide', 'engage2': 'Engage 2 slide', 'decision': 'Decision slide'}[p['slide_type']])
    tables = sorted({o['table']+1 for o in unique.values() if isinstance(o.get('table'), int)})
    if tables:
        context.append('Word table' + ('s ' if len(tables) > 1 else ' ') + ', '.join(map(str, tables)))
    if len(unique) > 1:
        context.append(f'{len(unique)} source locations')
    return header, ' / '.join(context)


def correction_offers(diagnostic, state=None):
    """Match only controls actually offered for this diagnostic's source cells.

    Accept the private state or its read-only presentation. Visual suggestions
    alone never establish correction eligibility.
    """
    state = state or {}
    if state.get('mode') == 'applied':
        return []
    if diagnostic['code'] not in {'ASSET_NOT_FOUND', 'IMAGE_REFERENCE_MISSING'}:
        return []
    offers = state.get('offers', {})
    offers = offers.items() if isinstance(offers, dict) else ((o['id'], o) for o in offers)
    cells = {o.get('cell_id') for o in diagnostic.get('provenance', {}).get('origins', ())
             if o.get('field') == 'image' and o.get('cell_id')}
    return [(key, offer) for key, offer in offers
            if offer.get('cell_id', offer.get('location', {}).get('cell_id')) in cells
            and diagnostic.get('original') in {offer['reference'], offer['diagnostic']}
            and (offer.get('candidates') or offer.get('browser'))]


def diagnostic_priority(diagnostic, state=None):
    if diagnostic['severity'] != 'error':
        return 3
    matches = correction_offers(diagnostic, state)
    cells = {o.get('cell_id') for o in diagnostic.get('provenance', {}).get('origins', ())
             if o.get('field') == 'image' and o.get('cell_id')}
    offered = {offer.get('cell_id', offer.get('location', {}).get('cell_id')) for _, offer in matches}
    if cells and cells <= offered:
        return 2
    code = diagnostic['code']
    if code == 'IMAGE_SLOT_UNSUPPORTED':
        return 0  # Source role clarification; absence of suggestions is not this case.
    if (diagnostic['category'] == 'source document'
            and not code.startswith('ASSET_')
            and code not in {'IMAGE_REFERENCE_MISSING', 'COMPILER_FAILURE'}):
        return 0
    return 1


def present_report(data, success=False, failed=False, correction_state=None):
    data = data or {}
    items = []
    navigation_counts = {}
    for diagnostic in data.get('diagnostics', ()):
        header, context = location(diagnostic)
        text = describe(diagnostic)
        if success and data.get('errors') == 0 and diagnostic['code'] == 'IMAGE_USER_CONFIRMED':
            text['correction'] = (text['correction'] or '').replace(
                'The selected asset is included when this build succeeds.',
                'The selected asset has been included in the compiled module.')
        evidence = data.get('visual_evidence', {}).get(diagnostic.get('original'))
        visual = visual_presentation(diagnostic, evidence) if evidence else None
        if visual:
            text['excerpt'] = None  # Reference is already in the problem/status.
            text['problem'] = visual['problem']
            text['correction'] = visual['correction']
        from hashlib import sha256
        identity = sha256(json.dumps(diagnostic, sort_keys=True, ensure_ascii=True).encode('utf-8')).hexdigest()[:24]
        count = navigation_counts.get(identity, 0)
        navigation_counts[identity] = count + 1
        items.append({**text, 'severity': diagnostic['severity'], 'header': header,
                      'diagnostic': diagnostic,
                      'navigation_id': 'diagnostic-' + identity + ('-' + str(count) if count else ''),
                      'context': context, 'technical': json.dumps(dict(diagnostic=diagnostic, visual_evidence=evidence) if evidence else diagnostic, indent=2, ensure_ascii=False),
                      'position': position(diagnostic),
                      'priority': diagnostic_priority(diagnostic, correction_state),
                      'offer_ids': [key for key, _ in correction_offers(diagnostic, correction_state)],
                      'visual': visual})
    items.sort(key=lambda item: (item['priority'], item['position']))
    headings = ('Correct document errors in Word', 'Resolve asset and processing blockers',
                'Review image corrections', 'Review warnings')
    groups = [dict(id='diagnostic-group-' + str(priority), title=title, priority=priority,
                   items=[item for item in items if item['priority'] == priority])
              for priority, title in enumerate(headings)]
    groups = [group for group in groups if group['items']]
    incomplete = None
    if data and not data.get('validation_complete', True):
        if any(d['code'] == 'COMPILER_FAILURE' for d in data.get('diagnostics', ())):
            incomplete = 'An unexpected failure prevented further processing. Only results from completed checks are available.'
        else:
            incomplete = 'Independent content was checked where possible. Invalid content could not undergo later checks, and compilation stopped before publication.'
    return {'items': items, 'groups': groups,
            'word_first': any(i['priority'] == 0 for i in items) and any(i['priority'] == 2 for i in items),
            'asset_workflow': any(i['severity'] == 'error' and
                                  i['diagnostic']['code'] in {'ASSET_NOT_FOUND', 'IMAGE_REFERENCE_MISSING', 'ASSET_AMBIGUOUS'}
                                  for i in items),
            'errors': data.get('errors', 0), 'warnings': data.get('warnings', 0),
            'module': data.get('module', {}), 'incomplete': incomplete,
            'meaningful_annotations': bool(items and data.get('annotation', {}).get('status') == 'available'
                                          and data.get('annotation', {}).get('comments', 0) > 0)}


def visual_presentation(diagnostic, evidence):
    """View-only copy; raw matching evidence remains in reports/details."""
    recovered = diagnostic['code'] == 'IMAGE_EXACT_RECOVERED' and evidence.get('retrieved') is True
    candidates = [dict(c) for c in evidence.get('candidates', [])]
    names = ', '.join('"' + c['filename'] + '"' for c in candidates)
    missing = diagnostic['code'] == 'IMAGE_REFERENCE_MISSING'
    if recovered:
        problem = 'Image recovered successfully.'
        correction = ('Update the original Word filename to ' + names + ' to prevent this warning in future compilations.')
        for candidate in candidates:
            candidate['label'] = 'Exact image match'
    elif diagnostic['code'] == 'IMAGE_SLOT_UNSUPPORTED':
        problem = 'This source structure does not establish an independently rendered image location.'
        correction = 'Clarify the image location in the original Word document. A filename alone cannot add an unsupported runtime image role.'
    elif missing:
        problem = 'This image has a thumbnail but no filename.'
        correction = 'Compare the images, then enter the correct filename in the original Word image cell and recompile. Clarify the intended role of the image if needed.'
    else:
        problem = 'Image reference "' + (diagnostic.get('original') or '') + '" could not be found.'
        correction = ('Compare the images. If a suggested image is correct, replace the filename in the original Word document with '
                      + names + ' and recompile.' if names else 'Enter the intended asset filename in the original Word document and recompile.')
    limitations = evidence.get('limitations', [])
    notices = []
    if limitations and not recovered:
        notices.append('Image verification is incomplete; automatic recovery was not possible.')
    if any('association' in reason or 'target' in reason for reason in limitations) and not recovered:
        notices.append('The intended role of this image needs clarification.')
    # Keep useful filename-only suggestions distinct, excluding visual duplicates.
    filename_suggestions = []
    raw = diagnostic.get('correction') or ''
    marker = ' Possible filenames (suggestions only; correct the Word reference): '
    if marker in raw and not recovered:
        labels = raw.split(marker, 1)[1].split(' Visual evidence:', 1)[0]
        filename_suggestions = [label for label in labels.split('; ')
                                if not any(c['relative_path'] in label for c in candidates)]
    return dict(evidence, candidates=candidates, recovered=recovered, missing=missing,
                unsupported_slot=diagnostic['code'] == 'IMAGE_SLOT_UNSUPPORTED',
                original=diagnostic.get('original'), problem=problem, correction=correction,
                notices=notices, filename_suggestions=filename_suggestions,
                classification='Exact image match' if recovered else evidence.get('classification'))


def comment_text(diagnostic):
    d = record(diagnostic)
    text = describe(d)
    lines = [d['severity'].capitalize() + ': ' + text['title'], '', text['problem']]
    if text['correction']:
        lines.extend(['', 'How to fix: ' + text['correction']])
    lines.extend(['', 'Code: ' + d['code']])
    return '\n'.join(lines)
