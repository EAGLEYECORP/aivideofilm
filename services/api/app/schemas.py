from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, HttpUrl

from vf_contracts import BrandSpec, FocusRegion, Template


class OrgCreate(BaseModel):
    name: str
    data_region: Literal["us", "eu"] = "us"


class OrgCreated(BaseModel):
    id: str
    api_key: str = Field(description="Shown once. Store it securely.")


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class BriefIn(BaseModel):
    audience: str
    tone: str
    languages: list[str] = Field(default_factory=lambda: ["en"], min_length=1, max_length=10)
    target_minutes: int = Field(ge=5, le=600)
    visual_style: str = ""
    creative_direction: str = Field(default="", max_length=10_000)
    brand: BrandSpec = Field(default_factory=BrandSpec)
    brand_rules: str = ""
    voice_engine: Literal["kokoro", "f5_tts"] = "kokoro"
    voice_id: str = "af_heart"
    voice_speed: float = Field(default=1.0, ge=0.7, le=1.3)
    custom_voice: bool = False
    custom_avatar: bool = False
    rush: bool = False


class UrlAssetIn(BaseModel):
    url: HttpUrl


class SegmentEdit(BaseModel):
    narration: Optional[str] = Field(default=None, max_length=2000)
    on_screen_title: Optional[str] = Field(default=None, max_length=300)
    on_screen_bullets: Optional[list[str]] = Field(default=None, max_length=4)
    template: Optional[Template] = None
    asset_label: Optional[str] = None
    motion_prompt: Optional[str] = Field(default=None, max_length=1000)
    focus_region: Optional[FocusRegion] = None


class LexiconEdit(BaseModel):
    respelling: Optional[str] = None
    ipa: Optional[str] = None
    approved: Optional[bool] = None


class LexiconCreate(BaseModel):
    term: str
    language: str = "en"
    respelling: str = ""
    ipa: str = ""
    org_wide: bool = False


class QuoteIn(BaseModel):
    target_minutes: int = Field(ge=5, le=600)
    languages: int = Field(default=1, ge=1, le=10)
    custom_voice: bool = False
    custom_avatar: bool = False
    rush: bool = False
