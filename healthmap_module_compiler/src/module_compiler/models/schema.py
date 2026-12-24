from __future__ import annotations

from typing import List, Optional, Literal
from pydantic import BaseModel, Field, PrivateAttr
from typing import Union, List, Dict

# -------------------------
# Quiz Models
# -------------------------

QuizType = Literal["mcq", "true_false"]


class QuizOption(BaseModel):
    id: str
    text: str


class QuizQuestion(BaseModel):
    prompt: str
    options: Optional[List[QuizOption]] = None
    correct_option_id: str
    explanation: Optional[str] = None


class QuizSlide(BaseModel):
    type: Literal["quiz"]
    quiz_scope: Literal["inline", "application", "final"] = "inline"
    quiz_type: QuizType
    questions: List[QuizQuestion]


# -------------------------
# Panel
# -------------------------

class PanelSlide(BaseModel):
    type: Literal["panel"]
    header: str
    menu_header: bool = False
    show_header: bool = True
    body: List[Union[str, Dict]]

    optional: bool = False

    image: Optional[str] = None
    image_position: Literal["left", "right", "center"] = "right"

    panel_pdf: Optional[str] = None


# -------------------------
# Engage 1 (Button Replace)
# -------------------------

class Engage1Item(BaseModel):
    label: str
    text: List[Union[str, Dict]]
    image: Optional[str]
    pdf: str | None = None


class Engage1Slide(BaseModel):
    type: Literal["engage_1"]
    header: str
    menu_header: bool = False
    show_header: bool = True
    intro: List[Union[str, Dict]]
    optional: bool = False
    intro_image: Optional[str] = None
    intro_pdf: str | None = None
    items: List[Engage1Item]


# -------------------------
# Engage 2 (Progressive Build)
# -------------------------

class Engage2Layer(BaseModel):
    body: List[Union[str, Dict]]
    image: Optional[str] = None


class Engage2Slide(BaseModel):
    type: Literal["engage_2"]
    header: str
    menu_header: bool = False
    show_header: bool = True
    intro: List[Union[str, Dict]]
    optional: bool = False
    intro_image: Optional[str] = None
    layers: List[Engage2Layer]
    mode: Literal["build", "replace"] = "build"
    button_label: Optional[str] = Field(default="Continue")

# -------------------------
# Decision Slide
# -------------------------
class DecisionSlide(BaseModel):
    type: Literal["decision"]
    header: str
    menu_header: bool = False
    show_header: bool = True
    body: List[Union[str, Dict]]
    buttons: List[str]
    optional: bool = False

# -------------------------
# Unified Slide Union
# -------------------------

Slide = PanelSlide | Engage1Slide | Engage2Slide | QuizSlide | DecisionSlide


# -------------------------
# Module Root
# -------------------------

class Module(BaseModel):
    _source_map: dict = PrivateAttr(default_factory=dict)
    module_id: str
    version: str = Field(default="1.0")
    slides: List[Slide]

