"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { Button, Card, Input, Label, Textarea } from "@/components/ui";
import { api, usd, type Project, type Quote } from "@/lib/api";

const KINDS = [
  ["pdf", "PDF manual / spec sheet", "application/pdf"],
  ["document", "Text / Markdown / HTML", ".txt,.md,.html"],
  ["product_image", "Product photo", "image/png,image/jpeg,image/webp"],
  ["screenshot", "UI screenshot / diagram", "image/png,image/jpeg,image/webp"],
  ["presenter_photo", "Presenter photo (optional)", "image/png,image/jpeg"],
  ["logo", "Logo (PNG)", "image/png"],
] as const;

function NewProject() {
  const router = useRouter();
  const params = useSearchParams();
  const [projectId, setProjectId] = useState<string | null>(params.get("id"));
  const [project, setProject] = useState<Project | null>(null);
  const [name, setName] = useState("");
  const [brief, setBrief] = useState({
    audience: "",
    tone: "clear, confident, friendly",
    languages: "en",
    target_minutes: 30,
    visual_style: "clean, modern, bright studio lighting",
    creative_direction: "",
    brand_rules: "",
    primary_color: "#0F172A",
    accent_color: "#38BDF8",
  });
  const [url, setUrl] = useState("");
  const [quote, setQuote] = useState<Quote | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const refresh = (id: string) => api<Project>(`/projects/${id}`).then(setProject);
  useEffect(() => {
    if (projectId) refresh(projectId).catch((e) => setErr(e.message));
  }, [projectId]);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setErr("");
    try {
      await fn();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const create = () =>
    run(async () => {
      const p = await api<Project>("/projects", { method: "POST", body: JSON.stringify({ name }) });
      setProjectId(p.id);
      router.replace(`/projects/new?id=${p.id}`);
    });

  const saveBrief = () =>
    run(async () => {
      const r = await api<{ quote: Quote }>(`/projects/${projectId}/brief`, {
        method: "PUT",
        body: JSON.stringify({
          audience: brief.audience,
          tone: brief.tone,
          languages: brief.languages.split(",").map((s) => s.trim()).filter(Boolean),
          target_minutes: Number(brief.target_minutes),
          visual_style: brief.visual_style,
          creative_direction: brief.creative_direction,
          brand_rules: brief.brand_rules,
          brand: { primary_color: brief.primary_color, accent_color: brief.accent_color },
        }),
      });
      setQuote(r.quote);
    });

  const upload = (kind: string, files: FileList | null) =>
    run(async () => {
      for (const f of Array.from(files ?? [])) {
        const fd = new FormData();
        fd.set("kind", kind);
        fd.set("file", f);
        await api(`/projects/${projectId}/assets`, { method: "POST", body: fd });
      }
      await refresh(projectId!);
    });

  const addUrl = () =>
    run(async () => {
      await api(`/projects/${projectId}/assets/url`, { method: "POST", body: JSON.stringify({ url }) });
      setUrl("");
      await refresh(projectId!);
    });

  const direct = () =>
    run(async () => {
      await api(`/projects/${projectId}/direct`, { method: "POST" });
      router.push(`/projects/view?id=${projectId}`);
    });

  if (!projectId)
    return (
      <Card className="mx-auto max-w-lg space-y-3">
        <h1 className="text-xl font-semibold">New video project</h1>
        <Label>Project name</Label>
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="X200 Pump — Nurse Onboarding" />
        <Button onClick={create} disabled={!name || busy}>
          Create
        </Button>
        {err && <p className="text-sm text-red-600">{err}</p>}
      </Card>
    );

  const set = (k: keyof typeof brief) => (e: { target: { value: string } }) => setBrief({ ...brief, [k]: e.target.value });

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="space-y-6 lg:col-span-2">
        <Card className="space-y-4">
          <h2 className="font-semibold">1 · Source material</h2>
          {KINDS.map(([kind, label, accept]) => (
            <div key={kind} className="flex items-center justify-between gap-4">
              <span className="text-sm">{label}</span>
              <input type="file" multiple accept={accept} onChange={(e) => upload(kind, e.target.files)} className="text-sm" />
            </div>
          ))}
          <div className="flex gap-2">
            <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://your-site.com/product" />
            <Button variant="outline" onClick={addUrl} disabled={!url || busy}>
              Add URL
            </Button>
          </div>
          <ul className="flex flex-wrap gap-2 text-xs">
            {project?.assets.map((a) => (
              <li key={a.id} className="rounded bg-slate-100 px-2 py-1">
                <b>{a.label}</b> {a.filename || a.url}
              </li>
            ))}
          </ul>
        </Card>

        <Card className="grid gap-4 md:grid-cols-2">
          <h2 className="font-semibold md:col-span-2">2 · Direction brief</h2>
          <div>
            <Label>Target audience</Label>
            <Input value={brief.audience} onChange={set("audience")} placeholder="ICU nurses, warehouse operators, B2B buyers…" />
          </div>
          <div>
            <Label>Tone</Label>
            <Input value={brief.tone} onChange={set("tone")} />
          </div>
          <div>
            <Label>Total runtime (minutes)</Label>
            <Input type="number" min={5} max={600} value={brief.target_minutes} onChange={set("target_minutes")} />
          </div>
          <div>
            <Label>Languages (comma-separated codes)</Label>
            <Input value={brief.languages} onChange={set("languages")} placeholder="en, fr, de" />
          </div>
          <div className="md:col-span-2">
            <Label>Visual style</Label>
            <Input value={brief.visual_style} onChange={set("visual_style")} />
          </div>
          <div className="md:col-span-2">
            <Label>Creative direction</Label>
            <Textarea rows={5} value={brief.creative_direction} onChange={set("creative_direction")}
              placeholder="What should viewers be able to do after watching? What must never be said? Any structure you want?" />
          </div>
          <div className="md:col-span-2">
            <Label>Brand rules</Label>
            <Textarea rows={2} value={brief.brand_rules} onChange={set("brand_rules")} placeholder="Always say 'X200 System', never 'device'…" />
          </div>
          <div>
            <Label>Primary color</Label>
            <Input type="color" value={brief.primary_color} onChange={set("primary_color")} />
          </div>
          <div>
            <Label>Accent color</Label>
            <Input type="color" value={brief.accent_color} onChange={set("accent_color")} />
          </div>
          <Button className="md:col-span-2" onClick={saveBrief} disabled={!brief.audience || busy}>
            Save brief & get price
          </Button>
        </Card>
      </div>

      <Card className="h-fit space-y-3 lg:sticky lg:top-6">
        <h2 className="font-semibold">3 · Generate storyboard</h2>
        {quote ? (
          <>
            <p className="text-3xl font-semibold">{usd(quote.total_cents)}</p>
            <p className="text-sm text-slate-600">
              {quote.minutes} min × {quote.languages} language(s) · ~{quote.est_turnaround_hours} h after approval
            </p>
          </>
        ) : (
          <p className="text-sm text-slate-600">Save the brief to see your exact price.</p>
        )}
        <p className="text-sm text-slate-600">
          Nothing is charged now. You&apos;ll review the full script, pronunciations and a 30-second sample before paying.
        </p>
        <Button className="w-full" onClick={direct} disabled={!quote || !project?.assets.length || busy}>
          Generate storyboard
        </Button>
        {err && <p className="text-sm text-red-600">{err}</p>}
      </Card>
    </div>
  );
}

export default function Page() {
  return (
    <Suspense>
      <NewProject />
    </Suspense>
  );
}
