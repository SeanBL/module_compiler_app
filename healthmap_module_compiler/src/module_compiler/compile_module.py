from __future__ import annotations
import re
import json
from pathlib import Path
from .version import COMPILER_VERSION
import argparse
import shutil
import tempfile
import os
from .build_workspace import create_build, record_failure
from .diagnostics import CURRENT, DiagnosticReport, CompilationBlocked
from .models.provenance import Provenance, SourceLocation

from .stage1.structural_extractor import extract_raw_slides
from .stage2.normalize import normalize_slides
from .stage2_5.final_quiz_builder import build_final_quiz
from .runtime_builder import build_module
from .utils.image_utils import convert_to_webp, copy_validated_image
from .image_validation import RESOURCE_IMAGE_EXTENSIONS
from .utils.video_utils import (
    compress_video,
    generate_video_poster
)
from .utils.annotate_doc import generate_annotated_doc

STRICT_ASSET_MODE = True  # Fail-fast if asset missing
ENABLE_VIDEO_COMPRESSION = True
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BUILD_ROOT = PROJECT_ROOT / "work" / "builds"

def extract_slide_id_from_error(msg: str) -> str | None:
    match = re.search(r"(slide_\d{3})", msg)
    return match.group(1) if match else None

from .storage_coord import operation


@operation
def compile_module(input_path: Path, output_path: Path, build_dir: Path | None = None, *,
                   auto_word_formatting: bool = False, build_id: str | None = None,
                   assets_dir: Path | None = None, resources_dir: Path | None = None,
                   shared_assets_dir: Path | None = None, shared_settings_error: str | None = None,
                   source_corrections: dict | None = None) -> Path:
    """Compile into an owned workspace and return its audited runtime directory.

    The requested CLI JSON is replaced atomically only after packaging succeeds.
    Callers may reserve build_dir beforehand, but an attempt can claim it only once.
    """
    input_path, output_path = Path(input_path), Path(output_path)
    if build_dir is None:
        build_dir = create_build(output_path.parent / "builds", build_id)
    else:
        build_dir = Path(build_dir)
        if build_id is not None and build_dir.name != build_id:
            raise ValueError("Build identifier does not match build directory")
        build_dir.mkdir(parents=True, exist_ok=True)
    work = build_dir / "work"
    work.mkdir()  # Exclusive claim; a repeated attempt must not touch old output.
    report = DiagnosticReport(build_dir)
    report.source_corrections = source_corrections or {}
    report.applied_corrections = {}
    token = CURRENT.set(report)
    try:
        report.shared_assets_dir = shared_assets_dir
        if shared_settings_error:
            report.add('SHARED_SETTINGS_UNREADABLE', shared_settings_error, severity='warning',
                       category='configuration', correction='Review and save the shared library settings, then rebuild.')
        inputs = work / "input"
        inputs.mkdir()
        owned_docx = inputs / input_path.name
        shutil.copy2(input_path, owned_docx)
        asset_source = Path(assets_dir) if assets_dir is not None else PROJECT_ROOT / "data" / "assets"
        resource_source = Path(resources_dir) if resources_dir is not None else input_path.parent / "resources" / input_path.stem
        for source, target in ((asset_source, inputs / "assets"),
                               (resource_source, inputs / "resources")):
            if source.exists():
                shutil.copytree(source, target)
            else:
                target.mkdir()
        from .asset_resolution import AssetIndex
        from .image_selections import retain_context
        try:
            context = retain_context(build_dir, owned_docx, shared_assets_dir, auto_word_formatting, shared_settings_error)
        except (OSError, ValueError, RuntimeError):
            record_failure(build_dir, 'interactive correction context unavailable')
            if source_corrections:
                raise
        if source_corrections and any(c['document_hash'] != context['document_hash'] for c in source_corrections.values()):
            raise ValueError('Confirmed corrections belong to a different source document')
        report.asset_index = AssetIndex(inputs / "assets", shared_assets_dir, normalize_filename, report)
        staged_package = work / "package"
        staged_package.mkdir()
        staged_json = work / "module.json"
        _compile_module(owned_docx, staged_json, build_dir,
                        auto_word_formatting=auto_word_formatting,
                        assets_dir=inputs / "assets", resources_dir=inputs / "resources",
                        export_dir=staged_package)
        report.block()
        report.stage = "publication"
        # Keep the legacy development JSON contract without early overwrites.
        output_path.parent.mkdir(parents=True, exist_ok=True)
        # This temporary file is unique to this attempt and on the target filesystem.
        with tempfile.NamedTemporaryFile(dir=output_path.parent, delete=False) as tmp:
            temp_json = Path(tmp.name)
        try:
            shutil.copyfile(staged_json, temp_json)
            final_dir = build_dir / "module_output"
            staged_package.rename(final_dir)
            os.replace(temp_json, output_path)
        finally:
            try:
                temp_json.unlink(missing_ok=True)
            except Exception:
                record_failure(build_dir, "temporary JSON cleanup")
        print(f"Build {build_dir.name}: {final_dir}")
        report.source_map["complete"] = True
        report.completed.append("publication")
        annotate_build(owned_docx, build_dir, report, failed=False)
        report.persist()
        return final_dir
    except Exception as error:
        record_failure(build_dir, "compilation")
        try:
            report.failure(error)
            source = locals().get("owned_docx", input_path)
            annotate_build(source, build_dir, report, failed=True)
            error.diagnostic_report = report.data()
            report.persist()
        except Exception:
            record_failure(build_dir, "diagnostic failure handling")
        raise
    finally:
        CURRENT.reset(token)


def annotate_build(source, build_dir, report, *, failed):
    """Secondary artifact generation must never change compilation success/failure."""
    from dataclasses import asdict
    from .utils.annotate_doc import AnnotationResult
    target = build_dir / f"{source.stem}_ANNOTATED.docx"
    try:
        result = generate_annotated_doc(source, target, diagnostics=report.items,
                                        require_annotations=failed)
        report.annotation = asdict(result) if isinstance(result, AnnotationResult) else {
            'status': 'available' if target.is_file() else 'unavailable'}
    except Exception:
        record_failure(build_dir, 'annotation generation')
        report.annotation = {'status': 'unavailable'}


def _compile_module(input_path: Path, output_path: Path, build_dir: Path, *,
                    auto_word_formatting: bool, assets_dir: Path,
                    resources_dir: Path, export_dir: Path) -> None:
    
    print()
    print("=" * 60)
    print(f"WiRED HealthMAP Module Compiler v{COMPILER_VERSION}")
    print("=" * 60)
    print(f"Building: {input_path.name}")
    print()
    
    report = CURRENT.get()
    report.stage = "extraction"
    try:
        stage1_output = extract_raw_slides(input_path, auto_word_formatting=auto_word_formatting)
    except Exception as error:
        raise RuntimeError(str(error)) from error
    report.module = {key: stage1_output[key] for key in ("module_title", "module_id") if stage1_output.get(key)}
    report.completed.append("extraction")
    report.snapshot(stage1_output.get("source_index"))
    if len(report.applied_corrections) != len(report.source_corrections):
        report.add('IMAGE_CONFIRMATION_INVALID', 'A confirmed image source slot could not be verified.', category='asset',
                   correction='Review the original Word document and refresh the correction evidence.')

    raw_slides = stage1_output["slides"]

    print("\n========== RAW SLIDES ==========")

    for slide in raw_slides:
        if slide.slide_type == "engage2":
            print("\n----------------")
            print("ID:", slide.slide_id)
            print("HEADER:", slide.header)
            print("TYPE:", slide.slide_type)
            print("BODY:", slide.body is not None)
            print("INTRO:", slide.engage2_intro)
            print("LAYERS:", slide.engage2_layers)

    print("================================\n")

    report.stage = "normalization"
    # Step 2: Normalize (Stage 2)
    normalized_slides = normalize_slides(raw_slides)

    no_final_quiz = stage1_output.get("no_final_quiz", False)
    if no_final_quiz and any(
        slide.slide_type == "quiz" and slide.quiz_scope == "final"
        for slide in normalized_slides
    ):
        report.source_error(ValueError(
            "[[NO_FINAL_QUIZ]] conflicts with an explicitly authored final quiz. "
            "Remove the command or the explicit final quiz from the Word document."),
            next(s.provenance for s in normalized_slides if s.slide_type == 'quiz' and s.quiz_scope == 'final'),
            'QUIZ_COMMAND_CONFLICT')
        report.block()

    # Debug counts
    print(f"Stage 1 slides: {len(raw_slides)}")
    print(f"Stage 2 slides: {len(normalized_slides)}")

    report.completed.append("normalization")
    report.context = Provenance()
    report.stage = "quiz assembly"
    # Step 2.5: Build Final Quiz (merge inline → final)
    normalized_slides = build_final_quiz(
        normalized_slides,
        include_inline=not no_final_quiz
    )

    # --------------------------------------------------
    # 🔍 DEBUG: Count inline + final quiz questions
    # --------------------------------------------------

    inline_count = 0
    final_count = 0

    for slide in normalized_slides:
        if getattr(slide, "slide_type", None) == "quiz":
            scope = getattr(slide, "quiz_scope", None)

            if scope == "inline":
                inline_count += len(slide.quiz_questions or [])

            if scope == "final":
                final_count += len(slide.quiz_questions or [])

    print("🧠 INLINE QUESTION COUNT:", inline_count)
    print("🎯 FINAL QUESTION COUNT:", final_count)

    report.completed.append("quiz assembly")
    report.stage = "runtime generation"
    # Step 3: Build runtime module
    module = build_module(
        module_id=stage1_output["module_id"] or "",
        raw_slides=normalized_slides,
    )

    report.completed.append('runtime generation')
    report.snapshot(mapping=module._source_map)
    report.selection_module = module
    if report.source_corrections:
        from .source_image_slots import verify_corrections
        verify_corrections(report, module)
    report.stage = 'asset validation'
    selections = validate_asset_inputs(module, assets_dir)
    report.completed.append('asset validation')
    report.block()
    report.stage = 'packaging'
    report.context = Provenance()
    # Step 4: Write JSON (development output copy)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    final_json = {
        "module_title": stage1_output["module_title"],
        "module_id": stage1_output["module_id"],
        "version": COMPILER_VERSION,
        "slides": [s.model_dump() for s in module.slides]
    }
    print("FINAL JSON:", final_json)

    output_path.write_text(
        json.dumps(final_json, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    # Step 5: Package runtime
    try:
        package_runtime(module, input_path, stage1_output, assets_dir=assets_dir,
                        resources_dir=resources_dir, export_dir=export_dir, selections=selections)
    except Exception as error:
        if not isinstance(error, CompilationBlocked):
            report.add('ASSET_PROCESSING_FAILED', 'Asset processing or runtime packaging failed.',
                       category='file processing', provenance=report.context,
                       correction='Check the selected media and build failure.log, then rebuild.')
        raise

    report.snapshot(mapping=module._source_map)
    report.completed.append('packaging')

    print(f"✅ Compiled module: {input_path.name}")
    print(f"📄 Slides: {len(module.slides)}")
    print(f"📦 Output: {output_path}")


# --------------------------------------------------
# 🔹 Asset Utilities
# --------------------------------------------------

def normalize_filename(name: str) -> str:
    name = name.strip().lower()
    name = name.replace("&", "and")
    name = re.sub(r"\s+", "-", name)
    name = re.sub(r"[^a-z0-9\-_.]", "", name)
    return name

def build_package_name(module_title: str, module_id: int | str) -> str:
    safe_title = normalize_filename(module_title)
    return f"{safe_title}_{module_id}"

def collect_image_references(module):
    images = set()

    for slide in module.slides:

        if hasattr(slide, "image") and slide.image:
            images.add(slide.image)

        if hasattr(slide, "intro_image") and slide.intro_image:
            images.add(slide.intro_image)

        if slide.type == "engage_1":
            for item in slide.items:
                if item.image:
                    images.add(item.image)

        if slide.type == "engage_2":
            for layer in slide.layers:
                if layer.image:
                    images.add(layer.image)

    return images


def stage3_audit(module, export_assets_dir: Path):
    print("\n🔍 Stage 3 Validation Audit")
    print("--------------------------------------------------")

    referenced = collect_image_references(module)
    exported = {p.name for p in export_assets_dir.iterdir() if p.is_file()}

    errors = 0

    # Check missing references
    for img in referenced:
        if img not in exported:
            print(f"❌ JSON references missing asset: {img}")
            errors += 1

    # Check normalization + unused
    for asset in exported:
        if asset != normalize_filename(asset):
            print(f"❌ Asset not normalized: {asset}")
            errors += 1

        if asset not in referenced:
            print(f"⚠️ Unused exported asset: {asset}")

    if errors == 0:
        print("✅ Stage 3 audit passed")
    else:
        raise RuntimeError("❌ Stage 3 audit failed")

    print("--------------------------------------------------\n")


# --------------------------------------------------
# 🔹 Runtime Packaging
# --------------------------------------------------

def asset_provenance(reference):
    report = CURRENT.get()
    entries = report.source_map.get('assets', {}).get(reference, []) if report else []
    if not entries:
        return Provenance()
    data = entries[0]
    # A shared missing reference may originate in several distinct source slides.
    owners = {entry['source_slide_id'] for entry in entries}
    origins = tuple(SourceLocation(**o) for entry in entries for o in entry['origins'])
    return Provenance(origins, data['source_slide_id'] if len(owners) == 1 else None,
                      data['header'] if len(owners) == 1 else None,
                      data['slide_type'] if len(owners) == 1 else None,
                      tuple(data['context']) if len(owners) == 1 else (), data['generated'])


def validate_asset_inputs(module, assets_dir):
    from .asset_resolution import resolve_assets
    report = CURRENT.get()
    return resolve_assets(collect_image_references(module), assets_dir,
                          getattr(report, 'shared_assets_dir', None), report.build_dir,
                          report, normalize_filename, asset_provenance)


def package_runtime(module, input_path: Path, stage1_output, *, assets_dir: Path,
                    resources_dir: Path, export_dir: Path, selections=None) -> Path:
    BASE_DIR = Path(__file__).resolve().parent

    templates_dir = BASE_DIR / "stage3" / "templates"
    assets_source_dir = assets_dir
    export_assets_dir = export_dir / "assets"
    export_assets_dir.mkdir()

    # --------------------------------------------------
    # 🔹 Resource Processing (PDFs)
    # --------------------------------------------------

    resources_source_dir = resources_dir
    export_resources_dir = export_assets_dir / "resources"

    export_resources_dir.mkdir(parents=True, exist_ok=True)

    if resources_source_dir.exists():
        for file in resources_source_dir.iterdir():
            if file.is_file():
                if file.suffix.lower() in RESOURCE_IMAGE_EXTENSIONS:
                    if CURRENT.get():
                        CURRENT.get().context = asset_provenance(file.name)
                    if not copy_validated_image(file, export_resources_dir / file.name):
                        continue
                else:
                    shutil.copy(file, export_resources_dir / file.name)
                print(f"[Resource] Copied: {file.name}")
        if CURRENT.get():
            CURRENT.get().context = Provenance()
    else:
        print("[Resource] No resources folder found for this module.")

    # Copy runtime templates
    for filename in [
        "index.html",
        "runtime_core.js",
        "runtime_drawer.js",
        "runtime_engage.js",
        "runtime_resume.js",
        "runtime.js",
        "runtime_state.js",
        "runtime_quiz.js",
        "runtime_bridge.js",
        "styles.css"
    ]:
        shutil.copy(templates_dir / filename, export_dir / filename)

    # --------------------------------------------------
    # 🔹 Asset Processing
    # --------------------------------------------------

    used_images = collect_image_references(module)
    missing_assets = []

    asset_lookup = selections if selections is not None else validate_asset_inputs(module, assets_source_dir)
    processed = {}

    filename_map = {}

    for img_name in used_images:

        key = img_name

        if key not in asset_lookup:
            missing_assets.append(img_name)
            continue

        source_path = asset_lookup[key]
        if source_path in processed:
            filename_map[img_name] = processed[source_path]
            continue
        if CURRENT.get():
            CURRENT.get().context = asset_provenance(img_name)

        ext = source_path.suffix.lower()

        SUPPORTED_IMAGE_EXTENSIONS = (
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".gif",
            ".svg"
        )

        SUPPORTED_VIDEO_EXTENSIONS = (
            ".mp4",
            ".webm"
        )

        SUPPORTED_MEDIA_EXTENSIONS = (
            *SUPPORTED_IMAGE_EXTENSIONS,
            *SUPPORTED_VIDEO_EXTENSIONS
        )

        if ext not in SUPPORTED_MEDIA_EXTENSIONS:
            continue
        
        print(f"[Asset] Processing: {source_path.name} (ext={ext})")

        # --------------------------------------------------
        # Raster Images → Convert to WebP
        # --------------------------------------------------

        RASTER_IMAGE_EXTENSIONS = (
            ".png",
            ".jpg",
            ".jpeg",
            ".gif"
        )

        if ext in RASTER_IMAGE_EXTENSIONS:

            new_filename = normalize_filename(source_path.stem) + ".webp"
            target_path = export_assets_dir / new_filename

            if not convert_to_webp(source_path, target_path):
                continue

            filename_map[img_name] = new_filename

        # --------------------------------------------------
        # SVG → Copy directly
        # --------------------------------------------------

        elif ext == ".svg":

            normalized_name = normalize_filename(source_path.name)
            target_path = export_assets_dir / normalized_name

            if not copy_validated_image(source_path, target_path):
                continue

            filename_map[img_name] = normalized_name

        # --------------------------------------------------
        # Video → Copy directly (for now)
        # --------------------------------------------------

        elif ext in SUPPORTED_VIDEO_EXTENSIONS:

            normalized_name = normalize_filename(source_path.name)
            target_path = export_assets_dir / normalized_name

            if ENABLE_VIDEO_COMPRESSION:

                try:

                    print(f"[Video] Compressing: {source_path.name}")

                    compress_video(source_path, target_path)

                    print(f"[Video] Compression complete: {normalized_name}")

                except Exception as e:

                    print(f"⚠️ Video compression failed: {source_path.name}")
                    print(f"⚠️ Reason: {e}")
                    print("⚠️ Falling back to original video...")

                    shutil.copy(source_path, target_path)

            else:

                print(f"[Video] Copying without compression: {source_path.name}")

                shutil.copy(source_path, target_path)

            # --------------------------------------------------
            # Generate Poster Frame
            # --------------------------------------------------

            try:

                poster_filename = (
                    Path(normalized_name).stem + "_poster.jpg"
                )

                poster_path = export_assets_dir / poster_filename

                generate_video_poster(
                    target_path,
                    poster_path
                )

                print(f"[Video] Poster created: {poster_filename}")

            except Exception as e:

                print(f"⚠️ Poster generation failed: {normalized_name}")
                print(f"⚠️ Reason: {e}")
            filename_map[img_name] = normalized_name

        # --------------------------------------------------
        # Already WebP
        # --------------------------------------------------

        elif ext == ".webp":

            normalized_name = normalize_filename(source_path.name)
            target_path = export_assets_dir / normalized_name

            if not copy_validated_image(source_path, target_path):
                continue

            filename_map[img_name] = normalized_name

        if img_name in filename_map:
            processed[source_path] = filename_map[img_name]

    if CURRENT.get():
        CURRENT.get().context = Provenance()
        CURRENT.get().block()
    if missing_assets:
        missing_assets_sorted = sorted(set(missing_assets))
        raise RuntimeError(
            "❌ Missing assets:\n" + "\n".join(f"- {a}" for a in missing_assets_sorted)
        )

    # --------------------------------------------------
    # 🔹 Update module object with normalized filenames
    # --------------------------------------------------

    for slide in module.slides:

        if hasattr(slide, "image") and slide.image in filename_map:
            slide.image = filename_map[slide.image]

        if hasattr(slide, "intro_image") and slide.intro_image in filename_map:
            slide.intro_image = filename_map[slide.intro_image]

        if slide.type == "engage_1":
            for item in slide.items:
                if item.image in filename_map:
                    item.image = filename_map[item.image]

        if slide.type == "engage_2":
            for layer in slide.layers:
                if layer.image in filename_map:
                    layer.image = filename_map[layer.image]

    # --------------------------------------------------
    # 🔹 Collect Resources Automatically
    # --------------------------------------------------

    resources = []

    resources_source_dir = resources_dir

    if resources_source_dir.exists():
        for file in resources_source_dir.iterdir():
            if file.is_file() and file.suffix.lower() == ".pdf":
                resources.append({
                    "title": file.stem.replace("-", " "),
                    "file": file.name
                })
                
    # ✅ Sort alphabetically (case-insensitive)
    resources.sort(key=lambda r: r["title"].lower())

    # --------------------------------------------------
    # 🔹 Write final module.json
    # --------------------------------------------------

    (export_dir / "module.json").write_text(
        json.dumps({
            "module_title": stage1_output["module_title"],
            "module_id": stage1_output["module_id"],
            "version": COMPILER_VERSION,
            "resources": resources,
            "slides": [s.model_dump() for s in module.slides]
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    # --------------------------------------------------
    # 🔹 Stage 3 Audit
    # --------------------------------------------------

    module._source_map["resolved_assets"] = {
        final: [origin for original, entries in module._source_map.get("assets", {}).items()
                if filename_map.get(original, original) == final for origin in entries]
        for final in filename_map.values()
    }
    stage3_audit(module, export_assets_dir)

    print(f"📦 Runtime package created at: {export_dir}")
    return export_dir


# --------------------------------------------------
# CLI
# --------------------------------------------------

def _auto_detect_input() -> Path:
  project_root = Path(__file__).resolve().parents[2]
  raw_dir = project_root / "data" / "raw"

  if not raw_dir.exists():
      raise SystemExit(f"❌ data/raw directory not found at {raw_dir}")

  docx_files = list(raw_dir.glob("*.docx"))

  if len(docx_files) == 0:
      raise SystemExit("❌ No .docx files found in data/raw")

  if len(docx_files) > 1:
      names = "\n".join(str(p.name) for p in docx_files)
      raise SystemExit(
          f"❌ Multiple .docx files found in data/raw:\n{names}\n"
          "Please specify --in explicitly."
      )

  return docx_files[0]


def main():
  parser = argparse.ArgumentParser(
      description="Compile Word blueprint into runtime JSON"
  )
  parser.add_argument("--in", dest="input_path", required=False)
  parser.add_argument("--out", dest="output_path", required=False)
  parser.add_argument("--shared-assets-dir", type=Path, help="Optional shared media directory (no saved UI settings used)")
  parser.add_argument("--debug", action="store_true")
  parser.add_argument("--auto-word-formatting", action="store_true",
                      help="Preserve direct Word bold, italic, and centered body text")

  args = parser.parse_args()

  if args.input_path:
      input_path = Path(args.input_path)
  else:
      input_path = _auto_detect_input()
      print(f"📄 Auto-detected input: {input_path.name}")

  if not input_path.exists():
      raise SystemExit(f"❌ Input file not found: {input_path}")

  if args.output_path:
      output_path = Path(args.output_path)
  else:
      output_path = Path("data") / "exports" / f"{input_path.stem}.json"

  compile_module(input_path, output_path, auto_word_formatting=args.auto_word_formatting, shared_assets_dir=args.shared_assets_dir)


if __name__ == "__main__":
  main()
