"""Stripe payment gate.

No GPU minute is spent on a full render until:
  1. the client reviewed the storyboard and approved every pronunciation rule,
  2. a capped 30-second preview rendered and the client saw it,
  3. the storyboard fits the purchased runtime,
  4. Stripe confirmed payment (checkout.session.completed, payment_status=paid),
     verified by webhook signature, and the storyboard version is unchanged
     since the price was locked.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import stripe
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from vf_contracts import Quote, quote

from .config import settings
from .models import (BatchKind, Invoice, InvoiceStatus, Organization, Project, ProjectStatus,
                     PronunciationRule)
from .storyboard_io import load_storyboard

log = logging.getLogger("billing")

_stripe: stripe.StripeClient | None = None


def get_stripe() -> stripe.StripeClient:
    global _stripe
    if _stripe is None:
        if not settings.stripe_secret_key:
            raise HTTPException(503, "Stripe is not configured")
        _stripe = stripe.StripeClient(settings.stripe_secret_key)
    return _stripe


def set_stripe(client) -> None:
    global _stripe
    _stripe = client


def project_quote(project: Project) -> Quote:
    b = project.brief
    return quote(b.target_minutes, len(b.languages), b.custom_voice, b.custom_avatar, b.rush)


def checkout_blockers(db: Session, project: Project) -> list[str]:
    """Human-readable reasons the client can't pay yet (shown in the UI)."""
    problems = []
    if project.status != ProjectStatus.PREVIEW_READY:
        problems.append("Render and review the 30-second preview first.")
    pending = db.scalars(select(PronunciationRule).where(
        PronunciationRule.project_id == project.id, PronunciationRule.approved.is_(False))).all()
    if pending:
        problems.append(f"Approve {len(pending)} pronunciation rule(s): "
                        + ", ".join(sorted(r.term for r in pending)[:8]))
    if project.brief:
        limit = project.brief.target_minutes * 60 * (1 + settings.runtime_tolerance)
        for lang in project.brief.languages:
            est = load_storyboard(project, lang).est_seconds
            if est > limit:
                problems.append(f"[{lang}] Script runs ~{est / 60:.1f} min, over the purchased "
                                f"{project.brief.target_minutes} min. Trim it or upgrade the runtime.")
    return problems


def create_checkout(db: Session, org: Organization, project: Project) -> str:
    blockers = checkout_blockers(db, project)
    if blockers:
        raise HTTPException(409, {"message": "Not ready for payment", "blockers": blockers})
    q = project_quote(project)
    inv = Invoice(org_id=org.id, project_id=project.id, storyboard_version=project.storyboard_version,
                  amount_cents=q.total_cents, line_items=q.model_dump(), est_cogs_cents=q.est_cogs_cents)
    db.add(inv)
    db.flush()
    sc = get_stripe()
    if not org.stripe_customer_id:
        cust = sc.v1.customers.create(params={"name": org.name, "metadata": {"org_id": org.id}})
        org.stripe_customer_id = cust.id
    langs = ", ".join(project.brief.languages)
    session = sc.v1.checkout.sessions.create(params={
        "mode": "payment",
        "customer": org.stripe_customer_id,
        "client_reference_id": project.id,
        "line_items": [{"quantity": 1, "price_data": {
            "currency": "usd", "unit_amount": q.total_cents,
            "product_data": {"name": f"{project.name}: {q.minutes} min video ({langs})",
                             "description": "Modular 1080p training video, captions and chapter manifest."}}}],
        "metadata": {"org_id": org.id, "project_id": project.id, "invoice_id": inv.id,
                     "storyboard_version": str(project.storyboard_version)},
        "payment_intent_data": {"metadata": {"invoice_id": inv.id, "project_id": project.id}},
        "success_url": f"{settings.web_url}/projects/view/?id={project.id}&paid=1",
        "cancel_url": f"{settings.web_url}/projects/storyboard/?id={project.id}&cancelled=1",
        "expires_at": int(datetime.now(timezone.utc).timestamp()) + 3600,
    }, options={"idempotency_key": f"checkout-{inv.id}"})
    inv.stripe_checkout_session_id = session.id
    project.quote_cents = q.total_cents
    project.purchased_minutes = q.minutes
    project.transition(ProjectStatus.AWAITING_PAYMENT)
    db.commit()
    return session.url


def create_portal_subscription_checkout(db: Session, org: Organization) -> str:
    if not settings.stripe_portal_price_id:
        raise HTTPException(503, "Portal plan price is not configured")
    sc = get_stripe()
    if not org.stripe_customer_id:
        org.stripe_customer_id = sc.v1.customers.create(params={"name": org.name,
                                                                "metadata": {"org_id": org.id}}).id
        db.commit()
    s = sc.v1.checkout.sessions.create(params={
        "mode": "subscription", "customer": org.stripe_customer_id,
        "line_items": [{"price": settings.stripe_portal_price_id, "quantity": 1}],
        "metadata": {"org_id": org.id},
        "success_url": f"{settings.web_url}/settings/billing?subscribed=1",
        "cancel_url": f"{settings.web_url}/settings/billing",
    })
    return s.url


def handle_stripe_event(db: Session, event) -> None:
    if hasattr(event, "to_dict"):   # stripe-python StripeObjects are not dicts (no .get)
        event = event.to_dict()
    etype, obj = event["type"], event["data"]["object"]
    if etype == "checkout.session.completed" and obj.get("mode") == "payment":
        if obj.get("payment_status") == "paid":
            _mark_paid(db, obj)
    elif etype == "checkout.session.async_payment_succeeded":
        _mark_paid(db, obj)
    elif etype == "checkout.session.expired":
        inv = db.scalar(select(Invoice).where(Invoice.stripe_checkout_session_id == obj["id"]))
        if inv and inv.status == InvoiceStatus.OPEN:
            inv.status = InvoiceStatus.EXPIRED
            project = db.get(Project, inv.project_id)
            if project.status == ProjectStatus.AWAITING_PAYMENT:
                project.transition(ProjectStatus.PREVIEW_READY)
            db.commit()
    elif etype in ("customer.subscription.created", "customer.subscription.updated",
                   "customer.subscription.deleted"):
        org = db.scalar(select(Organization).where(Organization.stripe_customer_id == obj["customer"]))
        if org:
            org.stripe_subscription_id = obj["id"]
            org.subscription_status = "canceled" if etype.endswith("deleted") else obj["status"]
            db.commit()
    elif etype == "charge.refunded":
        pi = obj.get("payment_intent")
        inv = db.scalar(select(Invoice).where(Invoice.stripe_payment_intent_id == pi)) if pi else None
        if inv:
            inv.status = InvoiceStatus.REFUNDED
            db.commit()


def _mark_paid(db: Session, session_obj) -> None:
    inv = db.scalar(select(Invoice).where(Invoice.stripe_checkout_session_id == session_obj["id"]))
    if not inv:
        log.warning("paid checkout %s has no invoice", session_obj["id"])
        return
    if inv.status == InvoiceStatus.PAID:
        return  # webhook redelivery
    if int(session_obj.get("amount_total") or 0) != inv.amount_cents:
        log.error("amount mismatch on invoice %s", inv.id)
        return
    project = db.get(Project, inv.project_id)
    inv.status, inv.paid_at = InvoiceStatus.PAID, datetime.now(timezone.utc)
    inv.stripe_payment_intent_id = session_obj.get("payment_intent")
    if project.storyboard_version != inv.storyboard_version:
        # Edits are locked while AWAITING_PAYMENT, so this should not happen; never render
        # something different from what was paid for without a human looking.
        project.error = "Storyboard changed after the price was locked; support will contact you."
        db.commit()
        return
    project.approved_storyboard_version = project.storyboard_version
    project.transition(ProjectStatus.QUEUED)
    db.commit()
    from .tasks import dispatch_project
    dispatch_project.delay(project.id, BatchKind.FULL.value, inv.id)
