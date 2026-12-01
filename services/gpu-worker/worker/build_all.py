"""Concierge-MVP renderer: storyboard JSON + local assets -> finished delivery zip.

Run it on any single GPU box (RunPod pod, Vast.ai, your own workstation) for
your first paying clients, before the self-serve SaaS exists. It uses the same
pipeline, hashing and caching as the platform, with a local cache directory,
so re-running after a script edit only re-renders what changed.

    python -m worker.build_all storyboard.en.json \
        --assets ./client/assets --presenter ./client/presenter.jpg \
        --brand brand.json --out ./client/out --cache ./client/cache
    # dry run on CPU (no models): add --mock
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path

from vf_contracts import (AssetRef, BrandSpec, LexiconRule, RenderJob, SegmentRenderSpec, Storyboard, VoiceSpec,
                          stamp_hashes)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "module"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("storyboard", type=Path)
    ap.add_argument("--assets", type=Path, required=True,
                    help="Folder of images named after Director asset IDs (IMG1.jpg...) or in upload order")
    ap.add_argument("--presenter", type=Path)
    ap.add_argument("--brand", type=Path, help="BrandSpec JSON")
    ap.add_argument("--voice", default="af_heart")
    ap.add_argument("--engine", default="kokoro", choices=["kokoro", "f5_tts"])
    ap.add_argument("--out", type=Path, default=Path("out"))
    ap.add_argument("--cache", type=Path, default=Path("cache"))
    ap.add_argument("--project-id", default="concierge")
    ap.add_argument("--mock", action="store_true", help="CPU dry run with stand-in models")
    args = ap.parse_args()
    if args.mock:
        os.environ["VF_ENGINE_MODE"] = "mock"

    from .pipeline import AssemblyInput, assemble_module, build_delivery_zip, render_job

    sb = Storyboard.model_validate_json(args.storyboard.read_text())
    brand = BrandSpec.model_validate_json(args.brand.read_text()) if args.brand else BrandSpec()
    images = sorted(p for p in args.assets.iterdir() if p.suffix.lower() in IMAGE_EXTS)
    by_id = {p.stem: p for p in images} | {f"IMG{i}": p for i, p in enumerate(images, 1)}
    lexicon = [LexiconRule(term=e.term, ipa=e.ipa, respelling=e.respelling) for e in sb.lexicon]
    cache = args.cache.resolve()
    presenter = AssetRef(asset_id="PRESENTER", sha256=_sha(args.presenter), url=args.presenter.resolve().as_uri()) \
        if args.presenter else None

    def make_spec(m, s) -> SegmentRenderSpec:
        img = by_id.get(s.asset_id or "")
        seed = int.from_bytes(hashlib.sha256(f"{args.project_id}:{m.order}:{s.order}".encode()).digest()[:4],
                              "big") & 0x7FFFFFFF   # same visual slot -> same clip, across languages
        return stamp_hashes(SegmentRenderSpec(
            project_id=args.project_id, module_order=m.order, segment_order=s.order, template=s.template,
            narration=s.narration, on_screen_title=s.on_screen_title, on_screen_bullets=s.on_screen_bullets,
            motion_prompt=s.motion_prompt, negative_prompt=s.negative_prompt, focus_region=s.focus_region,
            seed=seed, brand=brand, lexicon=lexicon,
            voice=VoiceSpec(engine="mock" if args.mock else args.engine, voice_id=args.voice, language=sb.language),
            asset=AssetRef(asset_id=s.asset_id, sha256=_sha(img), url=img.resolve().as_uri()) if img else None,
            presenter=presenter))

    slots = {(m.order, s.order): make_spec(m, s) for m in sb.modules for s in m.segments}
    todo: dict[str, SegmentRenderSpec] = {}
    for spec in slots.values():
        seg_mp4 = cache / "segments" / f"{spec.segment_hash}.mp4"
        if seg_mp4.exists() or spec.segment_hash in todo:
            continue
        audio = cache / "audio" / f"{spec.audio_hash}.wav"
        clip = cache / "clips" / f"{spec.visual_hash}.mp4"
        spec.output_put_url = seg_mp4.as_uri()
        spec.srt_put_url = seg_mp4.with_suffix(".srt").as_uri()
        spec.audio_get_url, spec.audio_put_url = (audio.as_uri(), "") if audio.exists() else ("", audio.as_uri())
        spec.clip_get_url, spec.clip_put_url = (clip.as_uri(), "") if clip.exists() else ("", clip.as_uri())
        todo[spec.segment_hash] = spec

    print(f"{len(slots)} segments, {len(slots) - len(todo)} cached, {len(todo)} to render")
    if todo:
        res = render_job(RenderJob(batch_id="concierge", org_id="local", kind="full", callback_url="",
                                   segments=list(todo.values())))
        failed = [r for r in res.results if r.status == "failed"]
        for r in failed:
            print("FAILED", r.segment_hash[:12], r.error[:300])
        if failed:
            raise SystemExit(f"{len(failed)} segment(s) failed; fix and re-run (successful ones are cached)")

    assembled = []
    for m in sb.modules:
        inputs = []
        for s in m.segments:
            mp4 = cache / "segments" / f"{slots[(m.order, s.order)].segment_hash}.mp4"
            inputs.append(AssemblyInput(title=s.on_screen_title or m.title, mp4_url=mp4.as_uri(),
                                        srt_url=mp4.with_suffix(".srt").as_uri()))
        am = assemble_module(inputs, args.out / sb.language, f"Module {m.order}: {m.title}",
                             f"{m.order:02d}-{_slug(m.title)}")
        assembled.append((m.order, m.title, am))
        print(f"Module {m.order}: {am.duration / 60:.1f} min -> {am.path}")
    zpath = args.out / f"{_slug(sb.project_title)}-{sb.language}.zip"
    manifest = build_delivery_zip(assembled, zpath, sb.project_title, sb.language)
    print(f"Delivered {manifest['total_duration_s'] / 60:.1f} min -> {zpath}")


if __name__ == "__main__":
    main()
