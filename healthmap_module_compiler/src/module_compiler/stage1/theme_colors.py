"""Resolve directly applied Word colors from the owning document's theme."""

import colorsys
import re

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from lxml.etree import XMLSyntaxError


HEX_RGB = re.compile(r"[0-9a-fA-F]{6}")
HEX_BYTE = re.compile(r"[0-9a-fA-F]{2}")
THEME_SLOTS = {
    "dark1": "dk1", "light1": "lt1", "dark2": "dk2", "light2": "lt2",
    **{f"accent{i}": f"accent{i}" for i in range(1, 7)},
    "hyperlink": "hlink", "followedHyperlink": "folHlink",
}
MAPPING_KEYS = {"background1": "bg1", "text1": "t1", "background2": "bg2", "text2": "t2"}
DEFAULT_MAPPING = {"background1": "light1", "text1": "dark1",
                   "background2": "light2", "text2": "dark2"}


def transform_theme_rgb(rgb, tint=None, shade=None):
    """Word changes HSL luminance, not individual RGB channels.

    MS-OI29500 2.1.72 specifies tint precedence when both are present.
    Tint FF and shade FF are identity transforms; 00 yields white/black.
    """
    value = tint if tint is not None else shade
    if value is None:
        return rgb.lower()
    if not HEX_BYTE.fullmatch(value):
        return None
    factor = int(value, 16) / 255
    if factor == 1:
        return rgb.lower()
    channels = [int(rgb[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    hue, luminance, saturation = colorsys.rgb_to_hls(*channels)
    luminance = 1 - (1 - luminance) * factor if tint is not None else luminance * factor
    # Truncate at the final byte conversion, guarding floating-point noise at
    # integer boundaries (e.g. 169.99999999999997 must remain 170).
    return "".join(f"{min(255, max(0, int(channel * 255 + 1e-9))):02x}"
                   for channel in colorsys.hls_to_rgb(hue, luminance, saturation))


class DocumentThemeColors:
    """Read the theme relationship and settings once per compilation.

    No assumed Office palette and no fallback to run-level cached RGB values.
    Unresolvable colors leave the runtime's default color in control.
    """

    def __init__(self, document):
        self.colors = {}
        self.mapping = dict(DEFAULT_MAPPING)
        mapping = document.settings.element.find(qn("w:clrSchemeMapping"))
        if mapping is not None:
            for name in [*MAPPING_KEYS, *THEME_SLOTS]:
                target = mapping.get(qn("w:" + MAPPING_KEYS.get(name, name)))
                if target is not None:
                    self.mapping[name] = target
        try:
            theme = parse_xml(document.part.part_related_by(RT.THEME).blob)
        except (KeyError, ValueError, XMLSyntaxError):
            return
        scheme = theme.find(qn("a:themeElements") + "/" + qn("a:clrScheme"))
        if scheme is None:
            return
        for slot in scheme:
            if len(slot) != 1:
                continue
            color = slot[0]
            if color.tag == qn("a:srgbClr"):
                rgb = color.get("val", "")
            elif color.tag == qn("a:sysClr"):
                # Theme-defined system-color fallback, not a cached run color.
                rgb = color.get("lastClr", "")
            else:
                continue
            if len(color) == 0 and HEX_RGB.fullmatch(rgb):
                self.colors[slot.tag.rsplit("}", 1)[-1]] = rgb.lower()

    def run_rgb(self, run):
        properties = run._r.rPr
        color = properties.color if properties is not None else None
        if color is None:
            return None  # Do not resolve paragraph/character style inheritance.
        theme = color.get(qn("w:themeColor"))
        if theme is None:
            rgb = color.get(qn("w:val"), "")
            return rgb.lower() if HEX_RGB.fullmatch(rgb) else None
        slot = THEME_SLOTS.get(self.mapping.get(theme, theme))
        rgb = self.colors.get(slot)
        if rgb is None:
            return None
        return transform_theme_rgb(rgb, color.get(qn("w:themeTint")), color.get(qn("w:themeShade")))
