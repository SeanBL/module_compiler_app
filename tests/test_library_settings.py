"""MC2.1 settings tests use only isolated temporary paths."""
import importlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from module_compiler.library_settings import LibrarySettings, SettingsStore, settings_path, validate


class LibrarySettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'config' / 'settings.json'
        self.store = SettingsStore(self.path)
        self.assets = self.root / 'Shared assets 日本語' / 'nested folder'
        self.assets.mkdir(parents=True)
        (self.assets / 'untouched.txt').write_bytes(b'original')
        self.settings = LibrarySettings(True, str(self.assets))

    def test_default_disabled(self):
        self.assertEqual(self.store.load(), (LibrarySettings(), None))
        self.assertFalse(self.path.exists())

    def test_reload_change_disable_and_unchanged_contents(self):
        before = {p.name: p.read_bytes() for p in self.assets.iterdir()}
        self.assertIsNone(self.store.save(self.settings))
        self.assertEqual(SettingsStore(self.path).load(), (self.settings, None))
        other = self.root / 'other'
        other.mkdir()
        changed = LibrarySettings(True, str(other))
        self.assertIsNone(self.store.save(changed))
        self.assertEqual(SettingsStore(self.path).load()[0], changed)
        disabled = LibrarySettings(False, str(other))
        self.assertIsNone(self.store.save(disabled))
        self.assertEqual(SettingsStore(self.path).load()[0], disabled)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.assets.iterdir()})

    def test_invalid_directories_preserve_saved_settings(self):
        self.store.save(self.settings)
        for path in ('', 'relative', str(self.root / 'missing'), str(self.assets / 'untouched.txt'), '\x00'):
            with self.subTest(path=path):
                self.assertIsNotNone(self.store.save(LibrarySettings(True, path)))
                self.assertEqual(self.store.load()[0], self.settings)
        with patch('module_compiler.library_settings.os.access', return_value=False):
            self.assertIn('not readable', validate(self.settings))
        self.assets.rename(self.root / 'moved')
        self.assertIn('unavailable', validate(self.store.load()[0]))

    def test_malformed_and_unreadable_config(self):
        self.path.parent.mkdir()
        for value in ('broken', '[]', '{}', '{"enabled":"yes","directory":"x"}', '{"enabled":true,"directory":42}'):
            self.path.write_text(value)
            settings, error = self.store.load()
            self.assertEqual(settings, LibrarySettings())
            self.assertIsNotNone(error)
        with patch.object(Path, 'read_text', side_effect=PermissionError):
            self.assertIsNotNone(self.store.load()[1])
        self.path.write_bytes(b'\xff')
        self.assertIsNotNone(self.store.load()[1])

    def test_write_failures_preserve_previous_bytes(self):
        self.store.save(self.settings)
        before = self.path.read_bytes()
        for target in ('os.replace', 'os.fsync', 'tempfile.NamedTemporaryFile'):
            with patch('module_compiler.library_settings.' + target, side_effect=PermissionError):
                self.assertIn('preserved', self.store.save(LibrarySettings(False, 'new')))
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        with patch.object(Path, 'mkdir', side_effect=PermissionError):
            self.assertIsNotNone(self.store.save(self.settings))
        self.assertEqual(self.path.read_bytes(), before)

    def test_per_user_path_independent_of_frozen_extraction(self):
        with patch('module_compiler.library_settings.sys.platform', 'win32'), patch.dict(os.environ, {'APPDATA': str(self.root)}), patch('sys._MEIPASS', str(self.assets), create=True):
            self.assertEqual(settings_path(), self.root / 'WiRED/ModuleCompiler/settings.json')

    def test_flask_persistence_safe_rendering_and_errors(self):
        module = importlib.import_module('app')
        with patch.dict(module.app.config, LIBRARY_SETTINGS_PATH=self.path):
            client = module.app.test_client()
            response = client.post('/settings/shared-assets', data={'library_enabled': 'on', 'library_directory': str(self.assets)}, follow_redirects=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Uploaded files take priority', response.data)
            # A freshly loaded application module reads the saved settings, without in-memory state.
            importlib.reload(module)
            with patch.dict(module.app.config, LIBRARY_SETTINGS_PATH=self.path):
                client = module.app.test_client()
                self.assertIn('日本語', client.get('/').get_data(as_text=True))
                response = client.post('/settings/shared-assets', data={'library_directory': '\"><script>alert(1)</script>'}, follow_redirects=True)
                self.assertNotIn(b'<script>alert(1)</script>', response.data)
                self.assertIn(b'&lt;script&gt;', response.data)
                self.assertFalse(self.store.load()[0].enabled)
                response = client.post('/settings/shared-assets', data={'library_enabled': 'on', 'library_directory': str(self.root / 'missing')}, follow_redirects=True)
                self.assertIn(b'unavailable', response.data)
                self.assertFalse(self.store.load()[0].enabled)
                with patch('module_compiler.library_settings.os.replace', side_effect=PermissionError):
                    response = client.post('/settings/shared-assets', data={'library_directory': 'new'}, follow_redirects=True)
                self.assertIn(b'preserved', response.data)
                with patch.object(Path, 'read_text', side_effect=PermissionError):
                    self.assertIsNotNone(module.library_store().load()[1])

    def test_enabled_library_does_not_change_real_build_or_package(self):
        from test_build_isolation import BuildIsolationTests
        fixture = BuildIsolationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        module = importlib.import_module('app')
        self.store.save(self.settings)
        before = {p.name: p.read_bytes() for p in self.assets.iterdir()}
        with patch.dict(module.app.config, LIBRARY_SETTINGS_PATH=self.path):
            fixture.test_flask_real_upload_and_download()
        import zipfile
        archive_path = next(fixture.builds.glob('*/module_output.zip'))
        with zipfile.ZipFile(archive_path) as archive:
            self.assertNotIn('assets/untouched.txt', archive.namelist())
            for name in archive.namelist():
                self.assertNotIn(str(self.assets).encode(), archive.read(name))
                self.assertNotIn(str(self.path).encode(), archive.read(name))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.assets.iterdir()})
