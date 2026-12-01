// Thin client for the FastAPI backend. MVP auth: org API key kept in localStorage.
// Replace with session auth (e.g. Clerk/Auth.js + server-side key exchange) before self-serve launch.

// Empty on the static GitHub Pages build: the marketing site works, the app pages explain they need the API.
export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "";
export const APP_ENABLED = API_URL !== "";
const KEY = "vf_api_key";

export function getKey(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function setKey(k: string) {
  try {
    localStorage.setItem(KEY, k);
  } catch {
    /* private mode */
  }
}

export class ApiError extends Error {
  constructor(public status: number, public detail: unknown) {
    super(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
}

export async function api<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  const key = getKey();
  if (key) headers.set("Authorization", `Bearer ${key}`);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  const res = await fetch(`${API_URL}${path}`, { ...init, headers });
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new ApiError(res.status, (data as { detail?: unknown })?.detail ?? data);
  return data as T;
}

export const usd = (cents: number) =>
  (cents / 100).toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

export type Quote = {
  minutes: number;
  languages: number;
  base_cents: number;
  extra_languages_cents: number;
  addons_cents: number;
  rush_cents: number;
  total_cents: number;
  est_turnaround_hours: number;
};

export type Segment = {
  id: string;
  order: number;
  template: "ai_showcase" | "slide_presenter_pip" | "full_presenter" | "diagram_callout" | "ken_burns";
  narration: string;
  on_screen_title: string;
  on_screen_bullets: string[];
  asset_id: string | null;
  motion_prompt: string;
  jargon: string[];
  source_refs: string[];
};

export type Module = {
  order: number;
  title: string;
  summary: string;
  target_seconds: number;
  segments: Segment[];
};

export type Storyboard = {
  project_title: string;
  language: string;
  modules: Module[];
  warnings: string[];
  est_seconds: number;
  total_target_seconds: number;
  storyboard_version: number;
};

export type LexiconRule = {
  id: string;
  term: string;
  language: string;
  respelling: string;
  ipa: string;
  note: string;
  approved: boolean;
  org_wide: boolean;
};

export type Project = {
  id: string;
  name: string;
  status: string;
  error: string | null;
  warnings: string[];
  previews_used: number;
  brief: { languages: string[]; target_minutes: number; audience: string; tone: string } | null;
  assets: { id: string; label: string; kind: string; filename: string; url: string | null }[];
};
