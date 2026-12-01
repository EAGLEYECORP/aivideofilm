"""Image-to-video product showcase clips (LTX-Video or Wan 2.2 via diffusers).

Clips are rendered at a fixed length (CLIP_SECONDS) regardless of narration
length and retimed during composition, which keeps them cacheable across
script edits and language versions.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from .ffmpeg import FPS, fit_16x9, pan_zoom

ENGINE = os.environ.get("VF_I2V_ENGINE", "ltx")          # ltx | wan
CLIP_SECONDS = float(os.environ.get("VF_I2V_SECONDS", "5"))
LTX_MODEL = os.environ.get("VF_LTX_MODEL", "Lightricks/LTX-Video")
WAN_MODEL = os.environ.get("VF_WAN_MODEL", "Wan-AI/Wan2.2-I2V-A14B-Diffusers")

DEFAULT_NEGATIVE = ("text, watermark, logo, subtitles, hands, people, deformed product, warped geometry, "
                    "extra parts, flicker, low quality, blurry, jpeg artifacts")


@lru_cache(maxsize=1)
def _pipe():
    import torch  # type: ignore
    if ENGINE == "wan":
        from diffusers import WanImageToVideoPipeline  # type: ignore
        pipe = WanImageToVideoPipeline.from_pretrained(WAN_MODEL, torch_dtype=torch.bfloat16)
    else:
        from diffusers import LTXImageToVideoPipeline  # type: ignore
        pipe = LTXImageToVideoPipeline.from_pretrained(LTX_MODEL, torch_dtype=torch.bfloat16)
    pipe.to("cuda")
    return pipe


def _frames_for(engine: str) -> tuple[int, int, int, int]:
    """(num_frames, fps, width, height) respecting each model's constraints."""
    if engine == "wan":
        fps = 16
        n = int(CLIP_SECONDS * fps) // 4 * 4 + 1      # Wan wants 4k+1 frames
        return n, fps, 1280, 720
    fps = 24
    n = int(CLIP_SECONDS * fps) // 8 * 8 + 1          # LTX wants 8k+1 frames
    return n, fps, 1216, 704                           # LTX: dims divisible by 32


def generate_clip(image: Path, prompt: str, negative: str, seed: int, out: Path,
                  style_suffix: str = "") -> Path:
    if os.environ.get("VF_ENGINE_MODE") == "mock":
        fitted = fit_16x9(image, out.with_suffix(".fit.jpg"))
        pan_zoom(fitted.path, out, CLIP_SECONDS, None, zmax=1.12)
        return out

    import torch  # type: ignore
    from diffusers.utils import export_to_video, load_image  # type: ignore

    n, fps, w, h = _frames_for(ENGINE)
    fitted = fit_16x9(image, out.with_suffix(".fit.jpg"), scale=1)
    img = load_image(str(fitted.path)).resize((w, h))
    full_prompt = ", ".join(p for p in [prompt.strip(), style_suffix.strip(),
                                        "product stays exactly the same shape and color"] if p)
    gen = torch.Generator(device="cuda").manual_seed(seed)
    result = _pipe()(image=img, prompt=full_prompt,
                     negative_prompt=", ".join(x for x in [negative, DEFAULT_NEGATIVE] if x),
                     width=w, height=h, num_frames=n, generator=gen,
                     num_inference_steps=int(os.environ.get("VF_I2V_STEPS", "40")))
    export_to_video(result.frames[0], str(out), fps=fps)
    return out


__all__ = ["generate_clip", "CLIP_SECONDS", "FPS"]
