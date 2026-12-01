"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Button, Card, Input, Label } from "@/components/ui";
import { api, usd, type Quote } from "@/lib/api";

const PAYMENT_LINK = process.env.NEXT_PUBLIC_CONCIERGE_PAYMENT_LINK;
const INTAKE_URL = process.env.NEXT_PUBLIC_INTAKE_FORM_URL;

const STEPS = [
  ["Upload what you have", "Manuals, spec sheets, web pages, product photos, UI screenshots, brand rules."],
  ["Give direction", "Audience, tone, languages, total runtime and your creative brief."],
  ["Approve the storyboard", "Read every script line, fix any pronunciations, watch a 30-second sample."],
  ["Get hours of video", "Modular 1080p MP4s, captions and a chapter manifest, or an embeddable portal."],
];

const TIERS = [
  { name: "Starter", minutes: 30, blurb: "Product launch or onboarding · 6–10 modules" },
  { name: "Training Suite", minutes: 120, blurb: "Full product line or support library · 30–40 modules" },
  { name: "Enterprise", minutes: 120, languages: 3, blurb: "2 h × 3 languages + custom voice & avatar", addons: true },
];

function useQuote(minutes: number, languages: number, addons = false) {
  const [q, setQ] = useState<Quote | null>(null);
  useEffect(() => {
    const t = setTimeout(() => {
      api<Quote>("/quote", {
        method: "POST",
        body: JSON.stringify({ target_minutes: minutes, languages, custom_voice: addons, custom_avatar: addons }),
      })
        .then(setQ)
        .catch(() => setQ(null));
    }, 250);
    return () => clearTimeout(t);
  }, [minutes, languages, addons]);
  return q;
}

function TierCard({ t }: { t: (typeof TIERS)[number] }) {
  const q = useQuote(t.minutes, t.languages ?? 1, t.addons);
  return (
    <Card>
      <h3 className="font-semibold">{t.name}</h3>
      <p className="mt-1 text-sm text-slate-600">{t.blurb}</p>
      <p className="mt-4 text-3xl font-semibold">{q ? usd(q.total_cents) : "…"}</p>
      <p className="text-xs text-slate-500">one-time, per project</p>
    </Card>
  );
}

export default function Landing() {
  const [minutes, setMinutes] = useState(60);
  const [languages, setLanguages] = useState(1);
  const q = useQuote(minutes, languages);

  return (
    <div className="space-y-16">
      <section className="grid gap-8 md:grid-cols-2 md:items-center">
        <div>
          <h1 className="text-4xl font-semibold tracking-tight md:text-5xl">
            Turn your manuals into hours of training video.
          </h1>
          <p className="mt-4 text-lg text-slate-600">
            Send us your docs, photos and a creative direction. Our AI director writes the curriculum, you approve
            every line, and we render modular, captioned 1080p video without anyone editing it by hand.
          </p>
          <div className="mt-6 flex flex-wrap gap-3">
            {INTAKE_URL && (
              <a href={INTAKE_URL}>
                <Button>Start a project</Button>
              </a>
            )}
            <Link href="/projects/new">
              <Button variant="outline">I have an API key</Button>
            </Link>
          </div>
        </div>
        <Card>
          <h2 className="font-semibold">Price your project</h2>
          <div className="mt-4 space-y-4">
            <div>
              <Label>Total runtime: {minutes} min</Label>
              <input
                type="range"
                min={10}
                max={360}
                step={10}
                value={minutes}
                onChange={(e) => setMinutes(Number(e.target.value))}
                className="w-full accent-slate-900"
              />
            </div>
            <div>
              <Label>Languages</Label>
              <Input type="number" min={1} max={10} value={languages} onChange={(e) => setLanguages(Math.max(1, Number(e.target.value)))} />
            </div>
            <div className="border-t pt-4">
              <p className="text-3xl font-semibold">{q ? usd(q.total_cents) : "…"}</p>
              <p className="text-sm text-slate-500">
                {q ? `About ${q.est_turnaround_hours} h turnaround after approval` : "Calculating"}
              </p>
            </div>
            {PAYMENT_LINK && (
              <a href={PAYMENT_LINK}>
                <Button className="w-full">Reserve a concierge slot</Button>
              </a>
            )}
          </div>
        </Card>
      </section>

      <section>
        <h2 className="text-2xl font-semibold">How it works</h2>
        <ol className="mt-6 grid gap-4 md:grid-cols-4">
          {STEPS.map(([title, body], i) => (
            <Card key={title}>
              <p className="text-sm font-medium text-sky-600">Step {i + 1}</p>
              <h3 className="mt-1 font-semibold">{title}</h3>
              <p className="mt-2 text-sm text-slate-600">{body}</p>
            </Card>
          ))}
        </ol>
      </section>

      <section>
        <h2 className="text-2xl font-semibold">Packages</h2>
        <div className="mt-6 grid gap-4 md:grid-cols-3">
          {TIERS.map((t) => (
            <TierCard key={t.name} t={t} />
          ))}
        </div>
        <p className="mt-4 text-sm text-slate-600">
          Add the hosted video portal with 1-click re-renders (when a price, spec or firmware version changes) from
          $49/month.
        </p>
      </section>
    </div>
  );
}
