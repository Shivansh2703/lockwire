// What the application menu needs to know: which robot is open, and the last robots opened.
// The recent list is newest first, capped, in userData/recent.json (as assistant.json): each robot's path and the name the start screen shows for it.
import { AsyncLocalStorage } from "node:async_hooks";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { app } from "electron";

export const RECENT_CAP = 10;
let current: string | null = null;
// The window shows only a refusal for `current` (no verdict). Set by the window's own report; cleared when the robot changes, a robot opens, or Close runs.
let refusedOnly = false;
const listeners = new Set<() => void>();
// Close robot bumps `closes`; a request started before a Close carries the older count and cannot set the open robot again.
let closes = 0;
const begun = new AsyncLocalStorage<number>();
const stale = () => (begun.getStore() ?? closes) !== closes;

/** Runs one request (an IPC call or a menu open) remembering how many Closes came before it. */
export function asRequest<T>(fn: () => T): T {
  return begun.run(closes, fn);
}
const file = () => join(app.getPath("userData"), "recent.json");

type Entry = { path: string; name?: string };

function stored(): Entry[] {
  try {
    const list: unknown = JSON.parse(readFileSync(file(), "utf8"));
    if (!Array.isArray(list)) return [];
    return list.flatMap((e): Entry[] => typeof e === "string" ? [{ path: e }] : typeof e?.path === "string" ? [{ path: e.path, ...(typeof e.name === "string" ? { name: e.name } : {}) }] : []);
  } catch {
    return [];
  }
}

function save(list: Entry[]): void {
  try {
    writeFileSync(file(), JSON.stringify(list));
  } catch {
    // no persistence; the menu still shows this session's list
  }
  for (const cb of listeners) cb();
}

/** Newest first; a file that is gone is left out. */
export function recentRobots(): string[] {
  return stored().map((e) => e.path).filter((p) => existsSync(p));
}

/** The name the start screen shows for this robot, when it was recorded. */
export function recentName(path: string): string | undefined {
  return stored().find((e) => e.path === path)?.name;
}

/** The robot just opened: current, and first in the recent list. */
export function noteOpened(path: string, name?: string): void {
  if (stale()) return; // the window was closed while this open ran: it shows the start screen, not this robot
  current = path;
  refusedOnly = false;
  save([{ path, ...(name ? { name } : {}) }, ...stored().filter((e) => e.path !== path)].slice(0, RECENT_CAP));
}

/** The window now shows this robot, or none (not an open: the recent list is untouched, and no Close is counted). */
export function setCurrentRobot(path: string | null, refused?: boolean): void {
  if (stale()) return;
  const only = path !== null && (refused ?? (path === current && refusedOnly));
  if (path === current && only === refusedOnly) return;
  current = path;
  refusedOnly = only;
  for (const cb of listeners) cb();
}

/** A page load in the window's main frame (a reload, or a reload after a renderer crash) starts it blank: forget the shown robot
 * here, in main, so Undo and Redo go off with it. It cannot race the launch reopen: the new page's first script runs after
 * this navigation started, so its open and report come later and set the robot again. */
export function forgetShownOnLoad(wc: { on(event: "did-start-navigation", cb: (details: { isMainFrame: boolean; isSameDocument: boolean }) => void): unknown }): void {
  wc.on("did-start-navigation", (d) => { if (d.isMainFrame && !d.isSameDocument) setCurrentRobot(null); });
}

/** File > Close robot: the window is back on the start screen, so no robot is open. */
export function closeRobot(): void {
  closes++;
  refusedOnly = false;
  if (current === null) return;
  current = null;
  for (const cb of listeners) cb();
}

export function clearRecent(): void {
  save([]);
}

export function currentRobot(): string | null {
  return current;
}

/** True while the window shows only a refusal for the open robot: its lockfile is not what is on screen. */
export function shownRefusalOnly(): boolean {
  return refusedOnly;
}

/** Rebuild the menu now (a paid build learned something the menu shows, e.g. which links are plates). */
export function refreshMenu(): void {
  for (const cb of listeners) cb();
}

export function onMenuState(cb: () => void): void {
  listeners.add(cb);
}
