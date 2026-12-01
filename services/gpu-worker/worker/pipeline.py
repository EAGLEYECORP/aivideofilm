"""GPU worker pipeline: render segments with layered caching, assemble modules.

Caching happens at three layers, all keyed by content hashes computed by the
API (see vf_contracts.render):

  segment_hash -> final composed .mp4 + .srt   (API skips the segment entirely)
  audio_hash   -> narration .wav               (worker downloads instead of TTS)
  visual_hash  -> raw diffusion/presenter clip (worker downloads instead of GPU)

The API resolves the first layer before dispatch, so a job only ever contains
segments that actually need work; a "1-click re-render" after changing one
price in one sentence ships a one-segment job, reuses that segment's cached
diffusion clip, and costs cents.

Assembly (concat + two-pass loudnorm + chapters + module SRT + zip) is
CPU-only and runs on the API's Celery workers, not on the GPU.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import shutil
import tempfile
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional

from vf_contracts import RenderJob, RenderJobResult, SegmentRenderSpec, SegmentResult, Template

from . import storage
from .engines import captions, ffmpeg as fx, i2v, presenter, tts

log = logging.getLogger("gpu-worker")
SCRATCH_ROOT = os.environ.get("VF_SCRATCH_DIR", tempfile.gettempdir())


@contextmanager
def scratch_dir(prefix: str) -> Iterator[Path]:
    """Per-job scratch space, always purged — tenant data never outlives the job."""
    d = Path(tempfile.mkdtemp(prefix=prefix, dir=SCRATCH_ROOT))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Segment rendering
# --------------------------------------------------------------------------- #

def _fetch_asset(ref, work: Path, name: str) -> Optional[Path]:
    if not ref or not ref.url:
        return None
    dest = work / "assets" / f"{name}_{ref.sha256[:16]}"
    if not dest.exists():
        storage.download(ref.url, dest)
    return dest


def render_segment(spec: SegmentRenderSpec, work: Path) -> SegmentResult:
    t0 = time.monotonic()
    seg = work / f"m{spec.module_order:03d}_s{spec.segment_order:03d}"
    seg.mkdir(parents=True, exist_ok=True)
    asset = _fetch_asset(spec.asset, work, "asset")
    photo = _fetch_asset(spec.presenter, work, "presenter")

    # 1) Narration (cache layer: audio_hash)
    wav = seg / "narration.wav"
    if spec.audio_get_url:
        storage.download(spec.audio_get_url, wav)
    else:
        tts.synthesize(spec.narration, spec.voice, spec.lexicon, wav)
        storage.upload(wav, spec.audio_put_url, "audio/wav")
    audio_d = fx.probe_duration(wav)
    total = fx.LEAD_IN_S + audio_d + fx.TAIL_S

    # 2) Captions: script text timed to the audio, offset by the lead-in
    srt = seg / "captions.srt"
    srt.write_text(captions.make_srt(spec.narration, wav, spec.voice.language, offset=fx.LEAD_IN_S))

    # 3) Visual track
    visual = seg / "visual.mp4"
    pip: Optional[Path] = None
    lower_third = ""
    tpl = spec.template

    def cached_clip(make: Callable[[Path], Path]) -> Path:
        clip = seg / "clip.mp4"
        if spec.clip_get_url:
            storage.download(spec.clip_get_url, clip)
        else:
            make(clip)
            storage.upload(clip, spec.clip_put_url, "video/mp4")
        return clip

    if tpl == Template.AI_SHOWCASE and asset:
        clip = cached_clip(lambda out: i2v.generate_clip(asset, spec.motion_prompt, spec.negative_prompt,
                                                         spec.seed, out))
        fx.fit_clip(clip, visual, total)
        lower_third = spec.on_screen_title
    elif tpl == Template.FULL_PRESENTER and photo:
        clip = cached_clip(lambda out: presenter.generate_presenter(photo, wav, out))
        fx.fill_frame(clip, visual, total)
        lower_third = spec.on_screen_title
    elif tpl in (Template.DIAGRAM_CALLOUT, Template.KEN_BURNS) and asset:
        fitted = fx.fit_16x9(asset, seg / "fitted.jpg")
        region = fitted.map_region(**spec.focus_region.model_dump()) if spec.focus_region else None
        if tpl == Template.DIAGRAM_CALLOUT and region:
            boxed = seg / "boxed.jpg"
            fx.draw_callout(fitted.path, boxed, region, spec.brand.accent_color, spec.on_screen_title)
            fx.callout_video(fitted.path, boxed, visual, total, region)
        else:
            fx.pan_zoom(fitted.path, visual, total, region)
            lower_third = spec.on_screen_title
    else:
        # slide_presenter_pip, and the safe fallback for any template missing its inputs
        if photo:
            pip = cached_clip(lambda out: presenter.generate_presenter(photo, wav, out))
        frames = fx.render_slides(seg, spec.on_screen_title, spec.on_screen_bullets, spec.brand,
                                  has_pip=pip is not None)
        fx.slides_video(frames, visual, total)

    # 4) Compose + upload (cache layer: segment_hash)
    out = seg / "segment.mp4"
    duration = fx.compose_segment(visual, wav, out, srt=srt, brand=spec.brand, pip=pip,
                                  lower_third=lower_third)
    storage.upload(out, spec.output_put_url, "video/mp4")
    storage.upload(srt, spec.srt_put_url, "application/x-subrip")
    return SegmentResult(segment_hash=spec.segment_hash, status="rendered", duration_s=round(duration, 3),
                         gpu_seconds=round(time.monotonic() - t0, 2))


def _sign(body: bytes) -> str:
    secret = os.environ.get("VF_CALLBACK_SECRET", "").encode()
    return hmac.new(secret, body, hashlib.sha256).hexdigest()


def _post(url: str, payload: dict) -> None:
    if not url:
        return
    body = json.dumps(payload).encode()
    try:
        storage.client().post(url, content=body, timeout=30, headers={
            "Content-Type": "application/json", "X-VF-Signature": _sign(body)})
    except Exception as e:  # progress callbacks are best-effort; the final result is retried by RunPod
        log.warning("callback failed: %s", e)


def render_job(job: RenderJob) -> RenderJobResult:
    results: list[SegmentResult] = []
    with scratch_dir(f"vf_{job.batch_id}_") as work:
        for spec in job.segments:
            try:
                r = render_segment(spec, work)
            except Exception as e:
                log.exception("segment %s failed", spec.segment_hash)
                r = SegmentResult(segment_hash=spec.segment_hash, status="failed", error=str(e)[:2000])
            results.append(r)
            _post(job.callback_url, {"event": "segment", "batch_id": job.batch_id, "result": r.model_dump()})
            # Free per-segment scratch as we go; long batches stay within disk.
            shutil.rmtree(work / f"m{spec.module_order:03d}_s{spec.segment_order:03d}", ignore_errors=True)
    result = RenderJobResult(batch_id=job.batch_id, results=results)
    _post(job.callback_url, {"event": "done", **result.model_dump()})
    return result


# --------------------------------------------------------------------------- #
# Assembly (CPU)
# --------------------------------------------------------------------------- #

@dataclass
class AssemblyInput:
    title: str
    mp4_url: str
    srt_url: str


@dataclass
class AssembledModule:
    path: Path
    srt_path: Path
    duration: float
    loudness: dict


def assemble_module(segments: list[AssemblyInput], out_dir: Path, module_title: str,
                    file_stem: str) -> AssembledModule:
    """Concat segments (stream copy), merge captions, chapters, -16 LUFS."""
    out_dir.mkdir(parents=True, exist_ok=True)
    parts_dir = out_dir / f".{file_stem}_parts"
    parts_dir.mkdir(exist_ok=True)
    parts, cues, chapters, t = [], [], [], 0.0
    for i, s in enumerate(segments):
        p = storage.download(s.mp4_url, parts_dir / f"{i:04d}.mp4")
        srt_text = storage.download(s.srt_url, parts_dir / f"{i:04d}.srt").read_text()
        d = fx.probe_duration(p)
        cues += fx.shift_srt(srt_text, t)
        if s.title:
            chapters.append((t, t + d, s.title))
        parts.append(p)
        t += d
    raw = parts_dir / "concat.mp4"
    fx.concat_copy(parts, raw)
    meta = parts_dir / "chapters.txt"
    meta.write_text(fx.ffmetadata_chapters(_merge_chapters(chapters), module_title))
    final = out_dir / f"{file_stem}.mp4"
    loud = fx.loudnorm_two_pass(raw, final, chapters=meta, title=module_title)
    srt_path = out_dir / f"{file_stem}.srt"
    srt_path.write_text(fx.write_srt(cues))
    shutil.rmtree(parts_dir, ignore_errors=True)
    return AssembledModule(final, srt_path, round(fx.probe_duration(final), 3), loud)


def _merge_chapters(ch: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """Consecutive segments with the same on-screen title become one chapter."""
    out: list[tuple[float, float, str]] = []
    for a, b, t in ch:
        if out and out[-1][2] == t:
            out[-1] = (out[-1][0], b, t)
        else:
            out.append((a, b, t))
    return out


def build_delivery_zip(modules: list[tuple[int, str, AssembledModule]], out_zip: Path,
                       project_title: str, language: str) -> dict:
    """Zip of module .mp4 + .srt files + manifest.json (chapter list)."""
    manifest = {"project": project_title, "language": language, "modules": []}
    t = 0.0
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_STORED) as z:  # mp4 is already compressed
        for order, title, m in modules:
            z.write(m.path, f"{language}/{m.path.name}")
            z.write(m.srt_path, f"{language}/{m.srt_path.name}")
            manifest["modules"].append({"order": order, "title": title, "file": f"{language}/{m.path.name}",
                                        "captions": f"{language}/{m.srt_path.name}",
                                        "start_s": round(t, 3), "duration_s": m.duration,
                                        "source_lufs": float(m.loudness["input_i"]),
                                        "target_lufs": fx.TARGET_LUFS})
            t += m.duration
        manifest["total_duration_s"] = round(t, 3)
        z.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
    return manifest
