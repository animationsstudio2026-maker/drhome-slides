"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { api, ApiError, type Post, type Publication } from "@/lib/api";
import { useWorkspace } from "@/lib/hooks";
import { formatDateTime } from "@/lib/utils";

const STATE_TONE: Record<string, "success" | "danger" | "warning" | "default"> = {
  published: "success",
  failed: "danger",
  paused: "warning",
  deferred: "warning",
  retry_wait: "warning",
};

function PubRow({ p }: { p: Publication }) {
  const qc = useQueryClient();
  const act = useMutation({
    mutationFn: (action: string) =>
      action === "post now"
        ? api(`/posts/${p.post_id}/publish-now`, { method: "POST", body: { account_ids: [p.social_account_id] } })
        : api(`/publications/${p.id}/action`, { method: "POST", body: { action } }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["posts"] }),
  });
  const actions =
    p.state === "failed" ? ["retry"]
    : p.state === "paused" ? ["resume", "cancel"]
    : ["scheduled", "retry_wait", "deferred"].includes(p.state) ? ["post now", "pause", "cancel"]
    : [];
  return (
    <li className="flex flex-wrap items-center gap-2 text-sm">
      <Badge variant="primary">{p.platform}</Badge>
      <Badge variant={STATE_TONE[p.state] ?? "default"}>{p.state}</Badge>
      {p.dry_run && <Badge>dry-run</Badge>}
      {p.state === "scheduled" && <span className="text-muted">{new Date(p.scheduled_at).toLocaleString()}</span>}
      {p.remote_url && (
        p.remote_url.startsWith("http")
          ? <a className="text-primary underline" href={p.remote_url} target="_blank" rel="noreferrer">open</a>
          : <code className="text-xs">{p.remote_url}</code>
      )}
      {p.state !== "published" && (p.state_reason || p.last_error_message) && (
        <span className="text-muted">{p.state_reason ?? p.last_error_message}</span>
      )}
      {p.warnings.map((w) => <Badge key={w} variant="warning">{w}</Badge>)}
      {actions.map((a) => (
        <Button key={a} size="sm" variant="ghost" onClick={() => act.mutate(a)} disabled={act.isPending}>{a}</Button>
      ))}
      {act.error && <span className="text-danger">{act.error instanceof ApiError ? act.error.message : String(act.error)}</span>}
    </li>
  );
}

export default function PostsPage() {
  const ws = useWorkspace();
  const [status, setStatus] = useState("");
  const posts = useQuery({
    queryKey: ["posts", status],
    queryFn: () => api<Post[]>(`/posts?limit=100${status ? `&status=${status}` : ""}`),
    refetchInterval: 15_000,
  });
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="flex-1 text-xl font-semibold">Posts</h1>
        <Select className="w-44" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
          <option value="">All</option>
          <option value="draft">Draft</option>
          <option value="approved">Approved</option>
          <option value="scheduled">Scheduled</option>
          <option value="published">Published</option>
          <option value="publishing">Publishing</option>
          <option value="failed">Failed</option>
        </Select>
        <Link href="/compose"><Button>New post</Button></Link>
      </div>
      {posts.error && <Alert tone="danger">{String(posts.error)}</Alert>}
      {posts.data?.length === 0 && <p className="text-sm text-muted">Nothing here yet.</p>}
      <div className="flex flex-col gap-3">
        {posts.data?.map((post) => {
          const yt = post.variants.find((v) => v.platform === "youtube");
          const label = post.title_internal || yt?.title || post.variants[0]?.caption.slice(0, 60) || post.media[0]?.filename || "Untitled";
          return (
            <Card key={post.id} data-testid="post-card">
              <CardContent className="flex flex-col gap-2 pt-5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{label}</span>
                  <Badge>{post.kind}</Badge>
                  <Badge variant={STATE_TONE[post.status] ?? "default"}>{post.status}</Badge>
                  <span className="ml-auto text-xs text-muted">
                    {formatDateTime(post.created_at, ws.data?.timezone)} · {post.source}
                  </span>
                </div>
                <ul className="flex flex-col gap-1">
                  {post.publications.map((p) => <PubRow key={p.id} p={p} />)}
                </ul>
              </CardContent>
            </Card>
          );
        })}
      </div>
    </div>
  );
}
