// Hidden real-app proof of three merged fixes (box 054-42): the REAL built app, launched hidden with a
// throwaway profile (scripts/e2e-drive.mjs launchApp), the REAL engine, locks made by the real command
// line from this tree. Nothing prebuilt; every robot is synthetic and lives in a fresh temp folder.
// Like App.e2e.test.ts it needs `npm run build` first and runs in vitest's e2e group (CI excludes it).
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

import { afterAll, describe, expect, it } from "vitest";

const appDir = process.cwd();
const repoRoot = join(appDir, "..");
const roots: string[] = [];
const sandbox = () => { const d = mkdtempSync(join(tmpdir(), "lockwire-e2e-update-")); roots.push(d); return d; };
afterAll(() => { for (const d of roots) rmSync(d, { recursive: true, force: true }); });

/** The real command line from this tree, with its own HOME and witness file. */
function lockwire(cwd: string, ...args: string[]): string {
  return execFileSync("uv", ["run", "--project", repoRoot, "lockwire", ...args], {
    cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"],
    env: { ...process.env, HOME: cwd, LOCKWIRE_WITNESS_CONFIG: join(cwd, "witness.toml") },
  });
}

const INERTIA = '<inertia ixx="1e-3" iyy="1e-3" izz="1e-3" ixy="0" ixz="0" iyz="0"/>';
const armUrdf = (upperMass: number, withFore = true) =>
  `<robot name="arm3"><link name="base"><inertial><mass value="2"/>${INERTIA}</inertial></link>` +
  `<link name="upper"><inertial><mass value="${upperMass}"/><origin xyz="0 0 0.1"/>${INERTIA}</inertial></link>` +
  (withFore ? `<link name="fore"><inertial><mass value="0.3"/><origin xyz="0 0 0.1"/>${INERTIA}</inertial></link>` : "") +
  '<joint name="shoulder" type="revolute"><parent link="base"/><child link="upper"/><origin xyz="0 0 0.1"/><axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="5" velocity="3"/></joint>' +
  (withFore ? '<joint name="elbow" type="revolute"><parent link="upper"/><child link="fore"/><origin xyz="0 0 0.2"/><axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="5" velocity="3"/></joint>' : "") + "</robot>\n";

/** The open-chain quadruped of tests/test_standing.py (_open_quadruped), as URDF text. */
function quadUrdf(): string {
  let links = `<link name="base"><inertial><mass value="4"/><origin xyz="0 0 0"/><inertia ixx="1" iyy="1" izz="1" ixy="0" ixz="0" iyz="0"/></inertial></link>`;
  let joints = "";
  for (const [n, x, y] of [["fl", 0.1, 0.05], ["fr", 0.1, -0.05], ["hl", -0.1, 0.05], ["hr", -0.1, -0.05]] as const) {
    links += `<link name="thigh_${n}"><inertial><mass value="0.2"/><origin xyz="0 0 -0.05"/>${INERTIA}</inertial></link>`;
    links += `<link name="shin_${n}"><inertial><mass value="0.1"/><origin xyz="0.025 0 -0.05"/>${INERTIA}</inertial>` +
      '<collision name="foot"><origin xyz="0.05 0 -0.1"/><geometry><sphere radius="0.01"/></geometry></collision></link>';
    joints += `<joint name="hip_${n}" type="revolute"><parent link="base"/><child link="thigh_${n}"/><origin xyz="${x} ${y} 0"/><axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="2" velocity="9"/></joint>`;
    joints += `<joint name="knee_${n}" type="revolute"><parent link="thigh_${n}"/><child link="shin_${n}"/><origin xyz="0 0 -0.1"/><axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="2" velocity="9"/></joint>`;
  }
  return `<robot name="q">${links}${joints}</robot>\n`;
}

// Launch hidden, open ONE model through the app's own "Open robot" button (the native dialog stubbed
// from this side, as every other e2e does), then hand the page to the case.
async function withApp<T>(urdfPath: string, body: (ctx: Ctx) => Promise<T>): Promise<T> {
  const driver = await import(/* @vite-ignore */ pathToFileURL(join(appDir, "scripts", "e2e-drive.mjs")).href);
  const electronBin = createRequire(import.meta.url)("electron") as unknown as string;
  const launched = await driver.launchApp({ executablePath: electronBin, args: ["."], cwd: appDir, env: {} });
  const { app, page } = launched;
  try {
    await driver.stubDialogs(app, { robot: urdfPath });
    await driver.waitForSidecar(page);
    const ctx: Ctx = {
      app, page,
      visible: () => app.evaluate(({ BrowserWindow }: { BrowserWindow: any }) => BrowserWindow.getAllWindows()[0].isVisible()), // eslint-disable-line @typescript-eslint/no-explicit-any
      click: (name: string) => page.getByRole("button", { name, exact: true }).click({ timeout: 10_000 }),
      headline: async () => (await page.waitForSelector(".check-headline:not(.verdict-pending)", { timeout: 45_000 })).textContent(),
    };
    await ctx.click("Open robot");
    await ctx.headline();
    return await body(ctx);
  } finally {
    await launched.app.close().catch(() => {});
  }
}
type Ctx = {
  app: any; page: any; // eslint-disable-line @typescript-eslint/no-explicit-any
  visible: () => Promise<boolean>;
  click: (name: string) => Promise<void>;
  headline: () => Promise<string | null>;
};

/** Re-check the way a person does, until the page offers "Update from model file" (the model drifted). */
async function recheckUntilUpdateOffered({ page, click }: Ctx): Promise<void> {
  await click("Re-check");
  await page.waitForSelector(".overwrite-from-model", { timeout: 45_000 });
}

/** Is the sentence its own line in the rendered note? Measured two ways, on the element in the real window:
 * the text has "\n" on both sides of it (the note is `white-space: pre-line`), and a DOM Range over just that
 * sentence has a line box (client rect) whose top differs from the previous and the next sentence's. */
async function ownLine(page: any, needle: string) { // eslint-disable-line @typescript-eslint/no-explicit-any
  return page.evaluate((needle: string) => {
    const el = document.querySelector(".start-note");
    if (!el) return { error: "no .start-note on the page" };
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node: Text | null = null;
    for (let t = walker.nextNode() as Text | null; t; t = walker.nextNode() as Text | null) if (t.data.includes(needle)) { node = t; break; }
    if (!node) return { error: "sentence not in one text node", text: (el as HTMLElement).innerText };
    const text = node.data;
    const at = text.indexOf(needle);
    const tops = (from: number, to: number) => {
      const r = document.createRange(); r.setStart(node!, from); r.setEnd(node!, to);
      return Array.from(r.getClientRects()).map((q) => Math.round(q.top));
    };
    const lines = text.split("\n");
    const idx = lines.findIndex((l) => l.includes(needle));
    const start = lines.slice(0, idx).join("\n").length + (idx ? 1 : 0);
    const mine = tops(start, start + lines[idx]!.length);
    const neighbour = (i: number) => { const s = lines.slice(0, i).join("\n").length + (i ? 1 : 0); return tops(s, s + lines[i]!.length); };
    return {
      whiteSpace: getComputedStyle(el).whiteSpace, lines, innerText: (el as HTMLElement).innerText,
      lineIsWholeSentence: lines[idx]!.trim().startsWith(needle) && lines.length > 1,
      noRunTogether: at === 0 || text[at - 1] === "\n",
      myTops: mine,
      sharedTopWithNeighbour: [idx - 1, idx + 1].filter((i) => i >= 0 && i < lines.length).some((i) => neighbour(i).some((t) => mine.includes(t))),
    };
  }, needle);
}

const TEN_MIN = 240_000;

describe("update from model file, in the real hidden app", () => {
  it("test_u1_update_keeps_what_was_declared_and_shows_the_kept_name_as_its_own_line", async () => {
    const dir = sandbox();
    writeFileSync(join(dir, "robot.urdf"), armUrdf(0.5));
    lockwire(dir, "start", "robot.urdf");
    lockwire(dir, "add", "battery", "lockwire.yaml", "--capacity", "74 Wh", "--source", "s", "--witness", "sam");
    lockwire(dir, "declare", "lockwire.yaml", "model/links/fore/payload", "0.2 kg", "--source", "s", "--witness", "sam"); // goes with the link removed below
    const lockPath = join(dir, "lockwire.yaml");
    const before = readFileSync(lockPath, "utf8");
    expect(before).toMatch(/battery/);
    expect(before).toMatch(/^\s+name: arm3\s*$/m);
    // The lock's robot name differs from the model's: the update must keep it and say so.
    writeFileSync(lockPath, before.replace(/^(robot:\s*\n\s+name:\s*)arm3\s*$/m, "$1renamed-by-hand"));
    expect(readFileSync(lockPath, "utf8")).toMatch(/renamed-by-hand/);

    const seen = await withApp(join(dir, "robot.urdf"), async (ctx) => {
      expect(await ctx.visible()).toBe(false);
      expect(await ctx.page.evaluate(`Boolean(document.querySelector('.overwrite-from-model'))`), "unchanged model offers no update").toBe(false);
      writeFileSync(join(dir, "robot.urdf"), armUrdf(0.9, false)); // a mass changed, and the forearm (with its joint) removed
      await recheckUntilUpdateOffered(ctx);
      await ctx.click("Update from model file");
      await ctx.page.waitForSelector(".overwrite-from-model", { state: "detached", timeout: 45_000 });
      await ctx.page.waitForSelector(".start-note", { timeout: 15_000 });
      await ctx.headline();
      return {
        pageText: await ctx.page.evaluate(`document.body.innerText`) as string,
        note: await ownLine(ctx.page, "kept the robot name"),
        note2: await ownLine(ctx.page, "link fore is no longer in the model"),
        startNote: await ctx.page.evaluate(`document.querySelector('.start-note')?.textContent ?? ''`) as string,
        visible: await ctx.visible(),
      };
    });
    expect(seen.visible).toBe(false);
    const after = readFileSync(lockPath, "utf8");
    expect(after, "the battery survived the update").toMatch(/battery/);
    expect(after).toMatch(/74/);
    expect(after).toMatch(/renamed-by-hand/);
    expect(seen.pageText).not.toMatch(/changed after the lock/i);
    expect(seen.startNote, "the lock sits beside its model").not.toContain("package folder");
    expect(seen.startNote).toBe("kept the robot name 'renamed-by-hand' from the lock; the model file names it 'arm3'\nlink fore is no longer in the model; its declared payload went with it");
    expect(seen.pageText).toMatch(/kept the robot name 'renamed-by-hand' from the lock; the model file names it 'arm3'/);
    const note = seen.note as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
    expect(note.error, JSON.stringify(note)).toBeUndefined();
    expect(note.whiteSpace).toBe("pre-line");
    expect(note.noRunTogether, JSON.stringify(note)).toBe(true);
    expect(note.lineIsWholeSentence, JSON.stringify(note)).toBe(true);
    expect(note.sharedTopWithNeighbour, JSON.stringify(note)).toBe(false);
    const second = seen.note2 as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
    expect(second.error, JSON.stringify(second)).toBeUndefined();
    expect(second.lineIsWholeSentence, JSON.stringify(second)).toBe(true);
    expect(second.noRunTogether, JSON.stringify(second)).toBe(true);
    expect(second.sharedTopWithNeighbour, JSON.stringify(second)).toBe(false);
    expect(second.myTops[0], "the two engine lines sit on different line boxes").not.toBe(note.myTops[0]);
  }, TEN_MIN);

  it("test_u2_update_through_a_linked_folder_rewrites_the_lock_and_keeps_the_battery", async () => {
    const real = sandbox();
    const links = sandbox();
    mkdirSync(join(real, "bot"));
    writeFileSync(join(real, "bot", "robot.urdf"), armUrdf(0.5));
    lockwire(join(real, "bot"), "start", "robot.urdf");
    lockwire(join(real, "bot"), "add", "battery", "lockwire.yaml", "--capacity", "74 Wh", "--source", "s", "--witness", "sam");
    symlinkSync(join(real, "bot"), join(links, "linked"), "dir");
    const viaLink = join(links, "linked", "robot.urdf");
    const lockPath = join(real, "bot", "lockwire.yaml");
    const before = readFileSync(lockPath, "utf8");

    const seen = await withApp(viaLink, async (ctx) => { // "Open robot" picked the model THROUGH the link
      writeFileSync(join(real, "bot", "robot.urdf"), armUrdf(0.9));
      await recheckUntilUpdateOffered(ctx);
      await ctx.click("Update from model file");
      await ctx.page.waitForSelector(".overwrite-from-model", { state: "detached", timeout: 45_000 });
      await ctx.headline();
      return {
        error: await ctx.page.evaluate(`document.querySelector('.open-face-error')?.textContent ?? null`),
        startNote: await ctx.page.evaluate(`document.querySelector('.start-note')?.textContent ?? ''`) as string,
        pageText: await ctx.page.evaluate(`document.body.innerText`) as string,
      };
    });
    expect(seen.error, "no error after Update from model file").toBeNull();
    const after = readFileSync(lockPath, "utf8");
    expect(after, "the lock was rewritten").not.toBe(before);
    expect(after).toMatch(/battery/);
    expect(seen.pageText).not.toMatch(/changed after the lock/i);
    expect(seen.startNote, "the lock sits beside its model").not.toContain("package folder");
  }, TEN_MIN);

  it("test_u3_part_swap_names_the_standing_load_for_a_hip", async () => {
    const dir = sandbox();
    writeFileSync(join(dir, "quad.urdf"), quadUrdf());
    lockwire(dir, "start", "quad.urdf");
    const text = await withApp(join(dir, "quad.urdf"), async ({ page, click }) => {
      await page.evaluate(`(async () => { const find = () => Array.from(document.querySelectorAll('.shell-tabs [role="tab"]')).find((b) => b.textContent === "Design"); find()?.click(); })()`);
      await page.waitForSelector(".design-face, .kit-tree-row", { timeout: 30_000 });
      await page.locator(".kit-tree-row", { hasText: /^Thigh fl$/ }).first().click({ timeout: 15_000 });
      await click("Swap servo");
      await page.locator(".check-note", { hasText: /^Now / }).first().waitFor({ timeout: 60_000 });
      return await page.evaluate(`document.body.innerText.includes('Swap the hip_fl servo') + ' :: ' + Array.from(document.querySelectorAll('.check-note')).map((n) => n.textContent).join('\\n')`) as string;
    });
    expect(text, "the panel is titled for the hip joint").toMatch(/^true ::/);
    expect(text).toContain("standing with all feet down at the file's pose");
  }, TEN_MIN);
});
