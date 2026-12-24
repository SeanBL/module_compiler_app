import contextlib
import importlib
import io
import json
import re
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.dml import MSO_COLOR_TYPE, MSO_THEME_COLOR_INDEX
from docx.shared import RGBColor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "healthmap_module_compiler" / "src"))
compiler = importlib.import_module("module_compiler.compile_module")
from module_compiler.stage1.structural_extractor import extract_raw_slides
from module_compiler.stage2.normalize import parse_style_modifiers
from module_compiler.stage1.word_formatting import merge_modifiers, authored_segments, rgb_modifier
import test_no_final_quiz as quiz_tests


class WordFormattingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.input = Path(self.temp.name) / "formatting.docx"
        self.output = Path(self.temp.name) / "module.json"
        self.doc = Document()
        self.doc.add_paragraph("Module title: Formatting")
        self.doc.add_paragraph("Module id: 123")

    def slide(self, kind="panel", rows=1, notes=""):
        table = self.doc.add_table(rows=2 + rows, cols=3)
        table.cell(0, 0).text = "Header: Formatting"
        for cell, label in zip(table.rows[1].cells, ["English", "Image", "Notes"]):
            cell.text = label
        table.cell(2, 2).text = f"Slide type = {kind} {notes}"
        return [table.cell(i, 0) for i in range(2, len(table.rows))]

    def text(self, paragraph, segments):
        for text, bold, italic in segments:
            run = paragraph.add_run(text)
            run.bold = bold
            run.italic = italic
        return paragraph

    def compile(self, enabled=True):
        self.doc.save(self.input)
        with (contextlib.redirect_stdout(io.StringIO()),
              patch.object(compiler, "generate_annotated_doc"),
              patch.object(compiler, "package_runtime"),
              patch.object(compiler, "validate_asset_inputs")):
            kwargs = {} if enabled is None else {"auto_word_formatting": enabled}
            compiler.compile_module(self.input, self.output, **kwargs)
        return json.loads(self.output.read_text(encoding="utf-8"))["slides"]

    def test_uniform_direct_formatting(self):
        cell, = self.slide()
        for i, (bold, italic, expected) in enumerate([
            (True, None, ["bold"]), (None, True, ["italic"]),
            (True, True, ["bold", "italic"]), (False, False, []),
        ]):
            p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
            self.text(p, [("Formatted text", bold, italic)])
        body = self.compile()[0]["body"]
        self.assertEqual([b["text"] for b in body], ["Formatted text"] * 4)
        self.assertEqual([b["modifiers"] for b in body],
                         [["bold"], ["italic"], ["bold", "italic"], []])

    def test_adjacent_mixed_spans_and_false_values(self):
        cell, = self.slide()
        self.text(cell.paragraphs[0], [
            ("Bold", True, False), ("Italic", False, True),
            ("Both", True, True), (" plain", False, False),
        ])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["modifiers"], [])
        self.assertEqual(block["text"],
                         "[STYLE=bold]Bold[/STYLE][STYLE=italic]Italic[/STYLE]"
                         "[STYLE=bold,italic]Both[/STYLE] plain")

    def test_multiple_spans_not_outer_wrapper(self):
        value = "[STYLE=bold]First[/STYLE] [STYLE=italic]last[/STYLE]"
        self.assertEqual(parse_style_modifiers(value), (value, []))
        self.assertEqual(parse_style_modifiers("[STYLE=bold,red]whole[/STYLE]", ["center"]),
                         ("whole", ["center", "bold", "red"]))

    def test_center_is_independent_of_authored_styles_and_layout(self):
        cell, = self.slide(notes="Layout = image left")
        p = self.text(cell.paragraphs[0], [("[STYLE=italic]Keep[/STYLE]", True, False)])
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        slide = self.compile()[0]
        self.assertEqual(slide["image_position"], "left")
        self.assertEqual(slide["body"][0]["text"], "Keep")
        self.assertEqual(slide["body"][0]["modifiers"], ["center", "bold", "italic"])

    def test_inherited_formatting_is_not_detected(self):
        cell, = self.slide()
        style = self.doc.styles["Normal"]
        style.font.bold = True
        style.font.italic = True
        style.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
        self.text(cell.paragraphs[0], [("Inherited", None, None), (" false", False, False)])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["text"], "Inherited false")
        self.assertEqual(block["modifiers"], [])

    def test_manual_and_word_bullets(self):
        cell, = self.slide()
        self.text(cell.paragraphs[0], [("- Bold", True, False), (" plain", False, False)])
        p = cell.add_paragraph(style="List Bullet")
        self.text(p, [("Both", True, True)])
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        items = self.compile()[0]["body"][0]["items"]
        self.assertEqual(items[0], {"text": "[STYLE=bold]Bold[/STYLE] plain", "modifiers": []})
        self.assertEqual(items[1], {"text": "Both", "modifiers": ["center", "bold", "italic"]})

    def test_whitespace_and_hyperlink_text(self):
        cell, = self.slide()
        p = self.text(cell.paragraphs[0], [("  before\t\u00a0", False, False)])
        hyperlink = OxmlElement("w:hyperlink")
        run = OxmlElement("w:r")
        properties = OxmlElement("w:rPr")
        properties.append(OxmlElement("w:b"))
        run.append(properties)
        value = OxmlElement("w:t")
        value.text = "linked"
        run.append(value)
        hyperlink.append(run)
        p._p.append(hyperlink)
        self.text(p, [("\n  after  ", False, False)])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["text"], "before [STYLE=bold]linked[/STYLE] after")
        self.assertEqual(self.compile(False)[0]["body"][0]["text"], "before linked after")

    def test_authored_commands_merge_with_native_formatting(self):
        cell, = self.slide()
        commands = ["[ITALIC]legacy[/ITALIC]",
                    "plain [STYLE=red]authored[/STYLE] ending",
                    "[STYLE=bold]first[/STYLE][STYLE=italic]last[/STYLE]"]
        for i, command in enumerate(commands):
            p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
            self.text(p, [(command, True, True)])
        enabled = self.compile()
        self.assertEqual(enabled[0]["body"][0]["modifiers"], ["bold", "italic"])
        self.assertEqual(enabled[0]["body"][1]["modifiers"], ["bold", "italic"])
        self.assertEqual(enabled[0]["body"][1]["text"], commands[1])
        self.assertEqual(enabled[0]["body"][2]["text"], "firstlast")
        self.assertEqual(enabled[0]["body"][2]["modifiers"], ["bold", "italic"])
        disabled = self.compile(False)[0]["body"]
        self.assertEqual(disabled[0]["modifiers"], ["italic"])
        self.assertEqual(disabled[1]["text"], commands[1])
        self.assertEqual(disabled[2]["text"], commands[2])

    def test_actual_modifier_inventory_whole_paragraph_and_inline(self):
        runtime = Path(compiler.__file__).parent / "stage3" / "templates" / "runtime_core.js"
        source = runtime.read_text(encoding="utf-8")
        inline = source[source.index("function appendInlineStyledText"):source.index("async function renderContentBlock")]
        supported = set(re.findall(r'modifiers.includes\("(.*?)"\)', inline))
        self.assertEqual(supported, {"bold", "italic", "blue", "red", "green"})
        cell, = self.slide()
        cases = sorted(supported | {"center"})
        for i, modifier in enumerate(cases):
            p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
            self.text(p, [(f"[STYLE={modifier}]first", True, False),
                          ("last[/STYLE]", False, True)])
            p = cell.add_paragraph()
            self.text(p, [("outside ", False, True),
                          (f"[STYLE={modifier}]inside[/STYLE]", True, False),
                          (" after", False, False)])
        body = self.compile()[0]["body"]
        for i, modifier in enumerate(cases):
            with self.subTest(modifier=modifier):
                whole, inline_block = body[2*i:2*i+2]
                self.assertIn("first", whole["text"])
                self.assertIn("last", whole["text"])
                if modifier == "center":
                    self.assertIn("center", whole["modifiers"])
                    self.assertNotIn("center", inline_block["modifiers"])
                else:
                    self.assertIn(modifier, whole["modifiers"])
                self.assertIn("[STYLE=italic]outside [/STYLE]", inline_block["text"])
                expected = ",".join(dict.fromkeys(["bold", *([] if modifier == "center" else [modifier])]))
                self.assertIn(f"[STYLE={expected}]inside[/STYLE]", inline_block["text"])
                self.assertTrue(inline_block["text"].endswith(" after"))

    def test_multiple_spans_split_across_word_runs(self):
        cell, = self.slide()
        self.text(cell.paragraphs[0], [
            ("[ST", False, False), ("YLE=red]", False, True),
            ("bold", True, False), (" italic", False, True),
            ("[/ST", True, True), ("YLE] plain ", False, False),
            ("[STYLE=green]both", True, True), ("[/STYLE]", False, False),
        ])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["modifiers"], [])
        self.assertEqual(block["text"], "[STYLE=bold,red]bold[/STYLE]"
                         "[STYLE=italic,red] italic[/STYLE] plain "
                         "[STYLE=bold,italic,green]both[/STYLE]")

    def test_legacy_wrapper_preserves_mixed_native_boundaries(self):
        cell, = self.slide()
        self.text(cell.paragraphs[0], [("[ITA", False, False), ("LIC]bold", True, False),
                                     (" plain", False, False), ("[/ITALIC]", True, False)])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["modifiers"], ["italic"])
        self.assertEqual(block["text"], "[STYLE=bold]bold[/STYLE] plain")
        self.assertEqual(self.compile(False)[0]["body"][0]["text"], "bold plain")

    def test_generic_property_precedence_and_css_conflicts(self):
        # Synthetic native modifier inputs test extension without enabling a
        # native color detector. Authored properties replace only their group.
        self.assertEqual(merge_modifiers(["bold", "blue"], ["italic", "red", "red"]),
                         ("bold", "red", "italic"))
        self.assertEqual(merge_modifiers(["bold"], ["bold", "bold"]), ("bold",))
        for colors in (["blue", "green", "red"], ["red", "blue", "green"]):
            self.assertEqual(merge_modifiers(colors), ("green",))
        self.assertEqual(merge_modifiers(["future", "bold"], ["italic", "future"]),
                         ("future", "bold", "italic"))
        # Nested authored scopes flatten with inner property precedence.
        text = "[STYLE=red,bold]outer[STYLE=blue]inner[/STYLE]end[/STYLE]"
        parsed, _ = authored_segments([(char, ("italic",)) for char in text])
        self.assertEqual(parsed[0][1], ("italic", "red", "bold"))
        self.assertEqual(parsed[len("outer")][1], ("italic", "blue", "bold"))

    def test_nested_sources_serialize_as_flat_nonoverlapping_spans(self):
        cell, = self.slide()
        self.text(cell.paragraphs[0], [("[STYLE=red]outer[STYLE=blue,bold]inner[/STYLE]end[/STYLE]", False, True)])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["modifiers"], ["italic"])
        self.assertEqual(block["text"], "[STYLE=red]outer[/STYLE]"
                         "[STYLE=blue,bold]inner[/STYLE][STYLE=red]end[/STYLE]")

    def test_mixed_authored_bullet_formatting_and_center(self):
        cell, = self.slide()
        p = self.text(cell.paragraphs[0], [("- outside ", True, False),
                 ("[STYLE=red,italic]inside[/STYLE]", False, False), (" after", False, True)])
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        item = self.compile()[0]["body"][0]["items"][0]
        self.assertEqual(item["modifiers"], ["center"])
        self.assertEqual(item["text"], "[STYLE=bold]outside [/STYLE]"
                         "[STYLE=red,italic]inside[/STYLE][STYLE=italic] after[/STYLE]")

    def test_invalid_authored_markup_is_preserved_without_new_markers(self):
        cell, = self.slide()
        self.text(cell.paragraphs[0], [("[STYLE=red]unclosed", True, True)])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["text"], "[STYLE=red]unclosed")
        self.assertEqual(block["modifiers"], [])

    def test_combined_sources_across_all_slide_bodies(self):
        expected = ("[STYLE=bold]before [/STYLE]"
                    "[STYLE=italic,green]inside[/STYLE] after")

        def populate(cell):
            for p, prefix in ((cell.paragraphs[0], ""), (cell.add_paragraph(), "- ")):
                self.text(p, [(prefix + "before ", True, False),
                             ("[STYLE=green]inside[/STYLE]", False, True),
                             (" after", False, False)])

        panel, = self.slide(notes="menu_only Optional = yes Layout = image left")
        populate(panel)
        self.doc.tables[-1].cell(2, 1).text = "panel-image"
        intro, item, button = self.slide("engage 1", rows=3)
        populate(intro)
        populate(item)
        self.text(button.paragraphs[0], [("[but", True, False), ("ton] Item", False, True)])
        intro, layer, button = self.slide("engage 2", rows=3, notes="Mode = replace")
        populate(intro)
        populate(layer)
        self.text(button.paragraphs[0], [("[button] Reveal", True, True)])
        decision, = self.slide("decision")
        populate(decision)
        for label in ("Yes", "No"):
            self.text(decision.add_paragraph(), [(f"[button] {label}", True, True)])
        slides = self.compile()
        bodies = [slides[0]["body"], slides[1]["intro"], slides[1]["items"][0]["text"],
                  slides[2]["intro"], slides[2]["layers"][0]["body"], slides[3]["body"]]
        for body in bodies:
            self.assertEqual(body[0]["text"], expected)
            self.assertEqual(body[1]["items"][0]["text"], expected)
        self.assertEqual(slides[1]["items"][0]["label"], "Item")
        self.assertEqual(slides[2]["button_label"], "Reveal")
        self.assertEqual(slides[3]["buttons"], ["Yes", "No"])
        self.assertEqual(slides[0]["image"], "panel-image")
        self.assertEqual(slides[0]["image_position"], "left")
        self.assertTrue(slides[0]["menu_header"])
        self.assertFalse(slides[0]["show_header"])
        self.assertTrue(slides[0]["optional"])
        self.assertEqual(slides[2]["mode"], "replace")
        # Navigation/layout metadata remains identical through either path.
        for enabled, disabled in zip(slides, self.compile(False)):
            for key in ("header", "menu_header", "show_header", "optional", "image", "image_position", "mode", "buttons"):
                self.assertEqual(enabled.get(key), disabled.get(key))

    def test_pdf_and_image_commands_with_authored_and_native_sources(self):
        cells = self.slide("engage 1", rows=3)
        self.text(cells[0].paragraphs[0], [("[STYLE=red][PDF: intro.pdf] Intro", True, False),
                                             (" plain[/STYLE]", False, False)])
        self.text(cells[1].paragraphs[0], [("[ITALIC][PDF: item.pdf] Item", True, False),
                                             (" plain[/ITALIC]", False, False)])
        self.text(cells[2].paragraphs[0], [("[button] One", True, True)])
        cell, = self.slide(notes="Layout = image center menu")
        self.text(cell.paragraphs[0], [("[STYLE=red][IMAGE_ONLY_CENTER]Caption[/STYLE]", True, True)])
        slides = self.compile()
        self.assertEqual(slides[0]["intro_pdf"], "intro.pdf")
        self.assertIn("Intro", slides[0]["intro"][0]["text"])
        self.assertEqual(slides[0]["intro"][0]["modifiers"], ["red"])
        self.assertEqual(slides[0]["items"][0]["pdf"], "item.pdf")
        self.assertEqual(slides[0]["items"][0]["text"][0]["modifiers"], ["italic"])
        self.assertEqual(slides[1]["image_position"], "center")
        self.assertTrue(slides[1]["menu_header"])
        self.assertEqual(slides[1]["body"][0]["text"], "[IMAGE_ONLY_CENTER]Caption")

    def test_hyperlink_and_whitespace_inside_authored_span(self):
        cell, = self.slide()
        p = self.text(cell.paragraphs[0], [("  before\t[STYLE=red]", False, False)])
        hyperlink = OxmlElement("w:hyperlink")
        run = OxmlElement("w:r")
        properties = OxmlElement("w:rPr")
        properties.append(OxmlElement("w:b"))
        run.append(properties)
        value = OxmlElement("w:t")
        value.text = "linked"
        run.append(value)
        hyperlink.append(run)
        p._p.append(hyperlink)
        self.text(p, [("[/STYLE]\u00a0\n after  ", False, True)])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["text"], "before [STYLE=bold,red]linked[/STYLE][STYLE=italic] after[/STYLE]")

    def test_explicit_authored_bold_overrides_native_false(self):
        cell, = self.slide()
        self.text(cell.paragraphs[0], [("[STYLE=bold]", True, True),
                      ("command", False, False), ("[/STYLE]", True, True),
                      (" plain", False, False)])
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["text"], "[STYLE=bold]command[/STYLE] plain")
        self.assertEqual(block["modifiers"], [])

    def test_exact_rgb_uniform_black_white_and_leading_zeros(self):
        cell, = self.slide()
        colors = ["000000", "FFFFFF", "0012AB", "12ABEF"]
        for i, rgb in enumerate(colors):
            p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
            p.add_run("Colored").font.color.rgb = RGBColor.from_string(rgb)
        body = self.compile()[0]["body"]
        self.assertEqual([b["modifiers"] for b in body],
                         [[f"color:#{rgb.lower()}"] for rgb in colors])
        self.assertEqual([b["text"] for b in body], ["Colored"] * len(colors))
        self.assertEqual(self.compile(False), self.compile(None))
        for p in cell.paragraphs:
            p.runs[0].font.color.rgb = None
        self.assertEqual(self.compile(False), self.compile(True))

    def test_mixed_rgb_with_default_text_and_bullets(self):
        cell, = self.slide()
        for p, prefix in ((cell.paragraphs[0], ""), (cell.add_paragraph(), "- ")):
            p.add_run(prefix)
            p.add_run("first").font.color.rgb = RGBColor.from_string("012345")
            p.add_run("second").font.color.rgb = RGBColor.from_string("ABCDEF")
            p.add_run(" default")
        body = self.compile()[0]["body"]
        expected = "[STYLE=color:#012345]first[/STYLE][STYLE=color:#abcdef]second[/STYLE] default"
        self.assertEqual(body[0]["text"], expected)
        self.assertEqual(body[0]["modifiers"], [])
        self.assertEqual(body[1]["items"][0], {"text": expected, "modifiers": []})

    def test_rgb_with_entire_authored_modifier_inventory(self):
        cell, = self.slide()
        for i, modifier in enumerate(["bold", "italic", "center", "blue", "red", "green"]):
            p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
            run = p.add_run(f"[STYLE={modifier}]inside[/STYLE]")
            run.bold = run.italic = True
            run.font.color.rgb = RGBColor.from_string("12ABEF")
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        body = self.compile()[0]["body"]
        for block in body[:3]:
            self.assertEqual(set(block["modifiers"]), {"center", "bold", "italic", "color:#12abef"})
        for block, named in zip(body[3:], ["blue", "red", "green"]):
            self.assertEqual(set(block["modifiers"]), {"center", "bold", "italic", named})

    def test_rgb_inside_outside_commands_and_split_runs(self):
        cell, = self.slide()
        parts = ["outside ", "[ST", "YLE=red]", "inside", "[/ST", "YLE]", " after"]
        p = cell.paragraphs[0]
        for text in parts:
            p.add_run(text).font.color.rgb = RGBColor.from_string("12ABEF")
        p = cell.add_paragraph()
        p.add_run("[ITALIC]")
        p.add_run("legacy").font.color.rgb = RGBColor.from_string("ABCDEF")
        p.add_run(" plain[/ITALIC]")
        body = self.compile()[0]["body"]
        self.assertEqual(body[0]["modifiers"], [])
        self.assertEqual(body[0]["text"], "[STYLE=color:#12abef]outside [/STYLE]"
                         "[STYLE=red]inside[/STYLE][STYLE=color:#12abef] after[/STYLE]")
        self.assertEqual(body[1]["modifiers"], ["italic"])
        self.assertEqual(body[1]["text"], "[STYLE=color:#abcdef]legacy[/STYLE] plain")

    def test_rgb_skips_inherited_automatic_and_cached_theme_colors(self):
        cell, = self.slide()
        self.doc.styles["Normal"].font.color.rgb = RGBColor.from_string("ABCDEF")
        p = cell.paragraphs[0]
        inherited = p.add_run("inherited ")
        automatic = p.add_run("automatic ")
        automatic._r.get_or_add_rPr().get_or_add_color().set(qn("w:val"), "auto")
        themed = p.add_run("theme ")
        themed.font.color.rgb = RGBColor.from_string("112233")
        themed.font.color.theme_color = MSO_THEME_COLOR_INDEX.ACCENT_1
        self.assertEqual(themed.font.color.type, MSO_COLOR_TYPE.THEME)
        self.assertIsNotNone(themed.font.color.rgb)  # Cached value must be ignored.
        character_style = self.doc.styles["Emphasis"]
        character_style.font.color.rgb = RGBColor.from_string("FFFFFF")
        styled = p.add_run("character")
        styled.style = character_style
        self.assertIsNone(inherited.font.color.type)
        block = self.compile()[0]["body"][0]
        self.assertEqual(block["text"], "inherited automatic [STYLE=color:#4f81bd]theme [/STYLE]character")
        self.assertEqual(block["modifiers"], [])

    def test_rgb_validation_and_property_precedence(self):
        self.assertEqual(rgb_modifier("color:#AB12ef"), "color:#ab12ef")
        for invalid in ["color:#abc", "color:#12345678", "color:#gggggg", "color:#123456\n",
                        " color:#123456", "color:#123456;background:red", "color:rgb(1,2,3)",
                        "color:var(--color)", "color:url(x)", "color:#123456\x00", None, 12]:
            with self.subTest(invalid=invalid):
                self.assertIsNone(rgb_modifier(invalid))
        self.assertEqual(merge_modifiers(["color:#123456"], ["red"]), ("red",))
        self.assertEqual(merge_modifiers(["red"], ["color:#ABCDEF"]), ("color:#abcdef",))
        self.assertEqual(merge_modifiers(["color:#123456", "green", "color:#abcdef"]), ("green",))
        self.assertEqual(merge_modifiers(["color:#123456", "color:#ABCDEF"]), ("color:#abcdef",))
        self.assertEqual(merge_modifiers(["color:#ABCDEF"], ["color:#abcdef"]), ("color:#abcdef",))

    def test_rgb_hyperlinks_whitespace_and_uniform_bullets(self):
        cell, = self.slide()
        p = cell.paragraphs[0]
        p.add_run("  before\t\u00a0")
        hyperlink = OxmlElement("w:hyperlink")
        run = OxmlElement("w:r")
        properties = OxmlElement("w:rPr")
        color = OxmlElement("w:color")
        color.set(qn("w:val"), "12ABEF")
        properties.append(color)
        run.append(properties)
        value = OxmlElement("w:t")
        value.text = "linked"
        run.append(value)
        hyperlink.append(run)
        p._p.append(hyperlink)
        p.add_run("\n after  ")
        bullet = cell.add_paragraph(style="List Bullet")
        bullet.add_run("uniform").font.color.rgb = RGBColor.from_string("FFFFFF")
        body = self.compile()[0]["body"]
        self.assertEqual(body[0]["text"], "before [STYLE=color:#12abef]linked[/STYLE] after")
        self.assertEqual(body[1]["items"][0], {"text": "uniform", "modifiers": ["color:#ffffff"]})

    def test_rgb_does_not_format_quizzes_or_change_final_quiz_control(self):
        cell, = self.slide(notes="[[NO_FINAL_QUIZ]]")
        cell.text = "Panel"
        notes = self.doc.tables[-1].cell(2, 2)
        self.doc.add_paragraph("quiz_mcq_inline")
        table = self.doc.add_table(rows=2, cols=3)
        table.cell(0, 0).text = "Question?\nA. Yes\nB. No"
        table.cell(0, 1).text = "Answer: A\nExplanation"
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    for run in p.runs:
                        run.font.color.rgb = RGBColor.from_string("12ABEF")
        for suppressed in (True, False):
            if not suppressed:
                notes.text = ""
            on = [s for s in self.compile() if s["type"] == "quiz"]
            off = [s for s in self.compile(False) if s["type"] == "quiz"]
            self.assertEqual(on, off)
            self.assertEqual([s["quiz_scope"] for s in on], ["inline"] if suppressed else ["inline", "final"])
            self.assertEqual(on[0]["questions"][0]["prompt"], "Question?")

    def test_rgb_all_body_paths_and_structural_metadata(self):
        cells = self.slide("engage 1", rows=3)
        cells[0].text = "[PDF: intro.pdf] Intro"
        cells[1].text = "Item"
        cells[2].text = "[button] One"
        cells = self.slide("engage 2", rows=3, notes="Mode = replace")
        cells[0].text, cells[1].text, cells[2].text = "Intro", "Layer", "[button] Reveal"
        cell, = self.slide(notes="Layout = image left menu_only Optional = yes")
        cell.text = "Panel"
        self.doc.tables[-1].cell(2, 1).text = "image"
        cell, = self.slide("decision")
        cell.text = "Decision"
        cell.add_paragraph("[button] Yes")
        cell.add_paragraph("[button] No")
        # Color every run, including structural commands and metadata.
        for table in self.doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for p in cell.paragraphs:
                        for run in p.runs:
                            run.font.color.rgb = RGBColor.from_string("12ABEF")
        enabled, disabled = self.compile(), self.compile(False)
        bodies = [enabled[0]["intro"], enabled[0]["items"][0]["text"], enabled[1]["intro"],
                  enabled[1]["layers"][0]["body"], enabled[2]["body"], enabled[3]["body"]]
        for body in bodies:
            self.assertEqual(body[0]["modifiers"], ["color:#12abef"])
        self.assertEqual(enabled[0]["intro_pdf"], "intro.pdf")
        self.assertEqual(enabled[0]["items"][0]["label"], "One")
        self.assertEqual(enabled[1]["button_label"], "Reveal")
        self.assertEqual(enabled[3]["buttons"], ["Yes", "No"])
        for on, off in zip(enabled, disabled):
            for key in ("header", "image", "image_position", "menu_header", "show_header", "optional", "mode"):
                self.assertEqual(on.get(key), off.get(key))

    def test_resource_and_layout_commands_remain_intact(self):
        cell, = self.slide()
        self.text(cell.paragraphs[0], [("[PDF: file.pdf]", True, True)])
        self.text(cell.add_paragraph(), [("[IMAGE_ONLY_CENTER]", True, False)])
        slide = self.compile()[0]
        self.assertEqual(slide["panel_pdf"], "file.pdf")
        self.assertEqual(slide["body"][0]["text"], "[IMAGE_ONLY_CENTER]")

    def test_engage1_intro_numbered_items_and_buttons(self):
        cells = self.slide("engage 1", rows=5)
        for cell, value in zip(cells, ["Intro", "1. First", "continued", "2. Second", "[button] One"]):
            self.text(cell.paragraphs[0], [(value, True, True)])
        self.text(cells[-1].add_paragraph(), [("[button] Two", True, True)])
        slide = self.compile()[0]
        self.assertEqual(slide["intro"][0]["modifiers"], ["bold", "italic"])
        self.assertEqual([i["label"] for i in slide["items"]], ["One", "Two"])
        self.assertEqual([b["text"] for b in slide["items"][0]["text"]], ["1. First", "continued"])
        self.assertEqual(slide["items"][1]["text"][0]["modifiers"], ["bold", "italic"])

    def test_mixed_numbered_section_recognition_precedes_formatting(self):
        cells = self.slide("engage 1", rows=4)
        cells[0].text = "Intro"
        self.text(cells[1].paragraphs[0], [("1. First", True, False), (" plain", False, False)])
        cells[2].text = "continued"
        cells[3].text = "[button] One"
        slide = self.compile()[0]
        self.assertEqual(len(slide["items"]), 1)
        self.assertEqual([b["text"] for b in slide["items"][0]["text"]],
                         ["[STYLE=bold]1. First[/STYLE] plain", "continued"])

    def test_engage1_pdf_commands_with_mixed_content(self):
        cells = self.slide("engage 1", rows=3)
        self.text(cells[0].paragraphs[0], [("[PDF: intro.pdf] Intro", True, False),
                                             (" plain", False, False)])
        self.text(cells[1].paragraphs[0], [("[PDF: item.pdf] Item", False, True),
                                             (" plain", False, False)])
        cells[2].text = "[button] One"
        slide = self.compile()[0]
        self.assertEqual(slide["intro_pdf"], "intro.pdf")
        self.assertEqual(slide["intro"][0]["text"], "[STYLE=bold] Intro[/STYLE] plain")
        self.assertEqual(slide["items"][0]["pdf"], "item.pdf")
        self.assertEqual(slide["items"][0]["text"][0]["text"],
                         "[STYLE=italic] Item[/STYLE] plain")

    def test_engage2_intro_layers_in_both_modes(self):
        for mode in ("build", "replace"):
            with self.subTest(mode=mode):
                self.setUp()
                cells = self.slide("engage 2", rows=3, notes=f"Mode = {mode}")
                for cell, value in zip(cells, ["Intro", "Layer", "[button] Reveal"]):
                    self.text(cell.paragraphs[0], [(value, True, False)])
                self.text(cells[1].add_paragraph(), [("- italic", False, True)])
                slide = self.compile()[0]
                self.assertEqual(slide["mode"], mode)
                self.assertEqual(slide["button_label"], "Reveal")
                self.assertEqual(slide["intro"][0]["modifiers"], ["bold"])
                layer = slide["layers"][0]["body"]
                self.assertEqual(layer[0]["modifiers"], ["bold"])
                self.assertEqual(layer[1]["items"][0]["modifiers"], ["italic"])

    def test_decision_body_and_unformatted_button_labels(self):
        cell, = self.slide("decision")
        self.text(cell.paragraphs[0], [("Bold", True, False), (" plain", False, False)])
        for label in ("Yes", "No"):
            self.text(cell.add_paragraph(), [(f"[button] {label}", True, True)])
        slide = self.compile()[0]
        self.assertEqual(slide["body"][0]["text"], "[STYLE=bold]Bold[/STYLE] plain")
        self.assertEqual(slide["buttons"], ["Yes", "No"])

    def test_default_and_disabled_match_unformatted_document(self):
        cell, = self.slide()
        p = self.text(cell.paragraphs[0], [("Bold", True, False), (" italic", False, True)])
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        default = self.compile(None)
        self.assertEqual(default, self.compile(False))
        p.alignment = None
        for run in p.runs:
            run.bold = None
            run.italic = None
        self.assertEqual(default, self.compile(None))

    def test_cli_option_defaults_off_and_can_be_enabled(self):
        for flag, expected in (([], False), (["--auto-word-formatting"], True)):
            with self.subTest(enabled=expected):
                self.doc.save(self.input)
                args = ["compile_module", "--in", str(self.input), "--out", str(self.output), *flag]
                with patch.object(sys, "argv", args), patch.object(compiler, "compile_module") as compile_mock:
                    compiler.main()
                self.assertEqual(compile_mock.call_args.kwargs["auto_word_formatting"], expected)

    def test_upload_form_option_defaults_off_and_is_forwarded(self):
        import zipfile
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        with contextlib.redirect_stdout(io.StringIO()):
            webapp = importlib.import_module("app")
        self.doc.save(self.input)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as package:
            package.write(self.input, "blueprint.docx")
            package.writestr("assets/placeholder.txt", "")
        client = webapp.app.test_client()
        html = client.get("/").get_data(as_text=True)
        self.assertIn('name="auto_word_formatting"', html)
        self.assertNotIn('name="auto_word_formatting" checked', html)
        for checked in (False, True):
            data = {"zip_file": (io.BytesIO(archive.getvalue()), "module.zip")}
            if checked:
                data["auto_word_formatting"] = "on"
            with (contextlib.redirect_stdout(io.StringIO()),
                  patch.object(webapp, "BUILD_DIR", Path(self.temp.name) / "builds"),
                  patch.object(webapp, "inject_assets", return_value=(None, None)),
                  patch.object(webapp, "run_compiler_pipeline", return_value={"build_id": "test"}) as pipeline):
                response = client.post("/build", data=data)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(pipeline.call_args.kwargs["auto_word_formatting"], checked)


class FinalQuizWithWordFormattingTests(quiz_tests.NoFinalQuizTests):
    """Repeat the existing quiz contract with the opt-in extraction path."""

    def compile(self):
        original = compiler.extract_raw_slides
        with patch.object(compiler, "extract_raw_slides",
                          side_effect=lambda path, **kwargs: original(path, auto_word_formatting=True)):
            return super().compile()

    def extract(self):
        self.doc.save(self.input)
        with contextlib.redirect_stdout(io.StringIO()):
            return extract_raw_slides(self.input, auto_word_formatting=True)


if __name__ == "__main__":
    unittest.main()
