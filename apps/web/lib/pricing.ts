// Client-side mirror of packages/contracts/vf_contracts/pricing.py (price side only),
// so the landing-page calculator works on a static host with no API.
// Keep in sync with the Python rate card; the API stays the source of truth at checkout.
import type { Quote } from "./api";

const RATE_CARD: [number, number][] = [
  [10, 14_900],
  [30, 39_900],
  [60, 79_000],
  [120, 149_000],
  [300, 329_000],
];
const EXTRA_LANGUAGE_FACTOR = 0.6;
const CUSTOM_VOICE_CENTS = 25_000;
const CUSTOM_AVATAR_CENTS = 50_000;
const RUSH_FACTOR = 0.25;

// Python's round(): ties go to the even neighbour (Math.round always rounds ties up).
function pyRound(x: number, digits = 0): number {
  const f = 10 ** digits;
  const r = x * f;
  const fl = Math.floor(r);
  const diff = r - fl;
  const n = diff > 0.5 ? fl + 1 : diff < 0.5 ? fl : fl % 2 === 0 ? fl : fl + 1;
  return n / f;
}

function basePriceCents(minutes: number): number {
  const [m0, p0] = RATE_CARD[0];
  if (minutes <= m0) return minutes > 0 ? Math.trunc((p0 * minutes) / m0) : 0;
  for (let i = 0; i < RATE_CARD.length - 1; i++) {
    const [a, pa] = RATE_CARD[i];
    const [b, pb] = RATE_CARD[i + 1];
    if (minutes >= a && minutes <= b) return pyRound(pa + ((pb - pa) * (minutes - a)) / (b - a));
  }
  const [a, pa] = RATE_CARD[RATE_CARD.length - 2];
  const [b, pb] = RATE_CARD[RATE_CARD.length - 1];
  return pyRound(pb + ((pb - pa) / (b - a)) * (minutes - b));
}

export function localQuote(minutes: number, languages = 1, customVoice = false, customAvatar = false, rush = false): Quote {
  const base = basePriceCents(minutes);
  const extra = pyRound(base * EXTRA_LANGUAGE_FACTOR * (languages - 1));
  const addons = (customVoice ? CUSTOM_VOICE_CENTS : 0) + (customAvatar ? CUSTOM_AVATAR_CENTS : 0);
  const rushC = rush ? pyRound((base + extra) * RUSH_FACTOR) : 0;
  const hours = Math.max(1, pyRound(((minutes * languages) / 60) * (rush ? 0.75 : 1.5), 1));
  return {
    minutes,
    languages,
    base_cents: base,
    extra_languages_cents: extra,
    addons_cents: addons,
    rush_cents: rushC,
    total_cents: base + extra + addons + rushC,
    est_turnaround_hours: hours,
  };
}
