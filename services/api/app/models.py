"""Database schema.

Every tenant-owned row carries ``org_id`` (directly or via its project), and
every query in the routers goes through ``tenancy.get_project`` which filters
by the caller's organization, so one tenant can never address another's rows.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (JSON, Boolean, DateTime, Enum, Float, ForeignKey, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _id() -> str:
    return uuid.uuid4().hex


def _now() -> datetime:
    return datetime.now(timezone.utc)


class DataRegion(str, enum.Enum):
    US = "us"
    EU = "eu"   # EU-only storage bucket + EU GPU endpoint (GDPR-sensitive clients)


class ProjectStatus(str, enum.Enum):
    DRAFT = "draft"                      # uploading assets / writing the brief
    DIRECTING = "directing"              # LLM Director running
    STORYBOARD_READY = "storyboard_ready"  # client reviews script, templates, lexicon
    PREVIEW_RENDERING = "preview_rendering"
    PREVIEW_READY = "preview_ready"      # 30-second sample rendered; client can approve & pay
    AWAITING_PAYMENT = "awaiting_payment"  # Stripe Checkout open
    QUEUED = "queued"                    # paid; GPU dispatch pending
    RENDERING = "rendering"
    ASSEMBLING = "assembling"
    DELIVERED = "delivered"
    FAILED = "failed"


# Allowed transitions. Anything else is a bug or an attack and is rejected.
TRANSITIONS: dict[ProjectStatus, set[ProjectStatus]] = {
    ProjectStatus.DRAFT: {ProjectStatus.DIRECTING},
    ProjectStatus.DIRECTING: {ProjectStatus.STORYBOARD_READY, ProjectStatus.FAILED},
    ProjectStatus.STORYBOARD_READY: {ProjectStatus.PREVIEW_RENDERING, ProjectStatus.DIRECTING},
    ProjectStatus.PREVIEW_RENDERING: {ProjectStatus.PREVIEW_READY, ProjectStatus.STORYBOARD_READY},
    ProjectStatus.PREVIEW_READY: {ProjectStatus.AWAITING_PAYMENT, ProjectStatus.STORYBOARD_READY,
                                  ProjectStatus.PREVIEW_RENDERING},
    ProjectStatus.AWAITING_PAYMENT: {ProjectStatus.QUEUED, ProjectStatus.PREVIEW_READY,
                                     ProjectStatus.STORYBOARD_READY},
    ProjectStatus.QUEUED: {ProjectStatus.RENDERING, ProjectStatus.ASSEMBLING, ProjectStatus.FAILED},
    ProjectStatus.RENDERING: {ProjectStatus.ASSEMBLING, ProjectStatus.FAILED, ProjectStatus.RENDERING},
    ProjectStatus.ASSEMBLING: {ProjectStatus.DELIVERED, ProjectStatus.FAILED},
    ProjectStatus.DELIVERED: {ProjectStatus.QUEUED},          # 1-click re-render after edits
    ProjectStatus.FAILED: {ProjectStatus.QUEUED, ProjectStatus.DIRECTING},
}


class AssetKind(str, enum.Enum):
    PDF = "pdf"
    DOCUMENT = "document"
    URL = "url"
    PRODUCT_IMAGE = "product_image"
    SCREENSHOT = "screenshot"
    SCREEN_RECORDING = "screen_recording"
    PRESENTER_PHOTO = "presenter_photo"
    VOICE_SAMPLE = "voice_sample"
    LOGO = "logo"
    BRAND_GUIDE = "brand_guide"


class SegmentStatus(str, enum.Enum):
    PLANNED = "planned"
    CACHED = "cached"
    QUEUED = "queued"
    RENDERED = "rendered"
    FAILED = "failed"


class BatchKind(str, enum.Enum):
    PREVIEW = "preview"
    FULL = "full"
    RERENDER = "rerender"


class BatchStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class InvoiceStatus(str, enum.Enum):
    OPEN = "open"
    PAID = "paid"
    EXPIRED = "expired"
    REFUNDED = "refunded"


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    name: Mapped[str] = mapped_column(String(200))
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    data_region: Mapped[DataRegion] = mapped_column(Enum(DataRegion), default=DataRegion.US)
    dedicated_bucket: Mapped[Optional[str]] = mapped_column(String(100))  # enterprise isolation option
    stripe_customer_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    stripe_subscription_id: Mapped[Optional[str]] = mapped_column(String(64))
    subscription_status: Mapped[str] = mapped_column(String(32), default="none")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    projects: Mapped[list["Project"]] = relationship(back_populates="org")

    @property
    def has_portal_plan(self) -> bool:
        return self.subscription_status in ("active", "trialing")


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[ProjectStatus] = mapped_column(Enum(ProjectStatus), default=ProjectStatus.DRAFT)
    storyboard_version: Mapped[int] = mapped_column(Integer, default=0)
    approved_storyboard_version: Mapped[Optional[int]] = mapped_column(Integer)
    previews_used: Mapped[int] = mapped_column(Integer, default=0)
    purchased_minutes: Mapped[int] = mapped_column(Integer, default=0)
    quote_cents: Mapped[int] = mapped_column(Integer, default=0)
    director_warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    director_usage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    delivery_key: Mapped[Optional[str]] = mapped_column(String(500))
    delivery_manifest: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)

    org: Mapped[Organization] = relationship(back_populates="projects")
    brief: Mapped[Optional["DirectionBrief"]] = relationship(back_populates="project", uselist=False,
                                                             cascade="all, delete-orphan")
    assets: Mapped[list["Asset"]] = relationship(back_populates="project", cascade="all, delete-orphan")
    modules: Mapped[list["Module"]] = relationship(back_populates="project", cascade="all, delete-orphan",
                                                   order_by="(Module.language, Module.order)")
    batches: Mapped[list["RenderBatch"]] = relationship(back_populates="project", cascade="all, delete-orphan")

    def transition(self, to: ProjectStatus) -> None:
        if to not in TRANSITIONS[self.status]:
            raise ValueError(f"illegal project transition {self.status.value} -> {to.value}")
        self.status = to


class DirectionBrief(Base):
    __tablename__ = "direction_briefs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), unique=True)
    audience: Mapped[str] = mapped_column(String(300))
    tone: Mapped[str] = mapped_column(String(300))
    languages: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["en"])
    target_minutes: Mapped[int] = mapped_column(Integer)
    visual_style: Mapped[str] = mapped_column(Text, default="")
    creative_direction: Mapped[str] = mapped_column(Text, default="")
    brand: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # vf_contracts.BrandSpec
    voice: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # vf_contracts.VoiceSpec
    custom_voice: Mapped[bool] = mapped_column(Boolean, default=False)
    custom_avatar: Mapped[bool] = mapped_column(Boolean, default=False)
    rush: Mapped[bool] = mapped_column(Boolean, default=False)

    project: Mapped[Project] = relationship(back_populates="brief")


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[AssetKind] = mapped_column(Enum(AssetKind))
    label: Mapped[str] = mapped_column(String(32))          # short ID the Director cites, e.g. IMG3 / D2
    filename: Mapped[str] = mapped_column(String(300), default="")
    source_url: Mapped[Optional[str]] = mapped_column(String(2000))
    storage_key: Mapped[Optional[str]] = mapped_column(String(500))
    sha256: Mapped[Optional[str]] = mapped_column(String(64))
    mime: Mapped[str] = mapped_column(String(100), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    caption: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    project: Mapped[Project] = relationship(back_populates="assets")
    __table_args__ = (UniqueConstraint("project_id", "label"),)


class Module(Base):
    __tablename__ = "modules"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    language: Mapped[str] = mapped_column(String(16))
    order: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str] = mapped_column(Text, default="")
    learning_objectives: Mapped[list[str]] = mapped_column(JSON, default=list)
    target_seconds: Mapped[int] = mapped_column(Integer, default=0)
    output_key: Mapped[Optional[str]] = mapped_column(String(500))
    duration_s: Mapped[Optional[float]] = mapped_column(Float)

    project: Mapped[Project] = relationship(back_populates="modules")
    segments: Mapped[list["Segment"]] = relationship(back_populates="module", cascade="all, delete-orphan",
                                                     order_by="Segment.order")
    __table_args__ = (UniqueConstraint("project_id", "language", "order"),)


class Segment(Base):
    __tablename__ = "segments"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    module_id: Mapped[str] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    order: Mapped[int] = mapped_column(Integer)
    template: Mapped[str] = mapped_column(String(32))
    narration: Mapped[str] = mapped_column(Text)
    on_screen_title: Mapped[str] = mapped_column(String(300), default="")
    on_screen_bullets: Mapped[list[str]] = mapped_column(JSON, default=list)
    asset_label: Mapped[Optional[str]] = mapped_column(String(32))
    motion_prompt: Mapped[str] = mapped_column(Text, default="")
    negative_prompt: Mapped[str] = mapped_column(Text, default="")
    focus_region: Mapped[Optional[dict[str, float]]] = mapped_column(JSON)
    seed: Mapped[int] = mapped_column(Integer, default=0)
    jargon: Mapped[list[str]] = mapped_column(JSON, default=list)
    source_refs: Mapped[list[str]] = mapped_column(JSON, default=list)
    edited_by_client: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[SegmentStatus] = mapped_column(Enum(SegmentStatus), default=SegmentStatus.PLANNED)
    audio_hash: Mapped[Optional[str]] = mapped_column(String(64))
    visual_hash: Mapped[Optional[str]] = mapped_column(String(64))
    segment_hash: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    duration_s: Mapped[Optional[float]] = mapped_column(Float)
    error: Mapped[Optional[str]] = mapped_column(Text)

    module: Mapped[Module] = relationship(back_populates="segments")


class PronunciationRule(Base):
    """Org-level lexicon (project_id NULL) is reused across all of a client's projects."""

    __tablename__ = "pronunciation_rules"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[Optional[str]] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    language: Mapped[str] = mapped_column(String(16))
    term: Mapped[str] = mapped_column(String(200))
    respelling: Mapped[str] = mapped_column(String(300), default="")
    ipa: Mapped[str] = mapped_column(String(300), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(16), default="director")   # director | client
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("org_id", "project_id", "language", "term"),)


class RenderBatch(Base):
    __tablename__ = "render_batches"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[BatchKind] = mapped_column(Enum(BatchKind))
    status: Mapped[BatchStatus] = mapped_column(Enum(BatchStatus), default=BatchStatus.PENDING)
    provider: Mapped[str] = mapped_column(String(16), default="")
    provider_job_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    segment_hashes: Mapped[list[str]] = mapped_column(JSON, default=list)   # work actually sent to GPU
    # hash -> {"status", "duration_s", "gpu_seconds", "error"}; callbacks are applied
    # idempotently (RunPod/webhooks may deliver twice) and counters derive from this.
    results: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    segments_total: Mapped[int] = mapped_column(Integer, default=0)
    segments_cached: Mapped[int] = mapped_column(Integer, default=0)
    segments_rendered: Mapped[int] = mapped_column(Integer, default=0)
    segments_failed: Mapped[int] = mapped_column(Integer, default=0)
    gpu_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_progress_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    project: Mapped[Project] = relationship(back_populates="batches")

    @property
    def done(self) -> bool:
        return self.segments_rendered + self.segments_failed >= len(self.segment_hashes)


class Invoice(Base):
    __tablename__ = "invoices"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    render_batch_id: Mapped[Optional[str]] = mapped_column(ForeignKey("render_batches.id"))
    storyboard_version: Mapped[int] = mapped_column(Integer)
    stripe_checkout_session_id: Mapped[Optional[str]] = mapped_column(String(100), unique=True)
    stripe_payment_intent_id: Mapped[Optional[str]] = mapped_column(String(100))
    amount_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), default="usd")
    status: Mapped[InvoiceStatus] = mapped_column(Enum(InvoiceStatus), default=InvoiceStatus.OPEN)
    line_items: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    est_cogs_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
