from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from vf_contracts import RenderJobResult, SegmentResult

from ..billing import handle_stripe_event
from ..config import settings
from ..db import get_db
from ..dispatch import apply_job_result, apply_segment_result, finish_batch
from ..models import BatchStatus, Organization, RenderBatch
from ..schemas import OrgCreate, OrgCreated
from ..tenancy import new_api_key

log = logging.getLogger("webhooks")
router = APIRouter(tags=["webhooks"])


@router.post("/webhooks/stripe")
async def stripe_webhook(request: Request, stripe_signature: str = Header(default=""),
                         db: Session = Depends(get_db)):
    payload = await request.body()
    try:
        event = stripe.Webhook.construct_event(payload, stripe_signature, settings.stripe_webhook_secret)
    except (ValueError, stripe.SignatureVerificationError):
        raise HTTPException(400, "Invalid Stripe signature")
    handle_stripe_event(db, event)
    return {"ok": True}


@router.post("/internal/render-callback")
async def render_callback(request: Request, x_vf_signature: str = Header(default=""),
                          db: Session = Depends(get_db)):
    """Progress + completion from GPU workers, HMAC-signed with VF_CALLBACK_SECRET."""
    body = await request.body()
    expected = hmac.new(settings.callback_secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_vf_signature):
        raise HTTPException(401, "Bad signature")
    msg = json.loads(body)
    if msg.get("event") == "segment":
        batch = db.get(RenderBatch, msg["batch_id"])
        if batch:
            apply_segment_result(db, batch, SegmentResult.model_validate(msg["result"]))
            db.commit()
            if batch.done and batch.status == BatchStatus.RUNNING:
                finish_batch(db, batch)
    elif msg.get("event") == "done":
        apply_job_result(db, RenderJobResult.model_validate({k: msg[k] for k in ("batch_id", "results")}))
    return {"ok": True}


@router.post("/admin/orgs", response_model=OrgCreated)
def create_org(body: OrgCreate, x_admin_token: str = Header(default=""), db: Session = Depends(get_db)):
    """Bootstrap an organization (concierge onboarding). Replace with real signup + SSO later."""
    admin = os.environ.get("ADMIN_TOKEN", "")
    if not admin or not hmac.compare_digest(admin, x_admin_token):
        raise HTTPException(403, "Forbidden")
    key, key_hash = new_api_key()
    org = Organization(name=body.name, api_key_hash=key_hash, data_region=body.data_region)
    db.add(org)
    db.commit()
    return OrgCreated(id=org.id, api_key=key)
