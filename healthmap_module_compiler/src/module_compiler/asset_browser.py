"""Private, build-scoped browser evidence; confirmation remains image_selections.confirm."""
from hashlib import sha256
from pathlib import Path
import secrets
import threading
from PIL import Image
from .image_selections import read_json, write_json
from .visual_matching import read_local, safe_path
from .image_validation import decode_static_preview as _decode
from .source_image_slots import inventory_slots

RASTER = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
# Full accepted masters can reach 20 MP. Decode one gallery preview at a time.
DECODERS = threading.BoundedSemaphore(1)


def publish_slots(report, index):
    build = report.build_dir
    if (not any(d.severity == 'error' and d.code in {'ASSET_NOT_FOUND', 'IMAGE_REFERENCE_MISSING'} for d in report.items)
            or not report.inventory or not hasattr(report, 'selection_module')):
        return
    inventory = report.inventory.thumbnails.data(report.source_map)
    slots = inventory_slots(inventory, report.selection_module)
    eligible = []
    for cell in inventory['image_cells']:
        slot = slots[cell['origin']['cell_id']]
        refs = cell['references']
        drawings = cell['occurrence_ids']
        if (not slot['supported'] or len(cell['owners']) != 1 or len(refs) > 1
                or len(drawings) > 1 or cell['origin']['row_span'] != 1
                or cell['origin']['column_span'] != 1
                or (not refs and not drawings)
                or any(a['state'] == 'uncertain' for a in cell['associations'])):
            continue
        reference = refs[0]['candidate'] if refs else None
        if reference and index.choose(reference):
            continue
        diagnostic = next((d for d in report.items if d.severity == 'error'
            and d.code in {'ASSET_NOT_FOUND', 'IMAGE_REFERENCE_MISSING'}
            and (d.original == reference or reference is None)
            and any(o.cell_id == cell['origin']['cell_id'] for o in d.provenance.origins)), None)
        if diagnostic:
            eligible.append((cell, slot, reference, diagnostic.original))
    if not eligible or not (build/'selection_context.json').is_file():
        return
    context = read_json(build, 'selection_context.json')
    state = read_json(build, 'image_selections.json') if (build/'image_selections.json').is_file() else dict(
        origin=build.name, document_hash=context['document_hash'], revision=0,
        csrf=secrets.token_hex(32), offers={}, confirmed={}, attempts={})
    for cell, slot, reference, diagnostic in eligible:
        key = next((k for k,o in state['offers'].items() if o['cell_id'] == cell['origin']['cell_id']), secrets.token_hex(16))
        offer = state['offers'].setdefault(key, dict(cell_id=cell['origin']['cell_id'],
            origin=cell['origin'], owner=cell['owners'][0], reference=reference,
            diagnostic=diagnostic, semantic_role=slot['role'], role_label=slot['label'],
            thumbnail=None, candidates={}))
        offer.update(browser=True, drawing_count=len(cell['occurrence_ids']))
    write_json(build, 'image_selections.json', state)


def catalogue(build):
    """Discover once, without image reads; roots come only from retained context."""
    if (build/'browser_catalogue.json').is_file():
        return read_json(build, 'browser_catalogue.json')
    from .asset_resolution import AssetIndex
    from .diagnostics import DiagnosticReport
    context = read_json(build, 'selection_context.json')
    uploaded = build/'work/input/assets'
    shared = Path(context['shared']) if context['shared'] else None
    if shared is not None:
        try:
            safe_path(shared, shared)
        except (ValueError, OSError):
            shared = None
    index = AssetIndex(uploaded, shared,
                       str.casefold, DiagnosticReport(build))
    # Browser discovery includes nested uploaded folders, without changing resolver precedence.
    index.scan(uploaded, 'uploaded', recursive=True)
    entries = {}
    for source, path in sorted({item for group in index.exact.values() for item in group}):
        root = index.shared if source == 'shared' else uploaded
        try:
            safe_path(root, path)
            relative = path.relative_to(root).as_posix()
        except (ValueError, OSError):
            continue
        key = secrets.token_hex(16)
        entries[key] = dict(id=key, source=source, filename=path.name,
            relative_path=relative, folder=str(Path(relative).parent).replace('\\', '/'),
            supported=path.suffix.lower() in RASTER, root=str(root), path=str(path))
    write_json(build, 'browser_catalogue.json', entries)
    return entries


def inspect(build, state, slot, entry, size):
    if not state['offers'][slot].get('browser') or not entry['supported']:
        raise ValueError('Unsupported selection')
    blob = read_local(Path(entry['root']), Path(entry['path']))
    digest = sha256(blob).hexdigest()
    candidate_id = sha256((entry['source']+'\0'+entry['relative_path']+'\0'+digest).encode()).hexdigest()[:32]
    preview = candidate_id + '-' + str(size)
    directory = build/'work/browser-previews'
    directory.mkdir(parents=True, exist_ok=True)
    target = directory/(preview+'.png')
    if not target.is_file():
        with DECODERS:
            image = _decode(blob)
            try:
                image.thumbnail((size,size), Image.Resampling.LANCZOS)
                temporary = directory/(preview+'.'+secrets.token_hex(8)+'.tmp')
                image.save(temporary, 'PNG')
                temporary.replace(target)
            finally:
                image.close()
    if size == 768:  # Gallery scanning must not create correction cards.
        state['offers'][slot]['candidates'][candidate_id] = dict(entry, content_id=digest,
            label='Manually browsed; identity not independently verified', preview=None, browser_preview=preview)
        write_json(build, 'image_selections.json', state)
    return candidate_id, preview
