"use client";

// TikTok's Direct Post rules: show the creator, let the user pick privacy (no default), respect
// interactions the creator disabled, disclose commercial content, and get music-usage consent.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Label, Select } from "@/components/ui/input";
import { api, ApiError, type Account } from "@/lib/api";

type CreatorInfo = {
  creator_username?: string;
  creator_nickname?: string;
  creator_avatar_url?: string | null;
  privacy_level_options: string[];
  comment_disabled: boolean;
  duet_disabled: boolean;
  stitch_disabled: boolean;
  max_video_post_duration_sec?: number;
  demo?: boolean;
};

export type TikTokSettingsValue = {
  privacy_level: string;
  allow_comment: boolean;
  allow_duet: boolean;
  allow_stitch: boolean;
  disclose_commercial: boolean;
  brand_organic: boolean;
  brand_content: boolean;
  ai_generated: boolean;
  music_consent: boolean;
};

const PRIVACY_LABEL: Record<string, string> = {
  PUBLIC_TO_EVERYONE: "Everyone",
  MUTUAL_FOLLOW_FRIENDS: "Friends",
  FOLLOWER_OF_CREATOR: "Followers",
  SELF_ONLY: "Only me",
};

const MUSIC_URL = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en";
const BRANDED_URL = "https://www.tiktok.com/legal/page/global/bc-policy/en";

function blank(saved: Partial<TikTokSettingsValue> | undefined): TikTokSettingsValue {
  return {
    privacy_level: saved?.privacy_level ?? "",
    allow_comment: saved?.allow_comment ?? false,
    allow_duet: saved?.allow_duet ?? false,
    allow_stitch: saved?.allow_stitch ?? false,
    disclose_commercial: saved?.disclose_commercial ?? false,
    brand_organic: saved?.brand_organic ?? false,
    brand_content: saved?.brand_content ?? false,
    ai_generated: saved?.ai_generated ?? false,
    music_consent: saved?.music_consent ?? false,
  };
}

function Check({
  label,
  checked,
  disabled,
  onChange,
  note,
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (v: boolean) => void;
  note?: string;
}) {
  return (
    <label className={`flex items-center gap-2 ${disabled ? "text-muted" : ""}`}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      {label}
      {note && <span className="text-xs text-muted">({note})</span>}
    </label>
  );
}

export function TikTokSettings({ a }: { a: Account }) {
  const qc = useQueryClient();
  const saved = (a.platform_meta?.post_settings ?? undefined) as Partial<TikTokSettingsValue> | undefined;
  const [open, setOpen] = useState(!saved && a.mode !== "inbox");
  const [v, setV] = useState<TikTokSettingsValue>(() => blank(saved));
  const info = useQuery({
    queryKey: ["creator-info", a.id],
    queryFn: () => api<CreatorInfo>(`/accounts/${a.id}/creator-info`),
    enabled: open,
  });
  const save = useMutation({
    mutationFn: () => api(`/accounts/${a.id}`, { method: "PATCH", body: { tiktok_settings: v } }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      setOpen(false);
    },
  });
  const set = (k: keyof TikTokSettingsValue) => (val: boolean | string) => setV({ ...v, [k]: val });
  const ci = info.data;
  const brandedPrivate = v.brand_content && v.privacy_level === "SELF_ONLY";
  const disclosureIncomplete = v.disclose_commercial && !v.brand_content && !v.brand_organic;
  const canSave = !!v.privacy_level && v.music_consent && !brandedPrivate && !disclosureIncomplete;

  if (!open) {
    return (
      <div className="flex items-center gap-2 text-sm">
        <span className="text-muted">
          TikTok posts:{" "}
          {saved?.privacy_level ? `${PRIVACY_LABEL[saved.privacy_level] ?? saved.privacy_level}` : "settings needed"}
        </span>
        <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
          {saved ? "Edit TikTok settings" : "Set TikTok settings"}
        </Button>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border p-3 text-sm" data-testid="tiktok-settings">
      {!saved && a.mode !== "inbox" && (
        <Alert tone="warning">TikTok needs your choices below before PostPilot can post to this account.</Alert>
      )}
      {info.isLoading && <p className="text-muted">Loading TikTok account…</p>}
      {info.error && (
        <Alert tone="danger">
          {info.error instanceof ApiError ? info.error.message : String(info.error)}
        </Alert>
      )}
      {ci && (
        <>
          <div className="flex items-center gap-2">
            {ci.creator_avatar_url && (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={ci.creator_avatar_url} alt="" className="h-8 w-8 rounded-full" />
            )}
            <span>
              Posting as <strong>{ci.creator_nickname ?? ci.creator_username}</strong>
              {ci.creator_username && <span className="text-muted"> @{ci.creator_username}</span>}
            </span>
            {ci.max_video_post_duration_sec && (
              <span className="text-xs text-muted">· videos up to {ci.max_video_post_duration_sec} s</span>
            )}
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor={`tt-privacy-${a.id}`}>Who can view your posts</Label>
            <Select
              id={`tt-privacy-${a.id}`}
              className="w-56"
              value={v.privacy_level}
              onChange={(e) => set("privacy_level")(e.target.value)}
            >
              <option value="" disabled>
                Choose…
              </option>
              {ci.privacy_level_options.map((p) => (
                <option key={p} value={p} disabled={p === "SELF_ONLY" && v.brand_content}>
                  {PRIVACY_LABEL[p] ?? p}
                  {p === "SELF_ONLY" && v.brand_content ? " (not for branded content)" : ""}
                </option>
              ))}
            </Select>
          </div>
          <div className="flex flex-wrap gap-4">
            <Check label="Allow comments" checked={v.allow_comment && !ci.comment_disabled} disabled={ci.comment_disabled} onChange={set("allow_comment")} note={ci.comment_disabled ? "off in your TikTok settings" : undefined} />
            <Check label="Allow Duet" checked={v.allow_duet && !ci.duet_disabled} disabled={ci.duet_disabled} onChange={set("allow_duet")} note={ci.duet_disabled ? "off in your TikTok settings" : undefined} />
            <Check label="Allow Stitch" checked={v.allow_stitch && !ci.stitch_disabled} disabled={ci.stitch_disabled} onChange={set("allow_stitch")} note={ci.stitch_disabled ? "off in your TikTok settings" : undefined} />
          </div>
          <div className="flex flex-col gap-2 rounded-md border border-border p-2">
            <Check
              label="Disclose commercial content (promotes a brand, product or service)"
              checked={v.disclose_commercial}
              onChange={(on) => setV({ ...v, disclose_commercial: on, ...(on ? {} : { brand_organic: false, brand_content: false }) })}
            />
            {v.disclose_commercial && (
              <div className="ml-6 flex flex-col gap-1">
                <Check label="Your brand" checked={v.brand_organic} onChange={set("brand_organic")} />
                <Check label="Branded content (paid partnership)" checked={v.brand_content} onChange={set("brand_content")} />
                <span className="text-xs text-muted">
                  {v.brand_content
                    ? 'Posts will be labeled "Paid partnership".'
                    : v.brand_organic
                      ? 'Posts will be labeled "Promotional content".'
                      : "Pick at least one."}
                </span>
              </div>
            )}
          </div>
          <Check label="Label posts as AI-generated" checked={v.ai_generated} onChange={set("ai_generated")} />
          <label className="flex items-start gap-2">
            <input type="checkbox" checked={v.music_consent} onChange={(e) => set("music_consent")(e.target.checked)} />
            <span>
              By posting, you agree to TikTok&apos;s{" "}
              {v.brand_content && (
                <>
                  <a className="underline" href={BRANDED_URL} target="_blank" rel="noreferrer">Branded Content Policy</a> and{" "}
                </>
              )}
              <a className="underline" href={MUSIC_URL} target="_blank" rel="noreferrer">Music Usage Confirmation</a>.
            </span>
          </label>
          <p className="text-xs text-muted">
            These apply to every scheduled TikTok post from this account unless a post sets its own. After
            publishing, TikTok may take a few minutes to process a post before it appears on the profile.
          </p>
          {brandedPrivate && <Alert tone="warning">Branded content can&apos;t be private.</Alert>}
          {save.error && <Alert tone="danger">{save.error instanceof ApiError ? save.error.message : String(save.error)}</Alert>}
          <div className="flex gap-2">
            <Button size="sm" disabled={!canSave || save.isPending} onClick={() => save.mutate()}>
              Save TikTok settings
            </Button>
            {saved && (
              <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
                Cancel
              </Button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
