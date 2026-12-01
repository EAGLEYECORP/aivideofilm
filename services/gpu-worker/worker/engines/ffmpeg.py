"""FFmpeg + Pillow compositing: slides, pan/zoom, callouts, retiming, assembly.

Every segment is encoded with identical stream parameters so modules can be
concatenated with stream copy (no re-encode); only the audio is re-encoded
once per module for two-pass -16 LUFS loudness normalization.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H, FPS = 1920, 1080, 24
LEAD_IN_S, TAIL_S = 0.25, 0.40      # breathing room around narration
TARGET_LUFS, TARGET_TP, TARGET_LRA = -16.0, -1.5, 11.0

VIDEO_ARGS = ["-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-preset",
              os.environ.get("VF_X264_PRESET", "veryfast"), "-crf", "20", "-r", str(FPS),
              "-g", str(FPS * 2), "-keyint_min", str(FPS * 2), "-sc_threshold", "0",
              # JPEG sources decode as full-range (yuvj420p); always deliver limited-range BT.709
              # so every segment matches for stream-copy concat and players show correct blacks.
              "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
AUDIO_ARGS = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]

FONT_CANDIDATES = {
    "bold": ["/usr/share/fonts/opentype/inter/Inter-Bold.otf",
             "/usr/share/fonts/truetype/inter/Inter-Bold.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "regular": ["/usr/share/fonts/opentype/inter/Inter-Regular.otf",
                "/usr/share/fonts/truetype/inter/Inter-Regular.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
}


class FFmpegError(RuntimeError):
    pass


def run(args: list[str], cwd: Optional[Path] = None) -> str:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args]
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        raise FFmpegError(f"ffmpeg failed ({p.returncode}): {' '.join(cmd)}\n{p.stderr[-4000:]}")
    return p.stderr


def probe_duration(path: Path) -> float:
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json",
                        str(path)], capture_output=True, text=True, check=True)
    return float(json.loads(p.stdout)["format"]["duration"])


def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES[kind]:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


# --------------------------------------------------------------------------- #
# Still-image preparation
# --------------------------------------------------------------------------- #

@dataclass
class Fitted:
    path: Path
    # Mapping from normalized source coords to normalized canvas coords
    ox: float
    oy: float
    sx: float
    sy: float

    def map_region(self, x, y, w, h):
        return self.ox + x * self.sx, self.oy + y * self.sy, w * self.sx, h * self.sy


def fit_16x9(src: Path, out: Path, scale: int = 2) -> Fitted:
    """Fit any image on a 16:9 canvas (2x output res for clean zooms) with a
    blurred cover background, so portrait product shots don't get cropped."""
    cw, ch = W * scale, H * scale
    img = Image.open(src).convert("RGB")
    bg = img.copy()
    r = max(cw / bg.width, ch / bg.height)
    bg = bg.resize((int(bg.width * r) + 1, int(bg.height * r) + 1), Image.LANCZOS)
    bg = bg.crop(((bg.width - cw) // 2, (bg.height - ch) // 2, (bg.width - cw) // 2 + cw,
                  (bg.height - ch) // 2 + ch)).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", bg.size, (0, 0, 0)), 0.35)
    r = min(cw / img.width, ch / img.height)
    fg = img.resize((int(img.width * r), int(img.height * r)), Image.LANCZOS)
    ox, oy = (cw - fg.width) // 2, (ch - fg.height) // 2
    bg.paste(fg, (ox, oy))
    bg.save(out, quality=94)
    return Fitted(out, ox / cw, oy / ch, fg.width / cw, fg.height / ch)


def draw_callout(fitted: Path, out: Path, region: tuple[float, float, float, float],
                 color: str, title: str = "") -> None:
    img = Image.open(fitted).convert("RGB")
    d = ImageDraw.Draw(img, "RGBA")
    x, y, w, h = region
    box = [x * img.width, y * img.height, (x + w) * img.width, (y + h) * img.height]
    # Dim everything except the callout
    dim = Image.new("RGBA", img.size, (0, 0, 0, 110))
    ImageDraw.Draw(dim).rounded_rectangle(box, radius=18, fill=(0, 0, 0, 0))
    img.paste(dim, (0, 0), dim)
    d = ImageDraw.Draw(img, "RGBA")
    d.rounded_rectangle(box, radius=18, outline=hex_rgb(color) + (255,), width=max(6, img.width // 480))
    if title:
        f = font("bold", img.width // 40)
        tw = d.textlength(title, font=f)
        tx = min(max(box[0], 24), img.width - tw - 48)
        ty = box[1] - f.size * 1.9 if box[1] > f.size * 2.2 else box[3] + 16
        d.rounded_rectangle([tx - 20, ty - 10, tx + tw + 20, ty + f.size * 1.35], radius=12,
                            fill=hex_rgb(color) + (235,))
        d.text((tx, ty), title, font=f, fill=(255, 255, 255))
    img.save(out, quality=94)


def render_slides(out_dir: Path, title: str, bullets: list[str], brand, has_pip: bool,
                  logo: Optional[Path] = None) -> list[Path]:
    """Render progressive-reveal slide frames: title only, then +1 bullet each."""
    bg, accent, fg = hex_rgb(brand.primary_color), hex_rgb(brand.accent_color), hex_rgb(brand.text_color)
    f_title, f_bullet = font("bold", 76), font("regular", 46)
    right_margin = 620 if has_pip else 160
    max_chars = 34 if has_pip else 52
    frames = []
    for n in range(0, len(bullets) + 1):
        img = Image.new("RGB", (W, H), bg)
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, 18, H], fill=accent)
        y = 150
        for line in textwrap.wrap(title or " ", width=max_chars - 6)[:3]:
            d.text((140, y), line, font=f_title, fill=fg)
            y += 96
        d.rectangle([140, y + 18, 340, y + 26], fill=accent)
        y += 90
        for b in bullets[:n]:
            lines = textwrap.wrap(b, width=max_chars)[:3]
            d.ellipse([146, y + 18, 168, y + 40], fill=accent)
            for line in lines:
                d.text((200, y), line, font=f_bullet, fill=fg)
                y += 62
            y += 30
        if logo and logo.exists():
            lg = Image.open(logo).convert("RGBA")
            lg.thumbnail((260, 110))
            img.paste(lg, (W - lg.width - (right_margin if has_pip else 80), H - lg.height - 60), lg)
        p = out_dir / f"slide_{n}.png"
        img.save(p)
        frames.append(p)
    return frames if bullets else frames[:1]


# --------------------------------------------------------------------------- #
# Video primitives (all output W x H @ FPS, silent; audio is muxed in compose)
# --------------------------------------------------------------------------- #

def _ease(expr_t: str, total: str) -> str:
    p = f"min({expr_t}/{total},1)"
    return f"({p}*{p}*(3-2*{p}))"   # smoothstep


def pan_zoom(src: Path, out: Path, duration: float, focus: Optional[tuple[float, float, float, float]],
             zmax: float = 1.35, zoom_portion: float = 0.75, is_video: bool = False,
             label_bias: float = 0.0) -> None:
    """Ken Burns: ease from the full frame into the focus region (or a gentle
    centered push-in). Works on stills (looped) and on videos (frame-by-frame)."""
    if focus:
        x, y, w, h = focus
        # Region ends up filling ~55% of the frame, leaving room for the callout label.
        zmax = max(1.05, min(2.2, 0.55 / max(w, h)))
        cx, cy = x + w / 2, y + h / 2 - label_bias  # shift up to keep a callout label in frame
    else:
        cx, cy = 0.5, 0.5
    n = max(1, int(duration * FPS))
    e = _ease("on", f"{max(1, int(n * zoom_portion))}")
    z = f"1+({zmax}-1)*{e}"
    xe = f"max(0,min(iw-iw/zoom,{cx}*iw-iw/zoom/2))"
    ye = f"max(0,min(ih-ih/zoom,{cy}*ih-ih/zoom/2))"
    inp = ["-i", str(src)] if is_video else ["-loop", "1", "-framerate", str(FPS), "-i", str(src)]
    vf = (f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},"
          f"zoompan=z='{z}':x='{xe}':y='{ye}':d=1:s={W}x{H}:fps={FPS},setsar=1")
    run([*inp, "-t", f"{duration:.3f}", "-vf", vf, "-an", *VIDEO_ARGS, str(out)])


def callout_video(base: Path, boxed: Path, out: Path, duration: float,
                  focus: tuple[float, float, float, float]) -> None:
    """Full frame -> callout box fades in -> eased zoom into the region."""
    tmp = out.with_name(out.stem + "_fade.mp4")
    fade_at = min(0.8, duration * 0.2)
    run(["-loop", "1", "-framerate", str(FPS), "-t", f"{duration:.3f}", "-i", str(base),
         "-loop", "1", "-framerate", str(FPS), "-t", f"{duration:.3f}", "-i", str(boxed),
         "-filter_complex",
         f"[1:v]format=rgba,fade=t=in:st={fade_at}:d=0.5:alpha=1[b];[0:v][b]overlay=format=auto,"
         f"scale={W * 2}:{H * 2},setsar=1[v]",
         "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
         "-pix_fmt", "yuv420p", str(tmp)])
    # Zoom starts after the box is visible
    pan_zoom(tmp, out, duration, focus, is_video=True, zoom_portion=0.85, label_bias=0.05)
    tmp.unlink(missing_ok=True)


def slides_video(frames: list[Path], out: Path, duration: float) -> None:
    """Hold title, then reveal bullets at evenly spaced points."""
    if len(frames) == 1:
        run(["-loop", "1", "-framerate", str(FPS), "-t", f"{duration:.3f}", "-i", str(frames[0]),
             "-vf", f"scale={W}:{H},setsar=1", "-an", *VIDEO_ARGS, str(out)])
        return
    title_hold = min(2.0, duration * 0.2)
    per = (duration - title_hold) / (len(frames) - 1)
    lst = out.with_suffix(".txt")
    lines = [f"file '{frames[0].resolve()}'", f"duration {title_hold:.3f}"]
    for f in frames[1:]:
        lines += [f"file '{f.resolve()}'", f"duration {per:.3f}"]
    lines.append(f"file '{frames[-1].resolve()}'")  # concat demuxer quirk: repeat last frame
    lst.write_text("\n".join(lines) + "\n")
    run(["-f", "concat", "-safe", "0", "-i", str(lst), "-t", f"{duration:.3f}",
         "-vf", f"fps={FPS},scale={W}:{H},setsar=1", "-an", *VIDEO_ARGS, str(out)])
    lst.unlink(missing_ok=True)


def fit_clip(src: Path, out: Path, duration: float, max_slowdown: float = 1.5) -> None:
    """Retime a short diffusion clip to the narration length.

    Strategy: slow down up to ``max_slowdown`` (motion still reads as natural),
    then ping-pong loop (forward+reverse) for anything longer, so there is
    never a visible jump cut back to frame 0.
    """
    L = probe_duration(src)
    slow = min(max_slowdown, max(1.0, duration / L))
    vf_base = (f"setpts={slow:.4f}*PTS,fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,"
               f"crop={W}:{H},setsar=1")
    if L * slow >= duration:
        run(["-i", str(src), "-t", f"{duration:.3f}", "-vf", vf_base, "-an", *VIDEO_ARGS, str(out)])
        return
    pp = out.with_name(out.stem + "_pp.mp4")
    run(["-i", str(src), "-filter_complex", f"[0:v]{vf_base},split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]",
         "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14",
         "-pix_fmt", "yuv420p", str(pp)])
    run(["-stream_loop", "-1", "-i", str(pp), "-t", f"{duration:.3f}", "-an", *VIDEO_ARGS, str(out)])
    pp.unlink(missing_ok=True)


def fill_frame(src: Path, out: Path, duration: float) -> None:
    """Scale/crop a presenter clip to full frame, looping if short."""
    run(["-stream_loop", "-1", "-i", str(src), "-t", f"{duration:.3f}",
         "-vf", f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1",
         "-an", *VIDEO_ARGS, str(out)])


# --------------------------------------------------------------------------- #
# Segment composition
# --------------------------------------------------------------------------- #

def _ass_color(hex_color: str, alpha: int = 0) -> str:
    r, g, b = hex_rgb(hex_color)
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def compose_segment(visual: Path, narration_wav: Path, out: Path, *, srt: Optional[Path],
                    brand, pip: Optional[Path] = None, lower_third: str = "",
                    logo: Optional[Path] = None) -> float:
    """Mux visual + narration (+PiP, lower third, logo, burned captions)."""
    audio_d = probe_duration(narration_wav)
    total = LEAD_IN_S + audio_d + TAIL_S
    inputs = ["-i", str(visual), "-i", str(narration_wav)]
    chains, last = [], "[0:v]"
    idx = 2
    if pip:
        inputs += ["-stream_loop", "-1", "-i", str(pip)]
        pw = 440
        chains.append(
            f"[{idx}:v]fps={FPS},scale={pw}:{pw}:force_original_aspect_ratio=increase,crop={pw}:{pw},"
            f"format=rgba,geq=lum='p(X,Y)':a='if(lte(hypot(X-{pw / 2},Y-{pw / 2}),{pw / 2 - 2}),255,0)'[pip]")
        chains.append(f"{last}[pip]overlay=W-w-70:H-h-190:shortest=0[v{idx}]")
        last, idx = f"[v{idx}]", idx + 1
    if logo and logo.exists():
        inputs += ["-i", str(logo)]
        chains.append(f"[{idx}:v]scale=-1:64[lg]")
        chains.append(f"{last}[lg]overlay=W-w-48:40[v{idx}]")
        last, idx = f"[v{idx}]", idx + 1
    if lower_third:
        safe = lower_third.replace("\\", "\\\\").replace(":", "\\:").replace("'", "’")
        fontfile = next((p for p in FONT_CANDIDATES["bold"] if Path(p).exists()), "")
        chains.append(
            # Sits above the caption zone; visible for the first 6 s of the segment.
            f"{last}drawbox=x=0:y=ih-330:w=iw*0.55:h=96:color={brand.primary_color}@0.82:t=fill:enable='lt(t,6)',"
            f"drawbox=x=0:y=ih-330:w=12:h=96:color={brand.accent_color}:t=fill:enable='lt(t,6)',"
            f"drawtext=fontfile='{fontfile}':text='{safe}':x=48:y=h-306:fontsize=44:fontcolor=white:"
            f"enable='lt(t,6)'[vlt]")
        last = "[vlt]"
    if srt and brand.caption_style == "burned":
        style = (f"FontName={brand.font_family},FontSize=15,PrimaryColour=&H00FFFFFF,"
                 f"BackColour={_ass_color('#000000', 0x60)},BorderStyle=4,Outline=0,Shadow=0,"
                 f"MarginV=28,Alignment=2")
        srt_path = str(srt).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        chains.append(f"{last}subtitles='{srt_path}':force_style='{style}'[vsub]")
        last = "[vsub]"
    chains.append(f"{last}tpad=stop_mode=clone:stop_duration=1,trim=duration={total:.3f},setpts=PTS-STARTPTS,"
                  f"scale=out_range=tv:out_color_matrix=bt709,format=yuv420p[vout]")
    lead_ms = int(LEAD_IN_S * 1000)
    chains.append(f"[1:a]aresample=48000,aformat=channel_layouts=stereo,adelay={lead_ms}|{lead_ms},"
                  f"apad=whole_dur={total:.3f}[aout]")
    run([*inputs, "-filter_complex", ";".join(chains), "-map", "[vout]", "-map", "[aout]",
         "-t", f"{total:.3f}", *VIDEO_ARGS, *AUDIO_ARGS, "-movflags", "+faststart", str(out)])
    return total


# --------------------------------------------------------------------------- #
# SRT utilities
# --------------------------------------------------------------------------- #

_TS = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)")


def ts_to_s(ts: str) -> float:
    h, m, s, ms = map(int, _TS.match(ts.strip()).groups())
    return h * 3600 + m * 60 + s + ms / 1000


def s_to_ts(s: float) -> str:
    s = max(0.0, s)
    ms = int(round(s * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def parse_srt(text: str) -> list[tuple[float, float, str]]:
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().splitlines()
        if len(lines) >= 2 and "-->" in lines[1]:
            a, b = lines[1].split("-->")
            cues.append((ts_to_s(a), ts_to_s(b), "\n".join(lines[2:])))
    return cues


def write_srt(cues: list[tuple[float, float, str]]) -> str:
    return "\n".join(f"{i}\n{s_to_ts(a)} --> {s_to_ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(cues, 1))


def shift_srt(text: str, offset: float) -> list[tuple[float, float, str]]:
    return [(a + offset, b + offset, t) for a, b, t in parse_srt(text)]


# --------------------------------------------------------------------------- #
# Assembly
# --------------------------------------------------------------------------- #

def concat_copy(parts: list[Path], out: Path) -> None:
    lst = out.with_suffix(".concat.txt")
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    run(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)])
    lst.unlink(missing_ok=True)


def loudnorm_two_pass(src: Path, out: Path, chapters: Optional[Path] = None,
                      title: str = "") -> dict:
    """EBU R128 two-pass normalization to -16 LUFS; video stream is copied."""
    # Pass 1: measure. The JSON stats block is printed at info level, so call ffmpeg directly.
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(src), "-af",
                        f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}:print_format=json",
                        "-f", "null", "-"], capture_output=True, text=True)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr, re.S)
    if not m:
        raise FFmpegError("loudnorm analysis failed:\n" + p.stderr[-2000:])
    st = json.loads(m.group(0))
    af = (f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}:measured_I={st['input_i']}:"
          f"measured_TP={st['input_tp']}:measured_LRA={st['input_lra']}:measured_thresh={st['input_thresh']}:"
          f"offset={st['target_offset']}:linear=true,aresample=48000")
    args = ["-i", str(src)]
    if chapters:
        args += ["-i", str(chapters), "-map_metadata", "1", "-map_chapters", "1"]
    args += ["-map", "0:v", "-map", "0:a", "-c:v", "copy", "-af", af, *AUDIO_ARGS]
    if title:
        args += ["-metadata", f"title={title}"]
    run([*args, "-movflags", "+faststart", str(out)])
    return st


def ffmetadata_chapters(chapters: list[tuple[float, float, str]], title: str = "") -> str:
    out = [";FFMETADATA1"]
    if title:
        out.append(f"title={_meta_escape(title)}")
    for a, b, t in chapters:
        out += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(a * 1000)}", f"END={int(b * 1000)}",
                f"title={_meta_escape(t)}"]
    return "\n".join(out) + "\n"


def _meta_escape(s: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", s)
