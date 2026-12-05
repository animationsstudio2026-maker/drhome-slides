"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Select } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";
import { useWorkspace } from "@/lib/hooks";

function errText(e: unknown) {
  return e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ""}` : String(e);
}

type Report = {
  found: number;
  created: number;
  scheduled: number;
  backlog: number;
  skipped: { source: string; why: string }[];
  preview: { source: string; platforms: string[]; at: string | null; media: number; text: string }[] | null;
  unsupported_profiles: string[];
};

export function BufferImportCard() {
  const qc = useQueryClient();
  const [source, setSource] = useState<"csv" | "api">("csv");
  const [csv, setCsv] = useState("");
  const [token, setToken] = useState("");
  const [report, setReport] = useState<Report | null>(null);
  const run = useMutation({
    mutationFn: (preview: boolean) =>
      api<Report>("/import/buffer", {
        method: "POST",
        body: source === "csv" ? { source, csv, preview } : { source, token, preview },
      }),
    onSuccess: (r, preview) => {
      setReport(r);
      if (!preview) qc.invalidateQueries();
    },
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Move from Buffer</CardTitle>
        <CardDescription>
          Bring your queued posts over: upload Buffer&apos;s CSV export (any sheet with Text, Media URL,
          Scheduled At, Profile works) or use a Buffer access token. Preview first; nothing is created until you import.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-1">
            <Label htmlFor="bf-src">Source</Label>
            <Select id="bf-src" className="w-40" value={source} onChange={(e) => setSource(e.target.value as "csv" | "api")}>
              <option value="csv">CSV file</option>
              <option value="api">Buffer API</option>
            </Select>
          </div>
          {source === "csv" ? (
            <div className="flex flex-col gap-1">
              <Label htmlFor="bf-file">CSV</Label>
              <input id="bf-file" type="file" accept=".csv,text/csv" onChange={async (e) => setCsv((await e.target.files?.[0]?.text()) ?? "")} />
            </div>
          ) : (
            <div className="flex flex-1 flex-col gap-1">
              <Label htmlFor="bf-token">Access token (used once, not stored)</Label>
              <Input id="bf-token" type="password" value={token} onChange={(e) => setToken(e.target.value)} />
            </div>
          )}
          <Button size="sm" variant="secondary" disabled={run.isPending || (source === "csv" ? !csv : !token)} onClick={() => run.mutate(true)}>Preview</Button>
          <Button size="sm" disabled={run.isPending || !report?.preview?.length} onClick={() => run.mutate(false)}>Import</Button>
        </div>
        {run.error && <Alert tone="danger">{errText(run.error)}</Alert>}
        {report && (
          <div className="flex flex-col gap-1" data-testid="buffer-report">
            {report.preview ? (
              <span>{report.preview.length} of {report.found} posts can be imported ({report.preview.filter((p) => p.at).length} at their Buffer time, the rest into your queue).</span>
            ) : (
              <span>Imported {report.created}: {report.scheduled} scheduled at their time, {report.backlog} in the backlog for queue slots.</span>
            )}
            {!!report.skipped.length && (
              <details>
                <summary>{report.skipped.length} skipped</summary>
                <ul className="list-disc pl-5">{report.skipped.map((s, i) => <li key={i}>{s.source}: {s.why}</li>)}</ul>
              </details>
            )}
            {!!report.unsupported_profiles.length && <span className="text-muted">Not supported: {report.unsupported_profiles.join("; ")}</span>}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

export function SettingsTransferCard() {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const [result, setResult] = useState<string | null>(null);
  const exp = useMutation({
    mutationFn: () => api<unknown>(`/workspaces/${ws.data!.id}/settings-export`),
    onSuccess: (data) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      a.download = `postpilot-settings-${ws.data!.slug}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
    },
  });
  const imp = useMutation({
    mutationFn: async (file: File) => api<Record<string, number>>(`/workspaces/${ws.data!.id}/settings-import`, { method: "POST", body: JSON.parse(await file.text()) }),
    onSuccess: (r) => {
      setResult(Object.entries(r).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(", "));
      qc.invalidateQueries();
    },
  });
  if (ws.data?.role !== "owner") return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Export / import settings</CardTitle>
        <CardDescription>Queues, slots, evergreen rules, templates, hashtag groups, brand voice and daily minimums as a JSON file. Posts, media, tokens and webhook URLs are not included. Import merges by name.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-wrap items-center gap-3 text-sm">
        <Button size="sm" variant="secondary" onClick={() => exp.mutate()}>Export settings</Button>
        <label className="flex items-center gap-2">
          Import:
          <input type="file" accept="application/json,.json" onChange={(e) => { const f = e.target.files?.[0]; if (f) imp.mutate(f); }} />
        </label>
        {result && <Alert tone="success">Imported {result}.</Alert>}
        {(exp.error ?? imp.error) && <Alert tone="danger">{errText(exp.error ?? imp.error)}</Alert>}
      </CardContent>
    </Card>
  );
}
