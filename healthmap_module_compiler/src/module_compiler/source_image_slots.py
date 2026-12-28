"""Inventory existing rendered image roles, using original row provenance.

Semantic indexes describe a role within an immutable source owner; they never
replace physical-cell/document identity. Filename equality is not association.
"""
from collections import Counter


def inventory_slots(inventory, module):
    slots = {}
    for cell in inventory['image_cells']:
        key = cell['origin']['cell_id']
        entry = dict(cell_id=key, role=None, label=None, supported=False,
                     reason='No single existing runtime image role is established.')
        slots[key] = entry
        if len(cell['owners']) != 1:
            continue
        owner = cell['owners'][0]
        kind = owner['slide_type']
        roles = set()
        for content in cell['semantic_content']:
            path = content['path']
            if not path:
                continue
            position = content['runtime_position']
            if kind == 'panel' and path[0] == 'body':
                roles.add(('panel_image', None, position))
            if kind == 'engage1':
                if path[0] == 'engage1_intro':
                    roles.add(('engage1_intro', None, position))
                elif path[0] == 'engage1_items' and len(path) > 1:
                    roles.add(('engage1_item', int(path[1]), position))
            if kind == 'engage2':
                if path[0] == 'engage2_intro':
                    roles.add(('engage2_intro', None, position))
                elif path[0] == 'engage2_layers' and len(path) > 1:
                    roles.add(('engage2_layer', int(path[1]), position))
        if len(roles) != 1:
            if kind == 'decision':
                entry['reason'] = 'Decision has no rendered image field in the existing runtime.'
            continue
        role, index, position = next(iter(roles))
        slide = module.slides[position]
        label = {'panel_image': 'Panel image', 'engage1_intro': 'Engage 1 introduction',
                 'engage1_item': 'Engage 1 item', 'engage2_intro': 'Engage 2 introduction',
                 'engage2_layer': 'Engage 2 layer'}[role]
        if role == 'engage1_item':
            label += ': ' + slide.items[index].label
        entry.update(role=dict(kind=role, index=index), label=label, supported=True,
                     owner=owner['source_slide_id'], runtime_position=position, reason='')
    # Continuation rows supplying one item, Panel's last-row-wins alias and
    # shared/merged ownership do not establish independently rendered images.
    bearing = {c['origin']['cell_id'] for c in inventory['image_cells'] if c['references'] or c['occurrence_ids']}
    counts = Counter((s.get('owner'), str(s['role'])) for s in slots.values()
                     if s['supported'] and s['cell_id'] in bearing)
    for slot in slots.values():
        if slot['supported'] and counts[(slot['owner'], str(slot['role']))] > 1:
            slot.update(supported=False, reason='Several source image cells share this runtime image role; clarify the Word source.')
    return slots


def runtime_image(module, slot):
    slide = module.slides[slot['runtime_position']]
    kind, index = slot['role']['kind'], slot['role']['index']
    if kind == 'panel_image':
        return slide.image
    if kind in {'engage1_intro', 'engage2_intro'}:
        return slide.intro_image
    if kind == 'engage1_item':
        return slide.items[index].image
    if kind == 'engage2_layer':
        return slide.layers[index].image


def verify_corrections(report, module):
    inventory = report.inventory.thumbnails.data(report.source_map)
    slots = inventory_slots(inventory, module)
    for cell_id, correction in report.source_corrections.items():
        slot = slots.get(cell_id, {})
        if (not slot.get('supported') or slot.get('role') != correction.get('semantic_role')
                or slot.get('owner') != correction['owner']['source_slide_id']
                or runtime_image(module, slot) != correction['alias']):
            report.add('IMAGE_CONFIRMATION_INVALID', 'A confirmed image role could not be verified after runtime expansion.',
                       category='asset', correction='Clarify the source image role and refresh the evidence.')
