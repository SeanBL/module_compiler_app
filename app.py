from __future__ import annotations
import sys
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
)
from werkzeug.utils import secure_filename

from compiler_bridge import run_compiler_pipeline
from module_compiler.build_workspace import create_build, record_failure
from module_compiler.diagnostics import DiagnosticReport, load_report, report_text
from module_compiler.diagnostic_presentation import present_report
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
        with zipfile.ZipFile(zip_path, "r") as archive:
            archive.extractall(temp_path)
        docx_files = list(temp_path.rglob("*.docx"))
        if len(docx_files) != 1:
            raise RuntimeError("No .docx file found in ZIP." if not docx_files else
                               "Multiple .docx files found. Please include only one.")
        docx_path = docx_files[0]
        assets_dir, _ = inject_assets(temp_path)
        resource_dirs = [p for p in temp_path.rglob("resources") if p.is_dir()]
        resources_dir = resource_dirs[0] if resource_dirs else temp_path / "resources"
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


if __name__ == "__main__":
    def open_browser():
        webbrowser.open("http://127.0.0.1:5000")

    if __name__ == "__main__":
        threading.Timer(1.0, open_browser).start()
        app.run(host="127.0.0.1", port=5000, debug=False)
