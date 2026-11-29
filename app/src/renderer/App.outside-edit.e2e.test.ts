// Hidden real-app proof (box 054-47): the open lockfile is changed ON DISK by something outside the app
// (an editor, git, an agent in a terminal) and the page must follow by itself, with no click. The REAL built
// app, launched hidden with a throwaway profile (scripts/e2e-drive.mjs launchApp), the REAL engine, a synthetic
// robot in a fresh temp folder. Like App.update.e2e.test.ts it needs `npm run build` first (CI excludes it).
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { mkdtempSync, readFileSync, rmSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

import { afterAll, describe, expect, it } from "vitest";

const appDir = process.cwd();
const repoRoot = join(appDir, "..");
const roots: string[] = [];
const sandbox = () => { const d = mkdtempSync(join(tmpdir(), "lockwire-e2e-outside-")); roots.push(d); return d; };
afterAll(() => { for (const d of roots) rmSync(d, { recursive: true, force: true }); });
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function lockwire(cwd: string, ...args: string[]): string {
  return execFileSync("uv", ["run", "--project", repoRoot, "lockwire", ...args], {
    cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"],
    env: { ...process.env, HOME: cwd, LOCKWIRE_WITNESS_CONFIG: join(cwd, "witness.toml") },
  });
}

const INERTIA = '<inertia ixx="1e-3" iyy="1e-3" izz="1e-3" ixy="0" ixz="0" iyz="0"/>';
const URDF = `<robot name="arm3"><link name="base"><inertial><mass value="2"/>${INERTIA}</inertial></link>` +
  `<link name="upper"><inertial><mass value="0.5"/><origin xyz="0 0 0.1"/>${INERTIA}</inertial></link>` +
  '<joint name="shoulder" type="revolute"><parent link="base"/><child link="upper"/><origin xyz="0 0 0.1"/><axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="5" velocity="3"/></joint></robot>\n';

/** What an editor does: the base link's recorded mass 2.0 kg becomes 9.0 kg, so the records no longer agree with the model. */
const breakLock = (lock: string) => writeFileSync(lock, readFileSync(lock, "utf8").replace("value: 2.0", "value: 9.0"));
const fixLock = (lock: string) => writeFileSync(lock, readFileSync(lock, "utf8").replace("value: 9.0", "value: 2.0"));

async function withApp<T>(urdfPath: string, body: (ctx: Ctx) => Promise<T>): Promise<T> {
  const driver = await import(/* @vite-ignore */ pathToFileURL(join(appDir, "scripts", "e2e-drive.mjs")).href);
  const electronBin = createRequire(import.meta.url)("electron") as unknown as string;
  const { app, page } = await driver.launchApp({ executablePath: electronBin, args: ["."], cwd: appDir, env: {} });
  try {
    await driver.stubDialogs(app, { robot: urdfPath });
    await driver.waitForSidecar(page);
    const ctx: Ctx = {
      app, page,
      visible: () => app.evaluate(({ BrowserWindow }: { BrowserWindow: any }) => BrowserWindow.getAllWindows()[0].isVisible()), // eslint-disable-line @typescript-eslint/no-explicit-any
      click: (name: string) => page.getByRole("button", { name, exact: true }).click({ timeout: 10_000 }),
      headline: async () => (await page.waitForSelector(".check-headline:not(.verdict-pending)", { timeout: 45_000 })).textContent(),
      verdictNow: () => page.evaluate(`document.querySelector('.check-headline')?.textContent ?? null`),
    };
    await ctx.click("Open robot");
    await ctx.headline();
    return await body(ctx);
  } finally {
    await app.close().catch(() => {});
  }
}
type Ctx = {
  app: any; page: any; // eslint-disable-line @typescript-eslint/no-explicit-any
  visible: () => Promise<boolean>;
  click: (name: string) => Promise<void>;
  headline: () => Promise<string | null>;
  verdictNow: () => Promise<string | null>;
};

/** Poll the page (no click) until the verdict word matches, or give up after `ms`; returns what it last read. */
async function waitVerdict(ctx: Ctx, re: RegExp, ms: number): Promise<string> {
  const until = Date.now() + ms;
  let last = "";
  while (Date.now() < until) {
    last = (await ctx.verdictNow()) ?? "";
    if (re.test(last)) return last;
    await sleep(250);
  }
  return last;
}

/** Declare is a row of the More menu (or a tab): the same in-page click scripts/e2e-drive.mjs uses. */
const openMode = (page: any, name: string) => page.evaluate( // eslint-disable-line @typescript-eslint/no-explicit-any
  `(async () => { const find = () => Array.from(document.querySelectorAll('.shell-tabs [role="tab"], .shell-menu-list [role="menuitem"]')).find((b) => b.textContent === ${JSON.stringify(name)}); let el = find(); if (!el) { document.querySelector('.shell-more')?.click(); await new Promise((r) => setTimeout(r, 0)); el = find(); } el?.click(); })()`);

const TEN_MIN = 480_000;

describe("the page follows an outside edit of the open lockfile, in the real hidden app", () => {
  it("test_o1_outside_edit_of_the_lock_changes_the_verdict_by_itself_and_an_app_edit_still_works", async () => {
    const dir = sandbox();
    writeFileSync(join(dir, "robot.urdf"), URDF);
    lockwire(dir, "start", "robot.urdf");
    const lock = join(dir, "lockwire.yaml");

    const seen = await withApp(join(dir, "robot.urdf"), async (ctx) => {
      expect(await ctx.visible()).toBe(false);
      const before = (await ctx.verdictNow()) ?? "";
      breakLock(lock);
      const after = await waitVerdict(ctx, /NO-GO/, 20_000); // no click: the page alone
      // Type into the Source field of the Declare form, then change the file outside again: the typing must survive.
      let typedKept: string | null = null;
      let appEdit: string | null = null;
      let settled = "";
      if (/NO-GO/.test(after)) {
        await openMode(ctx.page, "Declare");
        await ctx.page.waitForSelector('.declare-face input[aria-label="source"]', { timeout: 15_000 });
        await ctx.page.fill('.declare-face input[aria-label="source"]', "typed before the outside edit");
        fixLock(lock);
        await sleep(4_000); // the outside fix is picked up while the Declare form stays open
        typedKept = await ctx.page.inputValue('.declare-face input[aria-label="source"]');
        // The person now edits in the app: the stale-write guard must have the fresh revision.
        await ctx.page.fill('.declare-face input[aria-label="checked by"]', "sam");
        await ctx.click("Declare");
        await sleep(3_000);
        appEdit = await ctx.page.evaluate(`document.querySelector('.declare-face')?.innerText ?? ''`);
        await sleep(3_000); // the app's own write must not set off a second refresh into a wrong state
        await openMode(ctx.page, "Check");
        settled = await waitVerdict(ctx, /(?<!NO-)GO/, 20_000);
      }
      return { before, after, typedKept, appEdit, settled, visible: await ctx.visible() };
    });
    writeFileSync(join(tmpdir(), "lockwire-outside-edit-measure.json"), JSON.stringify(seen, null, 2));
    expect(seen.visible).toBe(false);
    expect(seen.before).toMatch(/GO/);
    expect(seen.before).not.toMatch(/NO-GO/);
    expect(seen.after, "the page shows the new verdict with no click").toMatch(/NO-GO/);
    expect(seen.typedKept, "what was typed in the form survives the refresh").toBe("typed before the outside edit");
    expect(readFileSync(lock, "utf8"), "the app's own edit landed in the lockfile").toContain("typed before the outside edit");
    expect(seen.appEdit, "the app wrote it").toMatch(/Written/);
    expect(readFileSync(lock, "utf8")).not.toContain("value: 9.0");
    expect(seen.settled, "after the app's own write the verdict is still the true one").toMatch(/(?<!NO-)GO/);
    expect(seen.appEdit, "an edit in the app after the outside change is not refused as stale").not.toMatch(/changed on disk|changed since|reload before/i);
  }, TEN_MIN);

  it("test_o2_a lock cut short or a deleted model file shows the refusal and no verdict, by itself, and restoring brings the verdict back", async () => {
    const dir = sandbox();
    const model = join(dir, "robot.urdf");
    writeFileSync(model, URDF);
    lockwire(dir, "start", "robot.urdf");
    const lock = join(dir, "lockwire.yaml");
    const good = readFileSync(lock, "utf8");
    const bodyText = (ctx: Ctx) => ctx.page.evaluate("document.body.innerText") as Promise<string>;
    /** Poll (no click) until the page has no verdict card; returns what it last read of the verdict and the page text. */
    const waitGone = async (ctx: Ctx) => {
      const until = Date.now() + 20_000;
      let verdict: string | null = "";
      while (Date.now() < until) { verdict = await ctx.verdictNow(); if (verdict === null) break; await sleep(250); }
      return { verdict, text: await bodyText(ctx), details: await ctx.page.evaluate(`document.querySelector(".open-face-error details")?.textContent ?? ""`) as string };
    };

    const seen = await withApp(model, async (ctx) => {
      const before = (await ctx.verdictNow()) ?? "";
      writeFileSync(lock, `${good.split("\n").slice(0, 29).join("\n")}\n`); // cut short in the middle of the model section
      const cut = await waitGone(ctx);
      writeFileSync(lock, good);
      const backLock = await waitVerdict(ctx, /(?<!NO-)GO/, 20_000);
      unlinkSync(model);
      const gone = await waitGone(ctx);
      writeFileSync(model, URDF);
      const backModel = await waitVerdict(ctx, /(?<!NO-)GO/, 20_000);
      return { before, cut, backLock, gone, backModel };
    });
    expect(seen.before).toMatch(/GO/);
    expect(seen.cut.verdict, "no verdict while the lock is cut short").toBeNull();
    expect(seen.cut.text, `details: ${seen.cut.details}`).toMatch(/cut short/);
    expect(seen.cut.text).not.toMatch(/\bGO\b/);
    expect(seen.backLock, "restoring the lock brings the verdict back with no click").toMatch(/(?<!NO-)GO/);
    expect(seen.gone.verdict, "no verdict while the model file is missing").toBeNull();
    expect(seen.gone.text).toMatch(/the model file robot\.urdf is missing/);
    expect(seen.gone.text).not.toMatch(/\bGO\b/);
    expect(seen.backModel, "putting the model back brings the verdict back with no click").toMatch(/(?<!NO-)GO/);
  }, TEN_MIN);
});
