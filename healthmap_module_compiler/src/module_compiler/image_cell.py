"""Conservative interpretation of image paragraphs using the build's media index."""
from dataclasses import asdict, replace
import unicodedata


def interpret_image_cell(cell, capture, slide, normalize):
    # Observation is independent of asset lookup and must include empty cells.
    try:
        capture.index.thumbnails.image_cell(cell, capture, slide, normalize)
    except Exception as error:
        capture.index.thumbnails.issues.append('Image-cell context unavailable: ' + type(error).__name__)
    from .diagnostics import CURRENT
    report = CURRENT.get()
    if report is None or not hasattr(report, 'asset_index'):
        return None  # Preserve standalone extraction without filesystem context.
    from .image_selections import apply_cell
    confirmed = apply_cell(cell, capture, slide, report)
    if confirmed is not None:
        return confirmed
    paragraphs = [(p, normalize(p.text)) for p in cell.paragraphs]
    entries = [(p, text) for p, text in paragraphs if text]
    def origin(p):
        location = replace(capture.index.paragraphs[p._p], field='image',
                           source_slide_id=slide.provenance.source_slide_id)
        return replace(slide.provenance, origins=(location,))
    report.source_map.setdefault('image_cells', []).append([
        {'text': p.text, 'candidate': text, 'provenance': asdict(origin(p))}
        for p, text in paragraphs])
    unique = list(dict.fromkeys(text for _, text in entries))
    if len(unique) <= 1:
        return unique
    matches = {text: report.asset_index.choose(text) for text in unique}
    valid = [text for text in unique if len(matches[text]) == 1]
    def reject(kind):
        slots = report.source_map.setdefault('rejected_image_cells', {})
        physical = capture.index.cells[cell._tc]
        key = str(physical.block) + ':' + str(physical.cell_id)
        slots[key] = {'kind': kind, 'references': unique,
                      'provenance': [asdict(origin(p)) for p, text in entries]}
        return []  # Rejected cells never supply an arbitrary runtime reference.
    if len({matches[text][0] for text in valid}) > 1:
        locations = tuple(o for p, text in entries if text in valid
                          for o in origin(p).origins)
        report.add('IMAGE_CELL_COMPETING',
                   'Image cell contains competing valid references: ' + '; '.join(valid) + '.',
                   category='asset', original='; '.join(valid),
                   provenance=replace(slide.provenance, origins=locations),
                   correction='Choose the intended image reference for this cell. If both images are required, place them in separate supported content rows. Remove unused references and stray punctuation from the original Word cell.')
        return reject('ambiguous')
    # The legacy slot is the first reference. A unique later reference is only
    # recoverable when everything preceding it is proven harmless stray text.
    retained = unique[0] if unique[0] in valid else (valid[0] if len(valid) == 1 else None)
    def harmless(text):
        return (all(unicodedata.category(c).startswith('P') for c in text)
                or (len(text) == 1 and text.isalpha()))
    def stray(text):
        # Brackets, paths and command-like punctuation are never stray recovery.
        return (not matches[text] and harmless(text)
                and not any(c in text for c in '[]{}<>/\\:=@#'))
    first_meaningful = next((text for text in unique if not stray(text)), None)
    def trailing_plain(text):
        # A positional compatibility heuristic, not a claim about author intent.
        # Dot/extension, path and command syntax deliberately fail this test.
        return (retained == first_meaningful and unique.index(text) > unique.index(retained)
                and not matches[text] and not report.asset_index.suggestions(text)
                and any(c.isalpha() for c in text)
                and all(c.isalpha() or c.isspace() or c in "-'\u2019," for c in text))
    chosen = matches[retained][0][1].name if retained else None
    rejected = []
    for p, text in entries:
        if text == retained:
            continue  # Never label the verified retained reference as invalid.
        if retained and stray(text):
            report.add('IMAGE_STRAY_TEXT_IGNORED',
                       'Ignored accidental image-cell text "' + text + '"; selected asset ' + chosen + '.',
                       severity='warning', category='source document', original=text,
                       provenance=origin(p), correction='Remove the accidental text from the original Word image cell.')
        elif retained and trailing_plain(text):
            report.add('IMAGE_UNUSED_TRAILING_TEXT',
                       'Retained asset ' + chosen + '; trailing image-cell text "' + text + '" was unused.',
                       severity='warning', category='source document', original=text,
                       provenance=origin(p),
                       correction='Review the unused text in the original Word image cell. Legacy first-reference compatibility was applied; confirm the retained asset is intended.')
        else:
            rejected.append((p, text))
    if rejected:
        locations = tuple(o for p, text in rejected for o in origin(p).origins)
        text = '; '.join(text for p, text in rejected)
        report.add('IMAGE_CELL_UNCLEAR', 'Additional image-cell content requires clarification: ' + text,
                   category='source document', original=text,
                   provenance=replace(slide.provenance, origins=locations),
                   correction='Clarify the intended image for this row and remove only accidental text. Keep legitimate images in their existing separate content rows.'
                   + ''.join(report.asset_index.suggestions(text) for p, text in rejected if not matches[text]))
    return reject('unresolved') if rejected else [retained]
