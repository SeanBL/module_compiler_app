from pathlib import Path
import uuid
import shutil
import sys
import tempfile
import time




BASE_DIR = Path(__file__).resolve().parent
COMPILER_ROOT = BASE_DIR / "healthmap_module_compiler"


if getattr(sys, 'frozen', False):
    RUNTIME_BASE = Path(tempfile.gettempdir()) / "module_compiler_runtime"
else:
    RUNTIME_BASE = COMPILER_ROOT / "data"

RUNTIME_BASE.mkdir(parents=True, exist_ok=True)

if not getattr(sys, 'frozen', False):
    SRC_PATH = COMPILER_ROOT / "src"
    sys.path.insert(0, str(SRC_PATH))
from module_compiler.compile_module import compile_module
from module_compiler.version import COMPILER_VERSION

def cleanup_old_builds(builds_root: Path, max_age_hours: int = 24):
    now = time.time()

    for build in builds_root.iterdir():
        if not build.is_dir():
            continue

        age = now - build.stat().st_mtime

        if age > max_age_hours * 3600:
            shutil.rmtree(build, ignore_errors=True)

def run_compiler_pipeline(input_docx: Path, builds_root: Path, *, auto_word_formatting: bool = False) -> dict:
    print()
    print("=" * 70)
    print(f"WiRED HealthMAP Module Compiler v{COMPILER_VERSION}")
    print(f"Build Started : {input_docx.name}")
    print("=" * 70)
    cleanup_old_builds(builds_root)
    build_id = uuid.uuid4().hex[:8]

    build_dir = builds_root / build_id
    build_dir.mkdir(parents=True, exist_ok=True)

    # Clean previous exports (prevents stale builds)
    export_root = RUNTIME_BASE / "exports"

    if export_root.exists():
        shutil.rmtree(export_root)

    export_root.mkdir(parents=True, exist_ok=True)

    # Step 1: Define where compiler writes JSON (required arg)
    output_json = RUNTIME_BASE / "exports" / f"{input_docx.stem}.json"
    output_json.parent.mkdir(parents=True, exist_ok=True)

    # Step 2: Run your compiler
    try:
        compile_module(input_docx, output_json, build_dir=build_dir, auto_word_formatting=auto_word_formatting)
    except Exception as e:
        print("🔥 COMPILER ERROR:", str(e))
        raise RuntimeError(str(e))

    # Step 3: Locate runtime output folder (created by your compiler)
    # export_dir = Path(tempfile.gettempdir()) / "data" / "exports" / input_docx.stem
    export_dir = RUNTIME_BASE / "data" / "exports" / input_docx.stem
    exports_root = Path(tempfile.gettempdir()) / "data" / "exports"

    print("EXPORTS ROOT:", exports_root)
    print("EXPORTS EXISTS:", exports_root.exists())

    if not exports_root.exists():
        raise RuntimeError(f"Exports root missing: {exports_root}")

    export_dirs = [p for p in exports_root.iterdir() if p.is_dir()]

    print("EXPORT DIRS FOUND:", export_dirs)

    if not export_dirs:
        raise RuntimeError(f"No export folders found in: {exports_root}")

    # Use the newest export folder
    export_dir = max(export_dirs, key=lambda p: p.stat().st_mtime)

    print("USING EXPORT DIR:", export_dir)

    # Step 4: Copy to Flask build folder
    final_output_dir = build_dir / "module_output"
    if final_output_dir.exists():
        shutil.rmtree(final_output_dir)

    shutil.copytree(export_dir, final_output_dir)

    # Step 5: Zip it
    zip_path = build_dir / "module_output.zip"
    shutil.make_archive(str(zip_path).replace(".zip", ""), "zip", final_output_dir)

    annotated_doc = next(build_dir.glob("*_ANNOTATED.docx"), None)
    return {
        "build_id": build_id,
        "output_dir": final_output_dir,
        "zip_path": zip_path,
        "preview_entry": final_output_dir / "index.html",
        "annotated_doc": annotated_doc,
    }