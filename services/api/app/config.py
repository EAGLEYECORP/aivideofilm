from __future__ import annotations

import os
import re
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def normalize_db_url(url: str) -> str:
    """Hosted Postgres (Render, Heroku, Fly) hands out postgres:// URLs; SQLAlchemy needs the driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def cors_origins(web_url: str, extra: str) -> list[str]:
    """Browsers send the bare origin (no path), so https://x.github.io/repo -> https://x.github.io."""
    out = []
    for u in [web_url, *extra.split(",")]:
        m = re.match(r"^(https?://[^/]+)", u.strip())
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: normalize_db_url(_env("DATABASE_URL", "sqlite:///./dev.db")))
    redis_url: str = field(default_factory=lambda: _env("REDIS_URL", "redis://localhost:6379/0"))
    celery_eager: bool = field(default_factory=lambda: _env("CELERY_ALWAYS_EAGER") == "1")
    public_api_url: str = field(default_factory=lambda: _env("PUBLIC_API_URL", "http://localhost:8000"))
    web_url: str = field(default_factory=lambda: _env("WEB_URL", "http://localhost:3000").rstrip("/"))
    cors_origins: list[str] = field(default_factory=lambda: cors_origins(_env("WEB_URL", "http://localhost:3000"),
                                                                         _env("CORS_ORIGINS")))

    # Storage: "s3" (R2/S3) or "local" (dev/tests). One bucket per data region.
    storage_backend: str = field(default_factory=lambda: _env("STORAGE_BACKEND", "local"))
    local_storage_root: str = field(default_factory=lambda: _env("LOCAL_STORAGE_ROOT", "./.storage"))
    s3_endpoint_url: str = field(default_factory=lambda: _env("S3_ENDPOINT_URL"))  # R2: https://<acct>.r2.cloudflarestorage.com
    s3_endpoint_url_eu: str = field(default_factory=lambda: _env("S3_ENDPOINT_URL_EU"))  # R2 EU jurisdiction endpoint
    bucket_us: str = field(default_factory=lambda: _env("BUCKET_US", "videofactory-us"))
    bucket_eu: str = field(default_factory=lambda: _env("BUCKET_EU", "videofactory-eu"))
    presign_ttl_s: int = field(default_factory=lambda: int(_env("PRESIGN_TTL_S", str(6 * 3600))))

    # GPU provider: runpod | modal | local
    gpu_provider: str = field(default_factory=lambda: _env("GPU_PROVIDER", "local"))
    runpod_api_key: str = field(default_factory=lambda: _env("RUNPOD_API_KEY"))
    runpod_endpoint_us: str = field(default_factory=lambda: _env("RUNPOD_ENDPOINT_ID_US"))
    runpod_endpoint_eu: str = field(default_factory=lambda: _env("RUNPOD_ENDPOINT_ID_EU"))
    segments_per_gpu_job: int = field(default_factory=lambda: int(_env("SEGMENTS_PER_GPU_JOB", "12")))
    callback_secret: str = field(default_factory=lambda: _env("VF_CALLBACK_SECRET", "dev-callback-secret"))
    batch_stall_minutes: int = field(default_factory=lambda: int(_env("BATCH_STALL_MINUTES", "45")))

    # Approval-gate limits
    max_previews_before_payment: int = field(default_factory=lambda: int(_env("MAX_PREVIEWS", "3")))
    preview_segments: int = field(default_factory=lambda: int(_env("PREVIEW_SEGMENTS", "2")))
    runtime_tolerance: float = 0.10   # storyboard may exceed purchased runtime by 10%

    # Stripe
    stripe_secret_key: str = field(default_factory=lambda: _env("STRIPE_SECRET_KEY"))
    stripe_webhook_secret: str = field(default_factory=lambda: _env("STRIPE_WEBHOOK_SECRET"))
    stripe_portal_price_id: str = field(default_factory=lambda: _env("STRIPE_PORTAL_PRICE_ID"))


settings = Settings()
