"""Object transfer via presigned URLs only (no storage credentials on the worker).

``file://`` URLs are supported for local development and tests.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx

_client: httpx.Client | None = None


def client() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(timeout=httpx.Timeout(300, connect=20), follow_redirects=True)
    return _client


def _retry(fn, attempts: int = 4):
    for i in range(attempts):
        try:
            return fn()
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            status = getattr(getattr(e, "response", None), "status_code", 0)
            if i == attempts - 1 or (400 <= status < 500 and status != 429):
                raise
            time.sleep(2 ** i)


def download(url: str, dest: Path) -> Path:
    u = urlparse(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if u.scheme == "file":
        shutil.copyfile(unquote(u.path), dest)
        return dest

    def go():
        with client().stream("GET", url) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        return dest
    return _retry(go)


def upload(src: Path, url: str, content_type: str = "application/octet-stream") -> None:
    if not url:
        return
    u = urlparse(url)
    if u.scheme == "file":
        p = Path(unquote(u.path))
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, p)
        return

    def go():
        with open(src, "rb") as f:
            r = client().put(url, content=f, headers={"Content-Type": content_type})
        r.raise_for_status()
    _retry(go)
