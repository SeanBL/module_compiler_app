"""Private source-bound confirmations; no client path or reference is authority."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets

from PIL import Image
from io import BytesIO
from .visual_matching import read_local, safe_path
from .image_validation import decode_static_preview as _decode


def read_json(build, name):
    return json.loads(read_local(build, build / name, 32 * 1024 * 1024))


def write_json(build, name, data):
    path = build / name
    temporary = path.with_name(path.name + '.' + secrets.token_hex(8) + '.tmp')
    temporary.write_text(json.dumps(data, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def tree_identity(root):
    return {p.relative_to(root).as_posix(): sha256(read_local(root, p)).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def retain_context(build, document, shared, formatting, settings_error):
    context = dict(document=document.relative_to(build).as_posix(),
                   document_hash=sha256(read_local(build, document)).hexdigest(),
                   assets=tree_identity(build / 'work/input/assets'),
                   resources=tree_identity(build / 'work/input/resources'),
                   shared=str(shared) if shared is not None else None,
                   formatting=formatting, settings_error=settings_error)
    if (build / 'upload/upload.zip').is_file():
        context['upload_hash'] = sha256(read_local(build, build / 'upload/upload.zip', 256 * 1024 * 1024)).hexdigest()
    write_json(build, 'selection_context.json', context)
    return context


def publish_offers(recovery):
    build = recovery.report.build_dir
    if not (build / 'selection_context.json').exists():
        return
    context = read_json(build, 'selection_context.json')
    if (build / 'image_selections.json').exists():
        state = read_json(build, 'image_selections.json')
    else:
        state = dict(origin=build.name, document_hash=context['document_hash'], revision=0,
                     csrf=secrets.token_hex(32), offers={}, confirmed={}, attempts={})
    inventory = recovery.inventory
    for key, evidence in recovery.records.items():
        for cell in inventory['image_cells']:
            refs = cell['references']
            if evidence.get('cell_id') != cell['origin']['cell_id']:
                continue
            if evidence.get('retrieved'):
                state['offers'] = {s:o for s,o in state['offers'].items() if o['cell_id'] != cell['origin']['cell_id']}
                continue
            slot = recovery.slots.get(cell['origin']['cell_id'], {})
            if (not slot.get('supported') or len(cell['owners']) != 1
                    or len(cell['occurrence_ids']) != 1 or len(refs) > 1
                    or cell['origin']['row_span'] != 1 or cell['origin']['column_span'] != 1
                    or not cell['semantic_content'] or len(cell['associations']) != 1
                    or cell['associations'][0]['state'] not in {'same_paragraph', 'single_cell_pair', 'missing_reference'}):
                continue
            owner = cell['owners'][0]
            reference = refs[0]['candidate'] if refs else None
            if reference and recovery.index.choose(reference):
                continue
            slot_id = next((s for s,o in state['offers'].items() if o['cell_id'] == cell['origin']['cell_id']), None) or secrets.token_hex(16)
            offer = state['offers'].setdefault(slot_id, dict(cell_id=cell['origin']['cell_id'],
                origin=cell['origin'], owner=owner, reference=reference, diagnostic=key,
                semantic_role=slot['role'], role_label=slot['label'],
                thumbnail=inventory['occurrences'][next(i for i,o in enumerate(inventory['occurrences'])
                    if o['id'] == cell['occurrence_ids'][0])]['media_id'], candidates={}))
            for candidate in evidence.get('candidates', []):
                if candidate['status'] != 'readable' or Path(candidate['filename']).suffix.lower() not in {'.png','.jpg','.jpeg','.webp','.gif'}:
                    continue
                _, _, root, path = next(c for c in recovery.matcher.candidates if
                    c[0]['source'] == candidate['source'] and c[0]['relative_path'] == candidate['relative_path'])
                if any(c['path'] == str(path) for c in offer['candidates'].values()):
                    continue
                offer['candidates'][secrets.token_hex(16)] = dict(candidate, root=str(root), path=str(path))
    write_json(build, 'image_selections.json', state)


@contextmanager
def locked(build):
    path = build / 'selection.lock'
    path.open('x').close()
    try:
        yield
    finally:
        path.unlink()


def validate_input(build, state):
    context = read_json(build, 'selection_context.json')
    if (state['origin'] != build.name or state['document_hash'] != context['document_hash']
            or sha256(read_local(build, build / context['document'])).hexdigest() != state['document_hash']
            or tree_identity(build / 'work/input/assets') != context['assets']
            or tree_identity(build / 'work/input/resources') != context['resources']):
        raise ValueError('Retained input changed; upload a new package. Corrections cannot transfer.')
    if context.get('upload_hash') and sha256(read_local(build, build / 'upload/upload.zip', 256 * 1024 * 1024)).hexdigest() != context['upload_hash']:
        raise ValueError('Retained archive changed')
    return context


from .storage_coord import operation


@operation
def confirm(build, state, slot_id, candidate_id):
    validate_input(build, state)
    offer = state['offers'][slot_id]
    diagnostics = read_json(build, 'diagnostics.json')['diagnostics']
    if not any(d['severity'] == 'error' and d['code'] in {'ASSET_NOT_FOUND', 'IMAGE_REFERENCE_MISSING'}
               and d.get('original') in {offer['reference'], offer['diagnostic']}
               and any(o.get('cell_id') == offer['cell_id'] for o in d.get('provenance', {}).get('origins', []))
               for d in diagnostics):
        raise ValueError('The source diagnostic does not authorize an unresolved-image correction')
    candidate = offer['candidates'][candidate_id]
    blob = read_local(Path(candidate['root']), Path(candidate['path']))
    if sha256(blob).hexdigest() != candidate['content_id']:
        raise ValueError('Candidate changed; refresh evidence in a new build and confirm again.')
    image = _decode(blob)
    image.close()
    directory = build / 'work/confirmed-images'
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = directory / (candidate_id + Path(candidate['filename']).suffix.lower())
    snapshot.write_bytes(blob)
    state['confirmed'][slot_id] = dict(candidate_id=candidate_id, snapshot=snapshot.relative_to(build).as_posix(),
                                       content_id=candidate['content_id'], confirmation='explicit_user_selection')


def prepare(build, target, state):
    context = validate_input(build, state)
    corrections = {}
    for slot_id, selected in state['confirmed'].items():
        offer = state['offers'][slot_id]
        candidate = offer['candidates'][selected['candidate_id']]
        blob = read_local(build, build / selected['snapshot'])
        if sha256(blob).hexdigest() != selected['content_id']:
            raise ValueError('Confirmed snapshot changed; confirmation must be renewed.')
        directory = target / 'confirmed' / selected['content_id']
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / candidate['filename']
        path.write_bytes(blob)
        corrections[offer['cell_id']] = dict(offer, alias='confirmed_' + slot_id,
            path=str(path), content_id=selected['content_id'], source=candidate['source'],
            filename=candidate['filename'], slot_id=slot_id, origin_build=build.name,
            document_hash=context['document_hash'])
        if 'semantic_role' not in offer:
            # Accepted C.1 manifests could only authorize a single Panel slot.
            # The fresh runtime inventory still verifies this role on replay.
            if offer['owner']['slide_type'] != 'panel':
                raise ValueError('Legacy correction role requires refreshed evidence')
            corrections[offer['cell_id']].update(semantic_role=dict(kind='panel_image', index=None), role_label='Panel image')
    write_json(target, 'confirmed_corrections.json', dict(origin=build.name, revision=state['revision'], corrections=corrections))
    return context, corrections


def carry_confirmations(build, target, previous):
    """Refresh only reuses consent when source and candidate identity persist."""
    write_json(target, 'selection_parent.json', dict(origin=build.name, method='refreshed_evidence'))
    if not (target / 'image_selections.json').is_file():
        return
    state = read_json(target, 'image_selections.json')
    if state['document_hash'] != previous['document_hash']:
        raise ValueError('Refreshed source identity changed')
    for old_slot, confirmed in previous['confirmed'].items():
        old_offer = previous['offers'][old_slot]
        old_candidate = old_offer['candidates'][confirmed['candidate_id']]
        for slot, offer in state['offers'].items():
            if offer['cell_id'] != old_offer['cell_id'] or offer['reference'] != old_offer['reference']:
                continue
            for candidate_id, candidate in offer['candidates'].items():
                if (candidate['content_id'] == confirmed['content_id']
                        and candidate['source'] == old_candidate['source']
                        and candidate['relative_path'] == old_candidate['relative_path']):
                    # Re-read the newly discovered candidate and verify it rather
                    # than silently transferring consent to changed bytes.
                    confirm(target, state, slot, candidate_id)
                    break
    # Browser candidates may be outside freshly generated visual suggestions.
    # Re-discover only in the new build's retained roots, inspect current bytes,
    # then use ordinary confirm if the exact previous identity still survives.
    for old_slot, selected in previous['confirmed'].items():
        old_offer = previous['offers'][old_slot]
        old_candidate = old_offer['candidates'][selected['candidate_id']]
        for slot, offer in state['offers'].items():
            if (slot in state['confirmed'] or not offer.get('browser')
                    or offer['cell_id'] != old_offer['cell_id'] or offer['reference'] != old_offer['reference']):
                continue
            from .asset_browser import catalogue, inspect
            entry = next((e for e in catalogue(target).values()
                          if e['source'] == old_candidate['source']
                          and e['relative_path'] == old_candidate['relative_path']), None)
            if entry:
                try:
                    candidate_id, _ = inspect(target, state, slot, entry, 768)
                    if offer['candidates'][candidate_id]['content_id'] == selected['content_id']:
                        confirm(target, state, slot, candidate_id)
                except (OSError, ValueError):
                    pass  # Unavailable or changed evidence cannot retain consent.
    state['revision'] += 1
    write_json(target, 'image_selections.json', state)


def apply_cell(cell, capture, slide, report):
    physical = capture.index.cells[cell._tc]
    correction = getattr(report, 'source_corrections', {}).get(physical.cell_id)
    if correction is None:
        return None
    if correction['reference'] and report.asset_index.choose(correction['reference']):
        raise ValueError('The authored filename now resolves or is ambiguous; refresh evidence instead of overriding filename rules')
    refs = [p.text.strip() for p in cell.paragraphs if p.text.strip()]
    images = list(cell._tc.iter('{http://schemas.openxmlformats.org/drawingml/2006/main}blip'))
    if (slide.slide_type not in {'panel','engage1','engage2'} or physical.row_span != 1 or physical.column_span != 1
            or refs != ([correction['reference']] if correction['reference'] else [])
            or len(images) != correction.get('drawing_count', 1)
            or slide.provenance.source_slide_id != correction['owner']['source_slide_id']):
        raise ValueError('Confirmed image source association could not be revalidated')
    report.applied_corrections[correction['alias']] = correction
    return [correction['alias']]
