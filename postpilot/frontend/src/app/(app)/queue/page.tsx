"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";

type Slot = { weekday: number; time: string };
type QAccount = { id: string; platform: string; handle: string; offset_minutes: number };
type Queue = {
  id: string; name: string; timezone: string; paused: boolean; is_default: boolean;
  offsets: Record<string, number>; slots: Slot[]; accounts: QAccount[]; items: number;
};
type QItem = { post_id: string; position: number; label: string; kind: string; next_at: string | null; states: Record<string, string> };
type Runway = { account_id: string; platform: string; handle: string; scheduled: number; backlog: number; days: number };

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function errText(e: unknown) {
  return e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ""}` : String(e);
}

function SlotEditor({ q, onSave, saving }: { q: Queue; onSave: (s: Slot[]) => void; saving: boolean }) {
  const [draft, setDraft] = useState<Record<number, string>>(() =>
    Object.fromEntries(DAYS.map((_, d) => [d, q.slots.filter((s) => s.weekday === d).map((s) => s.time).join(", ")])),
  );
  const parsed: Slot[] = [];
  let bad = false;
  for (const [d, txt] of Object.entries(draft)) {
    for (const t of txt.split(/[\s,]+/).filter(Boolean)) {
      if (!/^([01]?\d|2[0-3]):[0-5]\d$/.test(t)) bad = true;
      else parsed.push({ weekday: Number(d), time: t.padStart(5, "0") });
    }
  }
  return (
    <div className="flex flex-col gap-2">
      {DAYS.map((name, d) => (
        <label key={d} className="flex items-center gap-2 text-sm">
          <span className="w-10 text-muted">{name}</span>
          <Input
            aria-label={`${name} slots`}
            value={draft[d]}
            onChange={(e) => setDraft({ ...draft, [d]: e.target.value })}
            placeholder="07:30, 13:00, 18:30"
          />
          <span className="w-12 text-xs tabular-nums text-muted">{draft[d].split(/[\s,]+/).filter(Boolean).length}/day</span>
        </label>
      ))}
      {bad && <Alert tone="warning">Use 24-hour times like 07:30, separated by commas.</Alert>}
      <div>
        <Button size="sm" disabled={bad || saving} onClick={() => onSave(parsed)}>Save slots</Button>
      </div>
    </div>
  );
}

function QueueCard({ q }: { q: Queue }) {
  const qc = useQueryClient();
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["queues"] });
    qc.invalidateQueries({ queryKey: ["queue-items", q.id] });
    qc.invalidateQueries({ queryKey: ["runway"] });
  };
  const items = useQuery({ queryKey: ["queue-items", q.id], queryFn: () => api<QItem[]>(`/queues/${q.id}/items`) });
  const patch = useMutation({
    mutationFn: (body: Partial<{ paused: boolean; slots: Slot[]; offsets: Record<string, number> }>) =>
      api<Queue>(`/queues/${q.id}`, { method: "PATCH", body }),
    onSuccess: refresh,
  });
  const reorder = useMutation({
    mutationFn: (ids: string[]) => api(`/queues/${q.id}/reorder`, { method: "POST", body: { post_ids: ids } }),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: (postId: string) => api(`/queues/${q.id}/items/${postId}`, { method: "DELETE" }),
    onSuccess: refresh,
  });
  const list = items.data ?? [];
  function move(i: number, dir: -1 | 1) {
    const ids = list.map((x) => x.post_id);
    const j = i + dir;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    reorder.mutate(ids);
  }
  const err = patch.error ?? reorder.error ?? remove.error;
  return (
    <Card data-testid={`queue-${q.name}`}>
      <CardHeader>
        <div className="flex items-center gap-2">
          <CardTitle className="flex-1">{q.name}</CardTitle>
          {q.is_default && <Badge>default</Badge>}
          {q.paused && <Badge variant="warning">paused</Badge>}
          <Button size="sm" variant="secondary" onClick={() => patch.mutate({ paused: !q.paused })}>
            {q.paused ? "Resume" : "Pause"}
          </Button>
        </div>
        <CardDescription>
          {q.slots.length} slots a week · {q.timezone} · {q.items} queued
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-6 lg:grid-cols-2">
        {err && <Alert tone="danger" className="lg:col-span-2">{errText(err)}</Alert>}
        <div className="flex flex-col gap-4">
          <h3 className="text-sm font-medium">Time slots (local time)</h3>
          <SlotEditor key={q.slots.map((s) => `${s.weekday}${s.time}`).join()} q={q} saving={patch.isPending} onSave={(slots) => patch.mutate({ slots })} />
          <h3 className="text-sm font-medium">Accounts and offsets</h3>
          <p className="text-xs text-muted">Offsets stagger platforms so they don&apos;t all post the same minute.</p>
          <ul className="flex flex-col gap-1 text-sm">
            {q.accounts.map((a) => (
              <li key={a.id} className="flex items-center gap-2">
                <Badge variant="primary">{a.platform}</Badge>
                <span className="flex-1">@{a.handle}</span>
                <Input
                  type="number"
                  aria-label={`${a.platform} offset`}
                  className="w-20"
                  defaultValue={a.offset_minutes}
                  onBlur={(e) => {
                    const v = Number(e.target.value);
                    if (v !== a.offset_minutes) patch.mutate({ offsets: { ...q.offsets, [a.platform]: v } });
                  }}
                />
                <span className="text-xs text-muted">min</span>
              </li>
            ))}
          </ul>
        </div>
        <div className="flex flex-col gap-2">
          <h3 className="text-sm font-medium">Queue order</h3>
          {!list.length && <p className="text-sm text-muted">Nothing queued. Use “Add to queue” in Compose, or the agent’s schedule tool.</p>}
          <ol className="flex flex-col gap-1 text-sm" data-testid="queue-items">
            {list.map((it, i) => (
              <li key={it.post_id} className="flex items-center gap-2 rounded border border-border px-2 py-1">
                <span className="w-6 text-xs tabular-nums text-muted">{i + 1}</span>
                <span className="flex-1 truncate">{it.label}</span>
                <span className="text-xs text-muted">{it.next_at ? new Date(it.next_at).toLocaleString() : "—"}</span>
                <Button size="sm" variant="ghost" aria-label="Move up" onClick={() => move(i, -1)} disabled={i === 0}>↑</Button>
                <Button size="sm" variant="ghost" aria-label="Move down" onClick={() => move(i, 1)} disabled={i === list.length - 1}>↓</Button>
                <Button size="sm" variant="ghost" aria-label="Remove" onClick={() => remove.mutate(it.post_id)}>✕</Button>
              </li>
            ))}
          </ol>
        </div>
      </CardContent>
    </Card>
  );
}

export default function QueuePage() {
  const qc = useQueryClient();
  const queues = useQuery({ queryKey: ["queues"], queryFn: () => api<Queue[]>("/queues") });
  const runway = useQuery({ queryKey: ["runway"], queryFn: () => api<Runway[]>("/runway") });
  const fill = useMutation({
    mutationFn: () => api<{ filled: number; short: number }>("/coverage/fill", { method: "POST" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["queues"] });
      qc.invalidateQueries({ queryKey: ["runway"] });
    },
  });
  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center gap-2">
        <h1 className="flex-1 text-xl font-semibold">Queue</h1>
        <Button size="sm" variant="secondary" onClick={() => fill.mutate()} disabled={fill.isPending}>
          Fill short days from backlog
        </Button>
      </div>
      {fill.data && (
        <Alert tone={fill.data.short ? "warning" : "success"}>
          Filled {fill.data.filled} slot(s).{fill.data.short ? ` ${fill.data.short} day(s) still short — add more content.` : ""}
        </Alert>
      )}
      <Card>
        <CardHeader>
          <CardTitle>Runway</CardTitle>
          <CardDescription>How many days of posts are lined up (scheduled + unscheduled backlog).</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-2 sm:grid-cols-3">
          {(runway.data ?? []).map((r) => (
            <div key={r.account_id} className="rounded border border-border p-2 text-sm" data-testid="runway">
              <div className="flex items-center gap-2">
                <Badge variant="primary">{r.platform}</Badge>@{r.handle}
              </div>
              <div className={r.days < 3 ? "text-2xl font-semibold text-danger" : "text-2xl font-semibold"}>
                {r.days.toFixed(1)} days
              </div>
              <div className="text-xs text-muted">{r.scheduled} scheduled · {r.backlog} in backlog</div>
            </div>
          ))}
          {runway.data?.length === 0 && <p className="text-sm text-muted">No active accounts.</p>}
        </CardContent>
      </Card>
      {(queues.data ?? []).map((q) => <QueueCard key={q.id} q={q} />)}
    </div>
  );
}
