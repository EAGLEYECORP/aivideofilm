"""Captions: the *script* text, timed by faster-whisper word timestamps.

Whisper is only used for timing. Displaying Whisper's transcript would put
mis-heard jargon on screen ("H B A one C" instead of "HbA1c"), so script words
are aligned onto Whisper's words with difflib and unmatched words are
interpolated between their matched neighbours.
"""

from __future__ import annotations

import difflib
import os
import re
from functools import lru_cache
from pathlib import Path

from .ffmpeg import probe_duration, write_srt

MAX_CHARS_PER_LINE = 42
MAX_LINES = 2
MAX_CUE_S = 6.0


def _norm(w: str) -> str:
    return re.sub(r"[^\w]", "", w.lower())


@lru_cache(maxsize=1)
def _whisper():
    from faster_whisper import WhisperModel  # type: ignore
    device = os.environ.get("VF_WHISPER_DEVICE", "cuda")
    return WhisperModel(os.environ.get("VF_WHISPER_MODEL", "large-v3"), device=device,
                        compute_type="float16" if device == "cuda" else "int8")


def whisper_words(audio: Path, language: str) -> list[tuple[str, float, float]]:
    segments, _ = _whisper().transcribe(str(audio), language=language.split("-")[0],
                                        word_timestamps=True, vad_filter=False, beam_size=5)
    return [(w.word.strip(), w.start, w.end) for s in segments for w in (s.words or [])]


def even_timing(words: list[str], duration: float) -> list[tuple[str, float, float]]:
    """Fallback: distribute words by character length across the audio."""
    weights = [len(w) + 1 for w in words]
    total = sum(weights) or 1
    out, t = [], 0.0
    for w, k in zip(words, weights):
        d = duration * k / total
        out.append((w, t, t + d))
        t += d
    return out


def align(script_words: list[str], heard: list[tuple[str, float, float]],
          duration: float) -> list[tuple[str, float, float]]:
    if not heard:
        return even_timing(script_words, duration)
    sm = difflib.SequenceMatcher(a=[_norm(w) for w in script_words], b=[_norm(h[0]) for h in heard],
                                 autojunk=False)
    times: list[tuple[float, float] | None] = [None] * len(script_words)
    for a, b, size in sm.get_matching_blocks():
        for k in range(size):
            times[a + k] = (heard[b + k][1], heard[b + k][2])
    # Interpolate gaps
    i = 0
    while i < len(times):
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < len(times) and times[j] is None:
            j += 1
        start = times[i - 1][1] if i > 0 else 0.0
        end = times[j][0] if j < len(times) else duration
        step = max(0.0, end - start) / (j - i)
        for k in range(i, j):
            times[k] = (start + step * (k - i), start + step * (k - i + 1))
        i = j
    return [(w, t[0], t[1]) for w, t in zip(script_words, times)]  # type: ignore[index]


def to_cues(timed: list[tuple[str, float, float]], offset: float = 0.0) -> list[tuple[float, float, str]]:
    cues, cur, cur_start = [], [], None
    limit = MAX_CHARS_PER_LINE * MAX_LINES

    def flush(end):
        text = " ".join(w for w, _, _ in cur)
        lines, line = [], ""
        for w in text.split():
            if len(line) + len(w) + 1 > MAX_CHARS_PER_LINE and line:
                lines.append(line)
                line = w
            else:
                line = f"{line} {w}".strip()
        lines.append(line)
        cues.append((cur_start + offset, end + offset, "\n".join(lines[:MAX_LINES])))

    for w, a, b in timed:
        candidate = " ".join([x for x, _, _ in cur] + [w])
        if cur and (len(candidate) > limit or b - cur_start > MAX_CUE_S):
            flush(cur[-1][2])
            cur = []
        if not cur:
            cur_start = a
        cur.append((w, a, b))
        if re.search(r"[.!?]$", w) and b - cur_start > 1.2:
            flush(b)
            cur = []
    if cur:
        flush(cur[-1][2])
    return cues


def make_srt(script: str, audio: Path, language: str, offset: float = 0.0) -> str:
    words = script.split()
    duration = probe_duration(audio)
    if os.environ.get("VF_ENGINE_MODE") == "mock":
        timed = even_timing(words, duration)
    else:
        timed = align(words, whisper_words(audio, language), duration)
    return write_srt(to_cues(timed, offset))
