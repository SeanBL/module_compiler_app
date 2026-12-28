# Windows executable packaging

Use 64-bit CPython 3.11 on Windows. The pinned versions in `requirements.txt` and
`requirements-build.txt` record the successful installed runtime/build environment;
they do not upgrade the accepted dependencies. Test tooling is separate (pytest 7.4.0).
Use a clean environment, rather than an environment containing the obsolete `pathlib`
backport rejected by PyInstaller.

From the repository root:

```powershell
py -3.11 -m venv .env
.env/Scripts/python.exe -m pip install -r requirements-build.txt
$candidateRoot=Join-Path $env:TEMP ('HealthMAP-1.2.0-RC-'+[guid]::NewGuid())
.env/Scripts/python.exe -m PyInstaller --noconfirm --distpath "$candidateRoot/dist" --workpath "$candidateRoot/work" packaging/healthmap.spec
Get-FileHash "$candidateRoot/dist/app.exe" -Algorithm SHA256
```

Expected output: `$candidateRoot/dist/app.exe`. Each build uses a new directory;
do not replace an existing stable executable before review. This recipe produces
a candidate, not a published release. Byte-identical EXE reproducibility across
machines/toolchains is not asserted.

`packaging/healthmap.spec` is source-controlled through a narrow `.gitignore`
exception. The older local `app.spec` remains ignored and is not required. The
recipe retains the accepted PyInstaller one-file console configuration and
collect-all behavior for PIL/pydantic. Hidden imports are module_compiler, docx,
pydantic and PIL. Explicit analysis paths include the repository and compiler src,
so compiler Python code is collected into the frozen archive. Resource mappings:

| Source | Frozen destination |
| --- | --- |
| `templates/` | `templates/` |
| `static/` | `static/` |
| `healthmap_module_compiler/src/module_compiler/stage3/templates/` | `module_compiler/stage3/templates/` |

This replaces the old broad compiler-directory data copy with the required runtime
templates. It excludes private data, builds, reports, settings, tests, source packages,
validation artifacts and bytecode caches from application data. Do not add whole
working directories to the data list. FFmpeg/FFprobe are external PATH tools, not
bundled binaries. Standard Python/third-party native dependencies are handled by
PyInstaller hooks.

For isolated candidate testing, set TEMP, TMP **and TMPDIR** to one disposable test
directory, and APPDATA to a separate test settings directory before launch. Leave
PYTHONPATH unset and launch from outside the checkout. Verify version 1.2.0 through
startup output and compiled `module.json`, static resources, preview/download and
temporary working paths. Normal operation uses the user's existing APPDATA settings.
Do not exercise cleanup on real accumulated workspaces.

Clean-machine Windows verification remains outstanding. Confirm PATH FFmpeg availability
and media playback on the deployment machine. Android validation is deferred to routine
module deployment; no device-level execution is claimed. Retain the accepted headless
browser GPU failure and shell Node skip in validation records.
