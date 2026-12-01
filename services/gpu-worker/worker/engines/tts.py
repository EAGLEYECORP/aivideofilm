"""Narration TTS with pronunciation-lexicon support.

* Kokoro-82M: fast, runs fine on CPU too (used for the pre-payment
  pronunciation preview without spinning up a GPU). Lexicon terms are injected
  with Kokoro's inline phoneme syntax ``[term](/phonemes/)``. Kokoro's phoneme
  set (misaki) is IPA-based but not identical to IPA; the lexicon stores IPA
  and the client approves the *audio*, which is what matters.
* F5-TTS: zero-shot voice cloning from a client voice sample. It has no
  phoneme input, so lexicon terms are replaced by their respelling.
* mock: deterministic tone of the right length, for CPU tests/CI.
"""

from __future__ import annotations

import math
import os
import re
import struct
import wave
from functools import lru_cache
from pathlib import Path
from typing import Optional

from vf_contracts import LexiconRule, VoiceSpec, WORDS_PER_MINUTE

SAMPLE_RATE = 24_000

# Kokoro language codes. Languages not listed need F5-TTS (or another engine).
KOKORO_LANG = {"en": "a", "en-us": "a", "en-gb": "b", "es": "e", "fr": "f", "hi": "h", "it": "i",
               "ja": "j", "pt": "p", "pt-br": "p", "zh": "z"}


def apply_lexicon_kokoro(text: str, rules: list[LexiconRule]) -> str:
    for r in sorted(rules, key=lambda r: -len(r.term)):
        if not r.ipa:
            continue
        ph = r.ipa.strip().strip("/")
        text = re.sub(rf"(?<![\w\[]){re.escape(r.term)}(?![\w\]])", f"[{r.term}](/{ph}/)", text,
                      flags=re.IGNORECASE)
    return text


def apply_lexicon_respelling(text: str, rules: list[LexiconRule]) -> str:
    for r in sorted(rules, key=lambda r: -len(r.term)):
        if r.respelling:
            text = re.sub(rf"(?<!\w){re.escape(r.term)}(?!\w)", r.respelling.replace("-", " "), text,
                          flags=re.IGNORECASE)
    return text


@lru_cache(maxsize=4)
def _kokoro(lang_code: str):
    from kokoro import KPipeline  # type: ignore
    return KPipeline(lang_code=lang_code)


@lru_cache(maxsize=1)
def _f5():
    from f5_tts.api import F5TTS  # type: ignore
    return F5TTS()


def _write_wav(path: Path, samples, sr: int = SAMPLE_RATE) -> None:
    import numpy as np  # type: ignore
    pcm = (np.clip(np.asarray(samples, dtype="float32"), -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def _mock(text: str, out: Path, speed: float) -> None:
    secs = max(1.0, len(text.split()) / WORDS_PER_MINUTE * 60 / speed)
    n = int(secs * SAMPLE_RATE)
    frames = bytearray()
    for i in range(n):
        # Quiet 220 Hz tone with a syllable-like envelope so loudnorm has something to measure.
        env = 0.5 + 0.5 * math.sin(2 * math.pi * 3.5 * i / SAMPLE_RATE)
        frames += struct.pack("<h", int(6000 * env * math.sin(2 * math.pi * 220 * i / SAMPLE_RATE)))
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(bytes(frames))


def synthesize(text: str, voice: VoiceSpec, lexicon: list[LexiconRule], out: Path,
               reference_audio: Optional[Path] = None, reference_text: str = "") -> Path:
    engine = "mock" if os.environ.get("VF_ENGINE_MODE") == "mock" else voice.engine
    if engine == "mock":
        _mock(text, out, voice.speed)
    elif engine == "kokoro":
        lang = KOKORO_LANG.get(voice.language.lower())
        if lang is None:
            raise ValueError(f"Kokoro does not support '{voice.language}'; use f5_tts for this language")
        import numpy as np  # type: ignore
        pipe = _kokoro(lang)
        chunks = [audio for _, _, audio in pipe(apply_lexicon_kokoro(text, lexicon),
                                                voice=voice.voice_id, speed=voice.speed,
                                                split_pattern=r"\n+")]
        _write_wav(out, np.concatenate([np.asarray(c) for c in chunks]))
    elif engine == "f5_tts":
        if not reference_audio:
            raise ValueError("f5_tts needs the client's reference voice sample")
        f5 = _f5()
        # ref_text="" lets F5 transcribe the reference sample itself.
        f5.infer(ref_file=str(reference_audio), ref_text=reference_text,
                 gen_text=apply_lexicon_respelling(text, lexicon), file_wave=str(out),
                 speed=voice.speed, remove_silence=True)
    else:
        raise ValueError(f"unknown TTS engine {engine}")
    return out
