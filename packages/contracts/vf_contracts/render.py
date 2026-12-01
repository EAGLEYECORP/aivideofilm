"""Render job contract between the API (dispatcher) and the GPU worker.

Security model: the GPU worker never receives storage credentials. The API
signs short-lived GET URLs for every input and PUT URLs for every output, so a
compromised or misconfigured worker can only touch the exact objects of the
job it was handed, inside one tenant's prefix.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .storyboard import FocusRegion, Template

# Bump when a change to the worker would make previously cached renders look
# different (new encoder settings, new caption style, model upgrade...). Every
# segment hash includes it, so a bump invalidates the whole cache on purpose.
RENDER_PIPELINE_VERSION = "2026.12.1"


class VoiceSpec(BaseModel):
    engine: Literal["kokoro", "f5_tts", "mock"] = "kokoro"
    voice_id: str = "af_heart"            # Kokoro voice or F5 reference id
    speed: float = 1.0
    language: str = "en"
    reference_audio_sha256: Optional[str] = None  # cloned voice sample (F5-TTS)


class BrandSpec(BaseModel):
    primary_color: str = "#0F172A"
    accent_color: str = "#38BDF8"
    text_color: str = "#FFFFFF"
    font_family: str = "Inter"
    logo_sha256: Optional[str] = None
    caption_style: Literal["burned", "sidecar_only"] = "burned"


class LexiconRule(BaseModel):
    term: str
    ipa: str
    respelling: str = ""


class AssetRef(BaseModel):
    asset_id: str
    sha256: str
    url: str = ""  # presigned GET, filled by the dispatcher


class SegmentRenderSpec(BaseModel):
    """Everything needed to render one segment deterministically."""

    project_id: str
    module_order: int
    segment_order: int
    template: Template
    narration: str
    on_screen_title: str = ""
    on_screen_bullets: list[str] = Field(default_factory=list)
    motion_prompt: str = ""
    negative_prompt: str = ""
    focus_region: Optional[FocusRegion] = None
    seed: int = 0
    voice: VoiceSpec = Field(default_factory=VoiceSpec)
    brand: BrandSpec = Field(default_factory=BrandSpec)
    lexicon: list[LexiconRule] = Field(default_factory=list)  # only rules that occur in narration
    asset: Optional[AssetRef] = None
    presenter: Optional[AssetRef] = None
    width: int = 1920
    height: int = 1080
    fps: int = 24

    # Filled by the dispatcher
    segment_hash: str = ""
    audio_hash: str = ""
    visual_hash: str = ""
    output_put_url: str = ""      # final segment .mp4
    srt_put_url: str = ""         # segment .srt
    audio_put_url: str = ""       # cached narration .wav
    audio_get_url: str = ""       # set when narration is a cache hit
    clip_put_url: str = ""        # cached raw diffusion/presenter clip
    clip_get_url: str = ""        # set when the clip is a cache hit


class RenderJob(BaseModel):
    batch_id: str
    org_id: str
    kind: Literal["preview", "full", "rerender"]
    callback_url: str
    segments: list[SegmentRenderSpec]


class SegmentResult(BaseModel):
    segment_hash: str
    status: Literal["rendered", "failed"]
    duration_s: float = 0.0
    gpu_seconds: float = 0.0
    error: str = ""


class RenderJobResult(BaseModel):
    batch_id: str
    results: list[SegmentResult]


# --------------------------------------------------------------------------- #
# Hashing
# --------------------------------------------------------------------------- #

def _canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _h(*parts) -> str:
    return hashlib.sha256(_canon(parts).encode("utf-8")).hexdigest()


def normalize_narration(text: str) -> str:
    """Whitespace/unicode-normalize so cosmetic edits don't bust the cache."""
    text = unicodedata.normalize("NFC", text)
    return re.sub(r"\s+", " ", text).strip()


def relevant_lexicon(narration: str, rules: list[LexiconRule]) -> list[LexiconRule]:
    """Only rules whose term appears in this narration affect its audio.

    This matters for cache efficiency: approving a new pronunciation for
    "HbA1c" must not invalidate the 400 segments that never say it.
    """
    out = []
    for r in rules:
        if re.search(rf"(?<!\w){re.escape(r.term)}(?!\w)", narration, flags=re.IGNORECASE):
            out.append(r)
    return sorted(out, key=lambda r: r.term.lower())


def audio_hash(spec: SegmentRenderSpec) -> str:
    lex = [(r.term.lower(), r.ipa) for r in relevant_lexicon(spec.narration, spec.lexicon)]
    return _h("audio", RENDER_PIPELINE_VERSION, normalize_narration(spec.narration),
              spec.voice.model_dump(), lex)


def visual_hash(spec: SegmentRenderSpec) -> str:
    """Hash of the *raw* visual clip, independent of narration length.

    Diffusion/presenter clips are the expensive part. The diffusion clip is
    rendered at a fixed length and retimed to the narration during
    composition, so a script edit re-uses the cached clip.
    Presenter clips are lip-synced to audio, so they depend on audio too.
    """
    base = ["visual", RENDER_PIPELINE_VERSION, spec.template.value,
            spec.asset.sha256 if spec.asset else None,
            spec.motion_prompt.strip(), spec.negative_prompt.strip(), spec.seed,
            spec.width, spec.height, spec.fps]
    if spec.template in (Template.SLIDE_PRESENTER_PIP, Template.FULL_PRESENTER):
        base += [spec.presenter.sha256 if spec.presenter else None, audio_hash(spec)]
    return _h(*base)


def segment_hash(spec: SegmentRenderSpec) -> str:
    """Hash of the final composed segment (audio + visual + overlays)."""
    return _h("segment", RENDER_PIPELINE_VERSION, audio_hash(spec), visual_hash(spec),
              spec.on_screen_title, spec.on_screen_bullets,
              spec.focus_region.model_dump() if spec.focus_region else None,
              spec.brand.model_dump())


def stamp_hashes(spec: SegmentRenderSpec) -> SegmentRenderSpec:
    spec.lexicon = relevant_lexicon(spec.narration, spec.lexicon)
    spec.audio_hash = audio_hash(spec)
    spec.visual_hash = visual_hash(spec)
    spec.segment_hash = segment_hash(spec)
    return spec


# --------------------------------------------------------------------------- #
# Storage layout (tenant-scoped; caches are NEVER shared across tenants, since
# a cross-tenant hash hit would leak that another customer rendered the same
# content).
# --------------------------------------------------------------------------- #

def tenant_prefix(org_id: str) -> str:
    return f"tenants/{org_id}"


def key_asset(org_id: str, sha256: str, ext: str) -> str:
    return f"{tenant_prefix(org_id)}/assets/{sha256}.{ext.lstrip('.')}"


def key_segment(org_id: str, seg_hash: str) -> str:
    return f"{tenant_prefix(org_id)}/cache/segments/{seg_hash}.mp4"


def key_segment_srt(org_id: str, seg_hash: str) -> str:
    return f"{tenant_prefix(org_id)}/cache/segments/{seg_hash}.srt"


def key_audio(org_id: str, a_hash: str) -> str:
    return f"{tenant_prefix(org_id)}/cache/audio/{a_hash}.wav"


def key_clip(org_id: str, v_hash: str) -> str:
    return f"{tenant_prefix(org_id)}/cache/clips/{v_hash}.mp4"


def key_delivery(org_id: str, project_id: str, name: str) -> str:
    return f"{tenant_prefix(org_id)}/deliveries/{project_id}/{name}"
