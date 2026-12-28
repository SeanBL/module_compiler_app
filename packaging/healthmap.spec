# Existing one-file PyInstaller approach, restricted to application resources.
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH).parent
compiler = root / 'healthmap_module_compiler' / 'src' / 'module_compiler'
datas = []
for directory, destination in ((root / 'templates', 'templates'),
                               (root / 'static', 'static'),
                               (compiler / 'stage3' / 'templates', 'module_compiler/stage3/templates')):
    for file in sorted(directory.rglob('*')):
        if file.is_file() and '__pycache__' not in file.parts:
            datas.append((str(file), str(Path(destination) / file.relative_to(directory).parent)))
binaries = []
hiddenimports = ['module_compiler', 'docx', 'pydantic', 'PIL']
for package in ('pydantic', 'PIL'):
    package_data, package_binaries, package_imports = collect_all(package)
    datas += package_data
    binaries += package_binaries
    hiddenimports += package_imports

a = Analysis([str(root / 'app.py')],
             pathex=[str(root), str(compiler.parent)],
             binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=[],
             noarchive=False, optimize=0)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='app',
          debug=False, bootloader_ignore_signals=False, strip=False,
          upx=True, upx_exclude=[], runtime_tmpdir=None, console=True,
          disable_windowed_traceback=False, argv_emulation=False,
          target_arch=None, codesign_identity=None, entitlements_file=None)
