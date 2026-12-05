"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Textarea } from "@/components/ui/input";
import { api, ApiError, upload, type Account, type Media, type Platform, type Post } from "@/lib/api";
import { LIMITS, parseTags, renderCaption } from "@/lib/captions";
import { useWorkspace } from "@/lib/hooks";
import { uploadMultipart } from "@/lib/multipart";
import { zonedToUtc } from "@/lib/time";
import { cn } from "@/lib/utils";

type Text = { title: string; caption: string; tags: string; firstComment: string };
const EMPTY: Text = { title: "", caption: "", tags: "", firstComment: "" };
const NAMES: Record<Platform, string> = { youtube: "YouTube", instagram: "Instagram", tiktok: "TikTok" };

function errText(e: unknown) {
  return e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ""}` : String(e);
}

function Counter({ n, max }: { n: number; max: number }) {
  return (
    <span className={cn("text-xs tabular-nums", n > max ? "text-danger" : "text-muted")}>
      {n}/{max}
    </span>
  );
}

function PlatformText({
  platform,
  value,
  onChange,
}: {
  platform: Platform;
  value: Text;
  onChange: (t: Text) => void;
}) {
  const full = renderCaption(value.caption, parseTags(value.tags));
  const lim = LIMITS[platform];
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border p-3" data-testid={`text-${platform}`}>
      <span className="font-medium">{NAMES[platform]}</span>
      {platform === "youtube" && (
        <div className="flex flex-col gap-1">
          <div className="flex justify-between">
            <Label htmlFor={`title-${platform}`}>Title</Label>
            <Counter n={value.title.length} max={LIMITS.youtube.title} />
          </div>
          <Input
            id={`title-${platform}`}
            value={value.title}
            onChange={(e) => onChange({ ...value, title: e.target.value })}
            placeholder="Shown under the Short"
          />
        </div>
      )}
      <div className="flex flex-col gap-1">
        <div className="flex justify-between">
          <Label htmlFor={`caption-${platform}`}>{platform === "youtube" ? "Description" : "Caption"}</Label>
          <Counter n={full.length} max={lim.caption} />
        </div>
        <Textarea
          id={`caption-${platform}`}
          value={value.caption}
          onChange={(e) => onChange({ ...value, caption: e.target.value })}
        />
      </div>
      <div className="flex flex-col gap-1">
        <Label htmlFor={`tags-${platform}`}>Hashtags</Label>
        <Input
          id={`tags-${platform}`}
          value={value.tags}
          onChange={(e) => onChange({ ...value, tags: e.target.value })}
          placeholder="#shorts, money"
        />
      </div>
      {platform !== "tiktok" && (
        <div className="flex flex-col gap-1">
          <Label htmlFor={`fc-${platform}`}>First comment (optional)</Label>
          <Input
            id={`fc-${platform}`}
            value={value.firstComment}
            onChange={(e) => onChange({ ...value, firstComment: e.target.value })}
          />
        </div>
      )}
    </div>
  );
}

function Results({ post, accounts }: { post: Post; accounts: Account[] }) {
  const byId = Object.fromEntries(accounts.map((a) => [a.id, a]));
  return (
    <ul className="flex flex-col gap-2 text-sm" data-testid="results">
      {post.publications.map((p) => (
        <li key={p.id} className="flex flex-wrap items-center gap-2">
          <Badge variant="primary">{p.platform}</Badge>
          <span>{byId[p.social_account_id]?.handle}</span>
          <Badge variant={p.state === "published" ? "success" : p.state === "failed" ? "danger" : "warning"}>
            {p.state}
          </Badge>
          {p.dry_run && <Badge>dry-run</Badge>}
          {p.state === "scheduled" && (
            <span className="text-muted" data-testid="scheduled-at">{new Date(p.scheduled_at).toLocaleString()}</span>
          )}
          {p.remote_url && (
            p.remote_url.startsWith("http")
              ? <a className="text-primary underline" href={p.remote_url} target="_blank" rel="noreferrer">{p.remote_url}</a>
              : <code className="text-xs">{p.remote_url}</code>
          )}
          {p.state !== "published" && p.state_reason && <span className="text-muted">{p.state_reason}</span>}
        </li>
      ))}
    </ul>
  );
}

export default function ComposePage() {
  const qc = useQueryClient();
  const accounts = useQuery({ queryKey: ["accounts"], queryFn: () => api<Account[]>("/accounts") });
  const [media, setMedia] = useState<Media[]>([]);
  const [texts, setTexts] = useState<Record<Platform, Text>>({ youtube: EMPTY, instagram: EMPTY, tiktok: EMPTY });
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const [done, setDone] = useState<Post | null>(null);
  const [when, setWhen] = useState("");
  const ws = useWorkspace();
  const tz = ws.data?.timezone ?? "UTC";

  const active = (accounts.data ?? []).filter((a) => a.status === "active");
  const selected = picked ?? new Set(active.map((a) => a.id));
  const platforms = [...new Set(active.filter((a) => selected.has(a.id)).map((a) => a.platform))];

  const [progress, setProgress] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const cfg = useQuery({
    queryKey: ["upload-config"],
    queryFn: () => api<{ multipart: boolean; part_size: number }>("/uploads/config"),
  });
  const up = useMutation({
    mutationFn: async (files: FileList) => {
      const out: Media[] = [];
      for (const f of Array.from(files)) {
        // Big files go straight to object storage in resumable parts when S3/R2 is configured.
        if (cfg.data?.multipart && f.size > cfg.data.part_size) {
          out.push(
            await uploadMultipart<Media>(f, (d, t) => setProgress(`${f.name}: ${Math.floor((d / t) * 100)}%`)),
          );
        } else {
          setProgress(f.name);
          out.push(await upload<Media>("/media", f));
        }
      }
      return out;
    },
    onSuccess: (m) => setMedia((prev) => [...prev, ...m]),
    onSettled: () => setProgress(null),
  });
  const fromUrl = useMutation({
    mutationFn: (u: string) => api<Media>("/media/import-url", { method: "POST", body: { url: u } }),
    onSuccess: (m) => {
      setMedia((prev) => [...prev, m]);
      setUrl("");
    },
  });

  const submit = useMutation({
    mutationFn: async (action: "now" | "queue" | "at" | "draft") => {
      const variants = Object.fromEntries(
        platforms.map((p) => {
          const t = texts[p];
          return [p, {
            title: p === "youtube" ? t.title || null : null,
            caption: t.caption,
            hashtags: parseTags(t.tags),
            first_comment: t.firstComment || null,
          }];
        }),
      );
      const post = await api<Post>("/posts", {
        method: "POST",
        body: { media_ids: media.map((m) => m.id), variants, title_internal: texts.youtube.title || null },
      });
      if (action === "draft") return post;
      if (action === "now") {
        return api<Post>(`/posts/${post.id}/publish-now`, {
          method: "POST",
          body: { account_ids: [...selected] },
        });
      }
      const [day, time] = when.split("T");
      await api("/schedule", {
        method: "POST",
        body:
          action === "queue"
            ? { post_ids: [post.id], mode: "queue", account_ids: [...selected] }
            : { post_ids: [post.id], mode: "at", at: zonedToUtc(day, time, tz).toISOString(), account_ids: [...selected] },
      });
      return api<Post>(`/posts/${post.id}`);
    },
    onSuccess: (post) => {
      setDone(post);
      qc.invalidateQueries({ queryKey: ["posts"] });
      qc.invalidateQueries({ queryKey: ["calendar"] });
    },
  });

  function reset() {
    setMedia([]);
    setTexts({ youtube: EMPTY, instagram: EMPTY, tiktok: EMPTY });
    setDone(null);
    submit.reset();
  }

  if (accounts.data && accounts.data.length === 0) {
    return (
      <Card>
        <CardHeader><CardTitle>Compose</CardTitle></CardHeader>
        <CardContent className="text-sm">
          Connect an account first (a demo account works too): <Link className="text-primary underline" href="/accounts">Accounts</Link>.
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <h1 className="text-xl font-semibold">Compose</h1>
      <Card>
        <CardHeader>
          <CardTitle>1. Media</CardTitle>
          <CardDescription>
            One video (Short/Reel/TikTok), or several images for a carousel (YouTube gets it as a slideshow Short).
            PostPilot fixes size, frame rate, codecs and loudness for each platform.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <Input
            type="file"
            aria-label="Media file"
            accept="video/*,image/*"
            multiple
            onChange={(e) => e.target.files?.length && up.mutate(e.target.files)}
          />
          <div className="flex gap-2">
            <Input
              aria-label="Media URL"
              placeholder="…or paste a link (direct, Google Drive or Dropbox share link)"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
            <Button variant="secondary" disabled={!url || fromUrl.isPending} onClick={() => fromUrl.mutate(url)}>
              {fromUrl.isPending ? "Importing…" : "Import"}
            </Button>
          </div>
          {up.isPending && <p className="text-sm text-muted">Uploading {progress}…</p>}
          {up.error && <Alert tone="danger">{errText(up.error)}</Alert>}
          {fromUrl.error && <Alert tone="danger">{errText(fromUrl.error)}</Alert>}
          <ul className="flex flex-col gap-1 text-sm">
            {media.map((m) => (
              <li key={m.id} className="flex items-center gap-2" data-testid="media-item">
                {m.thumbnail_url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={m.thumbnail_url} alt="" className="h-12 w-7 rounded object-cover" />
                ) : m.kind === "image" && m.url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={m.url} alt="" className="h-12 w-7 rounded object-cover" />
                ) : null}
                <Badge>{m.kind}</Badge>
                <span>{m.filename}</span>
                {m.width && m.height && <span className="text-muted">{m.width}×{m.height}</span>}
                {m.duration_ms != null && <span className="text-muted">{(m.duration_ms / 1000).toFixed(1)}s</span>}
                {m.duplicate_of && <Badge variant="warning">uploaded before</Badge>}
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>2. Accounts</CardTitle></CardHeader>
        <CardContent className="flex flex-wrap gap-4 text-sm">
          {active.map((a) => (
            <label key={a.id} className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={selected.has(a.id)}
                onChange={(e) => {
                  const next = new Set(selected);
                  if (e.target.checked) next.add(a.id);
                  else next.delete(a.id);
                  setPicked(next);
                }}
              />
              {NAMES[a.platform]} · {a.handle}
              {a.dry_run && <Badge variant="warning">dry-run</Badge>}
            </label>
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>3. Text per platform</CardTitle>
          <CardDescription>Counters include the hashtags as they will be sent.</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-3 lg:grid-cols-3">
          {platforms.map((p) => (
            <PlatformText key={p} platform={p} value={texts[p]} onChange={(t) => setTexts({ ...texts, [p]: t })} />
          ))}
        </CardContent>
      </Card>

      {submit.error && <Alert tone="danger">{errText(submit.error)}</Alert>}
      {done ? (
        <Card>
          <CardHeader>
            <CardTitle>
              {!done.publications.length ? "Saved" : done.publications.every((p) => p.state === "scheduled") ? "Scheduled" : "Sent"}
            </CardTitle>
            <CardDescription>Post status: {done.status}</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {accounts.data && <Results post={done} accounts={accounts.data} />}
            <div className="flex gap-2">
              <Button onClick={reset}>New post</Button>
              <Link href="/posts"><Button variant="secondary">All posts</Button></Link>
            </div>
          </CardContent>
        </Card>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            onClick={() => submit.mutate("queue")}
            disabled={!media.length || !selected.size || submit.isPending}
          >
            Add to queue
          </Button>
          <Button
            variant="secondary"
            onClick={() => submit.mutate("now")}
            disabled={!media.length || !selected.size || submit.isPending}
          >
            Post now
          </Button>
          <Input
            type="datetime-local"
            aria-label="Schedule time"
            className="w-56"
            value={when}
            onChange={(e) => setWhen(e.target.value)}
          />
          <Button
            variant="secondary"
            onClick={() => submit.mutate("at")}
            disabled={!media.length || !selected.size || !when || submit.isPending}
          >
            Schedule at
          </Button>
          <Button variant="ghost" onClick={() => submit.mutate("draft")} disabled={!media.length || submit.isPending}>
            Save draft
          </Button>
          <span className="text-xs text-muted">Times are {tz}.</span>
        </div>
      )}
    </div>
  );
}
