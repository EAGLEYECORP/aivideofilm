"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button, Card, Input, Label } from "@/components/ui";
import { setKey } from "@/lib/api";

export default function Connect() {
  const [key, setK] = useState("");
  const router = useRouter();
  return (
    <Card className="mx-auto max-w-lg">
      <h1 className="text-xl font-semibold">Connect your organization</h1>
      <p className="mt-2 text-sm text-slate-600">Paste the API key you received during onboarding.</p>
      <form
        className="mt-4 space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          setKey(key.trim());
          router.push("/projects");
        }}
      >
        <Label htmlFor="key">API key</Label>
        <Input id="key" value={key} onChange={(e) => setK(e.target.value)} placeholder="vf_live_…" />
        <Button type="submit" disabled={!key.startsWith("vf_")}>
          Save
        </Button>
      </form>
    </Card>
  );
}
