from pathlib import Path
import shutil
import sys




BASE_DIR = Path(__file__).resolve().parent
COMPILER_ROOT = BASE_DIR / "healthmap_module_compiler"


if not getattr(sys, 'frozen', False):
    SRC_PATH = COMPILER_ROOT / "src"
    sys.path.insert(0, str(SRC_PATH))
from module_compiler.compile_module import compile_module
from module_compiler.build_workspace import create_build, record_failure
from module_compiler.diagnostics import external_failure


from module_compiler.storage_coord import operation


@operation
def run_compiler_pipeline(input_docx: Path, builds_root: Path, *,
                          auto_word_formatting: bool = False,
                          build_id: str | None = None,
                          build_dir: Path | None = None,
                          assets_dir: Path | None = None,
                          resources_dir: Path | None = None,
                          shared_assets_dir: Path | None = None,
                          shared_settings_error: str | None = None,
                          source_corrections: dict | None = None) -> dict:
    # Flask reserves its directory before upload ingestion, so even early errors
    # and annotations belong to the same identifier.
    if build_dir is None:
        build_dir = create_build(builds_root, build_id)
    else:
        build_dir = Path(build_dir)
        if build_id != build_dir.name or build_dir.parent.resolve() != Path(builds_root).resolve():
            raise ValueError("Build directory does not match reserved identifier/root")
    build_id = build_dir.name
    compiled = False
    try:
        output_dir = compile_module(
            input_docx, build_dir / "module.json", build_dir=build_dir,
            build_id=build_id, assets_dir=assets_dir, resources_dir=resources_dir,
            shared_assets_dir=shared_assets_dir, shared_settings_error=shared_settings_error,
            auto_word_formatting=auto_word_formatting,
            source_corrections=source_corrections,
        )
        compiled = True
        # Archive privately, then publish with a same-filesystem atomic rename.
        # The public ZIP is also the completion gate used by preview routes.
        staged_zip = Path(shutil.make_archive(
            str(build_dir / "work" / "module_output"), "zip", output_dir))
        zip_path = build_dir / "module_output.zip"
        result = {
            "build_id": build_id,
            "output_dir": output_dir,
            "zip_path": zip_path,
            "preview_entry": output_dir / "index.html",
            "annotated_doc": next(build_dir.glob("*_ANNOTATED.docx"), None),
        }
        # Finish all fallible result preparation before making the ZIP visible.
        staged_zip.rename(zip_path)
        return result
    except Exception as error:
        record_failure(build_dir, "pipeline / archive publication")
        if compiled:
            external_failure(build_dir, "archive publication", error)
        raise
