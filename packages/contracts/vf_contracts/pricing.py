"""Outcome-based pricing (runtime, languages, add-ons) and COGS estimates.

Prices are charged on delivered runtime, not compute. COGS is tracked per
invoice so gross margin is visible per project.
"""

from __future__ import annotations

from pydantic import BaseModel

# (minutes, price in USD cents) anchor points for the primary language.
# Linear interpolation between anchors, per-minute extrapolation beyond.
RATE_CARD: list[tuple[int, int]] = [
    (10, 14_900),
    (30, 39_900),     # Starter
    (60, 79_000),
    (120, 149_000),   # Growth / Training Suite
    (300, 329_000),
]
EXTRA_LANGUAGE_FACTOR = 0.60   # script & visuals are reused; TTS + captions re-run
CUSTOM_VOICE_CENTS = 25_000
CUSTOM_AVATAR_CENTS = 50_000
RUSH_FACTOR = 0.25             # +25% for priority queue
MIN_MINUTES, MAX_MINUTES = 5, 600

# COGS assumptions (USD). Tune from real RenderBatch.gpu_seconds data.
GPU_USD_PER_SECOND = 0.00076   # ~ $2.74/h for a 48-80GB serverless GPU
GPU_SECONDS_PER_OUTPUT_SECOND = {
    "ai_showcase": 9.0,          # LTX/Wan i2v is the expensive part
    "slide_presenter_pip": 3.0,  # lip-sync presenter
    "full_presenter": 4.0,
    "diagram_callout": 0.25,     # FFmpeg + TTS only
    "ken_burns": 0.25,
}
DEFAULT_TEMPLATE_MIX = {
    "ai_showcase": 0.20, "slide_presenter_pip": 0.35, "full_presenter": 0.05,
    "diagram_callout": 0.20, "ken_burns": 0.20,
}
STORAGE_USD_PER_OUTPUT_MINUTE = 0.002
LLM_USD_PER_OUTPUT_MINUTE = 0.04


class Quote(BaseModel):
    minutes: int
    languages: int
    base_cents: int
    extra_languages_cents: int
    addons_cents: int
    rush_cents: int
    total_cents: int
    est_cogs_cents: int
    est_gross_margin: float
    est_turnaround_hours: float


def base_price_cents(minutes: int) -> int:
    if minutes <= RATE_CARD[0][0]:
        return int(RATE_CARD[0][1] * minutes / RATE_CARD[0][0]) if minutes > 0 else 0
    for (m0, p0), (m1, p1) in zip(RATE_CARD, RATE_CARD[1:]):
        if m0 <= minutes <= m1:
            return int(round(p0 + (p1 - p0) * (minutes - m0) / (m1 - m0)))
    (m0, p0), (m1, p1) = RATE_CARD[-2], RATE_CARD[-1]
    per_min = (p1 - p0) / (m1 - m0)
    return int(round(p1 + per_min * (minutes - m1)))


def estimate_cogs_cents(minutes: int, languages: int = 1,
                        template_mix: dict[str, float] | None = None) -> int:
    mix = template_mix or DEFAULT_TEMPLATE_MIX
    secs = minutes * 60
    gpu_s_per_out = sum(GPU_SECONDS_PER_OUTPUT_SECOND[t] * w for t, w in mix.items())
    # Diffusion clips are reused across languages; only TTS/presenter/compose re-run.
    first = secs * gpu_s_per_out
    extra = secs * (gpu_s_per_out - GPU_SECONDS_PER_OUTPUT_SECOND["ai_showcase"] * mix.get("ai_showcase", 0))
    gpu_usd = (first + extra * (languages - 1)) * GPU_USD_PER_SECOND
    other = minutes * languages * (STORAGE_USD_PER_OUTPUT_MINUTE + LLM_USD_PER_OUTPUT_MINUTE)
    return int(round((gpu_usd + other) * 100))


def quote(minutes: int, languages: int = 1, custom_voice: bool = False,
          custom_avatar: bool = False, rush: bool = False) -> Quote:
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        raise ValueError(f"minutes must be between {MIN_MINUTES} and {MAX_MINUTES}")
    if languages < 1:
        raise ValueError("languages must be >= 1")
    base = base_price_cents(minutes)
    extra = int(round(base * EXTRA_LANGUAGE_FACTOR * (languages - 1)))
    addons = (CUSTOM_VOICE_CENTS if custom_voice else 0) + (CUSTOM_AVATAR_CENTS if custom_avatar else 0)
    rush_c = int(round((base + extra) * RUSH_FACTOR)) if rush else 0
    total = base + extra + addons + rush_c
    cogs = estimate_cogs_cents(minutes, languages)
    # Turnaround: GPU fan-out makes wall time mostly about parallelism; keep it honest.
    hours = max(1.0, round(minutes * languages / 60 * (1.5 if not rush else 0.75), 1))
    return Quote(minutes=minutes, languages=languages, base_cents=base,
                 extra_languages_cents=extra, addons_cents=addons, rush_cents=rush_c,
                 total_cents=total, est_cogs_cents=cogs,
                 est_gross_margin=round(1 - cogs / total, 4) if total else 0.0,
                 est_turnaround_hours=hours)
