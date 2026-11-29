// The card's Before and After carry the engine's printed text of a datasheet mass (with its unit), read from RECORDED served `check` replies
// (served-check.fixture.json: the real served door on the TurtleBot3 model, before and after one link's mass was raised by 0.1 kg).
import { copyFileSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { describe, expect, it, vi } from "vitest";

import recorded from "./served-check.fixture.json";

const dir = mkdtempSync(join(tmpdir(), "shown-"));
vi.mock("electron", () => ({ app: { getPath: () => tmpdir() }, BrowserWindow: { getAllWindows: () => [] }, safeStorage: {} }));
vi.mock("./log", () => ({ writeLogLine: () => {} }));
vi.mock("./sidecar", () => ({
  callSidecar: async (path: string, init?: { body?: string }) => {
    if (path === "/v1/hello") return { json: async () => ({ commands: [] }) };
    const copy = JSON.parse(init!.body!).args.contract.includes(".card-"); // the engine is asked about the held change's copy last
    return { json: async () => (copy ? recorded.after : recorded.before) };
  },
}));
const { compareProposal } = await import("./proposalCheck");

describe("a held change's comparison", () => {
  it("shows the mass with its unit in the Before and After words, compares on the stored text, and keeps the stored text", async () => {
    const lock = join(dir, "lockwire.yaml");
    writeFileSync(lock, "{}");
    const before = recorded.before.payload.findings.find((f) => f.quantity.startsWith("datasheet/"))!, after = recorded.after.payload.findings.find((f) => f.quantity.startsWith("datasheet/"))!;
    const c = await compareProposal(lock, async (copy) => (copyFileSync(lock, copy), null));
    if ("error" in c) throw new Error(c.error);
    expect(c.changes.filter((x) => x.quantity.startsWith("datasheet/"))).toEqual([{ kind: "changed", severity: "violation", quantity: after.quantity, observed: after.observed, expected: after.expected, observedShown: after.observed_shown, was: before.observed, wasShown: before.observed_shown }]);
    expect(after.observed_shown).toBe("URDF sum of link masses: 1.654 kg");
    expect(c.changes.find((x) => x.quantity.startsWith("datasheet/"))!.observed).toBe("URDF sum of link masses: 1.654"); // the stored text, untouched
  });
});
