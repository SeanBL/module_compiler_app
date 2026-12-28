"""Frozen Windows logging must tolerate limited redirected console encodings."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class WindowsConsoleTests(unittest.TestCase):
    def test_frozen_startup_preserves_data_with_ascii_console(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            env = os.environ.copy()
            env['PYTHONIOENCODING'] = 'ascii:strict'
            env['PYTHONPATH'] = os.pathsep.join(str(p) for p in sys.path if p)
            env['APPDATA'] = temporary
            script = """
import sys, tempfile
from pathlib import Path
sys.frozen = True
sys._MEIPASS = sys.argv[1]
tempfile.tempdir = sys.argv[2]
import app
text = '\\U0001f9e0 authored \\u2014 \\u4e2d\\u6587'
print(text)
print(text, file=sys.stderr)
target = Path(sys.argv[2]) / 'authored.txt'
target.write_text(text, encoding='utf-8')
assert target.read_text(encoding='utf-8') == text
assert app.RUNTIME_BASE == Path(sys.argv[2]) / 'module_compiler_runtime'
"""
            result = subprocess.run(
                [sys.executable, '-c', script, str(root), temporary],
                cwd=root, env=env, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr.decode('ascii'))
            self.assertIn(b'\\U0001f9e0 authored \\u2014 \\u4e2d\\u6587', result.stdout)
            self.assertIn(b'\\U0001f9e0 authored \\u2014 \\u4e2d\\u6587', result.stderr)


if __name__ == '__main__':
    unittest.main()
