"""Read-only selection/attempt views; never changes correction eligibility."""
from .image_selections import read_json
from hashlib import sha256
import json


def navigation_target(state, slot):
    offer = state['offers'][slot]
    identity = [state['document_hash'], offer['owner']['source_slide_id'], offer['cell_id']]
    return 'image-' + sha256(json.dumps(identity).encode('utf-8')).hexdigest()[:24]


def selection_view(build, resolve):
    diagnostics = read_json(build, 'diagnostics.json')
    attempt = read_json(build, 'confirmed_corrections.json') if (build / 'confirmed_corrections.json').is_file() else None
    if attempt:
        retrieved = {r['reference'] for r in read_json(build, 'asset_selections.json') if r['retrieved']} if (build / 'asset_selections.json').is_file() else set()
        applied = [dict(c, location=c['origin'], header=c['owner']['header'], role_label=c.get('role_label', 'Panel image'))
                   for c in attempt['corrections'].values() if c['alias'] in retrieved]
        if (build / 'module_output.zip').is_file() and diagnostics['errors'] == 0 and len(applied) == len(attempt['corrections']):
            return dict(mode='applied', build_id=attempt['origin'], applied=applied,
                        offers=[], count=len(applied))
        build = resolve(attempt['origin'])
    state = read_json(build, 'image_selections.json')
    context = read_json(build, 'selection_context.json')
    offers = []
    for slot, offer in state['offers'].items():
        candidates = [dict(id=key, filename=c['filename'], source=c['source'],
                           relative_path=c['relative_path'], label=c['label'], preview=c.get('preview'), browser_preview=c.get('browser_preview'))
                      for key,c in offer['candidates'].items()]
        selected = state['confirmed'].get(slot)
        candidates = [c for c in candidates if not c.get('browser_preview')
                      or (selected and c['id'] == selected['candidate_id'])]
        offers.append(dict(id=slot, header=offer['owner']['header'], reference=offer['reference'],
                           navigation_id=navigation_target(state, slot),
                           role_label=offer.get('role_label', 'Panel image'), browser=offer.get('browser', False),
                           diagnostic=offer['diagnostic'], location=offer['origin'], thumbnail=offer['thumbnail'],
                           candidates=candidates, selected=selected,
                           selected_name=next((c['filename'] for c in candidates if selected and c['id'] == selected['candidate_id']), None)))
    selected_cells = {state['offers'][slot]['cell_id'] for slot in state['confirmed']}
    remaining, other = set(), 0
    for index,d in enumerate(diagnostics['diagnostics']):
        if d['severity'] != 'error':
            continue
        if d['code'].startswith(('IMAGE_', 'ASSET_')):
            origins = d.get('provenance', {}).get('origins', [])
            image_origins = [o for o in origins if o.get('field') == 'image']
            cells = {o['cell_id'] for o in (image_origins or origins) if o.get('cell_id')}
            remaining.update(cells - selected_cells if not attempt else cells)
            if not cells:
                remaining.add('diagnostic:' + str(index))
        else:
            other += 1
    return dict(mode='failed' if attempt else 'source_review' if state['attempts'] else 'pending',
                build_id=build.name, revision=state['revision'], csrf=state['csrf'], offers=offers,
                count=len(state['confirmed']), remaining=len(remaining), other=other,
                shared_enabled=bool(context['shared']), shared_error=context['settings_error'],
                ready=bool(state['confirmed']) and not remaining and not other,
                latest=next(reversed(state['attempts'].values())) if state['attempts'] else None)
