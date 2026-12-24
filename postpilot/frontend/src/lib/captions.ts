// Mirrors backend app/services/posts.py (LIMITS, render_caption) so counters match the server.

export const LIMITS = {
  youtube: { title: 100, caption: 5000, hashtags: 15 },
  instagram: { caption: 2200, hashtags: 30 },
  tiktok: { caption: 2200 },
} as const;

const HASHTAG = /(?<!\w)#(\w+)/gu;

export function parseTags(input: string): string[] {
  return input
    .split(/[\s,]+/)
    .map((t) => t.replace(/^#+/, "").trim())
    .filter(Boolean);
}

export function renderCaption(caption: string, hashtags: string[]): string {
  const present = new Set([...caption.matchAll(HASHTAG)].map((m) => m[1].toLowerCase()));
  const extra = hashtags.filter((t) => !present.has(t.toLowerCase())).map((t) => `#${t}`);
  if (extra.length === 0) return caption;
  const sep = caption && !caption.slice(-2).includes("\n") ? "\n\n" : "";
  return `${caption}${sep}${extra.join(" ")}`.trim();
}
