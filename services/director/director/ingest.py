"""Turn raw client inputs (PDFs, URLs, text, images) into a source corpus.

Every piece of text gets a stable chunk ID (e.g. ``D2-p14``) that the Director
must cite in ``source_refs``. That gives the client traceability ("where did
this sentence come from?") and lets us flag hallucinated content in review.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

import httpx
from PIL import Image
from pypdf import PdfReader

MAX_IMAGE_EDGE = 1568  # Claude vision sweet spot; larger images are downscaled server-side anyway
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


@dataclass
class TextChunk:
    chunk_id: str
    source_name: str
    text: str


@dataclass
class ImageSource:
    asset_id: str
    name: str
    media_type: str
    data_b64: str
    width: int
    height: int
    sha256: str
    caption: str = ""


@dataclass
class Corpus:
    chunks: list[TextChunk] = field(default_factory=list)
    images: list[ImageSource] = field(default_factory=list)

    def as_text(self) -> str:
        return "\n\n".join(
            f'<chunk id="{c.chunk_id}" source="{c.source_name}">\n{c.text}\n</chunk>' for c in self.chunks
        )

    def image_ids(self) -> set[str]:
        return {i.asset_id for i in self.images}

    def chunk_ids(self) -> set[str]:
        return {c.chunk_id for c in self.chunks}


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in {"p", "br", "li", "h1", "h2", "h3", "h4", "tr", "div", "section"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _clean(text: str) -> str:
    text = text.replace("­", "")                 # soft hyphens from PDFs
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)      # de-hyphenate line breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def pdf_chunks(data: bytes, doc_id: str, name: str) -> list[TextChunk]:
    reader = PdfReader(io.BytesIO(data))
    out = []
    for i, page in enumerate(reader.pages, start=1):
        text = _clean(page.extract_text() or "")
        if text:
            out.append(TextChunk(f"{doc_id}-p{i}", name, text))
    return out


def text_chunks(text: str, doc_id: str, name: str, max_chars: int = 6000) -> list[TextChunk]:
    text = _clean(text)
    paras = re.split(r"\n\s*\n", text)
    out, buf, n = [], "", 1
    for p in paras:
        if buf and len(buf) + len(p) > max_chars:
            out.append(TextChunk(f"{doc_id}-c{n}", name, buf.strip()))
            buf, n = "", n + 1
        buf += p + "\n\n"
    if buf.strip():
        out.append(TextChunk(f"{doc_id}-c{n}", name, buf.strip()))
    return out


def url_chunks(url: str, doc_id: str, client: httpx.Client | None = None) -> list[TextChunk]:
    own = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=True,
                                    headers={"User-Agent": "VideoFactoryDirector/1.0"})
    try:
        resp = client.get(url)
        resp.raise_for_status()
        parser = _TextExtractor()
        parser.feed(resp.text)
        return text_chunks("".join(parser.parts), doc_id, url)
    finally:
        if own:
            client.close()


def image_source(data: bytes, asset_id: str, name: str, caption: str = "") -> ImageSource:
    img = Image.open(io.BytesIO(data))
    img.load()
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    w, h = img.size
    scale = min(1.0, MAX_IMAGE_EDGE / max(w, h))
    if scale < 1.0:
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return ImageSource(
        asset_id=asset_id, name=name, media_type="image/jpeg",
        data_b64=base64.b64encode(buf.getvalue()).decode("ascii"),
        width=w, height=h, sha256=hashlib.sha256(data).hexdigest(), caption=caption,
    )


def build_corpus(paths: list[Path] | None = None, urls: list[str] | None = None,
                 notes: str = "") -> Corpus:
    """Convenience loader for local files (concierge MVP / CLI usage)."""
    corpus = Corpus()
    d = 0
    for p in paths or []:
        ext = p.suffix.lower()
        if ext in IMAGE_EXTS:
            corpus.images.append(image_source(p.read_bytes(), f"IMG{len(corpus.images) + 1}", p.name))
            continue
        d += 1
        if ext == ".pdf":
            corpus.chunks += pdf_chunks(p.read_bytes(), f"D{d}", p.name)
        else:
            corpus.chunks += text_chunks(p.read_text(errors="ignore"), f"D{d}", p.name)
    for u in urls or []:
        d += 1
        corpus.chunks += url_chunks(u, f"D{d}")
    if notes.strip():
        corpus.chunks += text_chunks(notes, "NOTES", "client notes")
    return corpus
