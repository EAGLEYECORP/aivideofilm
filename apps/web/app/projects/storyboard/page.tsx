"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { Badge, Button, Card, Input, StatusBadge, Textarea } from "@/components/ui";
import { api, usd, type LexiconRule, type Project, type Quote, type Segment, type Storyboard } from "@/lib/api";

const TEMPLATE_LABEL: Record<Segment["template"], string> = {
  ai_showcase: "AI showcase",
  slide_presenter_pip: "Slide + presenter",
  full_presenter: "Presenter",
  diagram_callout: "Diagram callout",
  ken_burns: "Pan & zoom",
};

function SegmentRow({ projectId, seg, locked, onSaved }: { projectId: string; seg: Segment; locked: boolean; onSaved: () => void }) {
  const [text, setText] = useState(seg.narration);
  const [saving, setSaving] = useState(false);
  const dirty = text !== seg.narration;
  const secs = Math.round((text.split(/\s+/).filter(Boolean).length / 150) * 60);
  return (
    <div className="grid gap-2 border-t py-3 md:grid-cols-[110px_1fr]">
      <div className="space-y-1 text-xs">
        <Badge tone="sky">{TEMPLATE_LABEL[seg.template]}</Badge>
        <p className="text-slate-500">~{secs}s{seg.asset_id && ` · ${seg.asset_id}`}</p>
      </div>
      <div className="space-y-1">
        {seg.on_screen_title && (
          <p className="text-sm font-medium">
            {seg.on_screen_title}
            {seg.on_screen_bullets.length > 0 && <span className="font-normal text-slate-500"> · {seg.on_screen_bullets.join(" · ")}</span>}
          </p>
        )}
        <Textarea rows={2} value={text} disabled={locked} onChange={(e) => setText(e.target.value)} />
        {seg.motion_prompt && <p className="text-xs text-slate-500">Motion: {seg.motion_prompt}</p>}
        {dirty && (
          <Button
            variant="outline"
            disabled={saving}
            onClick={async () => {
              setSaving(true);
              await api(`/projects/${projectId}/segments/${seg.id}`, { method: "PATCH", body: JSON.stringify({ narration: text }) });
              setSaving(false);
              onSaved();
            }}
          >
            Save line
          </Button>
        )}
      </div>
    </div>
  );
}

function LexiconRow({ projectId, rule, onChange }: { projectId: string; rule: LexiconRule; onChange: () => void }) {
  const [resp, setResp] = useState(rule.respelling);
  const [audio, setAudio] = useState<string | null>(null);
  const save = async (body: object) => {
    await api(`/projects/${projectId}/lexicon/${rule.id}`, { method: "PATCH", body: JSON.stringify(body) });
    onChange();
  };
  return (
    <tr className="border-t align-top">
      <td className="py-2 pr-3 font-medium">{rule.term}</td>
      <td className="py-2 pr-3">
        <Input value={resp} onChange={(e) => setResp(e.target.value)} onBlur={() => resp !== rule.respelling && save({ respelling: resp })} />
        <p className="mt-1 text-xs text-slate-500">/{rule.ipa}/ {rule.note}</p>
      </td>
      <td className="whitespace-nowrap py-2">
        <Button
          variant="ghost"
          onClick={async () => setAudio((await api<{ audio_url: string }>(`/projects/${projectId}/lexicon/${rule.id}/preview`, { method: "POST" })).audio_url)}
        >
          ▶ Listen
        </Button>
        {audio && <audio src={audio} autoPlay />}
        {rule.approved ? <Badge tone="green">approved</Badge> : <Button variant="outline" onClick={() => save({ approved: true })}>Approve</Button>}
      </td>
    </tr>
  );
}

function StoryboardPage() {
  const id = useSearchParams().get("id") ?? "";
  const [project, setProject] = useState<Project | null>(null);
  const [lang, setLang] = useState<string | null>(null);
  const [sb, setSb] = useState<Storyboard | null>(null);
  const [lexicon, setLexicon] = useState<LexiconRule[]>([]);
  const [checkout, setCheckout] = useState<{ blockers: string[]; quote: Quote | null } | null>(null);
  const [preview, setPreview] = useState<{ status: string; clips: { segment_id: string; url: string; template: string }[] } | null>(null);
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    const p = await api<Project>(`/projects/${id}`);
    setProject(p);
    const l = lang ?? p.brief?.languages[0] ?? "en";
    setLang(l);
    const [s, lx, ck] = await Promise.all([
      api<Storyboard>(`/projects/${id}/storyboard?language=${l}`),
      api<LexiconRule[]>(`/projects/${id}/lexicon`),
      api<{ blockers: string[]; quote: Quote | null }>(`/projects/${id}/checkout`),
    ]);
    setSb(s);
    setLexicon(lx.filter((r) => !r.org_wide || !lx.some((x) => !x.org_wide && x.term === r.term)));
    setCheckout(ck);
    api<typeof preview>(`/projects/${id}/preview`).then(setPreview).catch(() => setPreview(null));
    if (p.status === "preview_rendering") setTimeout(load, 4000);
  }, [id, lang]);

  useEffect(() => {
    load().catch((e) => setErr(e.message));
  }, [load]);

  const act = async (fn: () => Promise<unknown>) => {
    setErr("");
    try {
      await fn();
      await load();
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  if (!project || !sb) return <p>Loading…</p>;
  const locked = !["storyboard_ready", "preview_ready", "delivered", "failed"].includes(project.status);
  const pending = lexicon.filter((r) => !r.approved).length;

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="space-y-6 lg:col-span-2">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-semibold">{sb.project_title}</h1>
          <StatusBadge status={project.status} />
          {project.brief!.languages.length > 1 &&
            project.brief!.languages.map((l) => (
              <Button key={l} variant={l === lang ? "default" : "outline"} onClick={() => setLang(l)}>
                {l}
              </Button>
            ))}
        </div>
        <p className="text-sm text-slate-600">
          {sb.modules.length} modules · ~{(sb.est_seconds / 60).toFixed(1)} of {sb.total_target_seconds / 60} min
        </p>
        {sb.warnings.length > 0 && (
          <Card className="border-amber-200 bg-amber-50">
            <p className="mb-2 text-sm font-medium">Please check</p>
            <ul className="list-disc space-y-1 pl-5 text-sm">
              {sb.warnings.slice(0, 12).map((w) => <li key={w}>{w}</li>)}
            </ul>
          </Card>
        )}
        {sb.modules.map((m) => (
          <Card key={m.order}>
            <h2 className="font-semibold">Module {m.order}: {m.title}</h2>
            <p className="mb-2 text-sm text-slate-600">{m.summary}</p>
            {m.segments.map((s) => (
              <SegmentRow key={`${s.id}-${s.narration}`} projectId={id} seg={s} locked={locked} onSaved={load} />
            ))}
          </Card>
        ))}
      </div>

      <div className="space-y-6">
        <Card className="space-y-3">
          <h2 className="font-semibold">Pronunciations {pending > 0 && <Badge tone="amber">{pending} to approve</Badge>}</h2>
          <table className="w-full text-sm">
            <tbody>
              {lexicon.map((r) => <LexiconRow key={r.id} projectId={id} rule={r} onChange={load} />)}
            </tbody>
          </table>
          {pending > 0 && (
            <Button variant="outline" className="w-full" onClick={() => act(() => api(`/projects/${id}/lexicon/approve-all`, { method: "POST" }))}>
              Approve all
            </Button>
          )}
        </Card>

        <Card className="space-y-3">
          <h2 className="font-semibold">30-second sample</h2>
          {preview?.clips.map((c) => <video key={c.segment_id} src={c.url} controls className="w-full rounded bg-black" />)}
          <Button
            variant="outline"
            className="w-full"
            disabled={!["storyboard_ready", "preview_ready"].includes(project.status)}
            onClick={() => act(() => api(`/projects/${id}/preview`, { method: "POST" }))}
          >
            {project.status === "preview_rendering" ? "Rendering sample…" : preview ? "Re-render sample" : "Render sample"}
          </Button>
        </Card>

        {project.status === "delivered" || project.status === "failed" ? (
          <Card className="space-y-3">
            <h2 className="font-semibold">Re-render</h2>
            <p className="text-sm text-slate-600">Only segments you changed are rendered again.</p>
            <Button className="w-full" onClick={() => act(() => api(`/projects/${id}/rerender`, { method: "POST" }))}>
              Re-render changes
            </Button>
          </Card>
        ) : (
          <Card className="space-y-3">
            <h2 className="font-semibold">Approve & pay</h2>
            {checkout?.quote && <p className="text-3xl font-semibold">{usd(checkout.quote.total_cents)}</p>}
            {checkout?.blockers.map((b) => <p key={b} className="text-sm text-amber-700">• {b}</p>)}
            <Button
              className="w-full"
              disabled={!checkout || checkout.blockers.length > 0}
              onClick={() =>
                act(async () => {
                  const r = await api<{ checkout_url: string }>(`/projects/${id}/checkout`, { method: "POST" });
                  window.location.href = r.checkout_url;
                })
              }
            >
              Approve storyboard & pay to render
            </Button>
          </Card>
        )}
        {err && <p className="text-sm text-red-600">{err}</p>}
      </div>
    </div>
  );
}

export default function Page() {
  return (
    <Suspense>
      <StoryboardPage />
    </Suspense>
  );
}
