"""LLM Director: raw docs + direction brief -> structured multi-module Storyboard.

Pipeline (all calls use Claude structured outputs, so every response is
schema-valid JSON that is then re-validated with pydantic):

  1. Outline   - one call over the whole corpus: modules, objectives, time budget.
  2. Modules   - one call per module, run concurrently: segment scripts,
                 template choice, image-to-video prompts, jargon.
  3. Lexicon   - one call: pronunciation (respelling + IPA) for all jargon,
                 merged with the organization's already-approved lexicon.
  4. Translate - per extra language, per module, concurrently.
  5. Repair    - deterministic validation: unknown asset IDs, presenter
                 templates without a presenter, ungrounded source refs,
                 duration drift. Fixed where safe, otherwise surfaced as warnings
                 in the storyboard for the client's review gate.

The corpus (images + text + brief) is the first, cache-controlled part of every
request, so calls 2-4 read it from the prompt cache instead of paying for the
full manual again on every module.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from typing import Optional, TypeVar

import anthropic
from pydantic import BaseModel, Field, ValidationError

from vf_contracts.storyboard import (
    WORDS_PER_MINUTE, LexiconEntry, ModulePlan, SegmentPlan, Storyboard, Template,
)

from . import prompts
from .ingest import Corpus

log = logging.getLogger("director")

MODEL = os.environ.get("DIRECTOR_MODEL", "claude-opus-5-5")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_CORPUS_TOKENS = 700_000      # leave headroom in the 1M window for images + output
CHARS_PER_TOKEN = 3.5            # rough; refuse loudly rather than silently truncate

T = TypeVar("T", bound=BaseModel)


# --------------------------------------------------------------------------- #
# Inputs / intermediate schemas
# --------------------------------------------------------------------------- #

class DirectionBrief(BaseModel):
    project_title: str
    audience: str = Field(examples=["warehouse operators", "cardiac surgeons", "B2B buyers"])
    tone: str = Field(examples=["authoritative & clinical", "energetic & commercial"])
    languages: list[str] = Field(default_factory=lambda: ["en"])
    target_minutes: int = 30
    visual_style: str = "clean, modern, bright studio lighting"
    creative_direction: str = ""
    presenter_available: bool = False
    voice_engine: str = "kokoro"
    brand_rules: str = ""

    @property
    def primary_language(self) -> str:
        return self.languages[0]


class OutlineModule(BaseModel):
    order: int
    title: str
    summary: str
    learning_objectives: list[str]
    target_seconds: int
    source_refs: list[str]


class Outline(BaseModel):
    project_title: str
    modules: list[OutlineModule]
    warnings: list[str]


class ModuleSegments(BaseModel):
    segments: list[SegmentPlan]
    warnings: list[str]


class LexiconResult(BaseModel):
    entries: list[LexiconEntry]


class TranslatedSegment(BaseModel):
    order: int
    narration: str
    on_screen_title: str
    on_screen_bullets: list[str]
    jargon: list[str]


class TranslatedModule(BaseModel):
    title: str
    summary: str
    learning_objectives: list[str]
    segments: list[TranslatedSegment]


class DirectorError(RuntimeError):
    pass


class DirectorRefusal(DirectorError):
    pass


class CorpusTooLarge(DirectorError):
    pass


# --------------------------------------------------------------------------- #
# LLM wrapper
# --------------------------------------------------------------------------- #

class ClaudeStructured:
    """Thin async wrapper: cached corpus prefix + structured output + fallbacks."""

    def __init__(self, client: anthropic.AsyncAnthropic | None = None, model: str = MODEL,
                 max_concurrency: int = 6) -> None:
        self.client = client or anthropic.AsyncAnthropic()
        self.model = model
        self.sem = asyncio.Semaphore(max_concurrency)
        self.usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}

    async def call(self, *, prefix: list[dict], task: str, schema: type[T],
                   effort: str = "medium", max_tokens: int = 64_000, retries: int = 1) -> T:
        content = [*prefix, {"type": "text", "text": task}]
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            async with self.sem:
                # Streaming: long corpora and large outputs would otherwise risk HTTP timeouts.
                async with self.client.beta.messages.stream(
                    model=self.model,
                    max_tokens=max_tokens,
                    system=prompts.SYSTEM,
                    messages=[{"role": "user", "content": content}],
                    thinking={"type": "adaptive"},
                    output_config={
                        "effort": effort,
                        "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)},
                    },
                    # On a safety-classifier decline, the API re-runs the request on a
                    # fallback model inside the same call instead of failing the job.
                    betas=[FALLBACK_BETA],
                    fallbacks="default",
                ) as stream:
                    msg = await stream.get_final_message()
            u = msg.usage
            self.usage["input"] += u.input_tokens or 0
            self.usage["output"] += u.output_tokens or 0
            self.usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
            self.usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0

            if msg.stop_reason == "refusal":
                cat = getattr(msg.stop_details, "category", None) if msg.stop_details else None
                raise DirectorRefusal(f"Model declined this content (category={cat}).")
            if msg.stop_reason == "max_tokens":
                last_err = DirectorError("Output hit max_tokens; module is too long for one call.")
                max_tokens = min(128_000, max_tokens * 2)
                continue
            text = next((b.text for b in msg.content if b.type == "text"), "")
            try:
                return schema.model_validate_json(text)
            except ValidationError as e:  # should be rare with structured outputs
                last_err = e
                log.warning("schema validation failed (attempt %s): %s", attempt + 1, e)
        raise DirectorError(f"Director call failed after {retries + 1} attempts: {last_err}")


# --------------------------------------------------------------------------- #
# Planner
# --------------------------------------------------------------------------- #

def _corpus_prefix(corpus: Corpus, brief: DirectionBrief) -> list[dict]:
    est_tokens = len(corpus.as_text()) / CHARS_PER_TOKEN
    if est_tokens > MAX_CORPUS_TOKENS:
        raise CorpusTooLarge(
            f"Source material is ~{int(est_tokens):,} tokens; limit is {MAX_CORPUS_TOKENS:,}. "
            "Split the project or remove redundant documents."
        )
    blocks: list[dict] = []
    for img in corpus.images:
        blocks.append({"type": "text", "text": f'<image asset_id="{img.asset_id}" name="{img.name}" '
                                               f'size="{img.width}x{img.height}">{img.caption}</image>'})
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": img.media_type,
                                                   "data": img.data_b64}})
    image_list = ", ".join(sorted(corpus.image_ids())) or "(none)"
    brief_text = (
        "<direction_brief>\n"
        f"Project: {brief.project_title}\n"
        f"Audience: {brief.audience}\n"
        f"Tone: {brief.tone}\n"
        f"Languages: {', '.join(brief.languages)} (write in {brief.primary_language})\n"
        f"Visual style: {brief.visual_style}\n"
        f"Presenter available: {'yes' if brief.presenter_available else 'no'}\n"
        f"Brand rules: {brief.brand_rules or '(none)'}\n"
        f"Creative direction from the client:\n{brief.creative_direction or '(none)'}\n"
        f"Available image asset_ids: {image_list}\n"
        "</direction_brief>"
    )
    blocks.append({"type": "text", "text": f"<sources>\n{corpus.as_text()}\n</sources>"})
    # Single cache breakpoint at the end of the shared prefix (images + sources + brief).
    blocks.append({"type": "text", "text": brief_text, "cache_control": {"type": "ephemeral"}})
    return blocks


def _module_count(minutes: int) -> tuple[int, int]:
    lo = max(1, round(minutes / 4))
    hi = max(lo, round(minutes / 3))
    return lo, hi


class DirectorPlanner:
    def __init__(self, llm: ClaudeStructured | None = None) -> None:
        self.llm = llm or ClaudeStructured()

    async def plan(self, corpus: Corpus, brief: DirectionBrief,
                   org_lexicon: Optional[list[LexiconEntry]] = None) -> dict[str, Storyboard]:
        """Return one Storyboard per language, keyed by language code."""
        prefix = _corpus_prefix(corpus, brief)
        total_s = brief.target_minutes * 60
        lo, hi = _module_count(brief.target_minutes)

        outline = await self.llm.call(
            prefix=prefix, schema=Outline, effort="high", max_tokens=32_000,
            task=prompts.OUTLINE_TASK.format(
                total_seconds=total_s, total_minutes=brief.target_minutes,
                language=brief.primary_language, min_modules=lo, max_modules=hi,
                audience=brief.audience),
        )
        outline.modules.sort(key=lambda m: m.order)
        _rescale_targets(outline, total_s)

        modules = await asyncio.gather(*[
            self._write_module(prefix, outline, i) for i in range(len(outline.modules))
        ])

        sb = Storyboard(
            project_title=outline.project_title or brief.project_title,
            language=brief.primary_language, audience=brief.audience,
            total_target_seconds=total_s, modules=[m for m, _ in modules],
            warnings=list(outline.warnings) + [w for _, ws in modules for w in ws],
        )
        repair_storyboard(sb, corpus, brief)
        sb.lexicon = await self._lexicon(prefix, sb, brief, org_lexicon or [])

        result = {brief.primary_language: sb}
        for lang in brief.languages[1:]:
            result[lang] = await self._translate(prefix, sb, brief, lang, org_lexicon or [])
        log.info("director usage: %s", self.llm.usage)
        return result

    async def _write_module(self, prefix, outline: Outline, i: int) -> tuple[ModulePlan, list[str]]:
        om = outline.modules[i]
        n_segments = max(1, round(om.target_seconds / 20))
        prev_tail = outline.modules[i - 1].summary if i > 0 else "(this is the first module)"
        next_title = outline.modules[i + 1].title if i + 1 < len(outline.modules) else "(last module)"
        res = await self.llm.call(
            prefix=prefix, schema=ModuleSegments, effort="medium",
            task=prompts.MODULE_TASK.format(
                order=om.order, title=om.title, summary=om.summary,
                objectives="; ".join(om.learning_objectives), source_refs=", ".join(om.source_refs),
                target_seconds=om.target_seconds,
                target_words=round(om.target_seconds / 60 * WORDS_PER_MINUTE),
                n_segments=n_segments, prev_tail=prev_tail, next_title=next_title),
        )
        module = ModulePlan(order=om.order, title=om.title, summary=om.summary,
                            learning_objectives=om.learning_objectives,
                            target_seconds=om.target_seconds,
                            segments=sorted(res.segments, key=lambda s: s.order))
        return module, [f"[M{om.order}] {w}" for w in res.warnings]

    async def _lexicon(self, prefix, sb: Storyboard, brief: DirectionBrief,
                       org_lexicon: list[LexiconEntry], language: str | None = None) -> list[LexiconEntry]:
        language = language or sb.language
        known = {e.term.lower(): e for e in org_lexicon if e.language == language}
        terms = sorted({t.strip() for m in sb.modules for s in m.segments for t in s.jargon if t.strip()},
                       key=str.lower)
        new_terms = [t for t in terms if t.lower() not in known]
        entries = [known[t.lower()] for t in terms if t.lower() in known]
        if new_terms:
            res = await self.llm.call(
                prefix=prefix, schema=LexiconResult, effort="low", max_tokens=32_000,
                task=prompts.LEXICON_TASK.format(
                    voice_engine=brief.voice_engine, language=language, audience=brief.audience,
                    terms="\n".join(f"- {t}" for t in new_terms)),
            )
            wanted = {t.lower() for t in new_terms}
            entries += [e for e in res.entries if e.term.lower() in wanted]
        return sorted(entries, key=lambda e: e.term.lower())

    async def _translate(self, prefix, sb: Storyboard, brief: DirectionBrief, lang: str,
                         org_lexicon: list[LexiconEntry]) -> Storyboard:
        async def one(m: ModulePlan) -> ModulePlan:
            payload = {"title": m.title, "summary": m.summary, "learning_objectives": m.learning_objectives,
                       "segments": [{"order": s.order, "narration": s.narration,
                                     "on_screen_title": s.on_screen_title,
                                     "on_screen_bullets": s.on_screen_bullets} for s in m.segments]}
            res = await self.llm.call(
                prefix=prefix, schema=TranslatedModule, effort="low",
                task=prompts.TRANSLATE_TASK.format(
                    source_lang=sb.language, target_lang=lang, audience=brief.audience,
                    tone=brief.tone, segments_json=json.dumps(payload, ensure_ascii=False)),
            )
            by_order = {t.order: t for t in res.segments}
            segs = []
            for s in m.segments:
                t = by_order.get(s.order)
                if t is None:
                    raise DirectorError(f"Translation to {lang} dropped M{m.order} S{s.order}")
                # Visual plan (template, asset, motion prompt, seed) is shared across
                # languages, so diffusion clips are rendered once and reused.
                segs.append(s.model_copy(update={
                    "narration": t.narration, "on_screen_title": t.on_screen_title,
                    "on_screen_bullets": t.on_screen_bullets, "jargon": t.jargon}))
            return m.model_copy(update={"title": res.title, "summary": res.summary,
                                        "learning_objectives": res.learning_objectives,
                                        "segments": segs})

        modules = await asyncio.gather(*[one(m) for m in sb.modules])
        out = sb.model_copy(update={"language": lang, "modules": list(modules), "lexicon": [],
                                    "warnings": list(sb.warnings)})
        out.lexicon = await self._lexicon(prefix, out, brief, org_lexicon, language=lang)
        return out


# --------------------------------------------------------------------------- #
# Deterministic repair / validation
# --------------------------------------------------------------------------- #

ASSET_TEMPLATES = {Template.AI_SHOWCASE, Template.DIAGRAM_CALLOUT, Template.KEN_BURNS}


def _rescale_targets(outline: Outline, total_s: int) -> None:
    s = sum(m.target_seconds for m in outline.modules) or 1
    if abs(s - total_s) / total_s > 0.03:
        for m in outline.modules:
            m.target_seconds = max(20, round(m.target_seconds * total_s / s))


def repair_storyboard(sb: Storyboard, corpus: Corpus, brief: DirectionBrief) -> Storyboard:
    images = corpus.image_ids()
    chunks = corpus.chunk_ids()
    for mi, m in enumerate(sb.modules, start=1):
        m.order = mi
        for si, s in enumerate(m.segments, start=1):
            s.order = si
            tag = f"M{mi}S{si}"
            if s.asset_id and s.asset_id not in images:
                sb.warnings.append(f"{tag}: unknown asset '{s.asset_id}' removed")
                s.asset_id = None
            if s.template in ASSET_TEMPLATES and not s.asset_id:
                s.template = Template.SLIDE_PRESENTER_PIP
                s.motion_prompt = ""
                s.focus_region = None
            if s.template == Template.FULL_PRESENTER and not brief.presenter_available:
                s.template = Template.SLIDE_PRESENTER_PIP  # renders as slide-only without presenter
            if s.template != Template.AI_SHOWCASE:
                s.motion_prompt, s.negative_prompt = "", ""
            if s.focus_region:
                f = s.focus_region
                f.x, f.y = min(max(f.x, 0.0), 0.95), min(max(f.y, 0.0), 0.95)
                f.w, f.h = min(max(f.w, 0.05), 1 - f.x), min(max(f.h, 0.05), 1 - f.y)
            s.on_screen_bullets = s.on_screen_bullets[:4]
            bad = [r for r in s.source_refs if r not in chunks]
            if bad:
                s.source_refs = [r for r in s.source_refs if r in chunks]
            if not s.source_refs and chunks:
                sb.warnings.append(f"{tag}: no valid source citation — review for unsupported claims")
            if s.est_seconds > 45:
                sb.warnings.append(f"{tag}: ~{s.est_seconds:.0f}s narration; consider splitting")
        drift = (m.est_seconds - m.target_seconds) / max(m.target_seconds, 1)
        if abs(drift) > 0.15:
            sb.warnings.append(
                f"M{mi}: estimated {m.est_seconds:.0f}s vs target {m.target_seconds}s ({drift:+.0%})")
    total_drift = (sb.est_seconds - sb.total_target_seconds) / max(sb.total_target_seconds, 1)
    if abs(total_drift) > 0.10:
        sb.warnings.append(
            f"Total runtime estimate {sb.est_seconds / 60:.1f} min vs purchased "
            f"{sb.total_target_seconds / 60:.0f} min ({total_drift:+.0%}).")
    return sb


def storyboard_markdown(sb: Storyboard) -> str:
    """Human-readable storyboard for concierge review or email."""
    out = [f"# {sb.project_title} ({sb.language})",
           f"Audience: {sb.audience} · Estimated {sb.est_seconds / 60:.1f} min · "
           f"{len(sb.modules)} modules · {sb.segment_count()} segments", ""]
    if sb.warnings:
        out += ["## Review warnings", *[f"- {w}" for w in sb.warnings], ""]
    for m in sb.modules:
        out += [f"## Module {m.order}: {m.title}  (~{m.est_seconds:.0f}s / target {m.target_seconds}s)",
                f"_{m.summary}_", ""]
        for s in m.segments:
            asset = f" · asset {s.asset_id}" if s.asset_id else ""
            out.append(f"**{m.order}.{s.order}** `{s.template.value}`{asset} · ~{s.est_seconds:.0f}s")
            if s.on_screen_title:
                out.append(f"> **{s.on_screen_title}** " + " · ".join(s.on_screen_bullets))
            out.append(s.narration)
            if s.motion_prompt:
                out.append(f"_motion:_ {s.motion_prompt}")
            out.append("")
    if sb.lexicon:
        out += ["## Pronunciation lexicon", "| Term | Say it | IPA | Note |", "|---|---|---|---|"]
        out += [f"| {e.term} | {e.respelling} | /{e.ipa}/ | {e.note} |" for e in sb.lexicon]
    return "\n".join(out)


def plan_sync(corpus: Corpus, brief: DirectionBrief, **kw) -> dict[str, Storyboard]:
    return asyncio.run(DirectorPlanner(**kw).plan(corpus, brief))


def estimated_segments(minutes: int) -> int:
    return math.ceil(minutes * 60 / 20)
