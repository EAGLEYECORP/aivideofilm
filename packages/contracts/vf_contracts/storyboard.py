"""Storyboard contract shared by the Director, the API and the GPU worker.

The Director emits a ``Storyboard``; the API persists it as Module/Segment rows,
lets the client edit it, and turns approved segments into ``SegmentRenderSpec``
jobs for the GPU worker. Keep this file dependency-free (pydantic only).
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

# Narration speed used for duration budgeting. ~150 spoken words per minute is
# a comfortable pace for training content; 15 s ≈ 37 words.
WORDS_PER_MINUTE = 150


class Template(str, Enum):
    AI_SHOWCASE = "ai_showcase"            # image-to-video diffusion clip of a product photo
    SLIDE_PRESENTER_PIP = "slide_presenter_pip"  # rendered slide + talking presenter picture-in-picture
    FULL_PRESENTER = "full_presenter"      # presenter full frame
    DIAGRAM_CALLOUT = "diagram_callout"    # still image/screenshot with zoom + animated callout box
    KEN_BURNS = "ken_burns"                # slow pan/zoom over a crisp still (UI screenshots, photos)


class FocusRegion(BaseModel):
    """Normalized (0-1) bounding box on the source image to zoom/call out."""

    x: float = Field(description="Left edge, 0-1")
    y: float = Field(description="Top edge, 0-1")
    w: float = Field(description="Width, 0-1")
    h: float = Field(description="Height, 0-1")


class SegmentPlan(BaseModel):
    order: int
    template: Template
    narration: str = Field(description="Spoken script for this segment, written for the ear.")
    on_screen_title: str = Field(description="Short headline shown on slides/callouts; may be empty.")
    on_screen_bullets: list[str] = Field(description="0-4 terse bullets for slide templates.")
    asset_id: Optional[str] = Field(
        description="ID of the client image this segment animates, or null for text-only slides."
    )
    motion_prompt: str = Field(
        description="Image-to-video motion prompt (camera move, lighting, action). Empty if not ai_showcase."
    )
    negative_prompt: str = Field(description="Things the video model must avoid. May be empty.")
    focus_region: Optional[FocusRegion] = Field(
        description="Region of the asset to zoom to for diagram_callout/ken_burns, or null."
    )
    jargon: list[str] = Field(description="Domain terms/acronyms in the narration a TTS may mispronounce.")
    source_refs: list[str] = Field(description="IDs of source chunks this segment was written from.")

    @property
    def est_seconds(self) -> float:
        words = len(self.narration.split())
        return round(words / WORDS_PER_MINUTE * 60, 1)


class ModulePlan(BaseModel):
    order: int
    title: str
    summary: str
    learning_objectives: list[str]
    target_seconds: int
    segments: list[SegmentPlan] = Field(default_factory=list)

    @property
    def est_seconds(self) -> float:
        return round(sum(s.est_seconds for s in self.segments), 1)


class LexiconEntry(BaseModel):
    term: str = Field(description="Exact spelling as it appears in narration.")
    respelling: str = Field(description="Plain-English phonetic respelling, e.g. 'AY-oh-tuh' for 'aorta'.")
    ipa: str = Field(description="IPA transcription (General American unless language says otherwise).")
    language: str = Field(description="BCP-47 language code, e.g. en, fr, de.")
    note: str = Field(description="Why it is risky (acronym spelled out vs. read as a word, brand name...).")


class Storyboard(BaseModel):
    project_title: str
    language: str
    audience: str
    total_target_seconds: int
    modules: list[ModulePlan]
    lexicon: list[LexiconEntry] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def est_seconds(self) -> float:
        return round(sum(m.est_seconds for m in self.modules), 1)

    def segment_count(self) -> int:
        return sum(len(m.segments) for m in self.modules)
