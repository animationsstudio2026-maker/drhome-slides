"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Suspense, useMemo, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { api, ApiError } from "@/lib/api";
import { useWorkspace } from "@/lib/hooks";
import { addDays, dayKey, hhmm, weekStart, zonedToUtc } from "@/lib/time";
import { cn } from "@/lib/utils";

type Item = {
  id: string; post_id: string; account_id: string; platform: string; handle: string;
  at: string; state: string; label: string; kind: string; dry_run: boolean;
  url: string | null; etag: string; queued: boolean;
};
type DayCount = { account_id: string; platform: string; handle: string; day: string; planned: number; minimum: number; short: number };
type Calendar = { timezone: string; items: Item[]; days: DayCount[] };

const PLATFORM_TONE: Record<string, string> = {
  youtube: "border-l-red-500",
  instagram: "border-l-pink-500",
  tiktok: "border-l-cyan-500",
};
const MOVABLE = new Set(["scheduled", "retry_wait", "deferred", "paused"]);
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function errText(e: unknown) {
  return e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ""}` : String(e);
}

function Chip({ it, tz }: { it: Item; tz: string }) {
  const movable = MOVABLE.has(it.state);
  return (
    <div
      draggable={movable}
      onDragStart={(e) => {
        e.dataTransfer.setData("text/plain", JSON.stringify({ id: it.id, etag: it.etag, at: it.at }));
        e.dataTransfer.effectAllowed = "move";
      }}
      data-testid="cal-item"
      title={`${it.platform} @${it.handle} · ${it.state}${it.queued ? " · queued" : ""}`}
      className={cn(
        "rounded border border-border border-l-4 bg-card px-1.5 py-1 text-xs shadow-sm",
        PLATFORM_TONE[it.platform],
        movable ? "cursor-grab" : "opacity-70",
        it.state === "failed" && "bg-danger/10",
      )}
    >
      <div className="flex items-center gap-1">
        <span className="tabular-nums text-muted">{hhmm(new Date(it.at), tz)}</span>
        <span className="truncate font-medium">{it.label}</span>
      </div>
      <div className="flex items-center gap-1 text-[10px] text-muted">
        <span>{it.platform}</span>
        {it.state !== "scheduled" && <span>· {it.state}</span>}
        {it.dry_run && <span>· dry</span>}
      </div>
    </div>
  );
}

function Coverage({ counts }: { counts: DayCount[] }) {
  if (!counts.length) return null;
  return (
    <div className="flex flex-wrap gap-1" data-testid="coverage">
      {counts.map((c) => (
        <span
          key={c.account_id}
          title={`@${c.handle}`}
          className={cn(
            "rounded px-1 text-[10px] tabular-nums",
            c.short ? "bg-danger/15 text-danger" : "bg-success/15 text-success",
          )}
        >
          {c.platform.slice(0, 2)} {c.planned}/{c.minimum}
        </span>
      ))}
    </div>
  );
}

function CalendarView() {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const tz = ws.data?.timezone ?? "UTC";
  const today = dayKey(new Date(), tz);
  const [view, setView] = useState<"week" | "month">("week");
  const [anchor, setAnchor] = useState<string | null>(null);
  const base = anchor ?? today;

  const [first, ndays] = useMemo(() => {
    if (view === "week") return [weekStart(base), 7];
    const monthFirst = `${base.slice(0, 7)}-01`;
    const start = weekStart(monthFirst);
    return [start, 42];
  }, [base, view]);
  const daysList = Array.from({ length: ndays }, (_, i) => addDays(first, i));

  const cal = useQuery({
    queryKey: ["calendar", first, ndays, tz],
    enabled: !!ws.data,
    queryFn: () =>
      api<Calendar>(
        `/calendar?from=${encodeURIComponent(zonedToUtc(first, "00:00", tz).toISOString())}` +
          `&to=${encodeURIComponent(zonedToUtc(addDays(first, ndays), "00:00", tz).toISOString())}`,
      ),
    refetchInterval: 30_000,
  });

  const move = useMutation({
    mutationFn: (v: { id: string; etag: string; at: Date }) =>
      api(`/publications/${v.id}`, {
        method: "PATCH",
        body: { scheduled_at: v.at.toISOString() },
        headers: { "If-Match": v.etag },
      }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["calendar"] }),
  });

  const byDay = new Map<string, Item[]>();
  for (const it of cal.data?.items ?? []) {
    const k = dayKey(new Date(it.at), tz);
    byDay.set(k, [...(byDay.get(k) ?? []), it]);
  }
  const countsByDay = new Map<string, DayCount[]>();
  for (const d of cal.data?.days ?? []) countsByDay.set(d.day, [...(countsByDay.get(d.day) ?? []), d]);
  const shortDays = (cal.data?.days ?? []).filter((d) => d.short && d.day >= today);

  function onDrop(day: string, e: React.DragEvent) {
    e.preventDefault();
    const raw = e.dataTransfer.getData("text/plain");
    if (!raw) return;
    const { id, etag, at } = JSON.parse(raw) as { id: string; etag: string; at: string };
    const time = hhmm(new Date(at), tz);
    if (dayKey(new Date(at), tz) === day) return;
    move.mutate({ id, etag, at: zonedToUtc(day, time, tz) });
  }

  const title =
    view === "week"
      ? `${first} – ${addDays(first, 6)}`
      : new Date(`${base.slice(0, 7)}-15T12:00:00Z`).toLocaleDateString("en-US", { month: "long", year: "numeric" });

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="flex-1 text-xl font-semibold">Calendar</h1>
        <span className="text-sm text-muted">{title} · {tz}</span>
        <Button size="sm" variant="secondary" onClick={() => setAnchor(addDays(base, view === "week" ? -7 : -30))}>←</Button>
        <Button size="sm" variant="secondary" onClick={() => setAnchor(null)}>Today</Button>
        <Button size="sm" variant="secondary" onClick={() => setAnchor(addDays(base, view === "week" ? 7 : 30))}>→</Button>
        <Button size="sm" variant={view === "week" ? "default" : "ghost"} onClick={() => setView("week")}>Week</Button>
        <Button size="sm" variant={view === "month" ? "default" : "ghost"} onClick={() => setView("month")}>Month</Button>
      </div>
      {shortDays.length > 0 && (
        <Alert tone="warning">
          {shortDays.length} account-day(s) in view are under the daily minimum. Add content and it fills
          the open slots automatically.
        </Alert>
      )}
      {move.error && <Alert tone="danger">{errText(move.error)}</Alert>}
      <Card>
        <CardContent className="p-2">
          <div className="grid grid-cols-7 gap-1">
            {WEEKDAYS.map((d) => (
              <div key={d} className="px-1 text-xs font-medium text-muted">{d}</div>
            ))}
            {daysList.map((day) => {
              const items = byDay.get(day) ?? [];
              const outside = view === "month" && day.slice(0, 7) !== base.slice(0, 7);
              return (
                <div
                  key={day}
                  data-testid={`day-${day}`}
                  onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; }}
                  onDrop={(e) => onDrop(day, e)}
                  className={cn(
                    "flex flex-col gap-1 rounded-md border border-border p-1",
                    view === "week" ? "min-h-72" : "min-h-28",
                    day === today && "ring-2 ring-primary/40",
                    outside && "opacity-50",
                  )}
                >
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-medium">{Number(day.slice(8))}</span>
                    {view === "month" && items.length > 0 && <Badge>{items.length}</Badge>}
                  </div>
                  <Coverage counts={day >= today ? countsByDay.get(day) ?? [] : []} />
                  {(view === "week" ? items : items.slice(0, 3)).map((it) => <Chip key={it.id} it={it} tz={tz} />)}
                  {view === "month" && items.length > 3 && (
                    <button className="text-left text-[10px] text-primary" onClick={() => { setAnchor(day); setView("week"); }}>
                      +{items.length - 3} more
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </CardContent>
      </Card>
      <p className="text-xs text-muted">Drag a post to another day to move it (same time of day). Moved posts stay where you put them.</p>
    </div>
  );
}

export default function CalendarPage() {
  // "today" depends on the clock, so render it per visit rather than at build time.
  return (
    <Suspense fallback={<p className="text-sm text-muted">Loading calendar…</p>}>
      <CalendarView />
    </Suspense>
  );
}
