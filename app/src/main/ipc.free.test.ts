import type { IpcMainInvokeEvent } from "electron";
import { chmodSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { describe, expect, it, vi } from "vitest";

import { PERMITTED_COMMAND_CLASSES } from "../shared/ipc-contract";

vi.mock("electron", () => ({
  app: { isPackaged: false, getPath: () => process.env.TEST_USER_DATA },
  safeStorage: { isEncryptionAvailable: () => true, encryptString: (k: string) => Buffer.from(k) },
  BrowserWindow: { getAllWindows: () => [] },
  dialog: { showOpenDialog: vi.fn() },
  ipcMain: { handle: vi.fn() },
}));
vi.mock("./dialogs", () => ({ pickRobot: vi.fn() }));
vi.mock("./sidecar", () => ({
  callSidecar: vi.fn(),
  getSidecarState: vi.fn(),
  startSidecar: vi.fn(),
  onSidecarState: vi.fn(),
}));
// The free app: no pro/ folder was found.
vi.mock("./proRegistry", () => ({ proMain: null }));

const { dispatch, isPermittedCommand } = await import("./ipc");

const TRUSTED_EVENT = { senderFrame: { url: "http://localhost:5173/" } } as IpcMainInvokeEvent;

// The whole free IPC surface, spelled out: a class added to the free list must be added here too.
const FREE_CLASSES = [
  "assistant:apply",
  "assistant:cancel",
  "assistant:send",
  "assistant:settings-get",
  "assistant:settings-set",
  "assistant:show-finding",
  "contract:declare-form",
  "contract:diff",
  "contract:edit",
  "contract:history",
  "contract:page",
  "contract:plan",
  "contract:plan-start",
  "contract:probe",
  "contract:shown",
  "contract:swap-preview",
  "contract:undo",
  "contract:upgrade-copy",
  "contract:what-if",
  "contract:write",
  "file:choose-package-folder",
  "file:choose-plan",
  "file:new-robot",
  "file:open",
  "file:open-dropped",
  "file:print-part",
  "file:save-picture",
  "file:start-urdf",
  "file:starters",
  "robot:command",
  "sidecar:restart",
  "sidecar:state",
  "terminal:kill",
  "terminal:resize",
  "terminal:start",
  "terminal:write",
];

describe("the free IPC surface (no pro/ folder)", () => {
  it("permits exactly the planning classes and nothing else", async () => {
    process.env.ELECTRON_RENDERER_URL = "http://localhost:5173/";
    expect([...PERMITTED_COMMAND_CLASSES].sort()).toEqual(FREE_CLASSES);
    for (const commandClass of FREE_CLASSES) expect(isPermittedCommand(commandClass)).toBe(true);
    // Anything outside the free list is refused (the paid classes are named in pro/ipc.pro.test.ts).
    for (const name of ["shell:exec", "constructor", "contract:unknown", "file:unknown"]) {
      expect(isPermittedCommand(name)).toBe(false);
      await expect(dispatch(TRUSTED_EVENT, name, {})).rejects.toThrow(`permission denied: unknown command "${name}"`);
    }
  });

  it("the old Agent tab's channels are gone: each is an unknown command", async () => {
    for (const name of ["agent:start", "agent:power-design", "agent:stop", "agent:review", "agent:part-search", "agent:brownout", "agent:pack-fit"]) {
      await expect(dispatch(TRUSTED_EVENT, name, {})).rejects.toThrow(`permission denied: unknown command "${name}"`);
    }
  });

  it("a read-only settings folder returns one plain line", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-ro-"));
    chmodSync(dir, 0o500);
    process.env.TEST_USER_DATA = dir;
    const r = (await dispatch(TRUSTED_EVENT, "assistant:settings-set", { model: "m" })) as { error?: string };
    expect(r.error).toBe(`Lockwire cannot save settings because ${dir} is read-only. Make it writable or move it, then try again.`);
  });

  it("other write errors still surface as thrown errors", async () => {
    const file = join(mkdtempSync(join(tmpdir(), "lw-file-")), "f");
    writeFileSync(file, "");
    process.env.TEST_USER_DATA = file; // a folder under a plain file: ENOTDIR
    await expect(dispatch(TRUSTED_EVENT, "assistant:settings-set", { model: "m" })).rejects.toThrow("ENOTDIR");
  });
});
