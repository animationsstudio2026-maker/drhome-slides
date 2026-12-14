// Wall-clock helpers for a given IANA time zone (the workspace's), independent of the browser's.

type Parts = { y: number; m: number; d: number; hh: number; mm: number; wd: number };
const WD: Record<string, number> = { Mon: 0, Tue: 1, Wed: 2, Thu: 3, Fri: 4, Sat: 5, Sun: 6 };

export function partsIn(date: Date, tz: string): Parts {
  const f = new Intl.DateTimeFormat("en-US", {
    timeZone: tz,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    weekday: "short",
    hourCycle: "h23",
  });
  const p = Object.fromEntries(f.formatToParts(date).map((x) => [x.type, x.value]));
  return {
    y: Number(p.year),
    m: Number(p.month),
    d: Number(p.day),
    hh: Number(p.hour),
    mm: Number(p.minute),
    wd: WD[p.weekday as string],
  };
}

/** "YYYY-MM-DD" of a moment in the zone. */
export function dayKey(date: Date, tz: string): string {
  const p = partsIn(date, tz);
  return `${p.y}-${String(p.m).padStart(2, "0")}-${String(p.d).padStart(2, "0")}`;
}

export function hhmm(date: Date, tz: string): string {
  const p = partsIn(date, tz);
  return `${String(p.hh).padStart(2, "0")}:${String(p.mm).padStart(2, "0")}`;
}

/** Local wall time in `tz` -> UTC Date. A time inside a DST gap moves forward (like the server). */
export function zonedToUtc(day: string, time: string, tz: string): Date {
  const [y, m, d] = day.split("-").map(Number);
  const [hh, mm] = time.split(":").map(Number);
  const wanted = Date.UTC(y, m - 1, d, hh, mm);
  let guess = wanted;
  for (let i = 0; i < 3; i++) {
    const p = partsIn(new Date(guess), tz);
    const seen = Date.UTC(p.y, p.m - 1, p.d, p.hh, p.mm);
    guess += wanted - seen;
  }
  const wall = (t: number) => {
    const p = partsIn(new Date(t), tz);
    return Date.UTC(p.y, p.m - 1, p.d, p.hh, p.mm);
  };
  // Ambiguous (fall back): prefer the first occurrence.
  if (wall(guess - 3600_000) === wanted) return new Date(guess - 3600_000);
  if (wall(guess) === wanted) return new Date(guess);
  // Inside a DST gap: the first instant whose wall time is past the wanted one (end of the gap).
  let lo = guess - 3 * 3600_000;
  let hi = guess + 3 * 3600_000;
  while (hi - lo > 60_000) {
    const mid = lo + Math.floor((hi - lo) / 120_000) * 60_000;
    if (wall(mid) >= wanted) hi = mid;
    else lo = mid;
  }
  return new Date(hi);
}

export function addDays(day: string, n: number): string {
  const [y, m, d] = day.split("-").map(Number);
  const t = new Date(Date.UTC(y, m - 1, d + n));
  return t.toISOString().slice(0, 10);
}

/** Monday of the week containing `day`. */
export function weekStart(day: string): string {
  const [y, m, d] = day.split("-").map(Number);
  const wd = (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7;
  return addDays(day, -wd);
}
