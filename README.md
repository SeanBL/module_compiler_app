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
# Shared Asset Library (MC2.2)

Open **Shared Asset Library settings** in the compiler, paste an absolute local
folder path without surrounding quotes, enable the library if desired, and save.
The browser-based application uses a path input rather than a native folder picker.
Spaces, Unicode characters, and nested directories are supported. You can change
the path or disable the library at any time. An enabled path must be an existing,
readable directory; an unavailable saved directory is reported when the page loads.

When enabled, each build indexes supported media recursively within the library.
Directory links/junctions and file links are skipped. Only selected media are copied
into build-owned staging and processed by the existing media pipeline. The shared
library and original document remain unchanged. Runtime packages are self-contained;
PDF/resources continue to come from the uploaded package.

Exact filenames (case-insensitive), then exact extensionless stems take precedence
before legacy normalized stems. Equivalent exact uploaded matches take priority over
shared matches. Competing files in a tier block compilation, with candidate names
and source comments; rename files or use a unique filename with extension. Unlike
the legacy resolver, ambiguous normalized stems never silently pick a winner.
Normalized output collisions also block publication. A missing library warns when
the uploaded assets suffice; unresolved required assets block compilation.

The assets folder may be omitted or empty when all media come from the library.
Each build captures settings at upload start, indexes once, and stages only selected
shared media. Later builds discover library changes. Asset counts deduplicate repeated
references and aliases selecting the same candidate. Build-private
`asset_selections.json` records actual source selections and local paths, never included
in distributable modules. CLI callers may opt in with `--shared-assets-dir PATH`;
without that argument, CLI behavior remains independent of saved UI settings.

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

## Image-cell recovery and filename suggestions (MC3.1)

During compilation, image paragraphs are checked against the same build-local asset
index used for hybrid resolution. Empty paragraphs remain ignored. With exactly one
unambiguous reference, isolated punctuation or a single unresolved letter may be
ignored with a warning and a comment on the original stray paragraph. A valid
single-letter filename is never discarded. When the first meaningful reference resolves uniquely, trailing plain text with
no asset match, ambiguity, explicit filename/path/command syntax, or plausible
filename suggestion retains legacy first-reference behavior with an unused-text
warning. This is a conservative compatibility heuristic, not a claim that the text
was accidental. Meaningful preceding text, competing references, and uncertain
filename or command content still block compilation for clarification. Existing separate image rows,
slide commands, and runtime contracts remain unchanged. Standalone structural
extraction without a build asset index retains its existing behavior.

Unresolved filenames may receive up to three deterministic local similarity
suggestions, labeled with source and shared relative folder. Short references and
weak similarities are suppressed. Suggestions never substitute files automatically.
Original cell paragraphs and recovery diagnostics remain in build-private records;
original documents, embedded thumbnails, and source assets are not modified.
