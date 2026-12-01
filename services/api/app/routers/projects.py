from __future__ import annotations

import mimetypes
import os

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vf_contracts import quote
from vf_contracts.render import key_asset

from ..billing import project_quote
from ..db import get_db
from ..models import Asset, AssetKind, DirectionBrief, Organization, Project, ProjectStatus
from ..schemas import BriefIn, ProjectCreate, QuoteIn, UrlAssetIn
from ..storage import get_storage, sha256_bytes
from ..tenancy import current_org, get_project

router = APIRouter(tags=["projects"])

MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "200")) * 1024 * 1024
ALLOWED_MIME = {
    AssetKind.PDF: {"application/pdf"},
    AssetKind.DOCUMENT: {"text/plain", "text/markdown", "text/html"},
    AssetKind.PRODUCT_IMAGE: {"image/png", "image/jpeg", "image/webp"},
    AssetKind.SCREENSHOT: {"image/png", "image/jpeg", "image/webp"},
    AssetKind.PRESENTER_PHOTO: {"image/png", "image/jpeg"},
    AssetKind.LOGO: {"image/png"},
    AssetKind.BRAND_GUIDE: {"application/pdf", "image/png", "image/jpeg"},
    AssetKind.VOICE_SAMPLE: {"audio/wav", "audio/x-wav", "audio/mpeg"},
    AssetKind.SCREEN_RECORDING: {"video/mp4", "video/quicktime"},
}
LABEL_PREFIX = {AssetKind.PRODUCT_IMAGE: "IMG", AssetKind.SCREENSHOT: "IMG", AssetKind.BRAND_GUIDE: "BRAND",
                AssetKind.PRESENTER_PHOTO: "PRESENTER", AssetKind.LOGO: "LOGO",
                AssetKind.VOICE_SAMPLE: "VOICE", AssetKind.SCREEN_RECORDING: "REC"}


def _editable(p: Project) -> None:
    if p.status not in (ProjectStatus.DRAFT, ProjectStatus.STORYBOARD_READY, ProjectStatus.PREVIEW_READY,
                        ProjectStatus.FAILED):
        raise HTTPException(409, f"Project can't be edited while {p.status.value}")


def _next_label(db: Session, project: Project, kind: AssetKind) -> str:
    prefix = LABEL_PREFIX.get(kind, "D")
    n = db.scalar(select(func.count()).select_from(Asset).where(
        Asset.project_id == project.id, Asset.label.like(f"{prefix}%"))) or 0
    return f"{prefix}{n + 1}"


def project_out(p: Project) -> dict:
    return {
        "id": p.id, "name": p.name, "status": p.status.value, "storyboard_version": p.storyboard_version,
        "previews_used": p.previews_used, "quote_cents": p.quote_cents, "error": p.error,
        "warnings": p.director_warnings,
        "brief": None if not p.brief else {
            "audience": p.brief.audience, "tone": p.brief.tone, "languages": p.brief.languages,
            "target_minutes": p.brief.target_minutes, "visual_style": p.brief.visual_style,
            "creative_direction": p.brief.creative_direction},
        "assets": [{"id": a.id, "label": a.label, "kind": a.kind.value, "filename": a.filename,
                    "url": a.source_url} for a in p.assets],
    }


@router.post("/quote")
def public_quote(q: QuoteIn):
    """Unauthenticated price calculator for the landing page."""
    r = quote(q.target_minutes, q.languages, q.custom_voice, q.custom_avatar, q.rush)
    return r.model_dump(exclude={"est_cogs_cents", "est_gross_margin"})


@router.post("/projects")
def create_project(body: ProjectCreate, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    p = Project(org_id=org.id, name=body.name)
    db.add(p)
    db.commit()
    return project_out(p)


@router.get("/projects")
def list_projects(org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    rows = db.scalars(select(Project).where(Project.org_id == org.id).order_by(Project.created_at.desc())).all()
    return [{"id": p.id, "name": p.name, "status": p.status.value, "created_at": p.created_at} for p in rows]


@router.get("/projects/{project_id}")
def read_project(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    return project_out(get_project(db, org, project_id))


@router.put("/projects/{project_id}/brief")
def put_brief(project_id: str, body: BriefIn, org: Organization = Depends(current_org),
              db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    _editable(p)
    fields = dict(audience=body.audience, tone=body.tone, languages=body.languages,
                  target_minutes=body.target_minutes, visual_style=body.visual_style,
                  creative_direction=body.creative_direction,
                  brand={**body.brand.model_dump(), "rules": body.brand_rules},
                  voice={"engine": body.voice_engine, "voice_id": body.voice_id, "speed": body.voice_speed},
                  custom_voice=body.custom_voice, custom_avatar=body.custom_avatar, rush=body.rush)
    if p.brief:
        for k, v in fields.items():
            setattr(p.brief, k, v)
    else:
        p.brief = DirectionBrief(project_id=p.id, **fields)
    db.commit()
    q = project_quote(p)
    return {"quote": q.model_dump(exclude={"est_cogs_cents", "est_gross_margin"})}


@router.post("/projects/{project_id}/assets")
async def upload_asset(project_id: str, kind: AssetKind = Form(...), caption: str = Form(""),
                       file: UploadFile = File(...), org: Organization = Depends(current_org),
                       db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    _editable(p)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File too large")
    mime = file.content_type or mimetypes.guess_type(file.filename or "")[0] or ""
    if kind in ALLOWED_MIME and mime not in ALLOWED_MIME[kind]:
        raise HTTPException(415, f"{mime or 'unknown type'} is not accepted for {kind.value}")
    digest = sha256_bytes(data)
    ext = (mimetypes.guess_extension(mime) or ".bin").lstrip(".")
    key = key_asset(org.id, digest, ext)
    get_storage().put_bytes(org, key, data, mime)
    a = Asset(project_id=p.id, kind=kind, label=_next_label(db, p, kind), filename=file.filename or "",
              storage_key=key, sha256=digest, mime=mime, size_bytes=len(data), caption=caption)
    db.add(a)
    db.commit()
    return {"id": a.id, "label": a.label, "sha256": digest}


@router.post("/projects/{project_id}/assets/url")
def add_url(project_id: str, body: UrlAssetIn, org: Organization = Depends(current_org),
            db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    _editable(p)
    a = Asset(project_id=p.id, kind=AssetKind.URL, label=_next_label(db, p, AssetKind.URL),
              source_url=str(body.url))
    db.add(a)
    db.commit()
    return {"id": a.id, "label": a.label}
