# HealthMAP Module Compiler 1.2.0

Convert approved Word source packages into self-contained HealthMAP learning modules.

## Practical workflow

1. Upload the source ZIP containing one Word document, its assets and optional resources.
   Each attempt has an isolated workspace. Compilation publishes a downloadable module
   only after validation and packaging succeed; failed attempts preserve previous builds.
2. Review structured diagnostics. Download the annotated Word document for source-level
   corrections. Guided navigation visits outstanding document, asset/package and image
   blockers, including collapsed cards, in priority order.
3. Use conservative structural/exact image recovery where verified. Perceptual image
   suggestions are advisory and require operator confirmation. Search and filter the
   virtualized asset browser to inspect and select other eligible images. Saved selections
   await recompilation; independent blockers still prevent publication. Unsupported or
   uncertain roles and complex Word content may require manual Word editing.
4. Recompile confirmed corrections into a separate build. To continue editing in Word,
   export a revised source ZIP, including selected assets, even while document errors block
   compilation. Files beginning `REVISED_SOURCE_NOT_FOR_RELEASE` are authoring packages,
   **not distributable modules**. Upload the corrected source package to compile again.

Shared Asset Library settings accept an absolute local directory path. Enable and save
it to resolve assets from both uploaded files and the library. Exact uploaded filenames
have precedence; ambiguous matches block compilation. Each build verifies selected files
and keeps private snapshots. Originals and shared assets remain unchanged. Settings persist
per user in `%APPDATA%/WiRED/ModuleCompiler/settings.json` on Windows, independently of
where the executable is installed. CLI compilation uses an explicit `--shared-assets-dir`
option rather than saved UI settings.

## Temporary working storage

The compiler is **not a module repository**. Save original source packages, revised
source packages and completed modules externally. Internal files support previews,
diagnostics, corrections and source export. Seven days is the default **cleanup eligibility
threshold**, not automatic deletion. Review and explicitly confirm cleanup in the storage
interface. Active operations, pending corrections, required build dependencies and uncertain
workspaces remain protected. Compilation success or downloading does not mark a workspace
finished. Do not manually remove control files while compiler instances are running.

## Build Windows Executable (Git Bash)

Run these commands from the repository root in **Git Bash**. Install 64-bit
CPython 3.11 with the Windows `py` launcher first. Create a dedicated build
environment once; these commands do not use the old `venv`:

```bash
py -3.11 -m venv .env
./.env/Scripts/python.exe -m pip install -r requirements-build.txt
```

`requirements-build.txt` includes the runtime dependencies from `requirements.txt`.
Rerun the installation command if the pinned requirements change. Activation is
unnecessary because the commands explicitly use the build environment's Python.

Build the latest executable with this single copy-and-paste command:

```bash
./.env/Scripts/python.exe -m PyInstaller --noconfirm --distpath dist/latest --workpath build/latest packaging/healthmap.spec
```

Output: **`dist/latest/app.exe`**, relative to the repository root. Subsequent
builds replace this latest-build output; keep accepted stable executables separately.
The source-controlled spec supplies the executable name, resource mappings and imports.

Before a future release, edit `COMPILER_VERSION` in
`healthmap_module_compiler/src/module_compiler/version.py` to the intended version,
update the release notes, then build. This value supplies startup and generated module
metadata; changing a filename alone does not change the compiler version.

See [Windows packaging](packaging/README.md) for isolated release-candidate builds
and deployment checks.

## Run and deploy

Windows users can launch the prepared executable and open `http://127.0.0.1:5000/`.
Only one compiler should use that port. Frozen working files are stored beneath the system
temporary directory in `module_compiler_runtime`; never store external originals there.
Video processing requires `ffmpeg.exe` on PATH; FFmpeg is not bundled. FFprobe can be used
for deployment checks. Existing codecs and video roles are unchanged.

For source use, install Python 3.11 and the pinned runtime dependencies, then run:

```powershell
python -m pip install -r requirements.txt
python app.py
```

See [Windows packaging](packaging/README.md) for the reproducible one-file build recipe
and [1.2.0 release notes](RELEASE_NOTES.md) for validation and deployment limitations.
