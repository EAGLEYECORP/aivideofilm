"""End-to-end pipeline test in mock mode: real FFmpeg, stand-in models."""

import json
import re
import subprocess
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from vf_contracts import (AssetRef, BrandSpec, FocusRegion, LexiconRule, RenderJob, SegmentRenderSpec,
                          Template, VoiceSpec, stamp_hashes)
from worker import pipeline
from worker.engines import captions, ffmpeg as fx, tts


@pytest.fixture(autouse=True)
def mock_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("VF_ENGINE_MODE", "mock")
    monkeypatch.setenv("VF_X264_PRESET", "ultrafast")
    monkeypatch.setattr(pipeline, "SCRATCH_ROOT", str(tmp_path))


def make_image(path: Path, w: int, h: int, color) -> Path:
    img = Image.new("RGB", (w, h), color)
    d = ImageDraw.Draw(img)
    d.rectangle([w * 0.3, h * 0.3, w * 0.7, h * 0.7], fill=(240, 240, 240))
    img.save(path)
    return path


def url(p: Path) -> str:
    return p.resolve().as_uri()


def spec(store: Path, assets: dict, template: Template, order: int, **kw) -> SegmentRenderSpec:
    s = SegmentRenderSpec(project_id="p1", module_order=1, segment_order=order, template=template,
                          narration=kw.pop("narration", "Prime the X200 pump before every use. "
                                           "Check the HbA1c reading on the panel."),
                          voice=VoiceSpec(engine="mock"), brand=BrandSpec(),
                          lexicon=[LexiconRule(term="HbA1c", ipa="eɪtʃ biː eɪ wʌn siː"),
                                   LexiconRule(term="unused", ipa="x")], **kw)
    stamp_hashes(s)
    h = s.segment_hash
    s.output_put_url = url(store / f"seg/{h}.mp4")
    s.srt_put_url = url(store / f"seg/{h}.srt")
    s.audio_put_url = url(store / f"audio/{s.audio_hash}.wav")
    s.clip_put_url = url(store / f"clips/{s.visual_hash}.mp4")
    return s


def test_tts_lexicon_markup():
    rules = [LexiconRule(term="HbA1c", ipa="/eɪtʃ biː/"), LexiconRule(term="A1", ipa="eɪ wʌn")]
    out = tts.apply_lexicon_kokoro("Your hba1c and A1 values", rules)
    assert out == "Your [HbA1c](/eɪtʃ biː/) and [A1](/eɪ wʌn/) values"


def test_caption_alignment_keeps_script_words():
    script = "Check the HbA1c value now.".split()
    heard = [("Check", 0.0, 0.3), ("the", 0.3, 0.4), ("H", 0.4, 0.6), ("B", 0.6, 0.7),
             ("A1C", 0.7, 1.0), ("value", 1.0, 1.4), ("now.", 1.4, 1.8)]
    timed = captions.align(script, heard, 2.0)
    assert [w for w, _, _ in timed] == script
    assert timed[2][1] == pytest.approx(0.4) and timed[2][2] == pytest.approx(1.0)
    assert timed[-1][2] == pytest.approx(1.8)


def test_lexicon_only_relevant_rules_affect_hash(tmp_path):
    a = spec(tmp_path, {}, Template.SLIDE_PRESENTER_PIP, 1)
    b = a.model_copy(deep=True)
    b.lexicon.append(LexiconRule(term="Zeta", ipa="zeɪtə"))
    stamp_hashes(b)
    assert a.audio_hash == b.audio_hash  # 'Zeta' isn't in narration
    assert [r.term for r in a.lexicon] == ["HbA1c"]


def test_render_all_templates_cache_and_assemble(tmp_path):
    store = tmp_path / "store"
    product = make_image(tmp_path / "product.jpg", 900, 1200, (30, 90, 160))   # portrait
    ui = make_image(tmp_path / "ui.png", 1600, 1000, (20, 20, 20))
    face = make_image(tmp_path / "face.jpg", 800, 800, (180, 140, 120))
    A = lambda p, i: AssetRef(asset_id=i, sha256=i * 8, url=url(p))  # noqa: E731

    specs = [
        spec(store, {}, Template.AI_SHOWCASE, 1, asset=A(product, "IMG1"),
             motion_prompt="slow orbit", on_screen_title="Meet the X200"),
        spec(store, {}, Template.SLIDE_PRESENTER_PIP, 2, presenter=A(face, "FACE"),
             on_screen_title="Priming steps", on_screen_bullets=["Open valve", "Run 10 s", "Close"]),
        spec(store, {}, Template.DIAGRAM_CALLOUT, 3, asset=A(ui, "IMG2"),
             focus_region=FocusRegion(x=0.6, y=0.1, w=0.3, h=0.25), on_screen_title="Status panel"),
        spec(store, {}, Template.KEN_BURNS, 4, asset=A(ui, "IMG2"), on_screen_title="Status panel"),
        spec(store, {}, Template.FULL_PRESENTER, 5, presenter=A(face, "FACE"),
             narration="That is everything. See you in the next module."),
    ]
    job = RenderJob(batch_id="b1", org_id="o1", kind="full", callback_url="", segments=specs)
    res = pipeline.render_job(job)
    assert [r.status for r in res.results] == ["rendered"] * 5, [r.error for r in res.results]

    for s, r in zip(specs, res.results):
        mp4 = store / f"seg/{s.segment_hash}.mp4"
        assert mp4.exists()
        assert abs(fx.probe_duration(mp4) - r.duration_s) < 0.15
        streams = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(mp4)],
            capture_output=True, text=True).stdout)["streams"]
        v = next(x for x in streams if x["codec_type"] == "video")
        assert (v["width"], v["height"], v["pix_fmt"]) == (1920, 1080, "yuv420p")
        assert v.get("color_range") == "tv" and v.get("color_space") == "bt709"
        cues = fx.parse_srt((store / f"seg/{s.segment_hash}.srt").read_text())
        assert cues and cues[0][0] >= fx.LEAD_IN_S - 0.01
    # Scratch purged
    assert not list(tmp_path.glob("vf_b1_*"))

    # Re-render after a script edit on the showcase segment: audio changes, clip is reused.
    edited = spec(store, {}, Template.AI_SHOWCASE, 1, asset=A(product, "IMG1"), motion_prompt="slow orbit",
                  on_screen_title="Meet the X200", narration="The new X200 now primes in half the time.")
    assert edited.visual_hash == specs[0].visual_hash and edited.audio_hash != specs[0].audio_hash
    clip = store / f"clips/{edited.visual_hash}.mp4"
    mtime = clip.stat().st_mtime_ns
    edited.clip_get_url = url(clip)
    r = pipeline.render_job(RenderJob(batch_id="b2", org_id="o1", kind="rerender", callback_url="",
                                      segments=[edited])).results[0]
    assert r.status == "rendered", r.error
    assert clip.stat().st_mtime_ns == mtime  # not regenerated

    # Assemble module 1 (CPU path) and package
    final_specs = [edited] + specs[1:]
    inputs = [pipeline.AssemblyInput(title=s.on_screen_title or "Wrap-up",
                                     mp4_url=url(store / f"seg/{s.segment_hash}.mp4"),
                                     srt_url=url(store / f"seg/{s.segment_hash}.srt")) for s in final_specs]
    out = tmp_path / "out"
    mod = pipeline.assemble_module(inputs, out, "Module 1: Meet the X200", "01-meet-the-x200")
    seg_total = sum(fx.probe_duration(store / f"seg/{s.segment_hash}.mp4") for s in final_specs)
    assert abs(mod.duration - seg_total) < 0.5

    # Integrated loudness within 1 LU of -16 LUFS
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(mod.path), "-af", "ebur128",
                        "-f", "null", "-"], capture_output=True, text=True)
    lufs = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", p.stderr)[-1])
    assert abs(lufs - fx.TARGET_LUFS) <= 1.0, lufs

    # Chapters: the two "Status panel" segments merge into one chapter
    chapters = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json",
                                          str(mod.path)], capture_output=True, text=True).stdout)["chapters"]
    assert [c["tags"]["title"] for c in chapters] == ["Meet the X200", "Priming steps", "Status panel",
                                                      "Wrap-up"]
    cues = fx.parse_srt(mod.srt_path.read_text())
    assert cues[-1][1] <= mod.duration + 0.05 and cues == sorted(cues)

    manifest = pipeline.build_delivery_zip([(1, "Meet the X200", mod)], out / "delivery.zip", "X200", "en")
    with zipfile.ZipFile(out / "delivery.zip") as z:
        assert set(z.namelist()) == {"en/01-meet-the-x200.mp4", "en/01-meet-the-x200.srt", "manifest.json"}
    assert manifest["total_duration_s"] == pytest.approx(mod.duration, abs=0.01)
