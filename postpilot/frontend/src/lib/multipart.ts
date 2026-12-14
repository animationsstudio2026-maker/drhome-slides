// Resumable multipart upload straight to S3/R2/MinIO. The API only signs parts; bytes never pass
// through it. Progress is remembered per file in localStorage, so a reload or a dropped connection
// resumes with the parts that are already uploaded.
import { api } from "@/lib/api";

type Start = { key: string; upload_id: string; part_size: number; parts: number };
type Saved = { key: string; upload_id: string; part_size: number };
type Part = { part: number; etag: string; size?: number };

const CONCURRENCY = 4;
const RETRIES = 4;

export function fileId(f: { name: string; size: number; lastModified: number }) {
  return `pp.mpu.${f.name}.${f.size}.${f.lastModified}`;
}

export function partRanges(size: number, partSize: number): [number, number, number][] {
  const out: [number, number, number][] = [];
  for (let i = 0, n = 1; i < size; i += partSize, n++) out.push([n, i, Math.min(i + partSize, size)]);
  return out;
}

async function putPart(url: string, body: Blob): Promise<string> {
  let last: unknown;
  for (let attempt = 0; attempt < RETRIES; attempt++) {
    try {
      const res = await fetch(url, { method: "PUT", body });
      if (res.ok) {
        const etag = res.headers.get("ETag");
        if (!etag) throw new Error("The storage bucket must expose the ETag header (CORS ExposeHeaders)");
        return etag;
      }
      if (res.status < 500 && res.status !== 408 && res.status !== 429) throw new Error(`part upload failed: ${res.status}`);
      last = new Error(`part upload failed: ${res.status}`);
    } catch (e) {
      last = e;
    }
    await new Promise((r) => setTimeout(r, 500 * 2 ** attempt));
  }
  throw last;
}

export async function uploadMultipart<T>(file: File, onProgress?: (done: number, total: number) => void): Promise<T> {
  const id = fileId(file);
  let saved: Saved | null = null;
  try {
    saved = JSON.parse(localStorage.getItem(id) ?? "null");
  } catch {
    saved = null;
  }
  let done: Part[] = [];
  if (saved) {
    try {
      done = (await api<{ parts: Part[] }>(`/uploads/multipart/parts?key=${encodeURIComponent(saved.key)}&upload_id=${encodeURIComponent(saved.upload_id)}`)).parts;
    } catch {
      saved = null; // expired or aborted: start over
      done = [];
    }
  }
  if (!saved) {
    const s = await api<Start>("/uploads/multipart", {
      method: "POST",
      body: { filename: file.name, mime: file.type || null, size: file.size },
    });
    saved = { key: s.key, upload_id: s.upload_id, part_size: s.part_size };
    localStorage.setItem(id, JSON.stringify(saved));
  }
  const { key, upload_id, part_size } = saved;
  const ranges = partRanges(file.size, part_size);
  const have = new Map(done.filter((p) => p.size === undefined || p.size > 0).map((p) => [p.part, p.etag]));
  let bytes = ranges.filter(([n]) => have.has(n)).reduce((a, [, s, e]) => a + (e - s), 0);
  onProgress?.(bytes, file.size);
  const todo = ranges.filter(([n]) => !have.has(n));
  let next = 0;
  async function worker() {
    while (next < todo.length) {
      const batch = todo.slice(next, next + 1);
      next += 1;
      const [n, s, e] = batch[0];
      const { urls } = await api<{ urls: Record<string, string> }>("/uploads/multipart/sign", {
        method: "POST",
        body: { key, upload_id, part_numbers: [n] },
      });
      have.set(n, await putPart(urls[String(n)], file.slice(s, e)));
      bytes += e - s;
      onProgress?.(bytes, file.size);
    }
  }
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, todo.length) }, worker));
  const out = await api<T>("/uploads/multipart/complete", {
    method: "POST",
    body: {
      key,
      upload_id,
      filename: file.name,
      mime: file.type || null,
      parts: ranges.map(([n]) => ({ part: n, etag: have.get(n) })),
    },
  });
  localStorage.removeItem(id);
  return out;
}
