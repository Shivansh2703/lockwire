// The last few robots opened, kept in localStorage like the theme (theme.ts).
export interface Recent { path: string; name: string; at?: number }

const KEY = "lockwire.recent";

export function readRecents(): Recent[] {
  try {
    const list = JSON.parse(window.localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(list) ? list.filter((r) => typeof r?.path === "string" && typeof r?.name === "string").slice(0, 5) : [];
  } catch {
    return [];
  }
}

function save(next: Recent[]): Recent[] {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // no persistence; the list still shows for this session
  }
  return next;
}

/** Newest first, no duplicate paths, at most 5. Returns the new list. */
export function pushRecent(item: Recent): Recent[] {
  return save([{ ...item, at: item.at ?? Date.now() }, ...readRecents().filter((r) => r.path !== item.path)].slice(0, 5));
}

/** A recent whose file is gone leaves the list. Returns the new list. */
export function removeRecent(path: string): Recent[] {
  return save(readRecents().filter((r) => r.path !== path));
}

/**
 * The robot the app reopens at launch: one lockfile path. Set when a robot is shown after a successful open; cleared by
 * Close robot, and taken (read and cleared at once) at launch, so a reopen that fails is never tried again on the next
 * launch. It is the start screen's own list that supplies the name and the missing-file note; this is only "reopen".
 */
const LAST = "lockwire.lastRobot";
export function rememberLast(path: string): void {
  try { window.localStorage.setItem(LAST, path); } catch { /* not reopened next launch */ }
}
export function forgetLast(): void {
  try { window.localStorage.removeItem(LAST); } catch { /* nothing stored */ }
}
export function takeLast(): string | null {
  try {
    const path = window.localStorage.getItem(LAST);
    window.localStorage.removeItem(LAST);
    return path || null;
  } catch { return null; }
}

/** "Checked by" is asked once and remembered: the last name used fills it next time. */
const BY = "lockwire.checkedBy";
export function lastCheckedBy(): string | null {
  try { return window.localStorage.getItem(BY); } catch { return null; }
}
export function rememberCheckedBy(name: string): void {
  try { if (name.trim()) window.localStorage.setItem(BY, name.trim()); } catch { /* this session only */ }
}

/** "today", "yesterday", "3 days ago" -- calendar days, so 23:50 then 00:10 reads "yesterday". */
export function ago(at: number, now = Date.now()): string {
  const day = (t: number) => new Date(t).setHours(0, 0, 0, 0);
  const n = Math.round((day(now) - day(at)) / 864e5);
  return n <= 0 ? "today" : n === 1 ? "yesterday" : `${n} days ago`;
}
