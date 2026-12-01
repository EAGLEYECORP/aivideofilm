"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Button, Card, StatusBadge } from "@/components/ui";
import { APP_ENABLED, api } from "@/lib/api";

type Row = { id: string; name: string; status: string; created_at: string };

export default function Projects() {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!APP_ENABLED) return setErr("The project app isn't connected to an API on this deployment.");
    api<Row[]>("/projects").then(setRows).catch((e) => setErr(String(e.message)));
  }, []);
  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-semibold">Projects</h1>
        <Link href="/projects/new">
          <Button>New project</Button>
        </Link>
      </div>
      {err && <p className="text-sm text-red-600">{err} · <Link className="underline" href="/connect">Set API key</Link></p>}
      <div className="grid gap-3">
        {rows?.map((p) => (
          <Link key={p.id} href={p.status === "draft" ? `/projects/new?id=${p.id}` : `/projects/view?id=${p.id}`}>
            <Card className="flex items-center justify-between py-4 hover:border-slate-400">
              <div>
                <p className="font-medium">{p.name}</p>
                <p className="text-xs text-slate-500">{new Date(p.created_at).toLocaleString()}</p>
              </div>
              <StatusBadge status={p.status} />
            </Card>
          </Link>
        ))}
        {rows?.length === 0 && <p className="text-slate-600">No projects yet.</p>}
      </div>
    </div>
  );
}
