"""Talking presenter from one photo + the narration audio.

Important: LivePortrait animates a portrait from a *driving video*; it does not
lip-sync to audio by itself. The production chain is therefore:

  1. LivePortrait: presenter photo + a stock "neutral talking" driving clip
     (head motion, blinks, micro-expressions) -> natural idle-talking clip,
     looped/trimmed to the narration length.
  2. Audio-driven lip-sync model (e.g. MuseTalk or LatentSync) re-renders the
     mouth region to match the narration.

Both steps are external repos invoked as subprocesses, configured by env vars
so the model choice can change without touching the pipeline.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .ffmpeg import fit_16x9, pan_zoom, probe_duration

LIVEPORTRAIT_DIR = os.environ.get("VF_LIVEPORTRAIT_DIR", "/opt/LivePortrait")
LIPSYNC_CMD = os.environ.get(
    "VF_LIPSYNC_CMD",
    # {video} {audio} {out} are substituted. Default assumes a MuseTalk wrapper script.
    "python /opt/lipsync/run.py --video {video} --audio {audio} --out {out}",
)
DRIVING_CLIP = os.environ.get("VF_DRIVING_CLIP", "/opt/assets/driving_talking_neutral.mp4")


def _run(cmd: list[str] | str, cwd: str | None = None) -> None:
    p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"presenter step failed: {cmd}\n{p.stderr[-3000:]}")


def generate_presenter(photo: Path, narration: Path, out: Path) -> Path:
    duration = probe_duration(narration)
    if os.environ.get("VF_ENGINE_MODE") == "mock":
        fitted = fit_16x9(photo, out.with_suffix(".fit.jpg"))
        pan_zoom(fitted.path, out, duration, None, zmax=1.05)
        return out

    work = out.parent / (out.stem + "_lp")
    work.mkdir(exist_ok=True)
    # 1) LivePortrait: photo + driving clip -> animated head (writes into work/)
    _run(["python", "inference.py", "-s", str(photo), "-d", DRIVING_CLIP, "-o", str(work),
          "--flag-crop-driving-video"], cwd=LIVEPORTRAIT_DIR)
    animated = max(work.glob("*.mp4"), key=lambda p: p.stat().st_size)
    # Loop the idle-talk clip to narration length
    looped = work / "looped.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(animated),
                    "-t", f"{duration:.3f}", "-an", "-c:v", "libx264", "-crf", "16", str(looped)],
                   check=True)
    # 2) Audio-driven lip-sync over the looped clip
    _run(LIPSYNC_CMD.format(video=looped, audio=narration, out=out))
    return out
