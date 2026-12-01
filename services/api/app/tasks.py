"""Background tasks (Celery). CPU-only: GPU work goes to the burst provider."""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from celery import Celery
from sqlalchemy import select

from .config import settings
from .db import SessionLocal
from .models import (AssetKind, BatchKind, BatchStatus, Invoice, Project, ProjectStatus,
                     PronunciationRule, RenderBatch)

log = logging.getLogger("tasks")

celery_app = Celery("videofactory", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_always_eager=settings.celery_eager, task_eager_propagates=True,
    task_acks_late=True, worker_prefetch_multiplier=1, task_serializer="json",
    beat_schedule={"reap-stale-batches": {"task": "app.tasks.reap_stale_batches", "schedule": 300.0}},
)


# --------------------------------------------------------------------------- #
# Director
# --------------------------------------------------------------------------- #

def _corpus_for(project: Project):
    from director.ingest import Corpus, image_source, pdf_chunks, text_chunks, url_chunks

    from .storage import get_storage
    storage, org, corpus = get_storage(), project.org, Corpus()
    for a in sorted(project.assets, key=lambda a: a.label):
        if a.kind in (AssetKind.PRODUCT_IMAGE, AssetKind.SCREENSHOT, AssetKind.BRAND_GUIDE) \
                and a.mime.startswith("image/"):
            corpus.images.append(image_source(storage.get_bytes(org, a.storage_key), a.label, a.filename,
                                              a.caption))
        elif a.kind == AssetKind.PDF:
            corpus.chunks += pdf_chunks(storage.get_bytes(org, a.storage_key), a.label, a.filename)
        elif a.kind == AssetKind.DOCUMENT:
            corpus.chunks += text_chunks(storage.get_bytes(org, a.storage_key).decode("utf-8", "ignore"),
                                         a.label, a.filename)
        elif a.kind == AssetKind.URL and a.source_url:
            corpus.chunks += url_chunks(a.source_url, a.label)
    return corpus


def _planner():
    from director.planner import DirectorPlanner
    return DirectorPlanner()


@celery_app.task(name="app.tasks.run_director")
def run_director(project_id: str) -> None:
    from director.planner import DirectionBrief as DirectorBrief

    from vf_contracts import LexiconEntry

    from .storyboard_io import save_storyboards
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        b = project.brief
        try:
            brief = DirectorBrief(
                project_title=project.name, audience=b.audience, tone=b.tone, languages=b.languages,
                target_minutes=b.target_minutes, visual_style=b.visual_style,
                creative_direction=b.creative_direction,
                presenter_available=any(a.kind == AssetKind.PRESENTER_PHOTO for a in project.assets),
                voice_engine=b.voice.get("engine", "kokoro"),
                brand_rules=str(b.brand.get("rules", "")))
            org_lex = [LexiconEntry(term=r.term, respelling=r.respelling, ipa=r.ipa, language=r.language,
                                    note=r.note)
                       for r in db.scalars(select(PronunciationRule).where(
                           PronunciationRule.org_id == project.org_id, PronunciationRule.project_id.is_(None),
                           PronunciationRule.approved.is_(True))).all()]
            planner = _planner()
            boards = asyncio.run(planner.plan(_corpus_for(project), brief, org_lexicon=org_lex))
            save_storyboards(db, project, boards)
            project.director_usage = dict(getattr(planner.llm, "usage", {}) or {})
            project.error = None
            project.transition(ProjectStatus.STORYBOARD_READY)
        except Exception as e:
            log.exception("director failed for %s", project_id)
            project.error = f"Director failed: {e}"[:2000]
            project.transition(ProjectStatus.FAILED)
        db.commit()


# --------------------------------------------------------------------------- #
# Render dispatch
# --------------------------------------------------------------------------- #

@celery_app.task(name="app.tasks.dispatch_project")
def dispatch_project(project_id: str, kind: str, invoice_id: str | None = None) -> str:
    from .dispatch import create_batch, select_preview_segments, submit_batch
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        bk = BatchKind(kind)
        segments = select_preview_segments(project, settings.preview_segments) if bk == BatchKind.PREVIEW else None
        batch, specs = create_batch(db, project, bk, segments)
        if invoice_id:
            inv = db.get(Invoice, invoice_id)
            inv.render_batch_id = batch.id
        if bk != BatchKind.PREVIEW and specs:
            project.transition(ProjectStatus.RENDERING)
        db.commit()
        submit_batch(db, project, batch, specs)
        return batch.id


@celery_app.task(name="app.tasks.reap_stale_batches")
def reap_stale_batches() -> int:
    """Safety net: batches with no progress are checked against the provider and
    cancelled if stuck, so a hung worker can't burn GPU hours silently."""
    from .dispatch import finish_batch
    from .gpu import get_provider
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=settings.batch_stall_minutes)
    n = 0
    with SessionLocal() as db:
        stale = db.scalars(select(RenderBatch).where(RenderBatch.status == BatchStatus.RUNNING,
                                                     RenderBatch.last_progress_at < cutoff)).all()
        provider = get_provider()
        for batch in stale:
            region = db.get(Project, batch.project_id).org.data_region
            states = [provider.status(j, region) for j in batch.provider_job_ids]
            if any(s in ("queued", "running") for s in states):
                for j, s in zip(batch.provider_job_ids, states):
                    if s in ("queued", "running"):
                        provider.cancel(j, region)
            batch.error = f"stalled; provider states={states}"
            # Anything that never reported is marked failed so the project can be retried.
            from vf_contracts import SegmentResult
            from .dispatch import apply_segment_result
            for h in batch.segment_hashes:
                apply_segment_result(db, batch, SegmentResult(segment_hash=h, status="failed",
                                                              error="worker stalled"))
            db.commit()
            finish_batch(db, batch)
            n += 1
    return n


# --------------------------------------------------------------------------- #
# Assembly (CPU)
# --------------------------------------------------------------------------- #

def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "module"


@celery_app.task(name="app.tasks.assemble_project")
def assemble_project(project_id: str) -> None:
    from vf_contracts.render import key_delivery, key_segment, key_segment_srt
    from worker.pipeline import AssemblyInput, assemble_module, build_delivery_zip

    from .storage import get_storage
    storage = get_storage()
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        org = project.org
        try:
            manifests = {}
            with tempfile.TemporaryDirectory(prefix="vf_asm_") as tmp:
                for lang in project.brief.languages:
                    out = Path(tmp) / lang
                    assembled = []
                    for m in [m for m in project.modules if m.language == lang]:
                        stem = f"{m.order:02d}-{_slug(m.title)}"
                        inputs = [AssemblyInput(
                            title=s.on_screen_title or m.title,
                            mp4_url=storage.presign_get(org, key_segment(org.id, s.segment_hash)),
                            srt_url=storage.presign_get(org, key_segment_srt(org.id, s.segment_hash)))
                            for s in m.segments]
                        am = assemble_module(inputs, out, f"Module {m.order}: {m.title}", stem)
                        m.output_key = key_delivery(org.id, project.id, f"{lang}/{am.path.name}")
                        m.duration_s = am.duration
                        storage.put_file(org, m.output_key, am.path, "video/mp4")
                        storage.put_file(org, key_delivery(org.id, project.id, f"{lang}/{am.srt_path.name}"),
                                         am.srt_path, "application/x-subrip")
                        assembled.append((m.order, m.title, am))
                    zpath = Path(tmp) / f"{lang}.zip"
                    manifests[lang] = build_delivery_zip(assembled, zpath, project.name, lang)
                    for _, _, am in assembled:   # keep scratch small for multi-hour projects
                        am.path.unlink(missing_ok=True)
                    storage.put_file(org, key_delivery(org.id, project.id, f"{_slug(project.name)}-{lang}.zip"),
                                     zpath, "application/zip")
            project.delivery_manifest = manifests
            project.delivery_key = key_delivery(org.id, project.id, "")
            project.transition(ProjectStatus.DELIVERED)
            project.error = None
        except Exception as e:
            log.exception("assembly failed for %s", project_id)
            project.error = f"Assembly failed: {e}"[:2000]
            project.transition(ProjectStatus.FAILED)
        db.commit()
    # TODO: send "your videos are ready" email (Postmark/Resend) with the portal link.

