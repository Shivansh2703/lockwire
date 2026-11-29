// 054-166: "sidecar" is the app's own word for its engine; a person never reads it. Every message
// the main process throws or stores for the screen says "the engine". The only literals that may
// carry the word are the internal prefixes preload's plain() strips ("sidecar: ", "sidecar:restart: ")
// and the log line "sidecar stderr:" (dev log, never shown).
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// The free copy of the app (npm run check:free) has no pro/ folders, so the pro files are skipped there and only
// there: in a checkout that has src/main/pro, a renamed or missing pro file still fails this test loudly.
const HAS_PRO = existsSync(join(process.cwd(), "src", "main", "pro"));
const FILES = ["main/sidecar.ts", "main/ipc.ts", "main/ipcKit.ts", "main/pro/index.ts", "renderer/pro/ActuatorReviewDraft.tsx"].filter(
  (f) => !f.includes("/pro/") || HAS_PRO,
);
const SHOWN = /(?:new Error\(|super\(|message:\s*|failPending\()\s*(?:[^"'`\n]*\?\?\s*)?(["'`])((?:\\.|(?!\1).)*)\1/g;

describe("person-visible engine messages", () => {
  it.each(FILES)("%s: no thrown or stored message says sidecar", (file) => {
    const src = readFileSync(join(process.cwd(), "src", file), "utf8");
    const words = [...src.matchAll(SHOWN)].map((m) => m[2] ?? "").filter((t) => /sidecar/i.test(t) && !/^sidecar(:[a-z-]+)*: /.test(t));
    expect(words).toEqual([]);
  });
});
