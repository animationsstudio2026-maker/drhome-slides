"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { api, ApiError, type Post } from "@/lib/api";
import { useWorkspace } from "@/lib/hooks";
import { formatDateTime } from "@/lib/utils";

type Pending = { id: string; title: string | null; kind: string; created_at: string; rejected_reason: string | null; ai_generated: boolean };

function Row({ p, canApprove }: { p: Pending; canApprove: boolean }) {
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const detail = useQuery({ queryKey: ["post", p.id], queryFn: () => api<Post>(`/posts/${p.id}`) });
  const inv = () => qc.invalidateQueries({ queryKey: ["approvals"] });
  const approve = useMutation({ mutationFn: () => api(`/posts/${p.id}/approve`, { method: "POST" }), onSuccess: inv });
  const reject = useMutation({ mutationFn: () => api(`/posts/${p.id}/reject`, { method: "POST", body: { reason } }), onSuccess: inv });
  const err = approve.error ?? reject.error;
  return (
    <li className="flex flex-col gap-2 py-3" data-testid="approval">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{p.title ?? "(untitled)"}</span>
        <Badge>{p.kind}</Badge>
        {p.ai_generated && <Badge variant="primary">AI captions</Badge>}
        <span className="text-xs text-muted">{formatDateTime(p.created_at)}</span>
        {p.rejected_reason && <Badge variant="warning">sent back: {p.rejected_reason}</Badge>}
      </div>
      <div className="grid gap-2 text-sm md:grid-cols-3">
        {detail.data?.variants.map((v) => (
          <div key={v.platform} className="rounded-md border border-border p-2">
            <div className="text-xs text-muted">{v.platform}</div>
            {v.title && <div className="font-medium">{v.title}</div>}
            <div className="whitespace-pre-wrap">{v.caption}</div>
            {!!v.hashtags.length && <div className="text-muted">{v.hashtags.map((t) => `#${t}`).join(" ")}</div>}
          </div>
        ))}
      </div>
      {canApprove && (
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => approve.mutate()}>Approve</Button>
          <Input aria-label="Reason" className="w-64" placeholder="What to fix (optional)" value={reason} onChange={(e) => setReason(e.target.value)} />
          <Button size="sm" variant="secondary" onClick={() => reject.mutate()}>Send back</Button>
        </div>
      )}
      {err && <Alert tone="danger">{err instanceof ApiError ? err.message : String(err)}</Alert>}
    </li>
  );
}

export default function ApprovalsPage() {
  const ws = useWorkspace();
  const list = useQuery({ queryKey: ["approvals"], queryFn: () => api<Pending[]>("/approvals") });
  const canApprove = ws.data?.role === "owner" || ws.data?.role === "approver";
  return (
    <div className="flex flex-col gap-6">
      <h1 className="text-xl font-semibold">Approvals</h1>
      <Card>
        <CardHeader>
          <CardTitle>{list.data?.length ? `${list.data.length} waiting` : "Nothing waiting"}</CardTitle>
          <CardDescription>
            {ws.data?.approval_required
              ? "New posts wait here until an owner or approver approves them."
              : <>Approvals are off: new posts are approved automatically. Turn them on with &quot;Require approval&quot; in <Link className="underline" href="/settings">Settings</Link>.</>}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <ul className="divide-y divide-border">
            {list.data?.map((p) => <Row key={p.id} p={p} canApprove={canApprove} />)}
          </ul>
        </CardContent>
      </Card>
    </div>
  );
}
