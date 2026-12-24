from __future__ import annotations

from typing import List, Literal, Optional
from .provenance import SourceModel


class ParagraphBlock(SourceModel):
    type: Literal["paragraph"]
    text: str
    image: Optional[str] = None
    modifiers: List[str] = []

class BulletsBlock(SourceModel):
    type: Literal["bullets"]
    items: List[BulletItem]

class BulletItem(SourceModel):
    text: str
    modifiers: list[str] = []


Block = ParagraphBlock | BulletsBlock