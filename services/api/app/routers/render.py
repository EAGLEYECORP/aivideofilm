from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from vf_contracts.render import key_delivery, key_segment

from ..billing import checkout_blockers, create_checkout, create_portal_subscription_checkout, project_quote
from ..config import settings
from ..db import get_db
from ..models import BatchKind, Organization, ProjectStatus, RenderBatch
from ..storage import get_storage
from ..tenancy import current_org, get_project

router = APIRouter(tags=["render"])


@router.post("/projects/{project_id}/preview")
def render_preview(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    """Capped ~30 s sample render: the approval gate before payment."""
    p = get_project(db, org, project_id)
    if p.status not in (ProjectStatus.STORYBOARD_READY, ProjectStatus.PREVIEW_READY):
        raise HTTPException(409, f"Can't preview while {p.status.value}")
    if p.previews_used >= settings.max_previews_before_payment:
        raise HTTPException(429, "Preview limit reached; approve and pay to render the full project")
    p.previews_used += 1
    p.transition(ProjectStatus.PREVIEW_RENDERING)
    p.error = None
    db.commit()
    from ..tasks import dispatch_project
    dispatch_project.delay(p.id, BatchKind.PREVIEW.value)
    return {"status": "preview_rendering", "previews_left": settings.max_previews_before_payment - p.previews_used}


@router.get("/projects/{project_id}/preview")
def get_preview(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    batch = db.scalar(select(RenderBatch).where(RenderBatch.project_id == p.id,
                                                RenderBatch.kind == BatchKind.PREVIEW)
                      .order_by(RenderBatch.created_at.desc()))
    if not batch:
        raise HTTPException(404, "No preview yet")
    storage = get_storage()
    from ..dispatch import select_preview_segments
    clips = [{"segment_id": s.id, "template": s.template,
              "url": storage.presign_get(org, key_segment(org.id, s.segment_hash))}
             for s in select_preview_segments(p, settings.preview_segments)
             if s.segment_hash and s.status.value in ("rendered", "cached")]
    return {"status": batch.status.value, "clips": clips}


@router.get("/projects/{project_id}/checkout")
def checkout_readiness(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    q = project_quote(p) if p.brief else None
    return {"blockers": checkout_blockers(db, p),
            "quote": q.model_dump(exclude={"est_cogs_cents", "est_gross_margin"}) if q else None}


@router.post("/projects/{project_id}/checkout")
def approve_and_pay(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    """'Approve & Pay to Render': locks the storyboard and opens Stripe Checkout."""
    p = get_project(db, org, project_id)
    return {"checkout_url": create_checkout(db, org, p)}


@router.post("/projects/{project_id}/rerender")
def rerender(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    """1-click re-render after edits. Only changed segments hit the GPU."""
    p = get_project(db, org, project_id)
    if p.approved_storyboard_version is None:
        raise HTTPException(402, "This project hasn't been paid for yet")
    if p.status == ProjectStatus.DELIVERED and not org.has_portal_plan:
        raise HTTPException(402, "Re-renders after delivery are included in the portal plan")
    if p.status not in (ProjectStatus.DELIVERED, ProjectStatus.FAILED):
        raise HTTPException(409, f"Can't re-render while {p.status.value}")
    p.transition(ProjectStatus.QUEUED)
    p.error = None
    db.commit()
    from ..tasks import dispatch_project
    dispatch_project.delay(p.id, BatchKind.RERENDER.value)
    return {"status": "queued"}


@router.get("/projects/{project_id}/progress")
def progress(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    batch = db.scalar(select(RenderBatch).where(RenderBatch.project_id == p.id)
                      .order_by(RenderBatch.created_at.desc()))
    out = {"status": p.status.value, "error": p.error, "batch": None}
    if batch:
        work = len(batch.segment_hashes)
        out["batch"] = {"id": batch.id, "kind": batch.kind.value, "status": batch.status.value,
                        "segments_total": batch.segments_total, "cached": batch.segments_cached,
                        "to_render": work, "rendered": batch.segments_rendered, "failed": batch.segments_failed,
                        "percent": round(100 * (batch.segments_cached + batch.segments_rendered)
                                         / max(1, batch.segments_total), 1)}
    return out


@router.get("/projects/{project_id}/delivery")
def delivery(project_id: str, org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    p = get_project(db, org, project_id)
    if p.status != ProjectStatus.DELIVERED:
        raise HTTPException(409, "Not delivered yet")
    from ..tasks import _slug
    storage = get_storage()
    langs = p.brief.languages
    return {
        "zips": {lang: storage.presign_get(org, key_delivery(org.id, p.id, f"{_slug(p.name)}-{lang}.zip"),
                                           filename=f"{_slug(p.name)}-{lang}.zip") for lang in langs},
        "modules": [{"language": m.language, "order": m.order, "title": m.title, "duration_s": m.duration_s,
                     "url": storage.presign_get(org, m.output_key)} for m in p.modules if m.output_key],
        "manifest": p.delivery_manifest,
    }


@router.post("/billing/portal-plan")
def subscribe_portal(org: Organization = Depends(current_org), db: Session = Depends(get_db)):
    return {"checkout_url": create_portal_subscription_checkout(db, org)}
