"""Tenant-isolated object storage (Cloudflare R2 / S3, or local disk for dev).

* Region routing: EU organizations live in an EU-jurisdiction bucket; their
  objects never land in the US bucket.
* Optional dedicated bucket per enterprise tenant.
* Every key is under ``tenants/{org_id}/``; callers can only build keys via
  vf_contracts helpers that take the org ID.
* The GPU worker only ever receives presigned URLs.
"""

from __future__ import annotations

import hashlib
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from vf_contracts.render import tenant_prefix

from .config import settings
from .models import DataRegion, Organization


class Storage(Protocol):
    def put_bytes(self, org: Organization, key: str, data: bytes, content_type: str) -> None: ...
    def put_file(self, org: Organization, key: str, path: Path, content_type: str) -> None: ...
    def presign_get(self, org: Organization, key: str, filename: str | None = None) -> str: ...
    def presign_put(self, org: Organization, key: str, content_type: str) -> str: ...
    def existing_keys(self, org: Organization, prefix: str) -> set[str]: ...
    def get_bytes(self, org: Organization, key: str) -> bytes: ...


def _check(org: Organization, key: str) -> None:
    if not key.startswith(tenant_prefix(org.id) + "/"):
        raise PermissionError(f"key {key!r} is outside tenant {org.id}")


class LocalStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()

    def _path(self, org: Organization, key: str) -> Path:
        _check(org, key)
        p = (self.root / org.data_region.value / key).resolve()
        if self.root not in p.parents:
            raise PermissionError("path traversal")
        return p

    def put_bytes(self, org, key, data, content_type):
        p = self._path(org, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def put_file(self, org, key, path, content_type):
        p = self._path(org, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, p)

    def presign_get(self, org, key, filename=None):
        return self._path(org, key).as_uri()

    def presign_put(self, org, key, content_type):
        p = self._path(org, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p.as_uri()

    def existing_keys(self, org, prefix):
        base = self._path(org, prefix.rstrip("/") + "/x").parent
        if not base.exists():
            return set()
        region_root = self.root / org.data_region.value
        return {str(p.relative_to(region_root)) for p in base.rglob("*") if p.is_file()}

    def get_bytes(self, org, key):
        return self._path(org, key).read_bytes()


class S3Storage:
    def __init__(self) -> None:
        import boto3  # noqa: F401  (imported lazily so tests don't need it)

    @staticmethod
    @lru_cache(maxsize=4)
    def _client(endpoint: str):
        import boto3
        from botocore.config import Config
        return boto3.client("s3", endpoint_url=endpoint or None,
                            config=Config(signature_version="s3v4", retries={"max_attempts": 5}))

    def _bucket(self, org: Organization) -> tuple[object, str]:
        if org.data_region == DataRegion.EU:
            client = self._client(settings.s3_endpoint_url_eu or settings.s3_endpoint_url)
            return client, org.dedicated_bucket or settings.bucket_eu
        return self._client(settings.s3_endpoint_url), org.dedicated_bucket or settings.bucket_us

    def put_bytes(self, org, key, data, content_type):
        _check(org, key)
        c, b = self._bucket(org)
        c.put_object(Bucket=b, Key=key, Body=data, ContentType=content_type)

    def put_file(self, org, key, path, content_type):
        _check(org, key)
        c, b = self._bucket(org)
        c.upload_file(str(path), b, key, ExtraArgs={"ContentType": content_type})

    def presign_get(self, org, key, filename=None):
        _check(org, key)
        c, b = self._bucket(org)
        params = {"Bucket": b, "Key": key}
        if filename:
            params["ResponseContentDisposition"] = f'attachment; filename="{filename}"'
        return c.generate_presigned_url("get_object", Params=params, ExpiresIn=settings.presign_ttl_s)

    def presign_put(self, org, key, content_type):
        _check(org, key)
        c, b = self._bucket(org)
        return c.generate_presigned_url("put_object", Params={"Bucket": b, "Key": key,
                                                              "ContentType": content_type},
                                        ExpiresIn=settings.presign_ttl_s)

    def existing_keys(self, org, prefix):
        _check(org, prefix.rstrip("/") + "/x")
        c, b = self._bucket(org)
        keys, token = set(), None
        while True:
            kw = {"Bucket": b, "Prefix": prefix}
            if token:
                kw["ContinuationToken"] = token
            r = c.list_objects_v2(**kw)
            keys.update(o["Key"] for o in r.get("Contents", []))
            if not r.get("IsTruncated"):
                return keys
            token = r["NextContinuationToken"]

    def get_bytes(self, org, key):
        _check(org, key)
        c, b = self._bucket(org)
        return c.get_object(Bucket=b, Key=key)["Body"].read()


_storage: Storage | None = None


def get_storage() -> Storage:
    global _storage
    if _storage is None:
        _storage = S3Storage() if settings.storage_backend == "s3" else LocalStorage(settings.local_storage_root)
    return _storage


def set_storage(s: Storage) -> None:
    global _storage
    _storage = s


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
