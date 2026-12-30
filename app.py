from __future__ import annotations
import sys
# Diagnostic printing must not abort builds on Windows consoles or redirected
# streams whose encoding cannot represent authored text or diagnostic symbols.
for _console in (sys.stdout, sys.stderr):
    if hasattr(_console, 'reconfigure'):
        _console.reconfigure(errors='backslashreplace')
from pathlib import Path
from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    send_file,
    send_from_directory,
    abort,
    g,
    session,
    jsonify,
)
from werkzeug.utils import secure_filename

from compiler_bridge import run_compiler_pipeline
from module_compiler.build_workspace import create_build, record_failure
from module_compiler.diagnostics import DiagnosticReport, load_report, report_text
from module_compiler.diagnostic_presentation import present_report
from module_compiler.image_policy import ImageProcessingError
import zipfile
import tempfile
import shutil
import webbrowser
import threading
import mammoth
import json
import re
from module_compiler.version import COMPILER_VERSION
from module_compiler.library_settings import LibrarySettings, SettingsStore, settings_path, validate

print("=" * 70)
print(f"WiRED HealthMAP Module Compiler v{COMPILER_VERSION}")
print("=" * 70)



def get_base_path():
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent

# -----------------------------
# Base paths
# -----------------------------
BASE_DIR = get_base_path()

if getattr(sys, 'frozen', False):
    RUNTIME_BASE = Path(tempfile.gettempdir()) / "module_compiler_runtime"
else:
    RUNTIME_BASE = BASE_DIR

RUNTIME_BASE.mkdir(parents=True, exist_ok=True)

COMPILER_ROOT = BASE_DIR / "healthmap_module_compiler"

UPLOAD_DIR = RUNTIME_BASE / "uploads"
BUILD_DIR = RUNTIME_BASE / "builds"
TEMP_DIR = RUNTIME_BASE / "temp"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
BUILD_DIR.mkdir(parents=True, exist_ok=True)
TEMP_DIR.mkdir(parents=True, exist_ok=True)
ALLOWED_EXTENSIONS = {".docx"}

# -----------------------------
# Flask paths (READ from MEIPASS)
# -----------------------------
if getattr(sys, 'frozen', False):
    FLASK_BASE = Path(sys._MEIPASS)
else:
    FLASK_BASE = BASE_DIR

app = Flask(
    __name__,
    template_folder=str(FLASK_BASE / "templates"),
    static_folder=str(FLASK_BASE / "static"),
)

app.jinja_env.globals["present_diagnostics"] = present_report

app.secret_key = "replace-this-with-a-real-secret-key"


app.config["LIBRARY_SETTINGS_PATH"] = settings_path()


@app.before_request
def protect_storage_operations():
    if request.endpoint in {'static','index','save_library_settings','storage_summary','storage_settings','storage_review','storage_delete'}:
        return
    from module_compiler.storage_coord import Lease
    build_id=(request.view_args or {}).get('build_id')
    if build_id and (not re.fullmatch(r'[A-Za-z0-9_-]+',build_id) or not (BUILD_DIR/build_id).is_dir()):
        return render_template('build_unavailable.html'),404
    try:
        g.storage_lease=Lease(BUILD_DIR,build_id)
        if build_id and not (BUILD_DIR/build_id).is_dir():
            g.storage_lease.close()
            return render_template('build_unavailable.html'),404
    except (OSError,ValueError,RuntimeError):
        return 'Build storage is busy or unavailable. Retry after the current operation completes.',503


@app.after_request
def retain_storage_operation(response):
    lease=getattr(g,'storage_lease',None)
    if lease:
        if not response.is_streamed or (response.status_code >= 300 and not response.direct_passthrough):
            lease.close()
            return response
        original=response.response
        def stream():
            try:yield from original
            finally:
                if hasattr(original,'close'):original.close()
                lease.close()
        response.response=stream()
        response.call_on_close(lease.close)
    return response


@app.teardown_request
def release_failed_storage_operation(error):
    if error and getattr(g,'storage_lease',None):g.storage_lease.close()


def storage_settings_path():
    return Path(app.config.get('STORAGE_SETTINGS_PATH') or Path(app.config['LIBRARY_SETTINGS_PATH']).with_name('storage_settings.json'))


def storage_token():
    import secrets
    if 'storage_csrf' not in session:session['storage_csrf']=secrets.token_hex(32)
    return session['storage_csrf']


def storage_guard():
    import secrets
    browser_guard()
    if not secrets.compare_digest(request.form.get('csrf',''),session.get('storage_csrf','')) or not session.get('storage_csrf'):
        abort(403)


@app.get('/storage')
def storage_summary():
    from module_compiler.build_storage import retention,summary
    try:
        days=retention(storage_settings_path());data=summary(BUILD_DIR,days)
        return render_template('build_storage.html',storage=data,csrf=storage_token())
    except (OSError,ValueError,RuntimeError):
        return 'Storage inventory is unavailable or busy. No builds were deleted; retry or review storage settings.',503


@app.post('/storage/settings')
def storage_settings():
    from module_compiler.build_storage import save_retention
    storage_guard()
    from module_compiler.storage_coord import gate
    try:
        with gate(BUILD_DIR):save_retention(storage_settings_path(),int(request.form.get('days','')))
    except (OSError,ValueError,RuntimeError):flash('Storage settings could not be saved. Choose a supported threshold.','error')
    return redirect(url_for('storage_summary'))


@app.post('/storage/review')
def storage_review():
    from module_compiler.build_storage import review,retention
    storage_guard()
    try:
        identity,token,data=review(BUILD_DIR,retention(storage_settings_path()))
        return render_template('build_storage.html',storage=data,csrf=storage_token(),review_id=identity,review_token=token)
    except (OSError,ValueError,RuntimeError):
        flash('Cleanup review is unavailable or busy. Nothing was deleted.','error')
        return redirect(url_for('storage_summary'))


@app.post('/storage/delete/<review_id>')
def storage_delete(review_id):
    from module_compiler.build_storage import cleanup,retention
    storage_guard()
    try:
        result=cleanup(BUILD_DIR,review_id,request.form.get('review_token',''),7,settings=storage_settings_path())
        flash(str(result['removed'])+' builds removed; '+str(result['bytes'])+' bytes reclaimed (estimated); '+str(result['skipped'])+' skipped.','success')
        for failure in result['failures']:flash(failure,'error')
    except (OSError,ValueError,RuntimeError):flash('Cleanup could not proceed safely. Review again; no additional deletion was authorized.','error')
    return redirect(url_for('storage_summary'))


def library_store():
    return SettingsStore(app.config["LIBRARY_SETTINGS_PATH"])


@app.context_processor
def library_context():
    settings, error = library_store().load()
    return {"library_settings": settings, "library_error": error or validate(settings)}


@app.route("/settings/shared-assets", methods=["POST"])
def save_library_settings():
    settings = LibrarySettings(request.form.get("library_enabled") == "on",
                               request.form.get("library_directory", ""))
    error = library_store().save(settings)
    flash(error or "Shared Asset Library settings saved.",
          "error" if error else "success")
    return redirect(url_for("index"))


def inject_assets(temp_path: Path):
    """Locate uploaded assets without replacing any shared compiler directory."""
    assets = [p for p in temp_path.rglob("*") if p.is_dir() and p.name.lower() == "assets"]
    if not assets:
        return temp_path / "assets", None
    return assets[0], None

def allowed_file(filename: str) -> bool:
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


@app.route("/", methods=["GET"])
def index():
    return render_template("index.html")


@app.route("/build", methods=["POST"])
def build_module():
    library_settings, library_error = library_store().load()
    library_error = library_error or validate(library_settings)
    uploaded_file = request.files.get("zip_file")

    if not uploaded_file or uploaded_file.filename == "":
        flash("Please upload a ZIP file.", "error")
        return redirect(url_for("index"))

    if not uploaded_file.filename.lower().endswith(".zip"):
        flash("Only .zip files are allowed.", "error")
        return redirect(url_for("index"))

    build_dir = create_build(BUILD_DIR)
    build_id = build_dir.name
    try:
        # Retain uploaded inputs in this attempt's workspace for failure review.
        temp_path = build_dir / "upload"
        temp_path.mkdir()
        zip_path = temp_path / "upload.zip"
        uploaded_file.save(zip_path)
        extracted = temp_path / 'package'
        extracted.mkdir()
        with zipfile.ZipFile(zip_path, "r") as archive:
            archive.extractall(extracted)
        docx_files = list(extracted.rglob("*.docx"))
        if len(docx_files) != 1:
            raise RuntimeError("No .docx file found in ZIP." if not docx_files else
                               "Multiple .docx files found. Please include only one.")
        docx_path = docx_files[0]
        assets_dir, _ = inject_assets(extracted)
        resource_dirs = [p for p in extracted.rglob("resources") if p.is_dir()]
        resources_dir = resource_dirs[0] if resource_dirs else extracted / "resources"
        # Support both resources/<module-name>/ and direct resources/ uploads.
        if (resources_dir / docx_path.stem).is_dir():
            resources_dir = resources_dir / docx_path.stem
        result = run_compiler_pipeline(
            docx_path, BUILD_DIR, build_dir=build_dir, build_id=build_id,
            assets_dir=assets_dir, resources_dir=resources_dir,
            shared_assets_dir=Path(library_settings.directory) if library_settings.enabled and not library_error else None,
            shared_settings_error=library_error,
            auto_word_formatting=request.form.get("auto_word_formatting") == "on",
        )
        return render_template("index.html", build_success=True,
                               build_id=result["build_id"],
                               annotated_available=bool(result.get("annotated_doc")),
                               diagnostic_report=load_report(build_dir))
    except Exception as exc:
        record_failure(build_dir, "upload / Flask build")
        data = load_report(build_dir) or getattr(exc, "diagnostic_report", None)
        if data is None:
            report = DiagnosticReport(build_dir)
            report.stage = 'upload'
            if isinstance(exc, RuntimeError):
                report.add('UPLOAD_INVALID', str(exc), category='file processing',
                           correction='Check the uploaded ZIP package contents.')
            else:
                report.failure(exc)
            report.skipped.append('Document and asset validation were not completed.')
            report.persist()
            data = report.data()
        return render_template("index.html", build_failed=True, build_id=build_id,
                               annotated_available=any(build_dir.glob("*_ANNOTATED.docx")) and
                               data.get("annotation", {}).get("status", "available") == "available",
                               diagnostic_report=data)

@app.route("/download/<build_id>", methods=["GET"])
def download_build(build_id: str):
    zip_path = BUILD_DIR / build_id / "module_output.zip"

    if not zip_path.exists():
        flash("Build ZIP not found.", "error")
        return redirect(url_for("index"))

    output_dir = BUILD_DIR / build_id / "module_output"
    module_json_path = output_dir / "module.json"

    if module_json_path.exists():
        with open(module_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        title = data.get("module_title", "module")
        module_id = data.get("module_id", "0")

        safe_title = re.sub(r"\s+", "-", title.lower())
        safe_title = re.sub(r"[^a-z0-9\-_.]", "", safe_title)

        filename = f"{safe_title}_{module_id}.zip"
    else:
        filename = f"compiled_module_{build_id}.zip"

    return send_file(
        zip_path,
        as_attachment=True,
        download_name=filename,
    )


@app.route("/preview/<build_id>/")
def preview_module(build_id: str):
    if not (BUILD_DIR / build_id / "module_output.zip").is_file():
        abort(404)
    output_dir = BUILD_DIR / build_id / "module_output"
    return send_from_directory(output_dir, "index.html")


@app.route("/preview/<build_id>/<path:filename>", methods=["GET"])
def preview_assets(build_id: str, filename: str):
    if not (BUILD_DIR / build_id / "module_output.zip").is_file():
        abort(404)
    output_dir = BUILD_DIR / build_id / "module_output"
    return send_from_directory(output_dir, filename)

@app.route("/download-annotated/<build_id>")
def download_annotated(build_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', build_id):
        abort(404)
    build_dir = BUILD_DIR / build_id
    doc_path = next(build_dir.glob("*_ANNOTATED.docx"), None)

    data = load_report(build_dir)
    if data and data.get('annotation', {}).get('status', 'available') != 'available':
        doc_path = None

    if not doc_path:
        flash("Annotated document not found.", "error")
        return redirect(url_for("index"))

    return send_file(doc_path, as_attachment=True)

@app.route("/preview-annotated/<build_id>")
def preview_annotated(build_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', build_id):
        abort(404)
    build_dir = BUILD_DIR / build_id
    doc_path = next(build_dir.glob("*_ANNOTATED.docx"), None)

    data = load_report(build_dir)
    if data and data.get('annotation', {}).get('status', 'available') != 'available':
        doc_path = None

    if not doc_path:
        flash("Annotated document not found.", "error")
        return redirect(url_for("index"))

    with open(doc_path, "rb") as docx_file:
        result = mammoth.convert_to_html(docx_file)
        html = result.value

    return f"""
    <html>
    <head>
        <title>Annotated Preview</title>
        <style>
            body {{ font-family: Arial; padding: 20px; }}
        </style>
    </head>
    <body>
        {html}
    </body>
    </html>
    """



@app.route('/visual-preview/<build_id>/<artifact_id>')
def visual_preview(build_id, artifact_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', build_id) or not re.fullmatch(r'[0-9a-f]{64}', artifact_id):
        abort(404)
    from module_compiler.visual_matching import safe_path
    build = BUILD_DIR / build_id
    data = load_report(build)
    evidence = (data or {}).get('visual_evidence', {})
    allowed = {e.get('thumbnail') for e in evidence.values()}
    allowed.update(c.get('preview') for e in evidence.values() for c in e.get('candidates', []))
    if artifact_id not in allowed:
        abort(404)
    try:
        path = safe_path(BUILD_DIR, build / 'work' / 'visual-previews' / (artifact_id + '.png'))
        return send_file(path, mimetype='image/png', conditional=True)
    except (OSError, ValueError, RuntimeError):
        abort(404)


def selection_build(build_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', build_id):
        abort(404)
    from module_compiler.visual_matching import safe_path
    try:
        return safe_path(BUILD_DIR, BUILD_DIR / build_id)
    except (ValueError, OSError, RuntimeError):
        abort(404)


@app.context_processor
def selection_context():
    # Expose only opaque offer identifiers, display labels and CSRF capability.
    def review(build_id):
        from module_compiler.selection_presentation import selection_view
        from werkzeug.exceptions import NotFound
        try:
            return selection_view(selection_build(build_id), selection_build)
        except (OSError, ValueError, KeyError, NotFound):
            return None
    def blockers(build_id):
        from module_compiler.blocker_navigation import guidance
        from module_compiler.image_selections import read_json
        from werkzeug.exceptions import NotFound
        try:
            build = selection_build(build_id)
            data = load_report(build)
            attempt = read_json(build,'confirmed_corrections.json') if (build/'confirmed_corrections.json').exists() else None
            source = selection_build(attempt['origin']) if attempt else build
            state = read_json(source,'image_selections.json') if (source/'image_selections.json').exists() else None
            return guidance(data or {},state,skip_confirmed=not attempt)
        except (OSError,ValueError,KeyError,NotFound):
            return guidance(load_report(BUILD_DIR/build_id) or {})
    def source_export(build_id):
        from module_compiler.source_export import access
        from werkzeug.exceptions import NotFound
        try:
            return access(selection_build(build_id))
        except (OSError, ValueError, KeyError, NotFound):
            return None
    return dict(selection_review=review, blocker_guidance=blockers, source_export=source_export)


@app.route('/corrections/<build_id>', methods=['GET'])
def review_corrections(build_id):
    build = selection_build(build_id)
    data = load_report(build)
    if data is None:
        abort(404)
    return render_template('index.html', build_id=build_id, diagnostic_report=data,
        build_success=(build / 'module_output.zip').is_file(),
        build_failed=not (build / 'module_output.zip').is_file(),
        annotated_available=any(build.glob('*_ANNOTATED.docx')))


@app.route('/corrections/<build_id>/<action>', methods=['POST'])
def update_corrections(build_id, action):
    from module_compiler.image_selections import read_json, write_json, locked, confirm, prepare, validate_input, carry_confirmations
    import secrets
    from urllib.parse import urlsplit
    from module_compiler.selection_presentation import navigation_target
    build = selection_build(build_id)
    if action not in {'confirm', 'remove', 'recompile', 'refresh'}:
        abort(404)
    if request.host.split(':')[0] not in {'localhost', '127.0.0.1', '[::1]'}:
        abort(403)
    if request.headers.get('Origin') and urlsplit(request.headers['Origin']).netloc != request.host:
        abort(403)
    def action_error(message, status=409):
        data = load_report(build)
        try:
            current = read_json(build, 'image_selections.json')
            selected_slot = request.form.get('slot')
            target = navigation_target(current, selected_slot) if selected_slot in current['offers'] else ''
        except (OSError, ValueError, KeyError):
            target = ''
        return render_template('index.html', build_id=build_id, diagnostic_report=data,
            build_success=(build/'module_output.zip').is_file(), build_failed=not (build/'module_output.zip').is_file(),
            annotated_available=any(build.glob('*_ANNOTATED.docx')), selection_error=message,
            selection_error_target=target), status
    try:
        with locked(build):
            state = read_json(build, 'image_selections.json')
            if not secrets.compare_digest(request.form.get('csrf', ''), state['csrf']):
                abort(403)
            revision = int(request.form['revision'])
            slot = request.form.get('slot')
            navigation = navigation_target(state, slot) if slot in state['offers'] else None
            if action == 'refresh':
                navigation = next((navigation_target(state, key) for key in state['offers']
                                   if navigation_target(state, key) == request.form.get('navigation')), None)
            attempt_key = ('refresh:' if action == 'refresh' else '') + str(revision)
            if action in {'recompile', 'refresh'} and attempt_key in state['attempts']:
                return redirect(url_for('review_corrections', build_id=state['attempts'][attempt_key],
                                        _anchor=navigation if action == 'refresh' else None))
            if revision != state['revision']:
                return action_error('Selection changed in another request. Review the current corrections before trying again.')
            if action == 'confirm':
                confirm(build, state, request.form['slot'], request.form['candidate'])
            elif action == 'remove':
                state['confirmed'].pop(request.form['slot'])
            else:
                if not state['confirmed'] and action != 'refresh':
                    return action_error('Confirm an eligible image before recompiling.',400)
                target = create_build(BUILD_DIR)
                if action == 'refresh':
                    context, corrections = validate_input(build, state), {}
                else:
                    context, corrections = prepare(build, target, state)
                state['attempts'][attempt_key] = target.name
                state['revision'] += 1
                write_json(build, 'image_selections.json', state)
                try:
                    run_compiler_pipeline(build / context['document'], BUILD_DIR, build_id=target.name,
                        build_dir=target, assets_dir=build / 'work/input/assets', resources_dir=build / 'work/input/resources',
                        shared_assets_dir=Path(context['shared']) if context['shared'] else None,
                        shared_settings_error=context['settings_error'], auto_word_formatting=context['formatting'],
                        source_corrections=corrections)
                except Exception:
                    record_failure(target, 'user-confirmed recompilation')
                if action == 'refresh':
                    carry_confirmations(build, target, state)
                    refreshed = read_json(target, 'image_selections.json') if (target / 'image_selections.json').is_file() else None
                    if not refreshed or not any(navigation_target(refreshed, key) == navigation for key in refreshed['offers']):
                        navigation = 'correction-review'
                return redirect(url_for('review_corrections', build_id=target.name,
                                        _anchor=navigation if action == 'refresh' else None))
            state['revision'] += 1
            write_json(build, 'image_selections.json', state)
            if action == 'confirm':
                from module_compiler.blocker_navigation import after_confirmation
                navigation = after_confirmation(load_report(build), state, slot)
                if request.form.get('confirmation_origin') == 'browser':
                    # Return to the containing diagnostic heading, not its nested source label.
                    item = next((item for item in present_report(load_report(build), correction_state=state)['items']
                                 if slot in item['offer_ids']), None)
                    if item:
                        return redirect(url_for('review_corrections', build_id=build_id,
                                                saved=slot, _anchor=item['navigation_id']))
        return redirect(url_for('review_corrections', build_id=build_id, _anchor=navigation))
    except FileExistsError:
        return action_error('Another correction request is in progress. Reload after it completes.')
    except ImageProcessingError as error:
        return action_error(str(error) + ' ' + error.correction)
    except (OSError, ValueError, KeyError) as error:
        return action_error('Correction rejected. The input, candidate or request could not be verified. Review this issue or refresh the evidence.')


@app.route('/diagnostics/<build_id>')
def download_diagnostics(build_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', build_id):
        abort(404)
    data = load_report(BUILD_DIR / build_id)
    if data is None:
        abort(404)
    from flask import Response
    return Response(report_text(data), mimetype='text/plain',
                    headers={'Content-Disposition': 'attachment; filename="diagnostics.txt"'})


@app.post('/source-export/<build_id>')
def create_source_export(build_id):
    from module_compiler.source_export import access, export, filesystem_path
    from werkzeug.exceptions import HTTPException
    from module_compiler.image_selections import locked
    build = selection_build(build_id)
    wants_json = request.accept_mimetypes.best == 'application/json'
    try:
        with locked(filesystem_path(build)):
            permission = access(build)
            if not permission:
                abort(409)
            browser_guard(permission)
            identity = export(build, selection_build)
        download_url = url_for('download_source_export', build_id=build_id, export_id=identity)
        return jsonify(download_url=download_url) if wants_json else redirect(download_url)
    except HTTPException:
        raise
    except Exception as error:
        record_failure(build, 'revised source export')
        if isinstance(error, OSError):
            message = 'A file could not be read or written. Check available disk space and folder access, then try again.'
        elif isinstance(error, ValueError) and '\\\\?\\' not in str(error):
            message = str(error)
        else:
            message = 'The source or snapshot could not be verified. Review the inputs and try again.'
        message = 'Source export failed: ' + message
        if wants_json:
            return jsonify(error=message), 503 if isinstance(error, OSError) else 409
        flash(message, 'error')
        return redirect(url_for('review_corrections', build_id=build_id, _anchor='correction-review'))


@app.get('/source-export/<build_id>/<export_id>')
def download_source_export(build_id, export_id):
    from module_compiler.source_export import download_path, download_filename
    browser_guard()
    build = selection_build(build_id)
    if not re.fullmatch(r'[a-f0-9]{32}', export_id):
        abort(404)
    try:
        path = download_path(build, export_id)
        return send_file(path, as_attachment=True, download_name=download_filename((load_report(build) or {}).get('module')), mimetype='application/zip')
    except (OSError, ValueError, KeyError):
        abort(404)


BROWSER_LOCK = threading.RLock()


def browser_guard(state=None):
    from urllib.parse import urlsplit
    import secrets
    if request.host.split(':')[0] not in {'localhost', '127.0.0.1', '[::1]'}:
        abort(403)
    if request.headers.get('Origin') and urlsplit(request.headers['Origin']).netloc != request.host:
        abort(403)
    if state is not None and (not secrets.compare_digest(request.form.get('csrf', ''), state['csrf'])
                              or request.form.get('revision') != str(state['revision'])):
        abort(409)


@app.get('/assets/<build_id>/<slot>')
def browse_assets(build_id, slot):
    from module_compiler.image_selections import read_json, locked
    from module_compiler.asset_browser import catalogue
    from module_compiler.selection_presentation import navigation_target
    from difflib import SequenceMatcher
    build = selection_build(build_id)
    browser_guard()
    try:
        with locked(build):
            state = read_json(build, 'image_selections.json')
            offer = state['offers'][slot]
            if not offer.get('browser'):
                abort(404)
            entries = catalogue(build)
        evidence = (load_report(build) or {}).get('visual_evidence', {}).get(offer['diagnostic'], {})
        ranked_candidates = evidence.get('candidates', [])
        matching = build/'work/visual-matching/results.json'
        if matching.is_file():
            raw = json.loads(matching.read_text(encoding='utf-8'))
            ranked_candidates = raw.get('content_results', {}).get(evidence.get('thumbnail'), {}).get('candidates', ranked_candidates)
        ranks = {(c['source'],c['relative_path']): n for n,c in enumerate(ranked_candidates)}
        public = [dict(id=k, **{f:e[f] for f in ('source','filename','relative_path','folder','supported')},
                       visual=ranks.get((e['source'],e['relative_path']), 1000000),
                       name_score=SequenceMatcher(None,(offer['reference'] or '').casefold(),e['filename'].casefold()).ratio())
                  for k,e in entries.items()]
        return render_template('asset_browser.html', build_id=build_id, slot=slot, offer=offer,
                               state=state, entries=public, ranked=bool(ranks), cancel_target=navigation_target(state, slot),
                               shared_enabled=bool(read_json(build, 'selection_context.json')['shared']))
    except (OSError,ValueError,KeyError):
        abort(404)


@app.post('/assets/<build_id>/<slot>/inspect/<entry_id>')
def inspect_asset(build_id, slot, entry_id):
    from module_compiler.image_selections import read_json, locked
    from module_compiler.asset_browser import catalogue, inspect
    build = selection_build(build_id)
    try:
        if request.form.get('large') != '1':
            # Scanning previews do not mutate selection state or need its write lock.
            state = read_json(build, 'image_selections.json')
            browser_guard(state)
            candidate, preview = inspect(build, state, slot, catalogue(build)[entry_id], 192)
            return dict(candidate=candidate, url=url_for('browser_preview', build_id=build_id, preview=preview))
        with BROWSER_LOCK, locked(build):
            state = read_json(build, 'image_selections.json')
            browser_guard(state)
            candidate, preview = inspect(build, state, slot, catalogue(build)[entry_id],
                                         768 if request.form.get('large') == '1' else 192)
        return dict(candidate=candidate, url=url_for('browser_preview', build_id=build_id, preview=preview))
    except ImageProcessingError as error:
        return dict(error=str(error) + ' ' + error.correction, code=error.code), 409
    except (OSError,ValueError,KeyError):
        return dict(error='Unavailable, changed or unsupported image. Refresh evidence.'), 409


@app.get('/asset-preview/<build_id>/<preview>')
def browser_preview(build_id, preview):
    from module_compiler.visual_matching import safe_path
    browser_guard()
    build = selection_build(build_id)
    if not re.fullmatch(r'[a-f0-9]{32}-(192|768)', preview):
        abort(404)
    try:
        return send_file(safe_path(build, build/'work/browser-previews'/(preview+'.png')), mimetype='image/png')
    except (OSError,ValueError):
        abort(404)


if __name__ == "__main__":
    def open_browser():
        webbrowser.open("http://127.0.0.1:5000")

    if __name__ == "__main__":
        threading.Timer(1.0, open_browser).start()
        app.run(host="127.0.0.1", port=5000, debug=False)
