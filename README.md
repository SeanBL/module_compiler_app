Use this command to run the app:
python app.py


Use this command to build the EXE:

python -m PyInstaller --onefile \
--hidden-import=module_compiler \
--hidden-import=docx \
--hidden-import=pydantic \
--hidden-import=PIL \
--collect-all pydantic \
--collect-all PIL \
--add-data "templates;templates" \
--add-data "static;static" \
--add-data "healthmap_module_compiler;healthmap_module_compiler" \
--add-data "healthmap_module_compiler/src/module_compiler;module_compiler" \
app.py
# Shared Asset Library settings (MC2.1)

Open **Shared Asset Library settings** in the compiler, paste an absolute local
folder path without surrounding quotes, enable the library if desired, and save.
The browser-based application uses a path input rather than a native folder picker.
Spaces, Unicode characters, and nested directories are supported. You can change
the path or disable the library at any time. An enabled path must be an existing,
readable directory; an unavailable saved directory is reported when the page loads.

Shared asset retrieval is not active until MC2.2. Compilation still uses only the
uploaded ZIP. This setting does not scan or modify the shared directory.

Settings persist as UTF-8 JSON in the per-user configuration directory:
`%APPDATA%\WiRED\ModuleCompiler\settings.json` on Windows (falling back to
`~/AppData/Roaming`), `~/Library/Application Support/WiRED/ModuleCompiler/settings.json`
on macOS, and `$XDG_CONFIG_HOME/WiRED/ModuleCompiler/settings.json` on Linux
(falling back to `~/.config`). Development and frozen builds use the same location,
independent of the repository, executable extraction directory, and build outputs.
Missing settings default to disabled. Invalid or unreadable settings produce a
disabled state with feedback. Saves use a temporary sibling file and atomic
replacement so a failed write leaves previous saved settings intact. Settings are
not included in module packages.
