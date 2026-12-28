"""Build ownership regressions using synthetic DOCX and real runtime packaging."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
import importlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from docx import Document
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "healthmap_module_compiler" / "src"))
sys.path.insert(0, str(ROOT))
compiler = importlib.import_module("module_compiler.compile_module")
bridge = importlib.import_module("compiler_bridge")
from module_compiler.build_workspace import create_build


class BuildIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.builds = self.root / "builds"
        self.assets = self.root / "assets"
        self.assets.mkdir()
        Image.new("RGB", (4, 4), "red").save(self.assets / "picture.png")
        (self.assets / "unused.svg").write_text("<svg/>")
        self.resources = self.root / "resources"
        self.resources.mkdir()
        (self.resources / "handout.pdf").write_bytes(b"%PDF-synthetic")
        self.docx = self.root / "module.docx"
        self.document()
        self.stdout = contextlib.redirect_stdout(io.StringIO())
        self.stdout.__enter__()
        self.addCleanup(self.stdout.__exit__, None, None, None)

    def document(self, image="picture", valid=True):
        doc = Document()
        if valid:
            doc.add_paragraph("Module title: Isolation")
        doc.add_paragraph("Module id: 123")
        table = doc.add_table(rows=3, cols=3)
        table.cell(0, 0).text = "Header: Example"
        for cell, text in zip(table.rows[1].cells, ("English", "Image", "Notes")):
            cell.text = text
        table.cell(2, 0).text = "Example content"
        table.cell(2, 1).text = image
        table.cell(2, 2).text = "Slide type = panel"
        doc.save(self.docx)

    def run_build(self, name):
        return bridge.run_compiler_pipeline(self.docx, self.builds, build_id=name,
                                            assets_dir=self.assets, resources_dir=self.resources)

    @staticmethod
    def contents(root):
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def test_exact_output_real_package_and_unchanged_inputs(self):
        original = (self.docx.read_bytes(), self.contents(self.assets), self.contents(self.resources))
        result = self.run_build("success")
        self.assertEqual(result["output_dir"], self.builds / "success" / "module_output")
        self.assertEqual(original, (self.docx.read_bytes(), self.contents(self.assets), self.contents(self.resources)))
        with zipfile.ZipFile(result["zip_path"]) as archive:
            names = archive.namelist()
            self.assertIn("index.html", names)
            self.assertIn("runtime_core.js", names)
            self.assertIn("assets/picture.webp", names)
            self.assertIn("assets/resources/handout.pdf", names)
            self.assertNotIn("assets/unused.svg", names)
            module = json.loads(archive.read("module.json"))
            from module_compiler.version import COMPILER_VERSION
            self.assertEqual(module["version"], COMPILER_VERSION)
            self.assertEqual(module["slides"][0]["image"], "picture.webp")
            self.assertEqual(module["resources"], [{"title": "handout", "file": "handout.pdf"}])
        template = ROOT / "healthmap_module_compiler/src/module_compiler/stage3/templates/runtime_core.js"
        self.assertEqual((result["output_dir"] / "runtime_core.js").read_bytes(), template.read_bytes())
        self.assertTrue(result["annotated_doc"].is_file())

    def test_failure_preserves_success_and_has_own_diagnostics(self):
        self.run_build("good")
        before = self.contents(self.builds / "good")
        self.document(image="missing")
        with self.assertRaisesRegex(RuntimeError, "Missing assets"):
            self.run_build("bad")
        self.assertEqual(before, self.contents(self.builds / "good"))
        self.assertFalse((self.builds / "bad/module_output.zip").exists())
        self.assertFalse((self.builds / "bad/module_output").exists())
        self.assertTrue((self.builds / "bad/module_ANNOTATED.docx").is_file())
        log = (self.builds / "bad/failure.log").read_text(encoding="utf-8")
        self.assertIn("Build bad", log)
        self.assertIn("Missing assets", log)

    def test_stale_exports_are_never_consumed_or_removed(self):
        stale = self.root / "data/exports/stale"
        stale.mkdir(parents=True)
        (stale / "module.json").write_text("stale")
        with patch.object(compiler, "PROJECT_ROOT", self.root):
            result = self.run_build("current")
        self.assertEqual((stale / "module.json").read_text(encoding="utf-8"), "stale")
        self.assertEqual(json.loads((result["output_dir"] / "module.json").read_text(encoding="utf-8"))["module_title"], "Isolation")

    def test_archive_failure_cannot_publish_zip_or_damage_previous(self):
        self.run_build("good")
        before = self.contents(self.builds / "good")
        def broken_archive(base, *args):
            Path(base + ".zip").write_bytes(b"partial")
            raise OSError("archive failed")
        with patch.object(bridge.shutil, "make_archive", side_effect=broken_archive):
            with self.assertRaisesRegex(OSError, "archive failed"):
                self.run_build("broken")
        self.assertFalse((self.builds / "broken/module_output.zip").exists())
        self.assertEqual(before, self.contents(self.builds / "good"))

    def test_zip_publication_failure_is_private(self):
        rename = Path.rename
        def fail_zip(path, target):
            if Path(target).name == "module_output.zip":
                raise OSError("publication failed")
            return rename(path, target)
        with patch.object(Path, "rename", fail_zip):
            with self.assertRaisesRegex(OSError, "publication failed"):
                self.run_build("broken")
        self.assertFalse((self.builds / "broken/module_output.zip").exists())

    def test_audit_failure_never_publishes_output(self):
        output = self.root / "previous.json"
        output.write_text("previous")
        with patch.object(compiler, "stage3_audit", side_effect=RuntimeError("audit failed")):
            with self.assertRaisesRegex(RuntimeError, "audit failed"):
                compiler.compile_module(self.docx, output, build_id="audit",
                                        assets_dir=self.assets, resources_dir=self.resources)
        self.assertEqual(output.read_text(), "previous")
        self.assertFalse((self.builds / "audit/module_output").exists())
        self.assertFalse((self.builds / "audit/module_output.zip").exists())
        self.assertTrue((self.builds / "audit/work/package/module.json").is_file())

    def test_flask_real_upload_and_download(self):
        app = importlib.import_module("app")
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.write(self.docx, "nested/module.docx")
            archive.write(self.assets / "picture.png", "nested/assets/picture.png")
            archive.write(self.resources / "handout.pdf", "nested/resources/handout.pdf")
        with patch.object(app, "BUILD_DIR", self.builds):
            client = app.app.test_client()
            response = client.post("/build", data={"zip_file": (io.BytesIO(payload.getvalue()), "module.zip")})
            self.assertIn(b"Module built successfully", response.data)
            current = next(p for p in self.builds.iterdir() if p.name != '.storage')
            response = client.get(f"/download/{current.name}")
            self.assertEqual(response.status_code, 200)
            self.assertIn("isolation_123.zip", response.headers["Content-Disposition"])
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertIn("assets/resources/handout.pdf", archive.namelist())
            response.close()
            response = client.get(f"/preview/{current.name}/")
            self.assertEqual(response.status_code, 200)
            response.close()

    def test_annotation_failure_keeps_primary_error(self):
        self.document(valid=False)
        with patch.object(compiler, "generate_annotated_doc", side_effect=OSError("annotation failed")):
            with self.assertRaisesRegex(RuntimeError, "Missing 'Module title:'"):
                self.run_build("bad")
        log = (self.builds / "bad/failure.log").read_text(encoding="utf-8")
        self.assertIn("annotation failed", log)
        self.assertIn("Missing 'Module title:'", log)

    def test_cleanup_failure_keeps_primary_error_and_prior_cli_json(self):
        output = self.root / "existing.json"
        output.write_text("previous valid JSON")
        original_unlink=Path.unlink
        def fail_compiler_cleanup(path,*args,**kwargs):
            if '.storage' in path.parts:return original_unlink(path,*args,**kwargs)
            raise OSError("cleanup failed")
        with (patch.object(compiler.os, "replace", side_effect=OSError("primary publication error")),
              patch.object(Path, "unlink", fail_compiler_cleanup)):
            with self.assertRaisesRegex(OSError, "primary publication error"):
                compiler.compile_module(self.docx, output, assets_dir=self.assets,
                                        resources_dir=self.resources, build_id="cli")
        self.assertEqual(output.read_text(encoding="utf-8"), "previous valid JSON")
        self.assertIn("cleanup failed", (self.builds / "cli/failure.log").read_text(encoding="utf-8"))

    def test_repeated_build_identifier_cannot_modify_success(self):
        self.run_build("same")
        before = self.contents(self.builds / "same")
        with self.assertRaises(FileExistsError):
            self.run_build("same")
        self.assertEqual(before, self.contents(self.builds / "same"))

    def test_cli_keeps_flags_and_returns_json_with_owned_runtime(self):
        self.document(image="")
        output = self.root / "cli.json"
        with (patch.object(compiler, "PROJECT_ROOT", self.root),
              patch.object(sys, "argv", ["compile_module", "--in", str(self.docx),
                                         "--out", str(output), "--auto-word-formatting"])):
            compiler.main()
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["module_id"], "123")
        build = next(p for p in self.builds.iterdir() if p.name != '.storage')
        self.assertTrue((build / "module_output/module.json").is_file())
        self.assertTrue((build / "module_ANNOTATED.docx").is_file())

    def test_overlapping_builds_use_separate_snapshots(self):
        barrier = threading.Barrier(2)
        package = compiler.package_runtime
        paths = []
        def overlap(*args, **kwargs):
            paths.append(kwargs)
            barrier.wait(timeout=15)
            return package(*args, **kwargs)
        with patch.object(compiler, "package_runtime", side_effect=overlap):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(self.run_build, ("one", "two")))
        for key in ("assets_dir", "resources_dir", "export_dir"):
            self.assertNotEqual(paths[0][key], paths[1][key])
        for result in results:
            self.assertTrue(result["zip_path"].exists())
            self.assertEqual((result["output_dir"] / "assets/resources/handout.pdf").read_bytes(), b"%PDF-synthetic")

    def test_failed_overlapping_build_does_not_disrupt_success(self):
        barrier = threading.Barrier(2)
        package = compiler.package_runtime
        def overlap(*args, **kwargs):
            barrier.wait(timeout=15)
            if "bad" in kwargs["export_dir"].parts:
                raise RuntimeError("independent failure")
            return package(*args, **kwargs)
        with patch.object(compiler, "package_runtime", side_effect=overlap):
            with ThreadPoolExecutor(max_workers=2) as pool:
                good = pool.submit(self.run_build, "good")
                bad = pool.submit(self.run_build, "bad")
                with self.assertRaisesRegex(RuntimeError, "independent failure"):
                    bad.result(timeout=20)
                result = good.result(timeout=20)
        self.assertTrue(result["zip_path"].is_file())
        self.assertFalse((self.builds / "bad/module_output.zip").exists())
        self.assertIn("independent failure", (self.builds / "bad/failure.log").read_text(encoding="utf-8"))

    def test_flask_early_failure_uses_current_id_and_blocks_preview(self):
        app = importlib.import_module("app")
        self.run_build("previous")
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("no-document.txt", "invalid package")
        with patch.object(app, "BUILD_DIR", self.builds):
            client = app.app.test_client()
            response = client.post("/build", data={"zip_file": (io.BytesIO(payload.getvalue()), "bad.zip")})
            self.assertIn(b"No .docx file", response.data)
            failed = next(p for p in self.builds.iterdir() if p.name not in {"previous", ".storage"})
            self.assertIn(failed.name, (failed / "failure.log").read_text(encoding="utf-8"))
            self.assertNotIn(b"/download-annotated/previous", response.data)
            self.assertEqual(client.get(f"/preview/{failed.name}/").status_code, 404)
            self.assertEqual(client.get(f"/preview/{failed.name}/module.json").status_code, 404)
            self.assertEqual(client.get(f"/download/{failed.name}").status_code, 302)


if __name__ == "__main__":
    unittest.main()
