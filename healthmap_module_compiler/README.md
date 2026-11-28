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

Early scaffold.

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
