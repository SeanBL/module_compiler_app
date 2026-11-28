"""Direct Word formatting encoded using the existing content contract."""

import re

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.dml import MSO_COLOR_TYPE


# Command syntax adapters are separate from property conflict resolution.
STYLE_TOKEN = re.compile(r"\[(?:(?P<close>/)(?P<end>STYLE|ITALIC)|STYLE=(?P<style>[^\]]*)|(?P<legacy>ITALIC))\]", re.I)
COMMAND = re.compile(r"\[[^\]]*\]")
PARAGRAPH_MODIFIERS = {"center"}
# Registry mirrors the current CSS properties and cascade within one STYLE list.
# New native detectors feed modifier lists into the same source merge function.
MODIFIER_PROPERTIES = {"bold": "font-weight", "italic": "font-style",
                       "blue": "color", "red": "color", "green": "color",
                       "center": "text-align"}
MODIFIER_PRIORITY = {"blue": 1, "red": 2, "green": 3}
RGB_MODIFIER = re.compile(r"color:#[0-9a-fA-F]{6}")


def rgb_modifier(value):
    """Accept only a complete six-digit RGB modifier; never arbitrary CSS."""
    if isinstance(value, str) and RGB_MODIFIER.fullmatch(value):
        return value.lower()
    return None


def merge_modifiers(*sources):
    """Later sources override a property; duplicates never accumulate.

    Within a source retain the winner of the existing CSS cascade. Unknown
    modifiers are opaque independent properties and survive serialization.
    """
    result = {}
    for source in sources:
        current = {}
        for name in source:
            name = rgb_modifier(name) or name
            key = "color" if rgb_modifier(name) else MODIFIER_PROPERTIES.get(name, name)
            previous = current.get(key)
            if previous is None or MODIFIER_PRIORITY.get(name, 0) >= MODIFIER_PRIORITY.get(previous, 0):
                current[key] = name
        result.update(current)
    return tuple(result.values())


def authored_segments(characters):
    """Remove matched formatting markers, retaining native character offsets.

    Other bracket commands are protected opaque text. Invalid formatting is
    left untouched by the caller rather than repaired or wrapped in new spans.
    """
    text = "".join(char for char, _ in characters)
    tokens = {match.start(): match for match in STYLE_TOKEN.finditer(text)}
    commands = {match.start(): match for match in COMMAND.finditer(text)}
    stack = []
    result = []
    paragraph_modifiers = []
    index = 0
    while index < len(text):
        token = tokens.get(index)
        if token:
            if token.group("close"):
                if not stack or stack[-1][0] != token.group("end").upper():
                    return None
                _, modifiers, start = stack.pop()
                if start == 0 and token.end() == len(text):
                    paragraph_modifiers.extend(m for m in modifiers if m in PARAGRAPH_MODIFIERS)
            else:
                kind = "ITALIC" if token.group("legacy") else "STYLE"
                modifiers = ("italic",) if kind == "ITALIC" else tuple(
                    m.strip().lower() for m in token.group("style").split(",") if m.strip())
                stack.append((kind, modifiers, index))
            index = token.end()
            continue
        command = commands.get(index)
        if command:
            result.extend((char, (), True) for char in command.group())
            index = command.end()
            continue
        char, native = characters[index]
        authored = [tuple(m for m in entry[1] if m not in PARAGRAPH_MODIFIERS) for entry in stack]
        result.append((char, merge_modifiers(native, *authored), False))
        index += 1
    return None if stack else (result, paragraph_modifiers)


def apply_word_formatting(block, paragraph, theme_colors=None):
    # Alignment is deliberately direct-only and independent of inline commands.
    if paragraph.alignment == WD_ALIGN_PARAGRAPH.CENTER:
        block.modifiers = list(dict.fromkeys([*block.modifiers, "center"]))

    # iter_inner_content includes hyperlink runs, unlike paragraph.runs alone.
    characters = []
    for content in paragraph.iter_inner_content():
        runs = [content] if hasattr(content, "font") else content.runs
        for run in runs:
            flags = tuple(name for name in ("bold", "italic")
                          if getattr(run, name) is True)
            if theme_colors is not None:
                rgb = theme_colors.run_rgb(run)
            else:
                color = run.font.color
                rgb = color.rgb if color.type == MSO_COLOR_TYPE.RGB else None
            if rgb is not None:
                modifier = rgb_modifier(f"color:#{rgb}")
                if modifier:
                    flags += (modifier,)
            characters.extend((char, flags) for char in run.text)

    # Match the existing whole-paragraph whitespace normalization, including
    # whitespace spanning run boundaries. Never normalize each run separately.
    normalized = []
    pending_space = None
    for char, flags in characters:
        if char.isspace():
            if normalized and pending_space is None:
                pending_space = flags
        else:
            if pending_space is not None:
                normalized.append((" ", pending_space))
                pending_space = None
            normalized.append((char, flags))

    plain = "".join(char for char, _ in normalized)
    # Bullet detection has already removed a prefix. Keep that exact decision.
    start = len(plain) - len(block.text)
    if start < 0 or plain[start:] != block.text:
        return  # Preserve text for unsupported Word content rather than lose it.
    normalized = normalized[start:]
    if not normalized:
        return

    parsed = authored_segments(normalized)
    if parsed is None:
        return
    characters, paragraph_modifiers = parsed
    # Strip the whitespace exposed by removing an outer authored wrapper,
    # matching the existing whole-paragraph command normalization.
    while characters and characters[0][0].isspace():
        characters.pop(0)
    while characters and characters[-1][0].isspace():
        characters.pop()
    visible = [flags for char, flags, protected in characters
               if not char.isspace() and not protected]
    uniform = [name for name in visible[0] if all(name in flags for flags in visible)] if visible else []
    block.modifiers = list(merge_modifiers(block.modifiers, uniform, paragraph_modifiers))

    segments = []
    for char, flags, protected in characters:
        flags = tuple(name for name in flags if name not in uniform)
        # Command text must never be embedded in an automatically styled span.
        if segments and segments[-1][0] == flags and segments[-1][2] == protected:
            segments[-1][1] += char
        else:
            segments.append([flags, char, protected])
    block.text = "".join(
        f"[STYLE={','.join(flags)}]{text}[/STYLE]" if flags else text
        for flags, text, _ in segments
    )
