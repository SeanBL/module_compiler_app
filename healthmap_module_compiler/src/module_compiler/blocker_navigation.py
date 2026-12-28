"""Read-only outstanding-action navigation; diagnostic totals remain intact."""
from .diagnostic_presentation import present_report, position, correction_offers
from .selection_presentation import navigation_target


def location_key(origins):
    return tuple(10**12 if value == float('inf') else value
                 for value in position({'provenance': {'origins': origins}}))


def guidance(data, state=None, skip_confirmed=True):
    targets = {}
    confirmed = (state or {}).get('confirmed', {}) if skip_confirmed else {}
    for item in present_report(data, correction_state=state)['items']:
        d = item['diagnostic']
        if d['severity'] != 'error':
            continue
        origins = d.get('provenance', {}).get('origins', [])
        images = [o for o in origins if o.get('field') == 'image' and o.get('cell_id')]
        remaining = []
        if d['code'] in {'ASSET_NOT_FOUND', 'IMAGE_REFERENCE_MISSING'} and images:
            for origin in images:
                match = next(((key, offer) for key, offer in correction_offers(d, state)
                              if offer['cell_id'] == origin['cell_id']), None)
                if match:
                    key, offer = match
                    if key not in confirmed:
                        target = navigation_target(state, key)
                        targets[target] = dict(id=target, position=location_key([offer['origin']]), priority=2, manual=False)
                else:
                    remaining.append(origin)
            if not remaining:
                continue
        else:
            remaining = origins
        target = item['navigation_id']
        targets[target] = dict(id=target, position=location_key(remaining), priority=item['priority'], manual=True)
    ordered = sorted(targets.values(), key=lambda t: (t['priority'], t['position']))
    return dict(targets=ordered, ready=not ordered and bool(confirmed),
                first=ordered[0]['id'] if ordered else 'recompile-module' if confirmed else None)


def after_confirmation(data, state, slot):
    result = guidance(data,state)
    if not result['targets']:
        return 'recompile-module' if result['ready'] else 'correction-review'
    # Continue after the confirmed slot in the same priority sequence. Manual
    # blockers remain reachable through wraparound and Next unresolved issue.
    all_targets = guidance(data, state, skip_confirmed=False)['targets']
    current = navigation_target(state, slot)
    index = next((i for i, target in enumerate(all_targets) if target['id'] == current), -1)
    remaining = {t['id'] for t in result['targets']}
    following = all_targets[index + 1:] + all_targets[:index + 1]
    return next((t['id'] for t in following if t['id'] in remaining), result['targets'][0]['id'])
