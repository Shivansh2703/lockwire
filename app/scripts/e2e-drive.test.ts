import { readdirSync, readFileSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, relative, resolve } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
// @ts-expect-error plain .mjs driver
import { isolatedArgs, witnessEnv } from "./e2e-drive.mjs";

const saved = process.env.LOCKWIRE_WITNESS_CONFIG;
afterEach(() => {
  if (saved === undefined) delete process.env.LOCKWIRE_WITNESS_CONFIG;
  else process.env.LOCKWIRE_WITNESS_CONFIG = saved;
});

describe("witnessEnv", () => {
  it("defaults to a file inside the user-data dir", () => {
    delete process.env.LOCKWIRE_WITNESS_CONFIG;
    expect(witnessEnv({}, "/tmp/ud").LOCKWIRE_WITNESS_CONFIG).toBe("/tmp/ud/witness.toml");
  });
  it("keeps a caller-provided value, from env option or process.env", () => {
    delete process.env.LOCKWIRE_WITNESS_CONFIG;
    expect(witnessEnv({ LOCKWIRE_WITNESS_CONFIG: "/x" }, "/tmp/ud").LOCKWIRE_WITNESS_CONFIG).toBe("/x");
    process.env.LOCKWIRE_WITNESS_CONFIG = "/y";
    expect(witnessEnv({}, "/tmp/ud").LOCKWIRE_WITNESS_CONFIG).toBeUndefined();
  });
});

describe("isolatedArgs", () => {
  it("adds one throwaway --user-data-dir inside the temp folder, different each call", () => {
    const a = isolatedArgs(["."]);
    const b = isolatedArgs(["."]);
    expect(a.args.filter((x: string) => x.startsWith("--user-data-dir="))).toEqual([`--user-data-dir=${a.userDataDir}`]);
    expect(a.userDataDir.startsWith(tmpdir())).toBe(true);
    expect(a.userDataDir).not.toBe(b.userDataDir);
  });
  it("keeps a caller-provided --user-data-dir untouched", () => {
    const args = [".", "--user-data-dir=/x"];
    expect(isolatedArgs(args)).toEqual({ args, userDataDir: "/x" });
  });
});

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n);
    if (n === "node_modules" || n === "out") return [];
    return statSync(p).isDirectory() ? sources(p) : /\.(mjs|js|ts|tsx)$/.test(n) ? [p] : [];
  });
}

describe("end-to-end runs never touch the real profile", () => {
  it("only launchApp in e2e-drive.mjs starts Electron directly", () => {
    const app = resolve(__dirname, "..");
    const strip = (t: string) => t.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
    const hits = [...sources(join(app, "scripts")), ...sources(join(app, "src"))]
      .filter((f) => /_electron\s*\.\s*launch\s*\(/.test(strip(readFileSync(f, "utf8"))))
      .map((f) => relative(app, f));
    expect(hits).toEqual(["scripts/e2e-drive.mjs"]);
  });
});
