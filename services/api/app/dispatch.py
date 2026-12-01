"""Render dispatch: DB segments -> hashed specs -> cache resolution -> GPU jobs.

Cache resolution happens *here*, before any GPU is provisioned:
  * final segment already in the tenant cache -> segment marked CACHED, not sent
  * narration/clip cached -> worker gets a GET URL instead of re-generating
If nothing is left to render (e.g. a re-render where only a caption style
changed back), no GPU spins up at all.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from vf_contracts import (AssetRef, BrandSpec, FocusRegion, LexiconRule, RenderJob, RenderJobResult,
                          SegmentRenderSpec, SegmentResult, Template, VoiceSpec, stamp_hashes)
from vf_contracts.pricing import GPU_USD_PER_SECOND
from vf_contracts.render import (key_audio, key_clip, key_segment, key_segment_srt, tenant_prefix)

from .config import settings
from .db import SessionLocal
from .gpu import get_provider
from .models import (Asset, AssetKind, BatchKind, BatchStatus, Module, Project, ProjectStatus,
                     PronunciationRule, RenderBatch, Segment, SegmentStatus)
from .storage import get_storage

log = logging.getLogger("dispatch")

CLIP_TEMPLATES = {Template.AI_SHOWCASE, Template.FULL_PRESENTER, Template.SLIDE_PRESENTER_PIP}


def visual_seed(project_id: str, module_order: int, segment_order: int) -> int:
    """Stable per visual slot and language-independent, so every language
    version reuses the same diffusion clip."""
    h = hashlib.sha256(f"{project_id}:{module_order}:{segment_order}".encode()).digest()
    return int.from_bytes(h[:4], "big") & 0x7FFFFFFF


def lexicon_for(db: Session, project: Project, language: str) -> list[LexiconRule]:
    """Org-level rules apply once approved. Project-level rules apply even while
    pending, so the preview lets the client *hear* the proposed pronunciations;
    the checkout gate guarantees they're all approved before a paid render, and
    approving them unchanged keeps the preview segments' cache hashes valid."""
    rows = db.scalars(select(PronunciationRule).where(
        PronunciationRule.org_id == project.org_id, PronunciationRule.language == language,
        (PronunciationRule.project_id == project.id)
        | (PronunciationRule.project_id.is_(None) & PronunciationRule.approved.is_(True)))).all()
    # Project-level rules override org-level ones for the same term.
    by_term: dict[str, PronunciationRule] = {}
    for r in sorted(rows, key=lambda r: r.project_id is not None):
        by_term[r.term.lower()] = r
    return [LexiconRule(term=r.term, ipa=r.ipa, respelling=r.respelling) for r in by_term.values()]


def build_specs(db: Session, project: Project, segments: list[Segment]) -> list[SegmentRenderSpec]:
    org, brief, storage = project.org, project.brief, get_storage()
    assets = {a.label: a for a in project.assets}
    presenter = next((a for a in project.assets if a.kind == AssetKind.PRESENTER_PHOTO), None)
    logo = next((a for a in project.assets if a.kind == AssetKind.LOGO), None)
    brand = BrandSpec(**{**brief.brand, "logo_sha256": logo.sha256 if logo else None})
    lex_cache: dict[str, list[LexiconRule]] = {}

    def ref(a: Asset | None) -> AssetRef | None:
        if not a or not a.storage_key:
            return None
        return AssetRef(asset_id=a.label, sha256=a.sha256 or "", url=storage.presign_get(org, a.storage_key))

    specs = []
    for seg in segments:
        mod = seg.module
        if mod.language not in lex_cache:
            lex_cache[mod.language] = lexicon_for(db, project, mod.language)
        tpl = Template(seg.template)
        spec = SegmentRenderSpec(
            project_id=project.id, module_order=mod.order, segment_order=seg.order, template=tpl,
            narration=seg.narration, on_screen_title=seg.on_screen_title,
            on_screen_bullets=seg.on_screen_bullets, motion_prompt=seg.motion_prompt,
            negative_prompt=seg.negative_prompt,
            focus_region=FocusRegion(**seg.focus_region) if seg.focus_region else None,
            seed=seg.seed, voice=VoiceSpec(**{**brief.voice, "language": mod.language}), brand=brand,
            lexicon=lex_cache[mod.language], asset=ref(assets.get(seg.asset_label or "")),
            presenter=ref(presenter) if tpl in (Template.SLIDE_PRESENTER_PIP, Template.FULL_PRESENTER) else None,
        )
        stamp_hashes(spec)
        seg.audio_hash, seg.visual_hash, seg.segment_hash = spec.audio_hash, spec.visual_hash, spec.segment_hash
        specs.append(spec)
    return specs


def select_preview_segments(project: Project, n: int) -> list[Segment]:
    """Show the client the risky stuff: first AI showcase + first presenter/slide segment."""
    primary = project.brief.languages[0]
    segs = [s for m in project.modules if m.language == primary for s in m.segments]
    picks: list[Segment] = []
    for want in (Template.AI_SHOWCASE.value, Template.SLIDE_PRESENTER_PIP.value, Template.FULL_PRESENTER.value):
        s = next((s for s in segs if s.template == want and s not in picks), None)
        if s and len(picks) < n:
            picks.append(s)
    for s in segs:
        if len(picks) >= n:
            break
        if s not in picks:
            picks.append(s)
    return picks


def create_batch(db: Session, project: Project, kind: BatchKind,
                 segments: list[Segment] | None = None) -> tuple[RenderBatch, list[SegmentRenderSpec]]:
    if segments is None:
        segments = [s for m in project.modules for s in m.segments]
    org, storage = project.org, get_storage()
    specs = build_specs(db, project, segments)
    existing = storage.existing_keys(org, f"{tenant_prefix(org.id)}/cache/")

    pending: dict[str, SegmentRenderSpec] = {}
    cached = 0
    for seg, spec in zip(segments, specs):
        h = spec.segment_hash
        if key_segment(org.id, h) in existing and key_segment_srt(org.id, h) in existing:
            seg.status, cached = SegmentStatus.CACHED, cached + 1
            continue
        seg.status = SegmentStatus.QUEUED
        if h in pending:      # identical segment appears twice -> render once
            continue
        spec.output_put_url = storage.presign_put(org, key_segment(org.id, h), "video/mp4")
        spec.srt_put_url = storage.presign_put(org, key_segment_srt(org.id, h), "application/x-subrip")
        ak = key_audio(org.id, spec.audio_hash)
        if ak in existing:
            spec.audio_get_url = storage.presign_get(org, ak)
        else:
            spec.audio_put_url = storage.presign_put(org, ak, "audio/wav")
        if spec.template in CLIP_TEMPLATES:
            ck = key_clip(org.id, spec.visual_hash)
            if ck in existing:
                spec.clip_get_url = storage.presign_get(org, ck)
            else:
                spec.clip_put_url = storage.presign_put(org, ck, "video/mp4")
        pending[h] = spec

    batch = RenderBatch(project_id=project.id, kind=kind, segments_total=len(segments),
                        segments_cached=cached, segment_hashes=list(pending), results={})
    db.add(batch)
    db.flush()
    return batch, list(pending.values())


def submit_batch(db: Session, project: Project, batch: RenderBatch, specs: list[SegmentRenderSpec]) -> None:
    if not specs:
        batch.status = BatchStatus.SUCCEEDED
        batch.finished_at = datetime.now(timezone.utc)
        db.commit()
        on_batch_finished(db, batch)
        return
    provider = get_provider()
    batch.provider, batch.status = provider.name, BatchStatus.RUNNING
    batch.last_progress_at = datetime.now(timezone.utc)
    db.commit()
    callback = f"{settings.public_api_url}/internal/render-callback"
    n_shards = -(-len(specs) // max(1, settings.segments_per_gpu_job))   # ceil
    # Round-robin after sorting expensive diffusion segments first, so every
    # shard gets a similar share of GPU-heavy work and they finish together.
    specs = sorted(specs, key=lambda s: s.template != Template.AI_SHOWCASE)
    shards = [specs[i::n_shards] for i in range(n_shards)]
    job_ids = []
    for shard in shards:
        job = RenderJob(batch_id=batch.id, org_id=project.org_id, kind=batch.kind.value,
                        callback_url=callback, segments=shard)
        job_ids.append(provider.submit(job, project.org.data_region))
        batch = db.get(RenderBatch, batch.id)  # inline providers may have updated it
        db.refresh(batch)
    batch.provider_job_ids = job_ids
    db.commit()


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #

def apply_segment_result(db: Session, batch: RenderBatch, r: SegmentResult) -> None:
    if r.segment_hash not in batch.segment_hashes or r.segment_hash in batch.results:
        return  # unknown or duplicate delivery
    batch.results = {**batch.results, r.segment_hash: r.model_dump()}
    batch.segments_rendered = sum(1 for x in batch.results.values() if x["status"] == "rendered")
    batch.segments_failed = sum(1 for x in batch.results.values() if x["status"] == "failed")
    batch.gpu_seconds = round(sum(x["gpu_seconds"] for x in batch.results.values()), 2)
    batch.cost_cents = int(round(batch.gpu_seconds * GPU_USD_PER_SECOND * 100))
    batch.last_progress_at = datetime.now(timezone.utc)
    segs = db.scalars(select(Segment).join(Module).where(
        Module.project_id == batch.project_id, Segment.segment_hash == r.segment_hash)).all()
    for s in segs:
        s.status = SegmentStatus.RENDERED if r.status == "rendered" else SegmentStatus.FAILED
        s.duration_s = r.duration_s or s.duration_s
        s.error = r.error or None


def apply_job_result(db: Session, result: RenderJobResult) -> None:
    batch = db.get(RenderBatch, result.batch_id)
    if not batch:
        return
    for r in result.results:
        apply_segment_result(db, batch, r)
    db.commit()
    if batch.done and batch.status == BatchStatus.RUNNING:
        finish_batch(db, batch)


def apply_job_result_in_new_session(result: RenderJobResult) -> None:
    with SessionLocal() as db:
        apply_job_result(db, result)


def finish_batch(db: Session, batch: RenderBatch) -> None:
    if batch.segments_failed == 0:
        batch.status = BatchStatus.SUCCEEDED
    elif batch.segments_rendered:
        batch.status = BatchStatus.PARTIAL
    else:
        batch.status = BatchStatus.FAILED
    batch.finished_at = datetime.now(timezone.utc)
    db.commit()
    on_batch_finished(db, batch)


def on_batch_finished(db: Session, batch: RenderBatch) -> None:
    project = db.get(Project, batch.project_id)
    if batch.kind == BatchKind.PREVIEW:
        project.transition(ProjectStatus.PREVIEW_READY if batch.status == BatchStatus.SUCCEEDED
                           else ProjectStatus.STORYBOARD_READY)
        if batch.status != BatchStatus.SUCCEEDED:
            project.error = "Preview render failed; please retry."
        db.commit()
        return
    if batch.status == BatchStatus.SUCCEEDED:
        project.transition(ProjectStatus.ASSEMBLING)
        db.commit()
        from .tasks import assemble_project
        assemble_project.delay(project.id)
    else:
        # Failed segments are simply re-sent by the next dispatch; everything that
        # succeeded is already cached, so a retry only costs the failures.
        project.transition(ProjectStatus.FAILED)
        project.error = f"{batch.segments_failed} segment(s) failed to render; retry will only re-render those."
        db.commit()
