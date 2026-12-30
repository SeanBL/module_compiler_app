"""Isolated authoring-package export. Never publishes a runtime module."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
import json
import os
import re
import secrets
import shutil
import zipfile
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from .image_selections import read_json, write_json, validate_input
from .visual_matching import read_local, safe_path
from .image_validation import decode_static_preview as _decode
from .models.provenance import WordSourceIndex
from .source_image_slots import inventory_slots
from .asset_resolution import AssetIndex
from .diagnostics import DiagnosticReport
from .compile_module import normalize_filename


def filesystem_path(path):
    """Internal export I/O path; never use this as an archive or display name.

    Do not resolve or normalize away '..': safe_path must still inspect lexical
    containment and every reparse point before reading retained material.
    """
    path = Path(path).absolute()
    if os.name != 'nt':
        return path
    value = str(path)
    if value.upper().startswith('\\\\?\\UNC\\') or re.match(r'^\\\\\?\\[A-Za-z]:\\', value):
        return path
    if value.startswith(('\\\\?\\', '\\\\.\\')):
        raise ValueError('Unsupported filesystem namespace.')
    if value.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + value[2:])
    return Path('\\\\?\\' + value)


def download_path(build, identity):
    """Verify the published record and bytes, returning only an internal path."""
    if not re.fullmatch(r'[a-f0-9]{32}', identity):
        raise ValueError('Invalid source export identity.')
    build = filesystem_path(build)
    directory = safe_path(build, build/'source_exports'/identity)
    record = read_json(directory, 'record.json')
    path = safe_path(build, directory/'revised_source.zip')
    if (record['origin'] != build.name
            or sha256(read_local(build, path, 512*1024*1024)).hexdigest() != record['zip_hash']):
        raise ValueError('Published source export identity changed.')
    return path


def download_filename(metadata=None):
    """Display-only Windows-safe name; export paths/identities are unchanged."""
    import unicodedata
    metadata = metadata or {}
    def component(value, fallback, limit):
        if not isinstance(value, (str, int)):
            value = ''
        value = unicodedata.normalize('NFC', str(value))
        value = ''.join(' ' if ch.isspace() else ch for ch in value)
        value = ''.join(ch for ch in value if not unicodedata.category(ch).startswith('C'))
        value = re.sub(r'[<>:"/\\|?*]', '_', value)
        value = re.sub(r'\s+', '_', value).strip(' ._') or fallback
        if re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', value, re.I):
            value = '_' + value
        result = ''
        for ch in value:
            if len((result+ch).encode('utf-16-le'))//2 > limit: break
            result += ch
        return result.rstrip(' .') or fallback
    prefix = 'REVISED_SOURCE_NOT_FOR_RELEASE_'
    module_id = component(metadata.get('module_id'), 'Unknown_ID', 32)
    title = component(metadata.get('module_title'), 'Untitled_Module', 180-len(prefix)-len(module_id.encode('utf-16-le'))//2-5)
    return prefix + module_id + '_' + title + '.zip'


def applied(build):
    build = filesystem_path(build)
    if not (build/'confirmed_corrections.json').is_file() or not (build/'module_output.zip').is_file():
        return None
    data = read_json(build, 'confirmed_corrections.json')
    retrieved = {r['reference'] for r in read_json(build, 'asset_selections.json') if r['retrieved']}
    if read_json(build, 'diagnostics.json')['errors'] or not data['corrections'] or any(
            c['alias'] not in retrieved for c in data['corrections'].values()):
        return None
    return data


def access(build):
    build = filesystem_path(build)
    immutable = applied(build)
    if immutable:
        name = 'source_export_access.json'
        if not (build/name).is_file():
            write_json(build, name, dict(csrf=secrets.token_hex(32), revision=immutable['revision']))
        return dict(read_json(build, name), count=len(immutable['corrections']))
    state = read_json(build, 'image_selections.json')
    return dict(csrf=state['csrf'], revision=state['revision'], count=len(state['confirmed'])) if state['confirmed'] else None


def evidence(build, resolve):
    build = filesystem_path(build)
    immutable = applied(build)
    context = read_json(build, 'selection_context.json')
    validate_input(build, dict(origin=build.name, document_hash=context['document_hash']))
    if immutable:
        origin = filesystem_path(resolve(immutable['origin']))
        corrections = [dict(c, blob=read_local(build, filesystem_path(c['path']))) for c in immutable['corrections'].values()]
        if any(c['document_hash'] != context['document_hash'] for c in corrections):
            raise ValueError('Applied corrections do not belong to this original document.')
        revision = immutable['revision']
    else:
        origin = build
        state = read_json(build, 'image_selections.json')
        validate_input(build, state)
        corrections = []
        for slot, selected in state['confirmed'].items():
            offer = state['offers'][slot]
            candidate = offer['candidates'][selected['candidate_id']]
            if selected.get('confirmation') != 'explicit_user_selection' or candidate['content_id'] != selected['content_id']:
                raise ValueError('Selection identity is invalid; confirm the image again.')
            corrections.append(dict(offer, slot_id=slot, filename=candidate['filename'], source=candidate['source'],
                content_id=selected['content_id'], blob=read_local(build, build/selected['snapshot'])))
        revision = state['revision']
    if not corrections:
        raise ValueError('Confirm an eligible image before exporting.')
    mapping = read_json(origin, 'source_map.json')
    inventory = mapping['thumbnails']
    if read_json(origin, 'selection_context.json')['document_hash'] != context['document_hash']:
        raise ValueError('Original source identity cannot be verified.')
    # Reuse the role inventory with immutable runtime/source provenance. Labels
    # are irrelevant here; fresh physical cells are checked against the DOCX below.
    positions = [c['runtime_position'] for cell in inventory['image_cells'] for c in cell['semantic_content']]
    class Labels:
        def __getitem__(self, index):
            return SimpleNamespace(label='')
    slides = [SimpleNamespace(items=Labels())
              for _ in range(max(positions, default=-1)+1)]
    slots = inventory_slots(inventory, SimpleNamespace(slides=slides))
    for c in corrections:
        slot = slots.get(c['cell_id'], {})
        if (not slot.get('supported') or slot['role'] != c.get('semantic_role')
                or slot['owner'] != c['owner']['source_slide_id']
                or sha256(c['blob']).hexdigest() != c['content_id']):
            raise ValueError('A source role or selected snapshot changed; refresh and confirm again.')
        image = _decode(c['blob']); image.close()
    return context, corrections, revision, inventory


def revise(blob, corrections):
    """Change w:t nodes only; preserve every other DOCX member byte-for-byte."""
    doc = Document(BytesIO(blob)); index = WordSourceIndex(doc)
    cells = {loc.cell_id:(element,loc) for element,loc in index.cells.items()}
    originals = {key:deepcopy(value[0]) for key,value in cells.items()}
    for c in corrections:
        cell, actual = cells[c['cell_id']]
        for key in ('block','table','row','column','row_span','column_span','text'):
            if getattr(actual,key) != c['origin'][key]:
                raise ValueError('Source cell changed; export cannot safely locate the image reference.')
        paragraphs = cell.findall(qn('w:p'))
        # Reject fields, hyperlinks, tracked changes and other ambiguous text
        # containers in an edited cell. Drawings/comment anchors remain untouched.
        allowed = {qn('w:pPr'),qn('w:r'),qn('w:commentRangeStart'),qn('w:commentRangeEnd'),qn('w:bookmarkStart'),qn('w:bookmarkEnd')}
        if any(child.tag not in allowed for p in paragraphs for child in p):
            raise ValueError('Complex image-cell content requires manual Word correction before export.')
        if list(cell.iter(qn('w:fldChar'))) or list(cell.iter(qn('w:instrText'))):
            raise ValueError('Fields in the image cell require manual Word correction before export.')
        texts = [t for p in paragraphs for r in p.findall(qn('w:r')) for t in r.findall(qn('w:t'))]
        reference = c['reference']
        content = ''.join(t.text or '' for t in texts)
        if reference:
            if content.strip() != reference:
                raise ValueError('Authored filename does not match the confirmed source reference.')
            runs = [r for p in paragraphs for r in p.findall(qn('w:r')) if r.findall(qn('w:t'))]
            if any(child.tag not in {qn('w:rPr'),qn('w:t')} for r in runs for child in r):
                raise ValueError('Complex filename runs require manual Word correction before export.')
            first = next(t for t in texts if t.text)
            for t in texts: t.text = c['export_name'] if t is first else ''
        else:
            if content.strip() or not paragraphs:
                raise ValueError('The missing-filename location is no longer empty.')
            run = OxmlElement('w:r'); text = OxmlElement('w:t'); text.text = c['export_name']; run.append(text)
            paragraphs[0].append(run)
    result = BytesIO()
    xml = doc.part.blob
    with zipfile.ZipFile(BytesIO(blob)) as source, zipfile.ZipFile(result,'w',zipfile.ZIP_DEFLATED) as target:
        for member in source.infolist(): target.writestr(member, xml if member.filename=='word/document.xml' else source.read(member))
    revised = result.getvalue(); reopened = WordSourceIndex(Document(BytesIO(revised)))
    edited = {c['cell_id']:c['export_name'] for c in corrections}
    for element, loc in reopened.cells.items():
        old_element, old = cells[loc.cell_id]
        if loc.cell_id in edited:
            if loc.text.strip() != edited[loc.cell_id]: raise ValueError('Revised reference validation failed.')
            # Remove only text from the comparison, proving preservation of
            # drawing/comment/formatting structures in edited cells.
            a,b = deepcopy(originals[loc.cell_id]),deepcopy(element)
            for node in (a,b):
                for t in node.iter(qn('w:t')): t.text=''
            if not next(c for c in corrections if c['cell_id']==loc.cell_id)['reference']:
                # Missing-name insertion adds exactly one ordinary text run.
                b.findall(qn('w:p'))[0].remove(b.findall(qn('w:p'))[0][-1])
            from lxml import etree
            if etree.tostring(a)!=etree.tostring(b): raise ValueError('Source structure preservation failed.')
        elif loc.text != old.text:
            raise ValueError('Unselected source content changed.')
    return revised


from .storage_coord import operation


def export(build, resolve):
    # Convert before lease acquisition as well as before package I/O. The
    # wrapper also handles immutable origin builds without rewriting manifests.
    return _export(filesystem_path(build), lambda name: filesystem_path(resolve(name)))


@operation
def _export(build, resolve):
    context, corrections, revision, inventory = evidence(build, resolve)
    root = build/'source_exports'; root.mkdir(exist_ok=True)
    safe_path(build, root)
    identity = secrets.token_hex(16); work = root/('.pending-'+identity); work.mkdir()
    try:
        package = work/'package'; package.mkdir()
        source_blob = read_local(build, build/context['document'])
        # Preserve ordinary original package extras/layout when an archive exists.
        archive_build, archive_context = build, context
        immutable = applied(build)
        if immutable and not context.get('upload_hash'):
            archive_build = resolve(immutable['origin'])
            archive_context = validate_input(archive_build, dict(origin=archive_build.name,
                                                               document_hash=context['document_hash']))
        if archive_context.get('upload_hash'):
            with zipfile.ZipFile(BytesIO(read_local(archive_build,archive_build/'upload/upload.zip',256*1024*1024))) as z:
                names=set(); total=0
                for item in z.infolist():
                    path=PurePosixPath(item.filename)
                    total+=item.file_size
                    if (path.is_absolute() or '..' in path.parts or '\\' in item.filename or ':' in item.filename
                            or path.as_posix().rstrip('/').casefold() in names or total>512*1024*1024
                            or (item.external_attr>>16)&0o170000==0o120000):
                        raise ValueError('Unsafe or ambiguous original ZIP structure; recreate the source package.')
                    names.add(path.as_posix().rstrip('/').casefold())
                    target=package.joinpath(*path.parts)
                    if item.is_dir(): target.mkdir(parents=True,exist_ok=True)
                    else: target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(z.read(item))
            documents=list(package.rglob('*.docx'))
            if len(documents)!=1 or documents[0].read_bytes()!=source_blob: raise ValueError('Original archive document identity changed.')
            document=documents[0]
            folders=[p for p in package.rglob('*') if p.is_dir() and p.name.lower()=='assets']
            if len(folders)>1: raise ValueError('Several asset folders require source-package clarification.')
            assets=folders[0] if folders else package/'assets'
        else:
            document=package/'source.docx';document.write_bytes(source_blob)
            assets=package/'assets';shutil.copytree(build/'work/input/assets',assets)
            shutil.copytree(build/'work/input/resources',package/'resources')
        assets.mkdir(exist_ok=True)
        shared = filesystem_path(context['shared']) if context['shared'] else None
        before=AssetIndex(assets,shared,normalize_filename,DiagnosticReport(work))
        corrected_cells={c['cell_id'] for c in corrections}
        unaffected={r['candidate'] for cell in inventory['image_cells'] if cell['origin']['cell_id'] not in corrected_cells for r in cell['references']}
        def resolution(index, ref):
            return sorted(sha256(read_local(index.shared if source=='shared' else assets,path)).hexdigest() for source,path in index.choose(ref))
        old={ref:resolution(before,ref) for ref in unaffected}
        occupied={normalize_filename(p.stem):p for p in assets.rglob('*') if p.is_file()}
        for c in corrections:
            name=c['filename'];suffix=Path(name).suffix.lower()
            if suffix not in {'.png','.jpg','.jpeg','.webp','.gif'}: raise ValueError('Unsupported selected source format.')
            stem=normalize_filename(Path(name).stem)
            collision=stem in occupied and sha256(occupied[stem].read_bytes()).hexdigest()!=c['content_id']
            if (not re.fullmatch(r'[A-Za-z0-9_.-]+',name) or not stem or collision
                    or any(normalize_filename(Path(ref).stem)==stem for ref in unaffected)):
                name='selected_'+c['content_id'][:24]+suffix;stem=normalize_filename(Path(name).stem)
            path=assets/name
            if path.exists() and path.read_bytes()!=c['blob']: raise ValueError('Selected filename collision; give assets unique names.')
            if stem in occupied and occupied[stem]!=path: raise ValueError('Normalized output-name collision; rename the conflicting asset.')
            path.write_bytes(c['blob']); occupied[stem]=path;c['export_name']=name
        after=AssetIndex(assets,shared,normalize_filename,DiagnosticReport(work))
        if any(resolution(after,ref)!=value for ref,value in old.items()): raise ValueError('Adding selected assets would redirect another reference; rename conflicting source assets.')
        for c in corrections:
            if resolution(after,c['export_name'])!=[c['content_id']]: raise ValueError('Revised filename does not resolve uniquely to its approved snapshot.')
        document.write_bytes(revise(source_blob,corrections))
        archive=work/'revised_source.zip'
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
            for path in sorted(package.rglob('*')):
                if path.is_file(): z.write(path,path.relative_to(package).as_posix())
        with zipfile.ZipFile(archive) as checked:
            if checked.testzip() is not None:
                raise ValueError('Revised source ZIP validation failed.')
            for path in package.rglob('*'):
                if path.is_file() and checked.read(path.relative_to(package).as_posix()) != path.read_bytes():
                    raise ValueError('Revised package contents did not validate.')
        record=dict(origin=build.name,source_build=corrections[0].get('origin_build',build.name),document_hash=context['document_hash'],revision=revision,
                    corrections=[{k:c[k] for k in ('cell_id','reference','filename','export_name','source','content_id','semantic_role')} for c in corrections],
                    validation='passed',zip_hash=sha256(archive.read_bytes()).hexdigest())
        record['correction_set']=sha256(json.dumps(record['corrections'],sort_keys=True).encode()).hexdigest()
        write_json(work,'record.json',record)
        shutil.rmtree(package)
        work.replace(root/identity)
        return identity
    except Exception:
        shutil.rmtree(work,ignore_errors=True)
        raise
