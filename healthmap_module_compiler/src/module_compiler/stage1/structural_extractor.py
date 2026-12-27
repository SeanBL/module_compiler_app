from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from docx import Document
from docx.oxml.ns import qn
from docx.document import Document as _Document
from docx.table import Table
from docx.text.paragraph import Paragraph

from dataclasses import replace
from ..models.provenance import (ACTIVE, Capture, WordSourceIndex, Provenance,
                                 finish_slide, union_origins, finalizing_slide)

from .word_formatting import apply_word_formatting
from .theme_colors import DocumentThemeColors
from .structural_labels import (canonical_column, header_plans, header_diagnostic,
                                resolve_columns, quiz_label_row, diagnostic)

from ..models.blocks import (
    ParagraphBlock,
    BulletsBlock,
    BulletItem,
    Block,
)
from ..models.raw_models import (
    RawSlide,
    RawEngage1Item,
    RawQuizQuestion,
    RawQuizOption,
)

# --------------------------------------------------
# Utilities
# --------------------------------------------------
def iter_block_items(parent):
    """
    Yield paragraphs and tables in document order.
    """
    if isinstance(parent, _Document):
        parent_elm = parent.element.body
    else:
        parent_elm = parent._tc

    for child in parent_elm.iterchildren():
        if child.tag.endswith('}p'):
            yield Paragraph(child, parent)
        elif child.tag.endswith('}tbl'):
            yield Table(child, parent)


def normalize(text: str) -> str:
    if not text:
        return ""
    return " ".join(text.replace("\u00A0", " ").split()).strip()


def is_list_paragraph(p) -> bool:
    try:
        pPr = p._p.pPr
        if pPr is None:
            return False
        return pPr.find(qn("w:numPr")) is not None
    except Exception:
        return False


def canonical_col_label(raw: str) -> str:
    return canonical_column(raw)


def is_slide_header(text: str) -> bool:
    t = text.lower()
    return (
        t.startswith("header:")
        or t.startswith("slide header")
        or t.startswith("slide (header)")
    )

def is_quiz_marker(text: str) -> bool:
    t = normalize(text).lower()
    return (
        t.startswith("quiz_")
        and (
            t.endswith("_inline")
            or t.endswith("_application")
            or t.endswith("_final")
        )
    )

def extract_quiz_scope(marker: str) -> str:
    t = normalize(marker).lower()

    if t.endswith("_final"):
        return "final"

    if t.endswith("_application"):
        return "application"

    return "inline"

def starts_numbered_engage_section(blocks: List[Block]) -> bool:
    if not blocks:
        return False

    first = blocks[0]

    if not isinstance(first, ParagraphBlock):
        return False

    text = first.text.strip()

    # Handles: 1. Text, 2. Text, etc.
    return (
        len(text) >= 3
        and text[0].isdigit()
        and text[1] == "."
        and text[2].isspace()
    )

def extract_module_metadata(doc) -> dict:
    module_title = None
    module_id = None

    for block in iter_block_items(doc):
        if isinstance(block, Paragraph):
            text = normalize(block.text)

            if text.lower().startswith("module title"):
                parts = text.split(":", 1)
                if len(parts) == 2:
                    module_title = parts[1].strip()

            if text.lower().startswith("module id"):
                parts = text.split(":", 1)
                if len(parts) == 2:
                    module_id = parts[1].strip()

        # Stop early once both found (SAFE optimization)
        if module_title and module_id:
            break

    return {
        "module_title": module_title,
        "module_id": module_id
    }

def is_real_bullet(p):
    try:
        # Case 1: standard numbering (works for some bullets)
        pPr = p._element.pPr
        if pPr is not None and pPr.numPr is not None:
            return True

        # Case 2: style-based bullets (VERY common in tables)
        style_name = p.style.name.lower()
        if "list" in style_name:
            return True

    except Exception:
        pass

    return False

def extract_cell_blocks(cell, pending_formatting=None) -> List[Block]:
    blocks: List[Block] = []
    bullet_items: List[BulletItem] = []

    def flush_bullets():
        nonlocal bullet_items
        if bullet_items:
            blocks.append(
                BulletsBlock(
                    type="bullets",
                    items=bullet_items
                )
            )
            blocks[-1]._provenance = replace(blocks[-1].provenance, origins=union_origins(bullet_items))
            bullet_items = []

    for p in cell.paragraphs:
        if ACTIVE.get() is not None:
            ACTIVE.get().paragraph(p)
        text = normalize(p.text)
        if not text:
            flush_bullets()
            continue

        # Detect bullet manually OR fallback pattern
        is_bullet = False

        # Case 1: real bullet character
        if text.startswith("•"):
            is_bullet = True
            text = text.replace("•", "").strip()

        # Case 2: dash bullet (YOUR CURRENT CASE)
        elif text.startswith("- "):
            is_bullet = True
            text = text[2:].strip()   # removes "- "

        # Case 3: Word list formatting
        elif is_real_bullet(p):
            is_bullet = True

        # # Case 4: semantic list (colon trigger)
        # elif (
        #     len(blocks) > 0
        #     and isinstance(blocks[-1], ParagraphBlock)
        #     and blocks[-1].text.strip().endswith(":")
        #     and text[0].isupper()  # basic guard
        #     and not text.endswith(".")  # prevents full sentences from joining bullets
        # ):
        #     is_bullet = True

        # Final decision
        if is_bullet:
            # FIX: prevent intro line from being treated as bullet
            if not bullet_items and text.endswith(":"):
                flush_bullets()
                blocks.append(
                    ParagraphBlock(
                        type="paragraph",
                        text=text
                    )
                )
                if pending_formatting is not None:
                    pending_formatting.append((blocks[-1], p))
            else:
                item = BulletItem(text=text)
                bullet_items.append(item)
                if pending_formatting is not None:
                    pending_formatting.append((item, p))
        else:
            flush_bullets()
            blocks.append(
                ParagraphBlock(
                    type="paragraph",
                    text=text
                )
            )

            if pending_formatting is not None:
                pending_formatting.append((blocks[-1], p))

    flush_bullets()
    if any("One person with a fever" in (getattr(b, "text", "") or "") for b in blocks):
        print("🔍 DEBUG TARGET BLOCKS:", blocks)
    return blocks

def finalize_engage1_slide(slide: RawSlide, pending_button_labels: List[str]) -> None:
    header = slide.header or "UNKNOWN HEADER"

    def format_error(msg: str) -> ValueError:
        buttons = ", ".join(pending_button_labels) if pending_button_labels else "NONE"

        return ValueError(
            f"\n🚨 Engage1 Error\n"
            f"Slide: {slide.slide_id}\n"
            f"Header: {header}\n"
            f"Buttons: {buttons}\n"
            f"{msg}\n"
        )

    if not pending_button_labels:
        raise format_error("No buttons found")

    if not slide.body or not any(
        isinstance(block, (ParagraphBlock, BulletsBlock))
        for section in slide.body
        for block in section
    ):
        raise format_error("No content blocks found")

    sections = slide.body
    intro = sections[0]
    groups = sections[1:]

    if len(groups) != len(pending_button_labels):
        raise format_error(
            f"Mismatch → Sections: {len(groups)} | Buttons: {len(pending_button_labels)}"
        )

    slide.engage1_items = [
        RawEngage1Item(
            label=label,
            body=group,
            image=next(
                (
                    getattr(block, "image", None)
                    for block in group
                    if getattr(block, "image", None)
                ),
                None
            )
        )
        for label, group in zip(pending_button_labels, groups)
    ]

    slide.engage1_intro = intro
    slide.engage1_intro_image = getattr(intro[0], "image", None)
    slide.body = None

def finalize_engage2_slide(slide: RawSlide) -> None:

    sections = slide.body or []

    if not sections or not any(
        isinstance(block, (ParagraphBlock, BulletsBlock))
        for section in sections
        for block in section
    ):
        raise ValueError(
            f"Engage2 slide {slide.slide_id} has no content blocks"
        )

    # First Word table row contains the introduction.
    # All paragraphs within that row belong to the intro.
    intro_blocks = sections[0]

    # Each subsequent Word table row is one reveal layer.
    layer_blocks = sections[1:]

    if not layer_blocks:
        raise ValueError(
            f"Engage2 slide {slide.slide_id} must have at least one reveal layer"
        )

    slide.engage2_intro = intro_blocks

    slide.engage2_intro_image = next(
        (
            getattr(block, "image", None)
            for block in intro_blocks
            if getattr(block, "image", None)
        ),
        None
    )

    slide.engage2_layers = layer_blocks
    slide.body = None

# --------------------------------------------------
# Structural Extraction
# --------------------------------------------------

def extract_raw_slides(docx_path: Path, *, auto_word_formatting: bool = False) -> dict:
    capture = Capture()
    token = ACTIVE.set(capture)
    try:
        result = _extract_raw_slides(docx_path, auto_word_formatting=auto_word_formatting)
        from ..diagnostics import CURRENT
        report = CURRENT.get()
        if report:
            for slide in capture.recognized_slides:
                finish_slide(slide)
            report.snapshot(capture.index, capture.recognized_slides)
        result['slides'] = [slide for slide in result['slides'] if id(slide) not in capture.invalid_slides]
        for slide in result["slides"]:
            finish_slide(slide)
        result["source_index"] = capture.index
        return result
    except Exception as error:
        # Inventory survives missing metadata/headers and other recognition failures.
        error.source_index = capture.index
        error.source_provenance = capture.current
        raise
    finally:
        ACTIVE.reset(token)


def _extract_raw_slides(docx_path: Path, *, auto_word_formatting: bool = False) -> dict:
    pending_formatting = [] if auto_word_formatting else None
    doc = Document(str(docx_path))
    capture = ACTIVE.get()
    capture.index = WordSourceIndex(doc)
    capture.index.thumbnails.document = str(docx_path)
    metadata = extract_module_metadata(doc)
    capture.current = Provenance()
    no_final_quiz = False

    if not metadata["module_title"]:
        from ..diagnostics import CURRENT
        report = CURRENT.get()
        if report is None:
            raise ValueError("Missing 'Module title:' in Word document")
        report.source_error(ValueError("Missing 'Module title:' in Word document"), Provenance(),
                            'DOCUMENT_MODULE_TITLE_MISSING')

    if not metadata["module_id"]:
        from ..diagnostics import CURRENT
        report = CURRENT.get()
        if report is None:
            raise ValueError("Missing 'Module id:' in Word document")
        report.source_error(ValueError("Missing 'Module id:' in Word document"), Provenance(),
                            'DOCUMENT_MODULE_ID_MISSING')

    slides: List[RawSlide] = []
    slide_index = 0

    current_slide: Optional[RawSlide] = None
    col_labels: List[str] = []

    engage1_items: List[RawEngage1Item] = []
    pending_button_labels: List[str] = []
    engage1_section_images: List[Optional[str]] = []

    quiz_questions: List[RawQuizQuestion] = []
    quiz_inline_mode = False
    quiz_inline_questions: List[RawQuizQuestion] = []

    for block in iter_block_items(doc):

        # -----------------------------
        # Paragraph blocks (markers)
        # -----------------------------
        if isinstance(block, Paragraph):
            capture.paragraph(block)
            text = normalize(block.text)

            # Skip metadata rows
            if text.lower().startswith("module title") or text.lower().startswith("module id"):
                continue

            print("PARAGRAPH:", repr(text))

            if is_quiz_marker(text):
                print("QUIZ MARKER DETECTED:", text)

                # Properly finalize previous slide first
                if current_slide is not None:
                    with finalizing_slide(current_slide):

                        if current_slide.slide_type == "engage1":
                            finalize_engage1_slide(current_slide, pending_button_labels)

                            # 🔥 CRITICAL RESET
                            pending_button_labels = []
                            current_slide.body = None

                        if current_slide.slide_type == "engage2":
                            finalize_engage2_slide(current_slide)

                        if current_slide.slide_type == "quiz":
                            current_slide.quiz_questions = quiz_questions
                            current_slide.quiz_type = "mcq"
                            quiz_questions = []

                        slides.append(current_slide)

                slide_index += 1

                scope = extract_quiz_scope(text)

                current_slide = RawSlide(
                    slide_id=f"slide_{slide_index:03d}",
                    header=text,
                    slide_type="quiz",
                )

                capture.start_slide(current_slide)
                pending_button_labels = []
                current_slide.quiz_scope = scope

                quiz_questions = []
                quiz_inline_mode = True
                continue
            continue

        # -----------------------------
        # Table blocks (real content)
        # -----------------------------
        if not isinstance(block, Table):
            continue

        tbl = block

        boundaries = header_plans(tbl)

        if len(tbl.rows) < 2 and not quiz_inline_mode and not boundaries:
            continue

        row_idx = 0

        while row_idx < len(tbl.rows):
            row = tbl.rows[row_idx]
            capture.row(row, (), None)
            first_cell = normalize(row.cells[0].text)

            # -----------------------------
            # Start new slide
            # -----------------------------
            plan = boundaries.get(row_idx)
            if plan is not None:

                # finalize previous slide
                if current_slide is not None:
                    with finalizing_slide(current_slide):

                        if current_slide.slide_type == "engage1":

                            if not pending_button_labels:
                                raise ValueError(
                                    f"Engage1 slide {current_slide.slide_id} has no buttons"
                                )

                            if not current_slide.body or not any(
                                isinstance(block, (ParagraphBlock, BulletsBlock))
                                for section in current_slide.body
                                for block in section
                            ):
                                raise ValueError(
                                    f"Engage1 slide {current_slide.slide_id} has no content blocks"
                                )

                            sections = current_slide.body

                            intro = sections[0]
                            groups = sections[1:]

                            intro_image = (
                                engage1_section_images[0]
                                if engage1_section_images
                                else None
                            )

                            group_images = engage1_section_images[1:]

                            if len(groups) != len(pending_button_labels):
                                raise ValueError(
                                    f"Engage1 slide {current_slide.slide_id} has {len(groups)} sections but {len(pending_button_labels)} buttons."
                                )

                            engage1_items = []

                            for index, (label, group) in enumerate(
                                zip(pending_button_labels, groups)
                            ):
                                engage1_items.append(
                                    RawEngage1Item(
                                        label=label,
                                        body=group,
                                        image=(
                                            group_images[index]
                                            if index < len(group_images)
                                            else None
                                        )
                                    )
                                )

                            current_slide.engage1_items = engage1_items
                            current_slide.engage1_intro = intro
                            current_slide.engage1_intro_image = intro_image
                            current_slide.body = None

                        if current_slide.slide_type == "engage2":
                            finalize_engage2_slide(current_slide)

                        if current_slide.slide_type == "quiz":
                            current_slide.quiz_questions = quiz_questions
                            current_slide.quiz_type = "mcq"
                            quiz_questions = []

                        slides.append(current_slide)

                        # attach inline quiz slide
                        if quiz_inline_questions:
                            slide_index += 1
                            quiz_slide = RawSlide(
                                slide_id=f"slide_{slide_index:03d}",
                                header=f"{current_slide.header} (Quiz)",
                                slide_type="quiz",
                            )
                            quiz_slide.quiz_questions = quiz_inline_questions
                            quiz_slide.quiz_type = "mcq"
                            slides.append(quiz_slide)

                            quiz_inline_questions = []
                            quiz_inline_mode = False

                slide_index += 1
                engage1_items = []
                pending_button_labels = []
                engage1_section_images = []

                current_slide = RawSlide(
                    slide_id=f"slide_{slide_index:03d}",
                    header=plan.header,
                    slide_type="panel",
                )

                capture.start_slide(current_slide)
                header_diagnostic(plan, row.cells[0], capture, current_slide)
                if plan.labels_at is None:
                    if id(current_slide) not in capture.invalid_slides:
                        diagnostic('STRUCTURAL_MISSING', 'Missing column-label row after the slide header.',
                                   row.cells[0], capture, current_slide)
                    col_labels = []
                    row_idx += 1
                    continue
                label_row = tbl.rows[plan.labels_at]
                next_boundary = min((i for i in boundaries if i > row_idx), default=len(tbl.rows))
                col_labels = resolve_columns(label_row, tbl.rows[plan.labels_at+1:next_boundary],
                                             capture, current_slide)

                print("DEBUG COL LABELS:", col_labels)

                row_idx = plan.labels_at + 1
                continue

            capture.row(row, ("question", "answer", "notes") if quiz_inline_mode else col_labels, current_slide)

            # Module commands must be read before quiz/empty-row early exits.
            for label, cell in zip(col_labels, row.cells):
                if label == "notes" and "[[no_final_quiz]]" in cell.text.lower():
                    no_final_quiz = True

            if current_slide is None:
                row_idx += 1
                continue

            # -----------------------------
            # INLINE QUIZ PARSING
            # -----------------------------
            if quiz_inline_mode:

                if row_idx == 0 and quiz_label_row(row):
                    col_labels = resolve_columns(row, tbl.rows[1:], capture, current_slide, quiz=True)
                    row_idx += 1
                    continue

                answer_text = row.cells[1].text if len(row.cells) > 1 else ''
                # Preserve the existing English quiz label row and intentional
                # blank/notes-only rows; neither is an authored question.
                if (first_cell.lower() == 'english question' and
                        normalize(answer_text).lower() == 'english answer'):
                    row_idx += 1
                    continue
                if not first_cell and not normalize(answer_text):
                    row_idx += 1
                    continue

                q_lines = [
                    l.strip()
                    for l in row.cells[0].text.splitlines()
                    if l.strip()
                ]

                prompt_lines = []
                options: List[RawQuizOption] = []

                for line in q_lines:
                    if len(line) >= 2 and line[1] == "." and line[0].isalpha():
                        capture.current = replace(capture.current, origins=tuple(
                            replace(capture.index.paragraphs[p._p], source_slide_id=current_slide.provenance.source_slide_id)
                            for p in row.cells[0].paragraphs
                            if line in p.text))
                        options.append(
                            RawQuizOption(
                                id=line[0].upper(),
                                text=line[2:].strip(),
                            )
                        )
                    else:
                        prompt_lines.append(line)

                prompt = " ".join(prompt_lines).strip()

                a_lines = [
                    l.strip()
                    for l in answer_text.splitlines()
                    if l.strip()
                ]

                correct_option_id = None
                explanation_lines = []
                declarations = []
                malformed_declaration = False

                for line in a_lines:
                    if line.lower().startswith("answer"):
                        parts = line.split(":")
                        if len(parts) == 2:
                            correct_option_id = parts[1].strip()
                            declarations.append(correct_option_id)
                        elif line.lower().startswith(('answer:', 'answer :')):
                            malformed_declaration = True
                    else:
                        explanation_lines.append(line)

                quiz_context = f"Quiz '{current_slide.header}', question {len(quiz_questions)+1}"
                answer_problem = None
                if malformed_declaration:
                    answer_problem = quiz_context + ' has an invalid Answer: declaration.'
                elif not declarations:
                    answer_problem = quiz_context + ' is missing an Answer: declaration.'
                elif any(not value for value in declarations):
                    answer_problem = quiz_context + ' has an empty Answer: declaration.'
                elif len({value.upper() for value in declarations}) > 1:
                    answer_problem = quiz_context + ' has conflicting Answer: declarations.'


                # ----------------------------------------
                # TRUE / FALSE AUTO-CONVERSION PATCH
                # ----------------------------------------
                if not answer_problem and not options and (correct_option_id or "").lower() in ("true", "false"):

                    capture.current = Provenance(generated=True)
                    options = [
                        RawQuizOption(id="A", text="True"),
                        RawQuizOption(id="B", text="False"),
                    ]

                    correct_option_id = (
                        "A" if correct_option_id.lower() == "true" else "B"
                    )

                capture.row(row, ("question", "answer", "notes") if quiz_inline_mode else col_labels, current_slide)
                quiz_questions.append(
                    RawQuizQuestion(
                        prompt=prompt,
                        options=options,
                        correct_option_id=correct_option_id or "",
                        explanation=" ".join(explanation_lines).strip()
                        if explanation_lines
                        else None,
                    )
                )

                question = quiz_questions[-1]
                question._answer_problem = answer_problem
                if answer_problem:
                    # Missing content has no character range. Use the original
                    # answer cell if it contains text, otherwise question cell.
                    target = row.cells[1] if len(row.cells) > 1 and normalize(answer_text) else row.cells[0]
                    question._answer_origins = (replace(capture.index.cells[target._tc],
                        field='answer' if target._tc is not row.cells[0]._tc else 'question',
                        source_slide_id=current_slide.provenance.source_slide_id),)

                row_idx += 1
                continue

            # -----------------------------
            # Normal row parsing
            # -----------------------------
            row_data = {}

            for idx, cell in enumerate(row.cells):
                if idx >= len(col_labels):
                    continue
                label = col_labels[idx]
                if not label:
                    continue

                # ✅ ONLY convert english to structured blocks
                if label == "english":
                    cell_blocks = extract_cell_blocks(cell, pending_formatting)
                    if cell_blocks:
                        existing = row_data.get(label, [])
                        existing.extend(cell_blocks)
                        row_data[label] = existing
                else:
                    # ✅ Keep everything else as plain text (UNCHANGED)
                    texts = [
                        normalize(p.text)
                        for p in cell.paragraphs
                        if normalize(p.text)
                    ]
                    if label == "image":
                        from ..image_cell import interpret_image_cell
                        interpreted = interpret_image_cell(cell, capture, current_slide, normalize)
                        if interpreted is not None:
                            texts = interpreted
                    if texts:
                        row_data[label] = texts

            notes = row_data.get("notes", [])
            english = row_data.get("english", [])
            image = row_data.get("image", [])

            if notes:
                blob = " ".join(n.lower() for n in notes)

                if "slide type = quiz" in blob:
                    current_slide.slide_type = "quiz"

                elif "slide type = engage 1" in blob:
                    current_slide.slide_type = "engage1"

                elif "slide type = engage 2" in blob:
                    current_slide.slide_type = "engage2"

                elif "slide type = decision" in blob:
                    current_slide.slide_type = "decision"

                if "optional = yes" in blob:
                    current_slide.optional = True
                
                if "layout = image left" in blob:
                    current_slide.image_position = "left"

                if "layout = image center" in blob:
                    current_slide.image_position = "center"
                
                if "mode = replace" in blob:
                    current_slide.engage2_mode = "replace"

                if "menu" in blob:
                    current_slide.menu_header = True

                if "menu_only" in blob:
                    current_slide.menu_header = True
                    current_slide.show_header = False

            # -----------------------------
            # ENGAGE1 PARSING (Correct Layout Handling)
            # -----------------------------
            if current_slide.slide_type == "engage1" and english:

                row_has_button = any(
                    isinstance(block, ParagraphBlock)
                    and block.text.strip().lower().startswith("[button]")
                    for block in english
                )

                # Button-definition row
                if row_has_button:
                    for block in english:
                        if isinstance(block, ParagraphBlock):
                            text = block.text.strip()
                            if text.strip().lower().startswith("[button]"):
                                label = text[8:].strip()
                                pending_button_labels.append(label)

                # Content row
                else:
                    sections = current_slide.body or []

                    section_blocks = []

                    for block in english:
                        if isinstance(block, ParagraphBlock):
                            if image:
                                block.image = image[0]
                            section_blocks.append(block)
                        else:
                            section_blocks.append(block)

                    has_numbered_sections = any(
                        starts_numbered_engage_section(section)
                        for section in sections[1:]  # skip intro
                    )

                    current_row_starts_numbered_section = starts_numbered_engage_section(section_blocks)

                    if current_row_starts_numbered_section:
                        sections.append(section_blocks)
                        engage1_section_images.append(image[0] if image else None)

                    elif has_numbered_sections and len(sections) > 1:
                        sections[-1].extend(section_blocks)

                        # If this continuation row supplies the section's image,
                        # preserve it for the existing section.
                        if image and engage1_section_images:
                            engage1_section_images[-1] = image[0]

                    else:
                        sections.append(section_blocks)
                        engage1_section_images.append(image[0] if image else None)

                    current_slide.body = sections

            # -----------------------------
            # ENGAGE2 PARSING
            # -----------------------------
            if current_slide.slide_type == "engage2" and english:

                sections = current_slide.body or []
                section_blocks = []

                for block in english:

                    if isinstance(block, ParagraphBlock):
                        text = block.text.strip()

                        if text.lower().startswith("[button]"):
                            current_slide.engage2_button_label = text[8:].strip()
                            continue

                        if image:
                            block.image = image[0]

                    section_blocks.append(block)

                # Preserve each Word table row as one section.
                # Multiple paragraphs within the same cell stay together.
                if section_blocks:
                    sections.append(section_blocks)

                current_slide.body = sections

            # -----------------------------
            # DECISION PARSING
            # -----------------------------
            if current_slide.slide_type == "decision" and english:

                blocks = current_slide.body or []
                buttons = current_slide.decision_buttons or []

                for block in english:

                    if isinstance(block, ParagraphBlock):

                        text = block.text.strip()

                        if text.lower().startswith("[button]"):
                            label = text[8:].strip()
                            buttons.append(label)
                            continue

                        if image:
                            block.image = image[0]

                        blocks.append(block)

                    else:
                        blocks.append(block)

                current_slide.body = blocks
                current_slide.decision_buttons = buttons

            if current_slide.slide_type == "panel" and english:
                blocks = current_slide.body or []

                for block in english:
                    if isinstance(block, ParagraphBlock):
                        if image:
                            block.image = image[0]
                        blocks.append(block)
                    else:
                        blocks.append(block)

                current_slide.body = blocks

            if image:
                image_filename = image[0]

                if current_slide.slide_type == "panel":
                    current_slide.image = image_filename

            row_idx += 1

        # ✅ after finishing this table
        if quiz_inline_mode:
            quiz_inline_mode = False

    # finalize last slide
    if current_slide is not None:
        with finalizing_slide(current_slide):

            if current_slide.slide_type == "engage1":

                if not pending_button_labels:
                    raise ValueError(
                        f"Engage1 slide {current_slide.slide_id} has no buttons"
                    )

                if not current_slide.body or not any(
                    isinstance(block, (ParagraphBlock, BulletsBlock))
                    for section in current_slide.body
                    for block in section
                ):
                    raise ValueError(
                        f"Engage1 slide {current_slide.slide_id} has no content blocks"
                    )

                sections = current_slide.body

                intro = sections[0]
                groups = sections[1:]

                intro_image = (
                    engage1_section_images[0]
                    if engage1_section_images
                    else None
                )

                group_images = engage1_section_images[1:]

                if len(groups) != len(pending_button_labels):
                    raise ValueError(
                        f"Engage1 slide {current_slide.slide_id} has {len(groups)} sections but {len(pending_button_labels)} buttons."
                    )

                engage1_items = []

                for index, (label, group) in enumerate(
                    zip(pending_button_labels, groups)
                ):
                    engage1_items.append(
                        RawEngage1Item(
                            label=label,
                            body=group,
                            image=(
                                group_images[index]
                                if index < len(group_images)
                                else None
                            )
                        )
                    )

                current_slide.engage1_items = engage1_items
                current_slide.engage1_intro = intro
                current_slide.engage1_intro_image = intro_image
                current_slide.body = None

            if current_slide.slide_type == "engage2":
                finalize_engage2_slide(current_slide)

            if current_slide.slide_type == "decision":

              buttons = current_slide.decision_buttons or []

              if len(buttons) != 2:
                  raise ValueError(
                      f"Decision slide {current_slide.slide_id} "
                      f"must contain exactly 2 buttons. "
                      f"Found: {len(buttons)}"
                  )

              if not current_slide.body:
                  raise ValueError(
                      f"Decision slide {current_slide.slide_id} "
                      f"has no content blocks"
                  )

            if current_slide.slide_type == "quiz":
                current_slide.quiz_questions = quiz_questions
                current_slide.quiz_type = "mcq"

        print(current_slide)
        slides.append(current_slide)

        for s in slides:
            if s.slide_type == "engage2":
                print("\n========================")
                print("ID:", s.slide_id)
                print("HEADER:", s.header)
                print("INTRO:", s.engage2_intro)
                print("LAYERS:", len(s.engage2_layers or []))
                print("========================")

    # Apply only after structural recognition (buttons and numbered sections).
    if pending_formatting is not None:
        theme_colors = DocumentThemeColors(doc)
        for content_block, paragraph in pending_formatting:
            apply_word_formatting(content_block, paragraph, theme_colors)

    return {
        "module_title": metadata["module_title"],
        "module_id": metadata["module_id"],
        "no_final_quiz": no_final_quiz,
        "slides": slides
    }

    


    
