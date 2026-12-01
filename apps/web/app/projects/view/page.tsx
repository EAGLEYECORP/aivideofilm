"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { Button, Card, StatusBadge } from "@/components/ui";
import { api, type Project } from "@/lib/api";

type Progress = {
  status: string;
  error: string | null;
  batch: null | { kind: string; status: string; segments_total: number; cached: number; to_render: number;
    rendered: number; failed: number; percent: number };
};
type Delivery = {
  zips: Record<string, string>;
  modules: { language: string; order: number; title: string; duration_s: number; url: string }[];
};

const ACTIVE = new Set(["directing", "preview_rendering", "queued", "rendering", "assembling"]);

function ProjectPage() {
  const id = useSearchParams().get("id") ?? "";
  const [project, setProject] = useState<Project | null>(null);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [delivery, setDelivery] = useState<Delivery | null>(null);

  useEffect(() => {
    let stop = false;
    const tick = async () => {
      const [p, pr] = await Promise.all([api<Project>(`/projects/${id}`), api<Progress>(`/projects/${id}/progress`)]);
      if (stop) return;
      setProject(p);
      setProgress(pr);
      if (p.status === "delivered") setDelivery(await api<Delivery>(`/projects/${id}/delivery`));
      if (ACTIVE.has(p.status)) setTimeout(tick, 4000);
    };
    tick().catch(() => {});
    return () => {
      stop = true;
    };
  }, [id]);

  if (!project) return <p>Loading…</p>;
  const b = progress?.batch;

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-3">
        <h1 className="text-2xl font-semibold">{project.name}</h1>
        <StatusBadge status={project.status} />
      </div>
      {project.error && <Card className="border-red-200 bg-red-50 text-sm text-red-800">{project.error}</Card>}

      {project.status === "directing" && (
        <Card>The AI Director is reading your material and writing the curriculum. This usually takes a few minutes.</Card>
      )}

      {["storyboard_ready", "preview_rendering", "preview_ready", "awaiting_payment"].includes(project.status) && (
        <Card className="flex items-center justify-between">
          <p>Your storyboard is ready for review.</p>
          <Link href={`/projects/storyboard?id=${id}`}>
            <Button>Review storyboard</Button>
          </Link>
        </Card>
      )}

      {b && b.kind !== "preview" && (
        <Card className="space-y-3">
          <div className="flex justify-between text-sm">
            <span>
              {b.kind === "rerender" ? "Re-render" : "Render"}: {b.rendered + b.cached} / {b.segments_total} segments
              {b.cached > 0 && ` (${b.cached} reused from cache)`}
            </span>
            <span>{b.percent}%</span>
          </div>
          <div className="h-2 overflow-hidden rounded bg-slate-100">
            <div className="h-full bg-sky-500 transition-all" style={{ width: `${b.percent}%` }} />
          </div>
          {b.failed > 0 && <p className="text-sm text-red-600">{b.failed} segment(s) failed.</p>}
        </Card>
      )}

      {delivery && (
        <Card className="space-y-4">
          <h2 className="font-semibold">Your videos</h2>
          <div className="flex flex-wrap gap-2">
            {Object.entries(delivery.zips).map(([lang, href]) => (
              <a key={lang} href={href}>
                <Button variant="outline">Download .zip ({lang})</Button>
              </a>
            ))}
          </div>
          <div className="grid gap-4 md:grid-cols-2">
            {delivery.modules.map((m) => (
              <div key={`${m.language}-${m.order}`}>
                <video controls preload="metadata" src={m.url} className="w-full rounded-lg bg-black" />
                <p className="mt-1 text-sm">
                  {m.order}. {m.title} · {Math.round(m.duration_s / 60)} min · {m.language}
                </p>
              </div>
            ))}
          </div>
          <Link href={`/projects/storyboard?id=${id}`} className="text-sm underline">
            Edit script & re-render changed segments
          </Link>
        </Card>
      )}
    </div>
  );
}

export default function Page() {
  return (
    <Suspense>
      <ProjectPage />
    </Suspense>
  );
}
