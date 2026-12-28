"""Release recipe contains only intended application resources."""
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


class ReleasePackagingTests(unittest.TestCase):
    def test_resource_allowlist_and_portable_source_paths(self):
        recipe = Path(__file__).resolve().parents[1] / 'packaging/healthmap.spec'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ('packaging', 'templates', 'static',
                         'healthmap_module_compiler/src/module_compiler/stage3/templates',
                         'builds/private', 'healthmap_module_compiler/data/raw'):
                (root/name).mkdir(parents=True)
            for name in ('templates/index.html', 'static/app.js',
                         'healthmap_module_compiler/src/module_compiler/stage3/templates/runtime.js',
                         'builds/private/source.docx', 'healthmap_module_compiler/data/raw/private.docx'):
                (root/name).write_text('fixture')
            captured = {}
            def analysis(scripts, **kwargs):
                from types import SimpleNamespace
                captured.update(scripts=scripts, **kwargs)
                return SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])
            with patch('PyInstaller.utils.hooks.collect_all', return_value=([], [], [])):
                runpy.run_path(str(recipe), init_globals=dict(
                    SPECPATH=str(root/'packaging'), Analysis=analysis,
                    PYZ=lambda *args: None, EXE=lambda *args, **kwargs: None))
            self.assertEqual(captured['scripts'], [str(root/'app.py')])
            self.assertEqual(len(captured['datas']), 3)
            self.assertEqual({destination for _, destination in captured['datas']},
                             {'templates', 'static', str(Path('module_compiler/stage3/templates'))})
            self.assertTrue(all('private' not in source for source, _ in captured['datas']))
            self.assertIn(str(root/'healthmap_module_compiler/src'), captured['pathex'])
