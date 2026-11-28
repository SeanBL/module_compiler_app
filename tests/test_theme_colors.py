"""Generated DOCX fixtures for document-specific theme colors and transforms."""

import unittest
from unittest.mock import patch

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.shared import RGBColor

import test_word_formatting as formatting_tests
from module_compiler.stage1.theme_colors import DocumentThemeColors, transform_theme_rgb


class ThemeColorTests(unittest.TestCase):
    setUp = formatting_tests.WordFormattingTests.setUp
    slide = formatting_tests.WordFormattingTests.slide
    text = formatting_tests.WordFormattingTests.text
    compile = formatting_tests.WordFormattingTests.compile

    def theme_part(self):
        return self.doc.part.part_related_by(RT.THEME)

    def set_theme(self, colors):
        part = self.theme_part()
        theme = parse_xml(part.blob)
        scheme = theme.find(qn("a:themeElements") + "/" + qn("a:clrScheme"))
        scheme.set("name", "Custom regression palette")
        for name, rgb in colors.items():
            slot = scheme.find(qn("a:" + name))
            for child in list(slot):
                slot.remove(child)
            value = OxmlElement("a:srgbClr")
            value.set("val", rgb)
            slot.append(value)
        from lxml.etree import tostring
        part._blob = tostring(theme)

    def themed(self, paragraph, text, name="accent1", tint=None, shade=None, cached="DEADBE"):
        run = paragraph.add_run(text)
        color = run._r.get_or_add_rPr().get_or_add_color()
        if cached is not None:
            color.set(qn("w:val"), cached)
        color.set(qn("w:themeColor"), name)
        for attribute, value in (("themeTint", tint), ("themeShade", shade)):
            if value is not None:
                color.set(qn("w:" + attribute), value)
        return run

    def test_all_standard_theme_slots_and_text_background_aliases(self):
        cell, = self.slide()
        palette = {
            "dark1": "000000", "light1": "ffffff", "dark2": "1f497d", "light2": "eeece1",
            "accent1": "4f81bd", "accent2": "c0504d", "accent3": "9bbb59",
            "accent4": "8064a2", "accent5": "4bacc6", "accent6": "f79646",
            "hyperlink": "0000ff", "followedHyperlink": "800080",
            "text1": "000000", "background1": "ffffff", "text2": "1f497d", "background2": "eeece1",
        }
        for index, name in enumerate(palette):
            p = cell.paragraphs[0] if index == 0 else cell.add_paragraph()
            self.themed(p, name, name)
        body = self.compile()[0]["body"]
        for block, (name, expected) in zip(body, palette.items()):
            with self.subTest(slot=name):
                self.assertEqual(block["text"], name)
                self.assertEqual(block["modifiers"], ["color:#" + expected])

    def test_custom_palette_and_nonstandard_theme_part_location(self):
        self.set_theme({"accent1": "123456", "accent2": "ABCDEF", "dk1": "010203", "lt1": "FEFDFC"})
        self.theme_part()._partname = PackURI("/word/theme/custom-palette.xml")
        cell, = self.slide()
        cases = [("accent1", "123456"), ("accent2", "abcdef"), ("text1", "010203"), ("background1", "fefdfc")]
        for index, (slot, _) in enumerate(cases):
            self.themed(cell.paragraphs[0] if index == 0 else cell.add_paragraph(), slot, slot)
        body = self.compile()[0]["body"]
        self.assertEqual([b["modifiers"] for b in body], [["color:#" + rgb] for _, rgb in cases])

    def test_stale_missing_invalid_and_auto_cached_rgb_are_ignored(self):
        self.set_theme({"accent1": "123456"})
        cell, = self.slide()
        for index, cached in enumerate(["FFFFFF", None, "not-rgb", "auto"]):
            self.themed(cell.paragraphs[0] if index == 0 else cell.add_paragraph(), "Theme", cached=cached)
        self.assertEqual([b["modifiers"] for b in self.compile()[0]["body"]], [["color:#123456"]] * 4)
        # This fixture also proves a missing w:val never reaches python-docx's
        # required RGB attribute accessor, including a save/reload round trip.

    def test_tint_lighter_and_shade_darker_palette_variations(self):
        self.set_theme({"accent1": "FF0000"})
        cell, = self.slide()
        cases = [("33", None, "ffcccc"), ("66", None, "ff9999"), ("99", None, "ff6666"),
                 (None, "BF", "bf0000"), (None, "80", "800000")]
        for index, (tint, shade, _) in enumerate(cases):
            self.themed(cell.paragraphs[0] if index == 0 else cell.add_paragraph(), "Color", tint=tint, shade=shade)
        self.assertEqual([b["modifiers"] for b in self.compile()[0]["body"]],
                         [["color:#" + expected] for _, _, expected in cases])
        # Published MS-OI29500 example: this is HSL luminance, not RGB-channel blending.
        self.assertEqual(transform_theme_rgb("4F81BD", tint="99"), "95b3d7")

    def test_tint_shade_endpoints_identity_and_tint_precedence(self):
        for base in ("123456", "000000", "ffffff"):
            self.assertEqual(transform_theme_rgb(base, tint="FF"), base)
            self.assertEqual(transform_theme_rgb(base, shade="FF"), base)
            self.assertEqual(transform_theme_rgb(base, tint="00"), "ffffff")
            self.assertEqual(transform_theme_rgb(base, shade="00"), "000000")
        self.assertEqual(transform_theme_rgb("FF0000", tint="99", shade="80"), "ff6666")
        self.assertEqual(transform_theme_rgb("FF0000", tint="99", shade="bad"), "ff6666")
        for invalid in ("G0", "0", "000", "80\n", "-1"):
            self.assertIsNone(transform_theme_rgb("123456", tint=invalid))
            self.assertIsNone(transform_theme_rgb("123456", shade=invalid))

    def test_document_color_scheme_mapping(self):
        self.set_theme({"accent1": "123456", "accent2": "ABCDEF", "dk1": "010203", "lt1": "FEFDFC"})
        mapping = self.doc.settings.element.find(qn("w:clrSchemeMapping"))
        mapping.set(qn("w:accent1"), "accent2")
        mapping.set(qn("w:t1"), "light1")
        mapping.set(qn("w:bg1"), "dark1")
        cell, = self.slide()
        for index, slot in enumerate(["accent1", "text1", "background1", "dark1"]):
            self.themed(cell.paragraphs[0] if index == 0 else cell.add_paragraph(), slot, slot)
        self.assertEqual([b["modifiers"] for b in self.compile()[0]["body"]],
                         [["color:#abcdef"], ["color:#fefdfc"], ["color:#010203"], ["color:#010203"]])

    def test_missing_mapping_uses_standard_slot_roles(self):
        self.doc.settings.element.remove(self.doc.settings.element.find(qn("w:clrSchemeMapping")))
        self.set_theme({"dk1": "010203", "lt1": "FEFDFC"})
        cell, = self.slide()
        self.themed(cell.paragraphs[0], "Text", "text1")
        self.themed(cell.add_paragraph(), "Background", "background1")
        body = self.compile()[0]["body"]
        self.assertEqual(body[0]["modifiers"], ["color:#010203"])
        self.assertEqual(body[1]["modifiers"], ["color:#fefdfc"])

    def test_missing_theme_does_not_use_cached_rgb_or_break_direct_rgb(self):
        for relationship in list(self.doc.part.rels.values()):
            if relationship.reltype == RT.THEME:
                self.doc.part.drop_rel(relationship.rId)
        cell, = self.slide()
        self.themed(cell.paragraphs[0], "Unresolved")
        cell.add_paragraph().add_run("Direct").font.color.rgb = RGBColor.from_string("123456")
        body = self.compile()[0]["body"]
        self.assertEqual(body[0]["modifiers"], [])
        self.assertEqual(body[1]["modifiers"], ["color:#123456"])

    def test_malformed_theme_or_missing_slot_leaves_default_color(self):
        for blob in (b"not xml", b'<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"/>'):
            self.theme_part()._blob = blob
            resolver = DocumentThemeColors(self.doc)
            run = self.themed(self.doc.add_paragraph(), "unresolved")
            self.assertIsNone(resolver.run_rgb(run))

    def test_bold_italic_center_authored_color_and_mixed_bullets(self):
        self.set_theme({"accent1": "FF0000"})
        cell, = self.slide()
        for p, prefix in ((cell.paragraphs[0], ""), (cell.add_paragraph(), "- ")):
            first = self.themed(p, prefix + "before ", tint="99")
            first.bold = True
            inside = self.themed(p, "[STYLE=blue]inside[/STYLE]", tint="99")
            inside.italic = True
            self.themed(p, " after", shade="80")
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        body = self.compile()[0]["body"]
        expected = "[STYLE=bold,color:#ff6666]before [/STYLE][STYLE=italic,blue]inside[/STYLE][STYLE=color:#800000] after[/STYLE]"
        self.assertEqual(body[0]["text"], expected)
        self.assertEqual(body[0]["modifiers"], ["center"])
        self.assertEqual(body[1]["items"][0], {"text": expected, "modifiers": ["center"]})

    def test_disabled_path_never_resolves_theme_and_has_unchanged_output(self):
        cell, = self.slide()
        run = self.themed(cell.paragraphs[0], "Text", tint="99", cached=None)
        with patch("module_compiler.stage1.structural_extractor.DocumentThemeColors", side_effect=AssertionError("disabled")):
            disabled = self.compile(False)
            self.assertEqual(self.compile(None), disabled)
        run._r.rPr.remove(run._r.rPr.color)
        self.assertEqual(self.compile(False), disabled)

    def test_custom_theme_across_all_body_paths_and_structural_commands(self):
        self.set_theme({"accent1": "123456"})
        intro, item, button = self.slide("engage 1", rows=3)
        intro.text, item.text, button.text = "[PDF: intro.pdf] Intro", "Item", "[button] One"
        intro, layer, button = self.slide("engage 2", rows=3, notes="Mode = replace")
        intro.text, layer.text, button.text = "Intro", "Layer", "[button] Reveal"
        panel, = self.slide(notes="Layout = image left menu_only Optional = yes")
        panel.text = "Panel"
        self.doc.tables[-1].cell(2, 1).text = "image"
        decision, = self.slide("decision")
        decision.text = "Decision"
        decision.add_paragraph("[button] Yes")
        decision.add_paragraph("[button] No")
        for table in self.doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for p in cell.paragraphs:
                        for run in p.runs:
                            color = run._r.get_or_add_rPr().get_or_add_color()
                            color.set(qn("w:themeColor"), "accent1")
        on, off = self.compile(), self.compile(False)
        bodies = [on[0]["intro"], on[0]["items"][0]["text"], on[1]["intro"],
                  on[1]["layers"][0]["body"], on[2]["body"], on[3]["body"]]
        for body in bodies:
            self.assertEqual(body[0]["modifiers"], ["color:#123456"])
        self.assertEqual(on[0]["intro_pdf"], "intro.pdf")
        self.assertEqual(on[0]["items"][0]["label"], "One")
        self.assertEqual(on[1]["button_label"], "Reveal")
        self.assertEqual(on[3]["buttons"], ["Yes", "No"])
        for enabled, disabled in zip(on, off):
            for key in ("header", "image", "image_position", "menu_header", "show_header", "optional", "mode"):
                self.assertEqual(enabled.get(key), disabled.get(key))

    def test_theme_hyperlink_runs_and_inherited_theme_exclusion(self):
        self.set_theme({"accent1": "123456", "hlink": "ABCDEF"})
        cell, = self.slide()
        inherited = self.doc.styles["Normal"].font.color
        from docx.enum.dml import MSO_THEME_COLOR_INDEX
        inherited.theme_color = MSO_THEME_COLOR_INDEX.ACCENT_1
        p = cell.paragraphs[0]
        p.add_run("  inherited\t")
        link = OxmlElement("w:hyperlink")
        # Use a real run with no cached RGB and then move it into the hyperlink.
        run = self.themed(p, "linked", "hyperlink", cached=None)
        link.append(run._r)
        p._p.append(link)
        p.add_run("\n after ")
        body = self.compile()[0]["body"]
        self.assertEqual(body[0]["text"], "inherited [STYLE=color:#abcdef]linked[/STYLE] after")
        self.assertEqual(body[0]["modifiers"], [])


if __name__ == "__main__":
    unittest.main()
