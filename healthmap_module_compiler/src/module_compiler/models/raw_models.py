from __future__ import annotations

from typing import List, Optional, Literal
from .provenance import SourceModel, SourceLocation
from pydantic import PrivateAttr

from .blocks import Block


RawSlideType = Literal["panel", "engage1", "engage2", "quiz", "decision"]


class RawEngage1Item(SourceModel):
    label: str
    body: List[Block]
    image: Optional[str] = None
    notes: Optional[str] = None
    pdf: str | None = None


class RawQuizOption(SourceModel):
    id: str
    text: str


class RawQuizQuestion(SourceModel):
    _answer_problem: str | None = PrivateAttr(default=None)
    _answer_origins: tuple[SourceLocation, ...] = PrivateAttr(default=())
    prompt: str
    options: List[RawQuizOption]
    correct_option_id: str
    explanation: Optional[str] = None


class RawSlide(SourceModel):
    slide_id: str
    header: str
    slide_type: RawSlideType

    # Force this slide's header into the navigation menu.
    menu_header: bool = False
    # Display the header on the slide itself.
    show_header: bool = True

    optional: bool = False
    decision_buttons: Optional[List[str]] = None

    # shared
    notes: Optional[str] = None
    image: Optional[str] = None

    image_position: Literal["left", "right"] = "right"

    # panel
    body: Optional[List[Block]] = None

    # engage1
    engage1_intro: Optional[List[Block]] = None
    engage1_intro_image: Optional[str] = None
    engage1_intro_pdf: Optional[str] = None
    engage1_items: Optional[List[RawEngage1Item]] = None

    # engage2
    engage2_intro: Optional[List[Block]] = None
    engage2_intro_image: Optional[str] = None
    engage2_layers: Optional[List[Block]] = None
    engage2_button_label: Optional[str] = None
    engage2_mode: Literal["build", "replace"] = "build"

    # quiz
    quiz_questions: Optional[List[RawQuizQuestion]] = None
    quiz_type: Optional[Literal["mcq", "true_false"]] = None
    quiz_scope: Optional[str] = None