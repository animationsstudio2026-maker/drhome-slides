"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/utils";

type AuditRow = {
  id: string; at: string; actor_type: string; actor_label: string | null; action: string;
  entity_type: string | null; entity_id: string | null;
  before: Record<string, unknown> | null; after: Record<string, unknown> | null;
};
type AuditPage = { items: AuditRow[]; next_cursor: string | null };

export default function AuditPage() {
  const [action, setAction] = useState("");
  const q = useInfiniteQuery({
    queryKey: ["audit", action],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const p = new URLSearchParams({ limit: "50" });
      if (pageParam) p.set("cursor", pageParam);
      if (action) p.set("action", action);
      return api<AuditPage>(`/audit-log?${p}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const rows = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">Audit log</h1>
        <Input className="w-64" placeholder="Filter by action prefix, e.g. auth." value={action}
          onChange={(e) => setAction(e.target.value)} aria-label="Filter by action" />
      </div>
      <Card>
        <CardContent className="p-0">
          <table className="w-full text-sm">
            <thead className="border-b border-border text-left text-muted">
              <tr><th className="px-4 py-2 font-medium">When</th><th className="px-4 py-2 font-medium">Who</th>
                <th className="px-4 py-2 font-medium">Action</th><th className="px-4 py-2 font-medium">Entity</th></tr>
            </thead>
            <tbody className="divide-y divide-border" data-testid="audit-rows">
              {rows.map((r) => (
                <tr key={r.id} title={JSON.stringify({ before: r.before, after: r.after })}>
                  <td className="whitespace-nowrap px-4 py-2">{formatDateTime(r.at)}</td>
                  <td className="px-4 py-2"><Badge>{r.actor_type}</Badge> {r.actor_label}</td>
                  <td className="px-4 py-2 font-mono">{r.action}</td>
                  <td className="px-4 py-2 text-muted">{r.entity_type ?? ""} {r.entity_id?.slice(0, 8) ?? ""}</td>
                </tr>
              ))}
              {!rows.length && !q.isLoading && (
                <tr><td colSpan={4} className="px-4 py-6 text-center text-muted">No events yet.</td></tr>
              )}
            </tbody>
          </table>
        </CardContent>
      </Card>
      {q.hasNextPage && (
        <div><Button variant="secondary" onClick={() => q.fetchNextPage()} disabled={q.isFetchingNextPage}>Load more</Button></div>
      )}
    </div>
  );
}
