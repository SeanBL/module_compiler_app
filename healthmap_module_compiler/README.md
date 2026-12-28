# HealthMAP Module Compiler

Deterministic Python compiler that converts **human-certified Word (.docx) learning blueprints**
into **runtime JSON** used to generate offline HTML/CSS/JS learning modules for the HealthMAP app.

## Design principles

- No AI rewriting or content generation
- Input is assumed to be final and human-approved
- Deterministic output (same input → same JSON)
- Runtime-oriented schema (slides, engages, quizzes)
- Safe to regenerate at any time

## Status

Integrated compiler release 1.2.0. See the [application README](../README.md) and
[release notes](../RELEASE_NOTES.md) for deployment and accepted limitations.

## Optional Word formatting

Word formatting detection is disabled by default. Enable **Preserve Word bold,
italic, and centered body text** in the upload form, pass
`auto_word_formatting=True` to `compile_module()`, or use the CLI flag:

```shell
python -m module_compiler.compile_module --in blueprint.docx --out module.json --auto-word-formatting
```

This preserves directly applied bold/italic and RGB font colors (including mixed
text and bullets), and explicit paragraph centering in Panel, Engage 1, Engage 2, and Decision body
content. It reuses existing JSON modifiers and inline style commands. Inherited
Word styles, quiz text, headers, and button labels are excluded. Authored
`[STYLE=...]` and legacy `[ITALIC]` commands combine with native formatting at
each text segment, including formatting inside and outside authored spans.
The STYLE modifiers currently supported by the runtime are `bold`, `italic`,
`blue`, `red`, `green`, `color:#rrggbb`, and paragraph-level `center`.

RGB colors use exact six-digit hexadecimal values, canonicalized to lowercase;
explicit black and white are preserved. Directly applied theme colors are resolved
from the document's theme relationship and color-scheme mappings, including custom
themes. Word's theme tint/shade values adjust HSL luminance; tint takes precedence
if both are present. Cached RGB values on theme-colored runs are ignored, even
when missing or stale. Theme `srgbClr` values and system colors with a `lastClr`
fallback are supported. Default, automatic, and inherited colors generate no
native color modifier. Missing/malformed theme definitions or unsupported theme
color definitions leave the runtime's default color in control, without guessing
an Office palette or using stale run caches. Style inheritance and arbitrary
DrawingML color definitions/transforms are not resolved.

Python and JavaScript independently validate the complete RGB token.
The runtime assigns only the validated `element.style.color` property. Existing
named-color CSS values are unchanged. Authored colors override native colors in
their spans; in one modifier list named colors beat hex, and the last valid hex
wins when there is no named color. Rebuild modules to include RGB-aware runtime
code; older runtimes ignore this new modifier.

Compatible properties combine and duplicate modifiers collapse. Authored values
override native values only for the same property; inner authored scopes override
outer scopes. Multiple conflicting colors in one STYLE list retain the existing
CSS winner (`green`, then `red`, then `blue`), independent of list order. There
are no authored commands to turn bold or italic off: explicit native False does
not cancel an authored bold/italic command. The property registry and source
merge function are independent of command syntax and native property detection.

Inline output is flattened to nonnested STYLE spans; properties common to all
visible content use block modifiers. Explicit Word centering and an authored
whole-paragraph `center` modifier stay at block level. Inline `center` retains
the runtime's existing behavior (no alignment effect). Image positioning and
layout commands remain separate. Structural classification precedes formatting,
and other bracket commands remain intact for their existing processing paths.

When the option is disabled, existing command handling is unchanged. Malformed
or unmatched formatting markers are preserved without adding automatic inline
formatting to that paragraph; direct centering is still applied. Unsupported
Word content falls back to its existing extracted text rather than dropping it.

## Private visual matching evaluation (MC3.3A)

The standalone evaluator is an explicit local command that does not change
filename resolution or compilation decisions. With `src` on `PYTHONPATH`:

```powershell
python -m module_compiler.visual_matching --source-build EXISTING_BUILD --uploaded UPLOADED_ASSETS --shared ENABLED_LIBRARY --evaluations-root PRIVATE_EVALUATIONS
```

The source build must contain the MC3.2 `source_map.json` thumbnail inventory
and its `work/thumbnails/*.bin` artifacts. Omit `--shared` to disable library
evaluation. The command reads these inputs and creates a fresh owned workspace
under `PRIVATE_EVALUATIONS`; that root must be outside the source inputs and
package trees. No personal library settings are read or changed.

Results are in `<evaluation-id>/work/visual-matching/results.json`. Content
results retain candidate sources/relative folders, comparison methods, distances,
rejection reasons and competitors. Occurrences retain original Word locations,
authored references and independent association/runtime safeguards. Repeated
content shares one result. Binary and decoded-pixel identity are distinct;
perceptual matching combines hashes, color, aspect, alpha and local differences.
Distances are not probabilities. A strong perceptual candidate can still differ
in small medical details and is suitable only as a suggestion. All results are
advisory; automatic recovery eligibility is always false in MC3.3A.

Evaluation uses only Pillow and the standard library. It bounds individual
files to 32 MiB, static raster decoding to 8 million pixels, candidates to
20,000, comparison rows to 250,000 and verification samples to a 32 MiB LRU.
Animated, vector, ICC-profiled and ambiguous/high precision color images are
not decoded for matching. Crops, transforms, Word effects and fallback choices
are not rendered. Exact pixels require equal EXIF-oriented dimensions and all
8-bit RGBA samples, including hidden RGB under transparency, without resizing
or color management. Incomplete evaluations and unavailable files retain their
reasons. A session represents observed input snapshots; rebuild/re-evaluate
after input changes. Evaluation artifacts are never runtime package inputs.

## Visual recovery diagnostics (MC3.3B)

Compilation keeps successful filename resolution authoritative. Only unresolved
references with embedded image evidence, or recognized image cells with missing
filenames, trigger a build-scoped visual session. Strong/weak perceptual matches
are suggestions only and remain blocking. Diagnostic cards show the original
thumbnail and up to three labeled candidate previews; additional contenders are
disclosed. Correct the original filename in Word to resolve suggestions.

Automatic recovery is restricted to a unique exact binary/decoded-pixel match
with complete supported candidate evidence, a single certain source association
and runtime image field, neutral verified Word presentation, and compatible
opaque RGB/grayscale PNG/JPEG processing. Orientation, transparency, effects,
fallbacks, merged/multiple associations, ambiguous filenames, competing exact or
strong candidates, unsupported candidate evidence and incomplete evaluations
prevent recovery. Retrieved bytes are checked against the matching identity and
stored in an owned private snapshot before normal conversion/packaging. A
successful retrieval produces an exact-recovery warning naming the source and
permanent Word correction. Source files are never edited.

A recognized thumbnail-only image cell requires a filename/clarification. The
current source map does not positively establish its runtime image target, so
missing filenames are not automatically repaired. Image-free cells and drawings
outside recognized image slots retain existing behavior. Private bounded PNG
previews and matching records stay under the owning build's `work` directory.
Preview routes accept only validated build/content identifiers recorded in that
build's diagnostics; they never serve shared-library paths. No new settings,
approval workflow, dependency or persistent mapping is introduced.

## Confirmed image corrections (MC3.3C.1)

Eligible visual diagnostic cards offer **Use this image**. This is explicit
operator confirmation, not automatic visual verification. Confirm multiple
images, change/remove choices, then choose **Recompile Module**. The original
Word document and upload remain unchanged. Each attempt uses a new owned build
and the normal compiler, asset conversion, audit and ZIP publication pipeline.
Independent document/asset errors still block publication.

C.1 supports single, unmerged Panel image cells with one embedded image, at
most one authored reference and surviving content. Missing filenames in those
cells can be corrected before normalization. Other layouts, uncertain/competing
references and already resolved filenames have no replacement controls. Each
physical cell has its own opaque selection identity, even when typos repeat.

Confirmation verifies candidate bytes against original evidence and creates an
owned snapshot. Changed/disappearing candidates are rejected. **Refresh
suggestions** rebuilds evidence from retained input without another upload;
only unchanged source/candidate identities retain eligible confirmations.
Recompilation retains the original shared-library path, formatting option and
resources; current personal settings do not redirect it. Unselected shared
assets resolve normally against that retained directory's current contents.
Confirmed snapshots remain usable if their original candidate disappears.

Private contexts, selection manifests, snapshots and lineage remain outside
distributable packages. New POST routes use build-specific CSRF tokens, local
host/origin checks, revision checks, exclusive request locks and duplicate
attempt tracking. The local Flask deployment remains the supported model.
Browser-rendered interaction still requires manual acceptance. Retention and
asset-library browsing remain deferred; no browser control is included here.

## Additional confirmed image roles (MC3.3C.1A)

The existing selection workflow also supports certain Engage 1 introduction
and item images, and Engage 2 introduction and layer images. Both unresolved
and missing filenames can be supplied at source interpretation before normal
runtime generation. Item/layer roles come from verified original-row semantic
provenance; repeated filenames, headers and labels never act as global keys.
Role labels and Word locations distinguish choices in the existing cards and
immutable applied-correction summary. Recompilation verifies the role again
and checks that the selected alias reached its intended existing runtime field.

Several source cells feeding one item image (such as competing continuation
rows), merged/uncertain cells and unsupported layouts require Word correction.
Decision currently has no rendered image field, and Panel has only one rendered
slide-level image; separate body image metadata does not create additional
runtime targets. An unresolved thumbnail in an unconsumed image location gets
a source-located clarification instead of an invented image field. Resolved
filenames and accepted trailing-text warnings retain existing behavior.

The extension does not change automatic exact recovery, perceptual thresholds,
runtime JavaScript, Engage 2 append/replace behavior, selection security or
publication. Browsing, MP4 and large-package enhancements remain deferred.


## Manual asset browsing (MC3.3C.2)

Browse Assets opens a dedicated source-slot view for eligible unresolved Panel,
Engage 1 introduction/item and Engage 2 introduction/layer images. A physical
image cell with one unresolved reference and a verified rendered role need not
have a Word thumbnail. Unsupported, merged, competing-role and successfully
resolved source cells retain their existing restrictions.

Search filename/folder metadata, filter retained uploaded/shared sources and
folders, sort, or resize the continuously scrolling gallery. Only a bounded row
window is mounted. Preview decoding is on demand and build-owned; visual order
reuses available matching evidence and never authorizes a replacement.

Inspecting a large preview enables an explicit Use this image action. Ordinary
source/revision/CSRF verification, content hashes, owned confirmation snapshots
and isolated recompilation still apply. Cancel does not alter confirmations.
Changed or missing asset bytes invalidate stale consent. Refresh can retain a
browsed confirmation only after rediscovery and renewed byte-identity checks in
the refreshed build. Library settings are those retained with the build.
No asset upload, package export, global index or additional dependency is added.


## Revised source packages (MC3.3C.3)

Download Revised Source Package saves explicitly confirmed image filename
corrections for further Word editing. It is available in source-build image
review even while unrelated errors block compilation, and in successful
corrected children using their immutable applied selections. This is not a
distributable module; ordinary compilation and publication checks still apply.

The separate ZIP retains the original source layout/assets/resources and adds
only selected original-format image snapshots. The revised DOCX changes only
verified image-cell filename text, preserving embedded images, author comments
and other DOCX parts. Safe split text runs and thumbnail-only filename insertion
are supported. Complex fields/hyperlinks/tracked content or unverifiable source
roles fail conservatively. Conflicting asset names receive deterministic names
where normal resolution can be verified; unrelated references cannot be silently
redirected. Other Word errors and automatic recovery suggestions are not applied.

Edit the revised Word copy, rebuild its source ZIP, and upload normally. Included
confirmed image assets resolve without previous selection state. Unselected
shared-library references retain their existing dependency. Export artifacts and
audit records stay private to the owning build; original inputs and runtime ZIPs
are not overwritten. A child's export still requires the retained originating
source provenance and archive when those were used by the original upload.
