"""Auth + tenant scoping. Every project lookup goes through ``get_project``."""

from __future__ import annotations

import hashlib
import secrets

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .models import Organization, Project


def new_api_key() -> tuple[str, str]:
    key = "vf_live_" + secrets.token_urlsafe(32)
    return key, hash_key(key)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def current_org(authorization: str = Header(default=""), db: Session = Depends(get_db)) -> Organization:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing bearer API key")
    org = db.scalar(select(Organization).where(Organization.api_key_hash == hash_key(authorization[7:].strip())))
    if not org:
        raise HTTPException(401, "Invalid API key")
    return org


def get_project(db: Session, org: Organization, project_id: str) -> Project:
    p = db.scalar(select(Project).where(Project.id == project_id, Project.org_id == org.id))
    if not p:
        raise HTTPException(404, "Project not found")   # same answer for "not yours" and "doesn't exist"
    return p
