from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from vf_contracts import LexiconRule, Template, VoiceSpec
from vf_contracts.render import tenant_prefix

from ..db import get_db
from ..models import Module, Organization, ProjectStatus, PronunciationRule, Segment
from ..schemas import LexiconCreate, LexiconEdit, SegmentEdit
from ..storage import get_storage
from ..storyboard_io import load_storyboard
from ..tenancy import current_org, get_project

router = APIRouter(tags=["storyboard"])

EDITABLE = {ProjectStatus.STORYBOARD_READY, ProjectStatus.PREVIEW_READY, ProjectStatus.DELIVERED,
            ProjectStatus.FAILED}


@router.post("/projects/{project_id}/direct")
def run_director(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    if not p.brief:
        raise HTTPException(409, "Add a direction brief first")
    if not p.assets:
        raise HTTPException(409, "Upload at least one document, URL or image first")
    p.transition(ProjectStatus.DIRECTING)
    db.commit()
    from ..tasks import run_director as task
    task.delay(p.id)
    return {"status": "directing"}


@router.get("/projects/{project_id}/storyboard")
def get_storyboard(project_id: str, language: str | None = None, org: Organization = Depends(current_org),
                   db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    lang = language or (p.brief.languages[0] if p.brief else "en")
    sb = load_storyboard(p, lang)
    ids = {(m.order, s.order): s.id for m in p.modules if m.language == lang for s in m.segments}
    data = sb.model_dump(mode="json")
    for m in data["modules"]:
        for s in m["segments"]:
            s["id"] = ids[(m["order"], s["order"])]
    data["est_seconds"] = sb.est_seconds
    data["storyboard_version"] = p.storyboard_version
    return data


@router.patch("/projects/{project_id}/segments/{segment_id}")
def edit_segment(project_id: str, segment_id: str, body: SegmentEdit, org: Organization = Depends(current_org),
                 db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    if p.status not in EDITABLE:
        raise HTTPException(409, f"Storyboard is locked while {p.status.value}")
    seg = db.scalar(select(Segment).join(Module).where(Segment.id == segment_id, Module.project_id == p.id))
    if not seg:
        raise HTTPException(404, "Segment not found")
    changes = body.model_dump(exclude_unset=True)
    labels = {a.label for a in p.assets}
    if "asset_label" in changes and changes["asset_label"] not in labels | {None}:
        raise HTTPException(422, "Unknown asset label")
    tpl = changes.get("template", seg.template)
    if Template(tpl) in (Template.AI_SHOWCASE, Template.DIAGRAM_CALLOUT, Template.KEN_BURNS) \
            and not changes.get("asset_label", seg.asset_label):
        raise HTTPException(422, f"{Template(tpl).value} needs an image asset")
    for k, v in changes.items():
        if k == "template":
            v = Template(v).value
        if k == "focus_region" and v is not None:
            v = dict(v)
        setattr(seg, k, v)
    seg.edited_by_client = True
    p.storyboard_version += 1
    if "narration" in changes and seg.module.language == p.brief.languages[0] and len(p.brief.languages) > 1:
        note = f"M{seg.module.order}S{seg.order} edited in {seg.module.language}; review other languages"
        if note not in p.director_warnings:
            p.director_warnings = [*p.director_warnings, note]
    db.commit()
    return {"id": seg.id, "storyboard_version": p.storyboard_version}


# --------------------------------------------------------------------------- #
# Pronunciation lexicon (1-click sign-off before any GPU spend)
# --------------------------------------------------------------------------- #

def _rule_out(r: PronunciationRule) -> dict:
    return {"id": r.id, "term": r.term, "language": r.language, "respelling": r.respelling, "ipa": r.ipa,
            "note": r.note, "approved": r.approved, "org_wide": r.project_id is None, "source": r.source}


@router.get("/projects/{project_id}/lexicon")
def list_lexicon(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    rows = db.scalars(select(PronunciationRule).where(
        PronunciationRule.org_id == org.id,
        (PronunciationRule.project_id == p.id) | (PronunciationRule.project_id.is_(None)))
        .order_by(PronunciationRule.language, PronunciationRule.term)).all()
    return [_rule_out(r) for r in rows]


def _get_rule(db: Session, org: Organization, project_id: str, rule_id: str) -> PronunciationRule:
    r = db.scalar(select(PronunciationRule).where(PronunciationRule.id == rule_id,
                                                  PronunciationRule.org_id == org.id))
    if not r or (r.project_id not in (None, project_id)):
        raise HTTPException(404, "Rule not found")
    return r


@router.post("/projects/{project_id}/lexicon")
def add_rule(project_id: str, body: LexiconCreate, org: Organization = Depends(current_org),
             db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    r = PronunciationRule(org_id=org.id, project_id=None if body.org_wide else p.id, language=body.language,
                          term=body.term, respelling=body.respelling, ipa=body.ipa, source="client",
                          approved=True)
    db.add(r)
    db.commit()
    return _rule_out(r)


@router.patch("/projects/{project_id}/lexicon/{rule_id}")
def edit_rule(project_id: str, rule_id: str, body: LexiconEdit, org: Organization = Depends(current_org),
              db: Session = Depends(get_db)):
    get_project(db, org, project_id)
    r = _get_rule(db, org, project_id, rule_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(r, k, v)
    if body.respelling is not None or body.ipa is not None:
        r.source = "client"
    db.commit()
    return _rule_out(r)


@router.post("/projects/{project_id}/lexicon/approve-all")
def approve_all(project_id: str, promote_to_org: bool = True, org: Organization = Depends(current_org),
                db: Session = Depends(get_db)):
    """1-click sign-off. Approved terms are promoted to the org lexicon so the
    client never has to approve the same pronunciation twice."""
    p = get_project(db, org, project_id)
    rows = db.scalars(select(PronunciationRule).where(PronunciationRule.project_id == p.id)).all()
    for r in rows:
        r.approved = True
    if promote_to_org:
        existing = {(r.language, r.term.lower()) for r in db.scalars(select(PronunciationRule).where(
            PronunciationRule.org_id == org.id, PronunciationRule.project_id.is_(None))).all()}
        for r in rows:
            if (r.language, r.term.lower()) not in existing:
                db.add(PronunciationRule(org_id=org.id, project_id=None, language=r.language, term=r.term,
                                         respelling=r.respelling, ipa=r.ipa, note=r.note, source=r.source,
                                         approved=True))
    db.commit()
    return {"approved": len(rows)}


@router.post("/projects/{project_id}/lexicon/{rule_id}/preview")
async def preview_pronunciation(project_id: str, rule_id: str, org: Organization = Depends(current_org),
                                db: Session = Depends(get_db)):
    """~5-10 s TTS clip of the term in context. Kokoro-82M runs on CPU, so this
    needs no GPU and is free to offer before payment."""
    from worker.engines.tts import synthesize

    p = get_project(db, org, project_id)
    r = _get_rule(db, org, project_id, rule_id)
    voice = VoiceSpec(**{**p.brief.voice, "language": r.language})
    if voice.engine == "f5_tts":
        voice = voice.model_copy(update={"engine": "kokoro"})  # previews use the stock voice
    text = f"{r.term}. Here is {r.term} in a sentence: this module explains {r.term} step by step."
    rule = LexiconRule(term=r.term, ipa=r.ipa, respelling=r.respelling)
    digest = hashlib.sha256(f"{text}|{voice.model_dump_json()}|{r.ipa}|{r.respelling}".encode()).hexdigest()
    key = f"{tenant_prefix(org.id)}/previews/lexicon/{digest}.wav"
    storage = get_storage()
    if key not in storage.existing_keys(org, f"{tenant_prefix(org.id)}/previews/lexicon/"):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "p.wav"
            await run_in_threadpool(synthesize, text, voice, [rule], out)
            storage.put_file(org, key, out, "audio/wav")
    return {"audio_url": storage.presign_get(org, key)}
