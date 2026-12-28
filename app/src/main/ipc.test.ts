import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import type { IpcMainInvokeEvent } from "electron";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { CheckPayload, PagePayload, WhatIfPayload } from "../shared/api.gen";
import servedCheck from "./served-check.fixture.json"; // recorded real served `check` replies
import { validateCheckPayload } from "./pagePayload";

const handlers = new Map<string, (event: unknown, ...args: unknown[]) => unknown>();
let mockIsPackaged = false;

const { showOpenDialog, showMessageBox } = vi.hoisted(() => ({ showOpenDialog: vi.fn(), showMessageBox: vi.fn() }));
vi.mock("electron", () => ({
  app: {
    get isPackaged() {
      return mockIsPackaged;
    },
    getPath: () => "/userdata",
  },
  dialog: { showOpenDialog, showMessageBox },
  ipcMain: {
    handle: (channel: string, fn: (event: unknown, ...args: unknown[]) => unknown) => {
      handlers.set(channel, fn);
    },
  },
}));

// This file proves the free edition: it never loads the paid registry.
vi.mock("./proRegistry", () => ({ proMain: null }));

const OPEN_ARGS = { contract: "/tmp/robot/lockwire.yaml" };
const pickRobotMock = vi.fn();
const pickNewRobotLocationMock = vi.fn();
vi.mock("./dialogs", () => ({
  pickRobot: () => pickRobotMock(),
  pickNewRobotLocation: (...args: unknown[]) => pickNewRobotLocationMock(...args),
}));

const callSidecarMock = vi.fn();
const getSidecarStateMock = vi.fn();
const startSidecarMock = vi.fn();
vi.mock("./sidecar", () => ({
  callSidecar: (...args: unknown[]) => callSidecarMock(...args),
  getSidecarState: (...args: unknown[]) => getSidecarStateMock(...args),
  startSidecar: (...args: unknown[]) => startSidecarMock(...args),
  onSidecarState: vi.fn(),
}));

import {
  __resetSidecarRestartRateLimitForTests,
  copyBeside,
  dispatch,
  isPermittedCommand,
  isTrustedSender,
  openRecentFromMenu,
  registerIpc,
  RUN_CHANNEL,
  stepFromMenu,
} from "./ipc";
vi.mock("./menuState", async (orig) => { const m = await orig<typeof import("./menuState")>(); return { ...m, noteOpened: vi.fn(m.noteOpened) }; });
import { closeRobot, currentRobot, noteOpened, setCurrentRobot } from "./menuState";
let insideRuns = -1; // engine calls made while an ownWrite callback ran: each write door must hold its engine call inside the bracket
vi.mock("./outsideEdit", async (orig) => { const m = await orig<typeof import("./outsideEdit")>(); return { ...m, watchIncluded: vi.fn(), ownWrite: vi.fn((f: () => Promise<unknown>) => m.ownWrite(async () => { const n = callSidecarMock.mock.calls.length; try { return await f(); } finally { insideRuns = callSidecarMock.mock.calls.length - n; } })) }; });
import { ownWrite, watchIncluded } from "./outsideEdit";
import recordedPage from "./page-with-include.recorded.json"; // the engine's own page reply for a xacro model with one include, recorded whole
import recordedTurned from "./page-rotated-link.recorded.json"; // the engine's own page reply for an arm whose forearm is turned 90 degrees, recorded whole

const TRUSTED_FRAME = { url: "http://localhost:5173/" } as IpcMainInvokeEvent["senderFrame"];
const TRUSTED_EVENT = { senderFrame: TRUSTED_FRAME } as IpcMainInvokeEvent;

// A complete `api.page` document shape, including every generated PagePayload
// requirement. Empty collections are valid output for an otherwise empty contract.
const PAGE_PAYLOAD: PagePayload = {
  robot: "Test Robot",
  contract_id: "test-robot",
  state: "go",
  headline: "Ready",
  qualifier: "Everything adds up",
  scored: 0,
  violations: 0,
  warnings: 0,
  unchecked: 0,
  adds_up: [],
  cards: [],
  joints: [],
  links: [],
  graph: {
    off: { nodes: [], edges: [], label: "Off", caption: "" },
    mechanical: { nodes: [], edges: [], label: "Mechanical", caption: "" },
    power: { nodes: [], edges: [], label: "Power", caption: "" },
    data: { nodes: [], edges: [], label: "Data", caption: "" },
    health: { nodes: [], edges: [], label: "Health", caption: "" },
  },
  budgets: [],
  constraints: [],
  setup: [],
  scene: null,
  modes: [],
  mode_labels: {},
  command_modes: {},
  faces: {
    design: { title: "Design", parts: [], cli: "lockwire check contract.yaml" },
    declare: { title: "Declare", lines: [] },
    plan: { title: "Plan", cli: "lockwire plan contract.yaml plan.yaml", outcomes: null },
    reference: { title: "Reference", devices: [], drawers: [], power_tree: null },
  },
  cli_line: null,
  document_identity: "contract.yaml \u00b7 generated for test",
};

const EDIT_PAYLOAD = {
  format_version: "1",
  schema_version: "1",
  artifact_type: "lockwire-edit-result" as const,
  contract_sha: null,
  written: true,
  diff: "",
  lines: [],
};

const EMPTY_FORCES: NonNullable<CheckPayload["forces"]> = {
  gravity: { value: null, unit: "m/s^2", kind: "derived" },
  mass_total: { value: null, unit: "kg", kind: "derived" },
  cg: { value: null, unit: "m", kind: "derived" },
  masses: [],
  mounts: [],
  mount_shapes: [],
  not_scored: [],
};

function runReply(payload: unknown, cli_line = "lockwire test") {
  const document = payload as Partial<Pick<CheckPayload, "verdict" | "exit_code">> | null;
  const verdict = document?.verdict ?? null;
  return {
    version: "0.1.0",
    cli_line,
    exit_code: verdict !== null && typeof document?.exit_code === "number" ? document.exit_code : 0,
    verdict,
    payload,
    refusal: null,
  };
}

beforeEach(() => {
  mockIsPackaged = false;
  process.env.ELECTRON_RENDERER_URL = "http://localhost:5173/";
  handlers.clear();
  pickRobotMock.mockReset();
  callSidecarMock.mockReset();
  getSidecarStateMock.mockReset();
  startSidecarMock.mockReset();
  __resetSidecarRestartRateLimitForTests();
});

describe("dispatch: sender validation", () => {
  it("test_untrusted_sender_is_refused_before_the_command_is_looked_at", async () => {
    const hostile = { senderFrame: { url: "https://attacker.example/" } } as IpcMainInvokeEvent;
    await expect(dispatch(hostile, "contract:probe", { probe: "x" })).rejects.toThrow(
      'permission denied: untrusted sender for "contract:probe"',
    );
  });

  it("isTrustedSender is false with no senderFrame (e.g. a destroyed frame)", () => {
    expect(isTrustedSender({ senderFrame: null })).toBe(false);
  });

  it("refuses a host that merely prefixes the dev-server URL", () => {
    process.env.ELECTRON_RENDERER_URL = "http://localhost:5173";
    const prefixHijack = { senderFrame: { url: "http://localhost:5173.attacker.example/" } } as IpcMainInvokeEvent;
    expect(isTrustedSender(prefixHijack)).toBe(false);
  });

  it("trusts a dev-server URL with a path component", () => {
    process.env.ELECTRON_RENDERER_URL = "http://localhost:5173";
    const devServerWithPath = { senderFrame: { url: "http://localhost:5173/index.html" } } as IpcMainInvokeEvent;
    expect(isTrustedSender(devServerWithPath)).toBe(true);
  });

  it("trusts only the packaged renderer's custom scheme and host", () => {
    delete process.env.ELECTRON_RENDERER_URL;
    const packaged = { senderFrame: { url: "lockwire://app/index.html" } } as IpcMainInvokeEvent;
    const wrongScheme = { senderFrame: { url: "hostile://app/index.html" } } as IpcMainInvokeEvent;
    const wrongHost = { senderFrame: { url: "lockwire://attacker/index.html" } } as IpcMainInvokeEvent;
    expect(isTrustedSender(packaged)).toBe(true);
    expect(isTrustedSender(wrongScheme)).toBe(false);
    expect(isTrustedSender(wrongHost)).toBe(false);
  });

  it("ignores an environment-selected renderer in a packaged app", () => {
    mockIsPackaged = true;
    process.env.ELECTRON_RENDERER_URL = "https://attacker.example/";
    expect(
      isTrustedSender({ senderFrame: { url: "https://attacker.example/" } as IpcMainInvokeEvent["senderFrame"] }),
    ).toBe(false);
    expect(
      isTrustedSender({ senderFrame: { url: "lockwire://app/index.html" } as IpcMainInvokeEvent["senderFrame"] }),
    ).toBe(true);
  });
});

describe("dispatch: the permission contract's negative case", () => {
  it("test_unauthorized_command_class_is_refused_not_executed", async () => {
    // "constructor" is not one of the three permitted classes, but it IS an inherited property
    // of the plain object HANDLERS is built from -- the exact case a bare truthy lookup would
    // get wrong. isPermittedCommand must say no, and dispatch must refuse before calling anything.
    expect(isPermittedCommand("constructor")).toBe(false);
    await expect(dispatch(TRUSTED_EVENT, "constructor", {})).rejects.toThrow(
      'permission denied: unknown command "constructor"',
    );
  });

  it("permits exactly the command classes named in the contract", () => {
    expect(isPermittedCommand("contract:edit")).toBe(true);
    expect(isPermittedCommand("contract:write")).toBe(true);
    expect(isPermittedCommand("contract:undo")).toBe(true);
    expect(isPermittedCommand("contract:probe")).toBe(true);
    expect(isPermittedCommand("contract:page")).toBe(true);
    expect(isPermittedCommand("contract:declare-form")).toBe(true);
    expect(isPermittedCommand("contract:what-if")).toBe(true);
    expect(isPermittedCommand("contract:plan")).toBe(true);
    expect(isPermittedCommand("contract:plan-start")).toBe(true);
    expect(isPermittedCommand("contract:upgrade-copy")).toBe(true);
    expect(isPermittedCommand("contract:diff")).toBe(true);
    expect(isPermittedCommand("contract:history")).toBe(true);
    expect(isPermittedCommand("robot:command")).toBe(true);
    expect(isPermittedCommand("file:open")).toBe(true);
    expect(isPermittedCommand("file:choose-plan")).toBe(true);
    expect(isPermittedCommand("sidecar:state")).toBe(true);
    expect(isPermittedCommand("sidecar:restart")).toBe(true);
    expect(isPermittedCommand("shell:exec")).toBe(false);
    // the paid classes are asserted exactly in pro/ipc.pro.test.ts; the free-only surface in ipc.free.test.ts
  });
});

describe("dispatch: contract writes and undo", () => {
  it.each([
    [
      "declare",
      { command: "declare", args: { contract: "c", path: "p", value: null, source: "manual", witness: "Maya", expected_revision: "revision" } },
    ],
    [
      "add",
      { command: "add", args: { contract: "c", kind: "bus", id: "bus.new", fields: {}, source: "manual", witness: "Maya", expected_revision: "revision" } },
    ],
    [
      "review",
      { command: "review", args: { contract: "c", path: "p", state: "questioned", witness: "Maya", note: "why", expected_revision: "revision" } },
    ],
    [
      "commit",
      { command: "commit", args: { contract: "c", message: "witness: Maya", paths: ["c"], expected_revision: "revision", dry_run: true } },
    ],
    [
      "place",
      { command: "place", args: { contract: "c", target: "camera", on: "frame", offset: [1, 2, 3], unit: "mm", source: "cad", witness: "Maya", expected_revision: "revision" } },
    ],
    [
      "move",
      { command: "move", args: { contract: "c", target: "camera", offset: [1, 2, 3], unit: "mm", source: "cad", witness: "Maya", expected_revision: "revision" } },
    ],
    [
      "rotate",
      { command: "rotate", args: { contract: "c", target: "frame", rpy: [0, 0, 90], unit: "deg", source: "cad", witness: "Maya", expected_revision: "revision" } },
    ],
    [
      "reparent",
      { command: "reparent", args: { contract: "c", target: "camera", to: "frame", source: "cad", witness: "Maya", expected_revision: "revision" } },
    ],
    [
      "mount-shape",
      { command: "mount-shape", args: { contract: "c", target: "camera", shape: { kind: "plate", dimensions_mm: [100, 50, 3], fastener_pattern: "4x M3" }, source: "cad", witness: "Maya", expected_revision: "revision" } },
    ],
  ])("accepts and forwards valid %s arguments", async (_command, request) => {
    const reply = runReply(
      request.command === "commit"
        ? { argv: [], committed: false, sha: null, untouched: [], reason: "not a repository" }
        : EDIT_PAYLOAD,
      "lockwire write",
    );
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(reply) });

    await expect(dispatch(TRUSTED_EVENT, "contract:write", request)).resolves.toEqual(reply);
    expect(callSidecarMock).toHaveBeenCalledTimes(1);
  });

  const ARGS = { contract: "c", expected_revision: "r", witness: "" };
  const FREE = {
    add: { kind: "device", id: "dev.x", fields: {}, source: "typed in the app" },
    place: { target: "t", on: "o", offset: [0, 0, 0], unit: "mm", source: "s" },
    move: { target: "t", offset: [0, 0, 0], unit: "mm", source: "s" },
    rotate: { target: "t", rpy: [0, 0, 0], unit: "deg", source: "s" },
    reparent: { target: "t", to: "u", source: "s" },
    delete: { kind: "device", name: "dev.x", source: "placed in the app" },
    "mount-shape": { target: "t", shape: { kind: "plate", dimensions_mm: [1, 2, 3] }, source: "s" },
  };
  const sentArgs = async (command: string, extra: object) => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(EDIT_PAYLOAD, "lockwire write")) });
    await dispatch(TRUSTED_EVENT, "contract:write", { command, args: { ...ARGS, ...extra } });
    return JSON.parse(callSidecarMock.mock.calls.at(-1)![1].body as string).args;
  };
  it.each(Object.keys(FREE))("a blank witness on %s records no name: the key is dropped, never filled in", async (command) => {
    expect(await sentArgs(command, FREE[command as keyof typeof FREE])).not.toHaveProperty("witness");
  });
  it.each(Object.keys(FREE))("a saved name on %s is kept on the request", async (command) => {
    expect((await sentArgs(command, { ...FREE[command as keyof typeof FREE], witness: "Maya" })).witness).toBe("Maya");
  });
  it("a blank witness on review is sent as is, for the engine to refuse", async () => {
    expect((await sentArgs("review", { path: "p", state: "approved" })).witness).toBe("");
  });
  const DECLARE = { path: "p", value: "1", source: "s" };
  it.each([["", {}], [null, {}], [undefined, {}]])("a quick declare with witness %j records no name: no witness key reaches the sidecar", async (witness, extra) => {
    const sent = await sentArgs("declare", { ...DECLARE, ...extra, witness });
    expect(sent).not.toHaveProperty("witness");
    expect(sent).not.toHaveProperty("formal");
  });
  it.each([
    ["efficiency", { path: "topology/rails/rail.5v/efficiency", value: "0.9", source: "typed in the Power panel" }],
    ["named size", { path: "params/arm_len/value", value: 0.4, source: "changed in the app" }],
    ["material", { path: "devices/d/physical/material", value: { name: "Aluminium", density_kg_m3: 2700, source: "c" }, source: "picked in the app" }],
    ["mass compare", { path: "budgets/bud.mass/nominal", value: "2 kg", source: "typed in the app" }],
  ])("the %s quick edit with no saved name reaches the sidecar with no witness and no marker", async (_panel, extra) => {
    const sent = await sentArgs("declare", { ...extra, witness: "" });
    expect(sent).not.toHaveProperty("witness");
    expect(sent).not.toHaveProperty("formal");
  });
  it("a formal declare keeps its blank name and its marker, for the engine to refuse", async () => {
    const sent = await sentArgs("declare", { ...DECLARE, formal: true });
    expect(sent).toMatchObject({ witness: "", formal: true });
  });
  it("a quick declare with a saved name stays signed, and a non-boolean formal is refused", async () => {
    expect((await sentArgs("declare", { ...DECLARE, witness: "Maya" })).witness).toBe("Maya");
    await expect(dispatch(TRUSTED_EVENT, "contract:write", { command: "declare", args: { ...ARGS, ...DECLARE, formal: "yes" } })).rejects.toThrow("invalid arguments");
  });

  it("forwards delete, undo-edit and redo-edit, and refuses a delete without its revision or with a kind the app never sends", async () => {
    const del = { command: "delete", args: { contract: "c", kind: "device", name: "dev.cam", source: "placed in the app", witness: "Maya", expected_revision: "revision" } };
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(EDIT_PAYLOAD, "lockwire delete")) });
    await expect(dispatch(TRUSTED_EVENT, "contract:write", del)).resolves.toBeTruthy();
    for (const [command, payload] of [["undo-edit", { undone: true }], ["redo-edit", { redone: true }]] as const) {
      callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(payload, "lockwire undo")) });
      await expect(dispatch(TRUSTED_EVENT, "contract:write", { command, args: { contract: "c" } })).resolves.toBeTruthy();
    }
    callSidecarMock.mockClear();
    await expect(dispatch(TRUSTED_EVENT, "contract:write", { ...del, args: { ...del.args, expected_revision: undefined } })).rejects.toThrow("invalid arguments");
    await expect(dispatch(TRUSTED_EVENT, "contract:write", { ...del, args: { ...del.args, kind: "wire" } })).rejects.toThrow("invalid arguments");
    await expect(dispatch(TRUSTED_EVENT, "contract:write", { command: "undo-edit", args: { contract: "c", extra: 1 } })).rejects.toThrow("invalid arguments");
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it("forwards an allowed write request unchanged to the sidecar", async () => {
    const request = {
      command: "review",
      args: { contract: "/tmp/lockwire.yaml", path: "devices/d/power/draw", state: "approved", witness: "Maya", expected_revision: "revision" },
    };
    const reply = runReply(EDIT_PAYLOAD, "lockwire review");
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(reply) });

    await expect(dispatch(TRUSTED_EVENT, "contract:write", request)).resolves.toEqual(reply);
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    });
  });

  it("refuses an otherwise valid contract write without its loaded revision", async () => {
    await expect(
      dispatch(TRUSTED_EVENT, "contract:write", {
        command: "declare",
        args: { contract: "c", path: "p", value: 1, source: "manual", witness: "Maya" },
      }),
    ).rejects.toThrow("contract:write: invalid arguments");
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it("refuses a sidecar command outside the write union", async () => {
    await expect(
      dispatch(TRUSTED_EVENT, "contract:write", { command: "check", args: { contract: "x" } }),
    ).rejects.toThrow("contract:write: invalid arguments");
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it.each([
    ["declare missing required fields", { command: "declare", args: {} }],
    [
      "declare missing its value",
      { command: "declare", args: { contract: "c", path: "p", source: "manual", witness: "Maya" } },
    ],
    [
      "add with non-object fields",
      { command: "add", args: { contract: "c", kind: "bus", fields: [], source: "manual", witness: "Maya" } },
    ],
    [
      "add with a non-record object",
      { command: "add", args: { contract: "c", kind: "bus", fields: new Date(0), source: "manual", witness: "Maya" } },
    ],
    [
      "review with an unknown state",
      { command: "review", args: { contract: "c", path: "p", state: "ignored", witness: "Maya" } },
    ],
    [
      "review with an undeclared source field",
      { command: "review", args: { contract: "c", path: "p", state: "approved", witness: "Maya", source: "x" } },
    ],
    ["commit missing its raw revision", { command: "commit", args: { contract: "c", message: "witness: Maya", paths: ["c"] } }],
    ["commit with non-array paths", { command: "commit", args: { contract: "c", message: "witness: Maya", paths: "c", expected_revision: "revision" } }],
    [
      "move with a non-triple offset",
      { command: "move", args: { contract: "c", target: "camera", offset: [1, 2], unit: "mm", source: "cad", witness: "Maya" } },
    ],
    [
      "mount shape with an extra field",
      { command: "mount-shape", args: { contract: "c", target: "camera", shape: { kind: "plate", dimensions_mm: [1, 2, 3], color: "red" }, source: "cad", witness: "Maya" } },
    ],
    [
      "write request with an extra top-level field",
      { command: "declare", args: { contract: "c", path: "p", value: 1, source: "manual", witness: "Maya" }, extra: true },
    ],
  ])("refuses malformed %s before calling the sidecar", async (_case, request) => {
    await expect(dispatch(TRUSTED_EVENT, "contract:write", request)).rejects.toThrow(
      "contract:write: invalid arguments",
    );
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it("accepts the plan's removes_lock and blocked flags, and refuses a malformed one", async () => {
    const args = { contract: "/tmp/lockwire.yaml", apply: false, expected_revision: "revision" };
    const plan = { kind: "revert", argv: ["revert"], scope: ["lockwire.yaml"], repo: "/tmp", sentence: "x" };
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply({ ...plan, removes_lock: true, blocked: true }, "lockwire undo")) });
    await expect(dispatch(TRUSTED_EVENT, "contract:undo", args)).resolves.toBeTruthy();
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply({ ...plan, removes_lock: "yes" }, "lockwire undo")) });
    await expect(dispatch(TRUSTED_EVENT, "contract:undo", args)).rejects.toThrow("contract:undo: invalid payload");
  });

  it("passes the optional undo mode through, and refuses an unknown one", async () => {
    const args = { contract: "/tmp/lockwire.yaml", source: "abc", mode: "version", apply: false, expected_revision: "revision" };
    const reply = runReply(
      { kind: "restore", argv: ["restore"], scope: ["lockwire.yaml"], repo: "/tmp", sentence: "restore" },
      "lockwire undo",
    );
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(reply) });
    await expect(dispatch(TRUSTED_EVENT, "contract:undo", args)).resolves.toEqual(reply);
    expect(JSON.parse(callSidecarMock.mock.calls.at(-1)![1].body).args.mode).toBe("version");
    await expect(dispatch(TRUSTED_EVENT, "contract:undo", { ...args, mode: "force" })).rejects.toThrow("contract:undo: invalid arguments");
  });

  it("wraps typed undo arguments in the undo sidecar command", async () => {
    const args = { contract: "/tmp/lockwire.yaml", source: "HEAD~1", apply: true, expected_revision: "revision" };
    const reply = runReply(
      { kind: "restore", argv: ["git", "restore"], scope: ["lockwire.yaml"], repo: "/tmp", sentence: "restore" },
      "lockwire undo",
    );
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(reply) });

    await expect(dispatch(TRUSTED_EVENT, "contract:undo", args)).resolves.toEqual(reply);
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ command: "undo", args }),
    });
  });

  it.each([
    ["missing contract", {}],
    ["missing expected revision", { contract: "c", apply: true }],
    ["non-string source", { contract: "c", source: 1 }],
    ["non-boolean apply", { contract: "c", apply: "yes" }],
    ["extra field", { contract: "c", apply: false, token: "must-not-cross" }],
  ])("refuses malformed undo: %s", async (_case, args) => {
    await expect(dispatch(TRUSTED_EVENT, "contract:undo", args)).rejects.toThrow(
      "contract:undo: invalid arguments",
    );
    expect(callSidecarMock).not.toHaveBeenCalled();
  });
});

describe("dispatch: contract:diff", () => {
  const diffPayload = {
    changed: true,
    changes: [],
    added: [{ kind: "device", id: "camera" }],
    removed: [],
    findings_new: [],
    findings_gone: [],
  };

  it("forwards the existing api.diff arguments and validates its reply", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(diffPayload, "lockwire diff HEAD~ HEAD")) });
    const args = { contract: "c", a: "HEAD~", b: "HEAD" };
    await expect(dispatch(TRUSTED_EVENT, "contract:diff", args)).resolves.toEqual(diffPayload);
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ command: "diff", args }),
    });
  });

  it("refuses malformed requests and incomplete replies", async () => {
    await expect(dispatch(TRUSTED_EVENT, "contract:diff", { contract: "c", token: "x" })).rejects.toThrow(
      "contract:diff: invalid arguments",
    );
    expect(callSidecarMock).not.toHaveBeenCalled();
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply({ changed: true })) });
    await expect(dispatch(TRUSTED_EVENT, "contract:diff", { contract: "c" })).rejects.toThrow(
      "contract:diff: invalid payload",
    );
  });
});

describe("dispatch: contract history", () => {
  const entries = [{
    sha: "abc123",
    author: "Maya",
    date: "2026-09-09",
    message: "lock the mount",
    verdict: "GO",
    fact_diff: null,
  }];

  it("forwards log and validates the generated LogPayload", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(entries, "lockwire log c --json")) });
    await expect(dispatch(TRUSTED_EVENT, "contract:history", { contract: "c" })).resolves.toEqual(entries);
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", expect.objectContaining({
      body: JSON.stringify({ command: "log", args: { contract: "c" } }),
    }));
  });

  it("hands the engine's refusal line back as a reply, not a thrown failure", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve({ ...runReply(null, "lockwire log c"), exit_code: 2, refusal: "the model file x500.urdf is missing, so there is no verdict; put it back, or re-lock" }) });
    await expect(dispatch(TRUSTED_EVENT, "contract:history", { contract: "c" })).resolves.toEqual({ refusal: "the model file x500.urdf is missing, so there is no verdict; put it back, or re-lock" });
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(null, "lockwire log c")) });
    await expect(dispatch(TRUSTED_EVENT, "contract:history", { contract: "c" })).rejects.toThrow("the engine returned no history");
  });

  it("refuses malformed requests and unvalidated rows", async () => {
    await expect(dispatch(TRUSTED_EVENT, "contract:history", { contract: "c", path: "invented" })).rejects.toThrow("invalid arguments");
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply([{ sha: "missing-fields" }])) });
    await expect(dispatch(TRUSTED_EVENT, "contract:history", { contract: "c" })).rejects.toThrow("invalid payload");
  });
});

describe("dispatch: contract:page", () => {
  it("forwards only the existing page command and returns its complete api.page payload", async () => {
    callSidecarMock.mockResolvedValueOnce({
      json: () => Promise.resolve(runReply(PAGE_PAYLOAD, "lockwire gui c --out lockwire-gui.html")),
    });

    await expect(dispatch(TRUSTED_EVENT, "contract:page", { contract: "c" })).resolves.toEqual(PAGE_PAYLOAD);
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ command: "page", args: { contract: "c" } }),
    });
  });

  it("the engine's real page reply for a robot with a turned link opens whole with that link's rotation, and the same reply without any rotation still opens", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(recordedTurned)) });
    const page = await dispatch(TRUSTED_EVENT, "contract:page", { contract: "/a/lock.yaml" });
    expect(page).toEqual(recordedTurned);
    expect((page as PagePayload).links.find((l) => l.name === "forearm")?.rotation).toHaveLength(9);
    const older = { ...recordedTurned, links: recordedTurned.links.map(({ rotation: _r, ...rest }) => rest) };
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(older)) });
    await expect(dispatch(TRUSTED_EVENT, "contract:page", { contract: "/a/lock.yaml" })).resolves.toEqual(older);
  });

  it("the engine's real page reply, whole, opens, and its included files go to the outside-edit watch for that robot only", async () => {
    vi.mocked(watchIncluded).mockClear();
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(recordedPage)) });
    await expect(dispatch(TRUSTED_EVENT, "contract:page", { contract: "/a/lock.yaml" })).resolves.toEqual(recordedPage);
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(PAGE_PAYLOAD)) }); // robot B: no includes
    await dispatch(TRUSTED_EVENT, "contract:page", { contract: "/b/lock.yaml" });
    expect(vi.mocked(watchIncluded).mock.calls).toEqual([["/a/lock.yaml", ["/work/robot/i.xacro"]], ["/b/lock.yaml", undefined]]);
  });

  it("refuses an incomplete sidecar page reply before the renderer", async () => {
    callSidecarMock.mockResolvedValueOnce({
      json: () => Promise.resolve(runReply({ robot: "Test Robot", faces: {} }, "lockwire gui c --out lockwire-gui.html")),
    });

    await expect(dispatch(TRUSTED_EVENT, "contract:page", { contract: "c" })).rejects.toThrow(
      "contract:page: invalid page payload",
    );
  });

  it("refuses malformed requests before the sidecar", async () => {
    await expect(dispatch(TRUSTED_EVENT, "contract:page", { contract: "c", extra: true })).rejects.toThrow(
      "contract:page: invalid arguments",
    );
    expect(callSidecarMock).not.toHaveBeenCalled();
  });
});

describe("dispatch: contract:declare-form", () => {
  it("returns only a generated-schema-valid declare form", async () => {
    const payload = { rows: [], witness: { prefill: "Maya" } };
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(payload, "lockwire declare-form c")) });
    await expect(dispatch(TRUSTED_EVENT, "contract:declare-form", { contract: "c" })).resolves.toEqual(payload);
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", expect.objectContaining({
      body: JSON.stringify({ command: "declare-form", args: { contract: "c" } }),
    }));
  });

  it("refuses an invalid declare form before the renderer", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply({ rows: [] })) });
    await expect(dispatch(TRUSTED_EVENT, "contract:declare-form", { contract: "c" })).rejects.toThrow(
      "contract:declare-form: invalid payload",
    );
  });

  it("refuses an invalid run envelope before the renderer", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve({ payload: { rows: [], witness: { prefill: "Maya" } } }) });
    await expect(dispatch(TRUSTED_EVENT, "contract:declare-form", { contract: "c" })).rejects.toThrow(
      "sidecar: invalid run reply",
    );
  });
});

describe("dispatch: contract:what-if", () => {
  const request = {
    contract: "/tmp/robot/lockwire.yaml",
    expected_revision: "a".repeat(64),
    change: { path: "topology/rails/rail.5v/capacity", value: "1 W", source: "bench", witness: "Maya" },
  };
  const side = {
    format_version: "1",
    schema_version: "1",
    robot: "Test Robot",
    verdict: "GO" as const,
    exit_code: 0,
    counts: { violation: 0, warning: 0, not_scored: 0 },
    scored: 0,
    findings: [],
    artifact_type: "lockwire-record-comparison" as const,
    facts: [],
    comparisons: [],
  };
  const payload: WhatIfPayload = {
    format_version: "1",
    schema_version: "1",
    artifact_type: "lockwire-what-if-report",
    current: side,
    proposed: side,
    diff: "",
  };

  it("routes one strict, read-only request to the existing what-if API payload", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(payload, "lockwire what-if c")) });
    await expect(dispatch(TRUSTED_EVENT, "contract:what-if", request)).resolves.toEqual(payload);
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", expect.objectContaining({
      body: JSON.stringify({ command: "what-if", args: request }),
    }));
  });

  it("denies malformed paths and unknown write-shaped fields before reaching the sidecar", async () => {
    await expect(dispatch(TRUSTED_EVENT, "contract:what-if", { ...request, change: { ...request.change, apply: true } })).rejects.toThrow(
      "contract:what-if: invalid arguments",
    );
    await expect(dispatch(TRUSTED_EVENT, "contract:what-if", { ...request, change: { ...request.change, path: 3 } })).rejects.toThrow(
      "contract:what-if: invalid arguments",
    );
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it("surfaces the sidecar stale refusal without a write fallback", async () => {
    callSidecarMock.mockResolvedValueOnce({
      json: () => Promise.resolve({ version: "0.1.0", cli_line: "lockwire what-if c", exit_code: 2, verdict: null, payload: null, refusal: "lockfile changed since it was opened; reload before comparing" }),
    });
    await expect(dispatch(TRUSTED_EVENT, "contract:what-if", request)).rejects.toThrow(
      "lockfile changed since it was opened; reload before comparing",
    );
    expect(callSidecarMock).toHaveBeenCalledOnce();
  });
});

describe("dispatch: plan", () => {
  it("validates and returns the served plan payload", async () => {
    const payload = {
      format_version: "2", schema_version: "1", robot: "X500", verdict: "GO", exit_code: 0,
      counts: { violation: 0, warning: 0, not_scored: 0 }, scored: 1, findings: [],
      artifact_type: "lockwire-plan-report", steps: [],
    };
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(payload, "lockwire plan c p")) });
    await expect(dispatch(TRUSTED_EVENT, "contract:plan", { contract: "c", plan: "p" })).resolves.toEqual(payload);
  });

  it("an empty plan path means the sibling <stem>.plan.yaml, resolved here, or null when absent", async () => {
    const dir = mkdtempSync(join(tmpdir(), "plan-"));
    const contract = join(dir, "bot.yaml");
    await expect(dispatch(TRUSTED_EVENT, "contract:plan", { contract, plan: "" })).resolves.toBeNull();
    writeFileSync(join(dir, "bot.plan.yaml"), "steps: []\n");
    const payload = {
      format_version: "2", schema_version: "1", robot: "X500", verdict: "GO", exit_code: 0,
      counts: { violation: 0, warning: 0, not_scored: 0 }, scored: 1, findings: [],
      artifact_type: "lockwire-plan-report", steps: [],
    };
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(payload, "lockwire plan c p")) });
    await dispatch(TRUSTED_EVENT, "contract:plan", { contract, plan: "" });
    expect(JSON.stringify(callSidecarMock.mock.lastCall)).toContain(join(dir, "bot.plan.yaml").replace(/\\/g, "\\\\"));
  });

  it.each([
    ["contract:plan", { contract: "c", plan: "p" }],
  ])("refuses an invalid %s payload before the renderer", async (command, request) => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply({ robot: "X500" })) });
    await expect(dispatch(TRUSTED_EVENT, command, request)).rejects.toThrow("invalid payload");
  });
});

describe("dispatch: plan-start (the starter plan write)", () => {
  const OPEN = "/robots/arm/lockwire.yaml";
  const wrote = (payload: unknown) => callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(payload, "lockwire plan-start")) });

  it("asks the engine to write beside the open robot and returns its reply", async () => {
    setCurrentRobot(OPEN);
    wrote({ path: "/robots/arm/lockwire.plan.yaml", written: true });
    await expect(dispatch(TRUSTED_EVENT, "contract:plan-start", { contract: OPEN })).resolves.toEqual({ path: "/robots/arm/lockwire.plan.yaml", written: true });
    expect(callSidecarMock).toHaveBeenCalledTimes(1);
  });

  it("refuses a contract that is not the open robot, and the engine is never asked", async () => {
    setCurrentRobot(OPEN);
    callSidecarMock.mockClear();
    await expect(dispatch(TRUSTED_EVENT, "contract:plan-start", { contract: "/elsewhere/lockwire.yaml" })).rejects.toThrow("not the open robot");
    closeRobot();
    await expect(dispatch(TRUSTED_EVENT, "contract:plan-start", { contract: OPEN })).rejects.toThrow("not the open robot");
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it("refuses extra arguments", async () => {
    setCurrentRobot(OPEN);
    await expect(dispatch(TRUSTED_EVENT, "contract:plan-start", { contract: OPEN, out: "/x" })).rejects.toThrow("invalid arguments");
  });

  it.each([[{ path: "/p" }], [{ path: "/p", written: "yes" }], [{ written: true }]])("refuses a reply with no path or no boolean written: %j", async (reply) => {
    setCurrentRobot(OPEN);
    wrote(reply);
    await expect(dispatch(TRUSTED_EVENT, "contract:plan-start", { contract: OPEN })).rejects.toThrow("the engine returned no plan file");
  });
});

const PLAIN_NOT_OPEN = "This robot is no longer the open one. Nothing was saved.";
describe("dispatch: upgrade-copy (the old-format refusal's action)", () => {
  const OPEN = "/robots/arm/lockwire.yaml";
  const REV = "a".repeat(64);
  const wrote = (payload: unknown) => callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(payload, "lockwire upgrade")) });
  const sent = () => JSON.parse(callSidecarMock.mock.calls.at(-1)![1].body);

  it("asks the engine to upgrade the open lock into a copy beside it, with the revision", async () => {
    setCurrentRobot(OPEN);
    callSidecarMock.mockClear();
    wrote({ path: "/robots/arm/lockwire.0.9.yaml", written: true, notes: ["j read as 0 0 1"] });
    await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", { contract: OPEN, expected_revision: REV })).resolves.toEqual({ path: "/robots/arm/lockwire.0.9.yaml", notes: ["j read as 0 0 1"] });
    expect(sent()).toEqual({ command: "upgrade", args: { contract: OPEN, out: "/robots/arm/lockwire.0.9.yaml", expected_revision: REV } });
  });

  it("puts the copy beside the real file when the open lock is a link", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-link-"));
    mkdirSync(join(dir, "real")); mkdirSync(join(dir, "shown"));
    writeFileSync(join(dir, "real", "lockwire.yaml"), "x");
    symlinkSync(join(dir, "real", "lockwire.yaml"), join(dir, "shown", "lockwire.yaml"));
    const link = join(dir, "shown", "lockwire.yaml");
    setCurrentRobot(link);
    callSidecarMock.mockClear();
    const out = join(realpathSync(dir), "real", "lockwire.0.9.yaml");
    wrote({ path: out, written: true, notes: [] });
    await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", { contract: link, expected_revision: REV })).resolves.toEqual({ path: out, notes: [] });
    expect(sent().args.out).toBe(out);
    rmSync(dir, { recursive: true });
  });

  it("picks the next free name and never one that is taken", () => {
    expect(copyBeside(OPEN, () => false)).toBe("/robots/arm/lockwire.0.9.yaml");
    expect(copyBeside(OPEN, (p) => p.endsWith("0.9.yaml"))).toBe("/robots/arm/lockwire.0.9.2.yaml");
    expect(copyBeside(OPEN, (p) => p.endsWith("0.9.yaml") || p.endsWith("0.9.2.yaml"))).toBe("/robots/arm/lockwire.0.9.3.yaml");
  });

  it("refuses a contract that is not the open robot, and the engine is never asked", async () => {
    setCurrentRobot(OPEN);
    callSidecarMock.mockClear();
    await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", { contract: "/elsewhere/lockwire.yaml", expected_revision: REV })).rejects.toThrow(PLAIN_NOT_OPEN);
    closeRobot();
    await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", { contract: OPEN, expected_revision: REV })).rejects.toThrow(PLAIN_NOT_OPEN);
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it.each([[{ contract: OPEN, expected_revision: REV, out: "/x.yaml" }], [{ contract: OPEN }], [{ contract: OPEN, expected_revision: "abc" }]])("refuses a request the renderer may not make: %j", async (request) => {
    setCurrentRobot(OPEN);
    callSidecarMock.mockClear();
    await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", request)).rejects.toThrow("This robot's file could not be checked. Nothing was saved.");
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it("the person never reads a channel name from this action's own throws", async () => {
    setCurrentRobot(OPEN);
    for (const request of [{ contract: OPEN }, { contract: "/else/lockwire.yaml", expected_revision: REV }]) {
      await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", request)).rejects.toThrow(/^(?!.*(contract:|upgrade-copy|invalid arguments))/);
    }
  });

  it("says a copy may exist when the engine wrote it somewhere unexpected", async () => {
    setCurrentRobot(OPEN);
    wrote({ path: "/elsewhere/lockwire.0.9.yaml", written: true, notes: [] });
    await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", { contract: OPEN, expected_revision: REV })).rejects.toThrow("The copy may have been saved in an unexpected place. This robot's file is unchanged.");
  });

  it.each([
    [{ path: "/robots/arm/lockwire.0.9.yaml", written: false, notes: [] }],
    [{ path: "/robots/arm/lockwire.0.9.yaml", written: true }],
    [{ written: true, notes: [] }],
  ])("says nothing was saved for a reply that wrote no copy: %j", async (reply) => {
    setCurrentRobot(OPEN);
    wrote(reply);
    await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", { contract: OPEN, expected_revision: REV })).rejects.toThrow("The copy was not saved. Nothing changed.");
  });

  it("passes the engine's refusal on as given", async () => {
    setCurrentRobot(OPEN);
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve({ ...runReply(null, "lockwire upgrade"), exit_code: 2, payload: null, refusal: "legacy lockfile changed since its revision was selected" }) });
    await expect(dispatch(TRUSTED_EVENT, "contract:upgrade-copy", { contract: OPEN, expected_revision: REV })).rejects.toThrow("changed since its revision was selected");
  });
});

// The renderer is sandboxed and can no longer import "../main/sidecar" directly (that
// import is what broke `npm run build`) -- these two command classes are its only legal reach
// into the sidecar's state, routed through the same dispatch gate as every other command.
describe("dispatch: sidecar:state and sidecar:restart", () => {
  it("sidecar:state returns whatever getSidecarState() reports, untouched", async () => {
    getSidecarStateMock.mockReturnValue({ phase: "ready", port: 4321 });
    await expect(dispatch(TRUSTED_EVENT, "sidecar:state", undefined)).resolves.toEqual({
      phase: "ready",
      port: 4321,
    });
  });

  it("sidecar:restart calls startSidecar() with no overrides and reports accepted", async () => {
    await expect(dispatch(TRUSTED_EVENT, "sidecar:restart", undefined)).resolves.toEqual({ accepted: true });
    expect(startSidecarMock).toHaveBeenCalledWith();
  });

  it("an untrusted sender is refused before either sidecar handler runs", async () => {
    const hostile = { senderFrame: { url: "https://attacker.example/" } } as IpcMainInvokeEvent;
    await expect(dispatch(hostile, "sidecar:state", undefined)).rejects.toThrow("permission denied");
    expect(getSidecarStateMock).not.toHaveBeenCalled();
  });
});

// Rate limit: sidecar:restart is a state-changing class
// reachable from the renderer with no guard, so a buggy component (a restart call in a render
// loop) or a hostile one can thrash the sidecar process indefinitely. The guard lives in the
// main process, at the handler, because the renderer is the untrusted side.
describe("dispatch: sidecar:restart is rate-limited in the main process", () => {
  it("test_a_tight_loop_of_restart_calls_restarts_the_sidecar_at_most_once_in_the_window_and_the_rest_come_back_refused", async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(0);
      const results: Array<"ok" | string> = [];
      for (let i = 0; i < 5; i++) {
        try {
          await dispatch(TRUSTED_EVENT, "sidecar:restart", undefined);
          results.push("ok");
        } catch (err) {
          results.push((err as Error).message);
        }
      }

      // Exactly one restart happened -- the tight loop did not spawn-storm the sidecar.
      expect(startSidecarMock).toHaveBeenCalledTimes(1);
      // The first call succeeded; every excess call was refused, honestly and visibly (a
      // rejected promise carrying "rate limited"), never silently swallowed as a success.
      expect(results[0]).toBe("ok");
      expect(results.slice(1)).toEqual(results.slice(1).map(() => expect.stringMatching(/rate limited/)));

      // Advancing past the window lets a real restart through again.
      vi.setSystemTime(2_001);
      await expect(dispatch(TRUSTED_EVENT, "sidecar:restart", undefined)).resolves.toEqual({ accepted: true });
      expect(startSidecarMock).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("dispatch: file:open asks the sidecar for a real check, never a fixture", () => {
  it("routes the native URDF selection through start, cancels without sidecar work, and refuses unobserved overwrite", async () => {
    pickRobotMock.mockResolvedValueOnce(null).mockResolvedValueOnce("/tmp/robot.urdf");
    expect(await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined)).toEqual({ started: false });
    expect(callSidecarMock).not.toHaveBeenCalled();
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: "/tmp/lockwire.yaml", written: false, revision: "a".repeat(64) }) });
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    expect(await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined)).toMatchObject({ started: true, start: { written: false }, opened: { opened: true } });
    expect(callSidecarMock.mock.calls[0]?.[1].body).toBe(JSON.stringify({ command: "start", args: { urdf: "/tmp/robot.urdf" } }));
    pickRobotMock.mockResolvedValueOnce("/tmp/robot/lockwire.yaml");
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    expect(await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined)).toMatchObject({ started: false, opened: { opened: true, path: "/tmp/robot/lockwire.yaml" } });
    await expect(dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf: "/other.urdf", expected_revision: "a".repeat(64) })).rejects.toThrow("invalid overwrite");
    pickRobotMock.mockResolvedValueOnce("/tmp/robot.urdf"); // opening the lockfile above forgot the model: pick it again
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: "/tmp/lockwire.yaml", written: false, revision: "a".repeat(64) }) });
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined);
    callSidecarMock.mockResolvedValueOnce({ json: async () => ({ ...runReply(null), exit_code: 2, refusal: "lockfile changed since it was opened" }) });
    await expect(dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf: "/tmp/robot.urdf", expected_revision: "a".repeat(64) })).rejects.toThrow("changed since");
  });
  it("refuses a bad extension before any sidecar call, and runs the start flow for a good one", async () => {
    await expect(dispatch(TRUSTED_EVENT, "file:open-dropped", { path: "/tmp/notes.txt" })).rejects.toThrow("Can't open that file");
    await expect(dispatch(TRUSTED_EVENT, "file:open-dropped", { path: "/tmp/x", extra: 1 })).rejects.toThrow("expected { path }");
    expect(callSidecarMock).not.toHaveBeenCalled();
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: "/tmp/lockwire.yaml", written: false, revision: "a".repeat(64) }) });
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    const real = join(mkdtempSync(join(tmpdir(), "lw-drop-")), "robot.URDF");
    writeFileSync(real, "<robot/>");
    expect(await dispatch(TRUSTED_EVENT, "file:open-dropped", { path: real })).toMatchObject({ started: true });
    expect(callSidecarMock.mock.calls[0]?.[1].body).toBe(JSON.stringify({ command: "start", args: { urdf: real } }));
  });
  it("drop accepts MuJoCo and Webots files and sends each to start", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-drop-fmt-"));
    for (const name of ["a.xml", "b.mjcf", "c.wbt", "d.proto"]) {
      const path = join(dir, name);
      writeFileSync(path, "x");
      callSidecarMock.mockClear();
      callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: "/tmp/lockwire.yaml", written: false, revision: "a".repeat(64) }) });
      callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
      expect(await dispatch(TRUSTED_EVENT, "file:open-dropped", { path })).toMatchObject({ started: true });
      expect(callSidecarMock.mock.calls[0]?.[1].body).toBe(JSON.stringify({ command: "start", args: { urdf: path } }));
    }
  });
  it("Choose folder re-starts the mesh-less robot into the picked folder, and refuses one not holding the model", async () => {
    const pkg = mkdtempSync(join(tmpdir(), "lw-pkg-"));
    const urdf = join(pkg, "urdf.urdf");
    const first = join(pkg, "urdf-lock.yaml");
    writeFileSync(first, "robot: {}\n");
    writeFileSync(join(pkg, ".urdf-lock.yaml.lock"), "");
    pickRobotMock.mockResolvedValueOnce(urdf);
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: first, written: true, revision: createHash("sha256").update("robot: {}\n").digest("hex"), mesh_gap: { missing: 1, total: 1, example: "package://p/m.stl" } }) })
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined);
    showOpenDialog.mockResolvedValueOnce({ canceled: false, filePaths: [mkdtempSync(join(tmpdir(), "lw-other-"))] }).mockResolvedValueOnce({ canceled: false, filePaths: [pkg] });
    await expect(dispatch(TRUSTED_EVENT, "file:choose-package-folder", undefined)).rejects.toThrow("holds the robot's model");
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: join(pkg, "lockwire.yaml"), written: true, revision: "b".repeat(64) }) })
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    expect(await dispatch(TRUSTED_EVENT, "file:choose-package-folder", undefined)).toMatchObject({ started: true, opened: { opened: true }, removed: first });
    expect([existsSync(first), existsSync(join(pkg, ".urdf-lock.yaml.lock"))]).toEqual([false, false]); // moved, write lock too: one robot, one lockfile
    expect(callSidecarMock.mock.calls[2]?.[1].body).toBe(JSON.stringify({ command: "start", args: { urdf, out: join(pkg, "lockwire.yaml") } }));
    await expect(dispatch(TRUSTED_EVENT, "file:choose-package-folder", undefined)).rejects.toThrow("no robot is missing meshes");
  });
  it("finds the package:// folder up the tree and starts there; a lockfile changed since is never deleted", async () => {
    const ws = mkdtempSync(join(tmpdir(), "lw-ws-"));
    mkdirSync(join(ws, "tb3_description", "meshes"), { recursive: true });
    writeFileSync(join(ws, "tb3_description", "meshes", "b.stl"), "");
    const beside = join(ws, "robot", "lockwire.yaml");
    mkdirSync(join(ws, "robot"));
    writeFileSync(beside, "edited by the user\n");
    pickRobotMock.mockResolvedValueOnce(join(ws, "robot", "x.urdf"));
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: beside, written: true, revision: "a".repeat(64), mesh_gap: { missing: 1, total: 1, example: "package://tb3_description/meshes/b.stl" } }) })
      .mockResolvedValueOnce({ json: async () => runReply({ path: join(ws, "lockwire.yaml"), written: true, revision: "b".repeat(64) }) })
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    const placed = await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined);
    expect(placed).not.toHaveProperty("removed");
    expect(placed).toMatchObject({ beside: false }); // the lock went above the model: the renderer says so
    expect(JSON.parse(callSidecarMock.mock.calls[1]?.[1].body).args.out).toBe(join(ws, "lockwire.yaml"));
    expect(showOpenDialog).not.toHaveBeenCalled();
    expect(existsSync(beside)).toBe(true);
    pickRobotMock.mockResolvedValueOnce(join(ws, "robot", "x.urdf")); // now ws/lockwire.yaml exists: no move into it
    callSidecarMock.mockClear().mockResolvedValueOnce({ json: async () => runReply({ path: beside, written: false, revision: "a".repeat(64), mesh_gap: { missing: 1, total: 1, example: "package://tb3_description/meshes/b.stl" } }) })
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    writeFileSync(join(ws, "lockwire.yaml"), "robot: {}\n");
    await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined);
    expect(JSON.parse(callSidecarMock.mock.calls[1]?.[1].body).command).toBe("check");
  });
  it("reopening a robot whose lockfile moved up opens that one: one lockfile, no mesh row; one already there is never deleted", async () => {
    const ws = mkdtempSync(join(tmpdir(), "lw-re-"));
    mkdirSync(join(ws, "tb3_description", "meshes"), { recursive: true });
    mkdirSync(join(ws, "robot"));
    writeFileSync(join(ws, "tb3_description", "meshes", "b.stl"), "");
    const [urdf, beside, home] = [join(ws, "robot", "x.urdf"), join(ws, "robot", "lockwire.yaml"), join(ws, "lockwire.yaml")];
    const gap = { missing: 1, total: 1, example: "package://tb3_description/meshes/b.stl" };
    const sha = (text: string) => createHash("sha256").update(text).digest("hex");
    writeFileSync(beside, "mine\n"); // already there, unchanged: written:false must never make it the app's to delete
    pickRobotMock.mockResolvedValueOnce(urdf);
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: beside, written: false, revision: sha("mine\n"), mesh_gap: gap }) })
      .mockResolvedValueOnce({ json: async () => runReply({ path: home, written: true, revision: "b".repeat(64) }) })
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined);
    expect(existsSync(beside)).toBe(true);
    writeFileSync(beside, "robot: {}\n");
    pickRobotMock.mockResolvedValueOnce(urdf);
    callSidecarMock.mockClear().mockResolvedValueOnce({ json: async () => runReply({ path: beside, written: true, revision: sha("robot: {}\n"), mesh_gap: gap }) })
      .mockImplementationOnce(async () => (writeFileSync(home, "model:\n  source: robot/x.urdf\n"), { json: async () => runReply({ path: home, written: true, revision: "c".repeat(64) }) }))
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    expect(await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined)).toMatchObject({ removed: beside });
    pickRobotMock.mockResolvedValueOnce(urdf);
    callSidecarMock.mockClear().mockResolvedValueOnce({ json: async () => runReply({ path: home, written: false, revision: "c".repeat(64) }) })
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    expect(await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined)).toMatchObject({ opened: { path: home } });
    expect(callSidecarMock.mock.calls[0]?.[1].body).toBe(JSON.stringify({ command: "start", args: { urdf, out: home } }));
    expect([existsSync(beside), existsSync(home)]).toEqual([false, true]);
  });
  it("a robot opens when the engine's real served check carries the printed mass (observed_shown), whole as recorded", async () => {
    const reply = servedCheck.before;
    expect(JSON.stringify(reply.payload)).toContain("observed_shown"); // the recorded reply has it
    expect(() => validateCheckPayload(reply.payload)).not.toThrow();
    callSidecarMock.mockResolvedValueOnce({ json: async () => reply });
    const opened = await dispatch(TRUSTED_EVENT, "file:open", { contract: "/tmp/mass-robot/lockwire.yaml" }) as { error?: string; payload: { robot: string } };
    expect(opened.error).toBeUndefined();
    expect(opened.payload.robot).toBe(reply.payload.robot);
  });
  it("an opened lockfile is remembered under the robot name the start screen shows", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    const lock = "/tmp/named-robot/lockwire.yaml";
    const opened = await dispatch(TRUSTED_EVENT, "file:open", { contract: lock }) as { payload: { robot: string } };
    expect(noteOpened).toHaveBeenCalledWith(lock, opened.payload.robot);
    expect(opened.payload.robot).toBeTruthy();
  });
  it("a lockfile opened from Recent names its model, and that model may be re-locked into it", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-recent-"));
    const [urdf, lock] = [join(dir, "arm.urdf"), join(dir, "lockwire.yaml")];
    [writeFileSync(urdf, "<robot/>"), writeFileSync(lock, "model:\n  source: arm.urdf\n")];
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) })
      .mockResolvedValueOnce({ json: async () => runReply({ path: lock, written: true, revision: "b".repeat(64) }) })
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    expect(await dispatch(TRUSTED_EVENT, "file:open", { contract: lock })).toMatchObject({ model: urdf });
    await dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf, expected_revision: "a".repeat(64) });
    expect(callSidecarMock.mock.calls[1]?.[1].body).toBe(JSON.stringify({ command: "start", args: { urdf, overwrite: true, expected_revision: "a".repeat(64) } }));
  });
  it("Update from model file is the app's own write: the outside-edit watcher is re-armed, so it does not reload the page over the result", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-rebase-"));
    const [urdf, lock] = [join(dir, "arm.urdf"), join(dir, "lockwire.yaml")];
    [writeFileSync(urdf, "<robot/>"), writeFileSync(lock, "model:\n  source: arm.urdf\n")];
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) })
      .mockResolvedValueOnce({ json: async () => runReply({ path: lock, written: true, revision: "b".repeat(64) }) })
      .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    await dispatch(TRUSTED_EVENT, "file:open", { contract: lock });
    vi.mocked(ownWrite).mockClear();
    await dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf, expected_revision: "a".repeat(64) });
    expect(ownWrite).toHaveBeenCalledTimes(1);
  });
  it("each write door runs its one engine call inside the ownWrite bracket (a bare re-arm after it would leave a push window)", async () => {
    const door = async (go: () => Promise<unknown>, payload: unknown) => {
      callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(payload, "lockwire write")) });
      vi.mocked(ownWrite).mockClear(); insideRuns = -1;
      await go();
      return [vi.mocked(ownWrite).mock.calls.length, insideRuns];
    };
    const win = { isDestroyed: () => false, webContents: { send: vi.fn() } } as never;
    setCurrentRobot("/tmp/lock-pin/lockwire.yaml");
    expect(await door(() => dispatch(TRUSTED_EVENT, "contract:write", { command: "move", args: { contract: "c", expected_revision: "r", witness: "", target: "t", offset: [0, 0, 0], unit: "mm", source: "s" } }), EDIT_PAYLOAD)).toEqual([1, 1]);
    expect(await door(() => dispatch(TRUSTED_EVENT, "contract:undo", { contract: "/tmp/lockwire.yaml", apply: false, expected_revision: "revision" }), { kind: "revert", argv: ["revert"], scope: ["lockwire.yaml"], repo: "/tmp", sentence: "x" })).toEqual([1, 1]);
    expect(await door(() => stepFromMenu(win, "undo-edit"), { undone: true })).toEqual([1, 1]);
    expect(await door(() => stepFromMenu(win, "redo-edit"), { redone: true })).toEqual([1, 1]);
    closeRobot();
  });
  it("opening a lockfile with no model after one with a model forgets the first model", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-forget-"));
    const [urdf, lock, other] = [join(dir, "arm.urdf"), join(dir, "lockwire.yaml"), join(dir, "other.yaml")];
    [writeFileSync(urdf, "<robot/>"), writeFileSync(lock, "model:\n  source: arm.urdf\n"), writeFileSync(other, "robot: x\n")];
    callSidecarMock.mockResolvedValue({ json: async () => runReply(checkPayload("GO", 0)) });
    expect(await dispatch(TRUSTED_EVENT, "file:open", { contract: lock })).toMatchObject({ model: urdf });
    expect(await dispatch(TRUSTED_EVENT, "file:open", { contract: other })).not.toHaveProperty("model");
    await expect(dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf, expected_revision: "a".repeat(64) })).rejects.toThrow("invalid overwrite");
  });
  it("a lockfile whose check is refused after one with a model forgets the first model", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-refused-"));
    const [urdf, lock, other] = [join(dir, "arm.urdf"), join(dir, "lockwire.yaml"), join(dir, "other.yaml")];
    [writeFileSync(urdf, "<robot/>"), writeFileSync(lock, "model:\n  source: arm.urdf\n"), writeFileSync(other, "robot: x\n")];
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) })
      .mockResolvedValueOnce({ json: async () => ({ ...runReply(null, "x"), exit_code: 2, refusal: "cannot read this lockfile" }) });
    expect(await dispatch(TRUSTED_EVENT, "file:open", { contract: lock })).toMatchObject({ model: urdf });
    expect(await dispatch(TRUSTED_EVENT, "file:open", { contract: other })).toMatchObject({ error: "cannot read this lockfile" });
    await expect(dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf, expected_revision: "a".repeat(64) })).rejects.toThrow("invalid overwrite");
  });
  it("a re-check that gets no answer forgets the model, as a refused one does", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-recheck-"));
    const [urdf, lock] = [join(dir, "arm.urdf"), join(dir, "lockwire.yaml")];
    [writeFileSync(urdf, "<robot/>"), writeFileSync(lock, "model:\n  source: arm.urdf\n")];
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) }).mockRejectedValueOnce(new Error("timed out"));
    await dispatch(TRUSTED_EVENT, "file:open", { contract: lock });
    await expect(dispatch(TRUSTED_EVENT, "file:open", { contract: lock })).rejects.toThrow("timed out");
    await expect(dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf, expected_revision: "a".repeat(64) })).rejects.toThrow("invalid overwrite");
  });
  it("Update from model file is accepted while a re-check of the same robot runs, and not after that re-check is refused", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-recheck-"));
    const [urdf, lock] = [join(dir, "arm.urdf"), join(dir, "lockwire.yaml")];
    [writeFileSync(urdf, "<robot/>"), writeFileSync(lock, "model:\n  source: arm.urdf\n")];
    const update = () => dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf, expected_revision: "a".repeat(64) });
    let refuse = (): void => undefined;
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) })
      .mockReturnValueOnce(new Promise((done) => { refuse = () => done({ json: async () => ({ ...runReply(null, "x"), exit_code: 2, refusal: "cannot read this lockfile" }) }); }))
      .mockResolvedValueOnce({ json: async () => ({ ...runReply(null, "x"), exit_code: 2, refusal: "the engine was asked" }) });
    await dispatch(TRUSTED_EVENT, "file:open", { contract: lock });
    const recheck = dispatch(TRUSTED_EVENT, "file:open", { contract: lock }); // the file watcher's own re-check, still running
    await expect(update()).rejects.toThrow("the engine was asked");
    refuse();
    expect(await recheck).toMatchObject({ error: "cannot read this lockfile" });
    await expect(update()).rejects.toThrow("invalid overwrite");
  });
  describe("a picked model whose folder already holds a lockfile", () => {
    const request = { expected_revision: "a".repeat(64) };
    // Pick x.urdf; the engine says the lockfile exists (written: false); then ask to overwrite with x.urdf.
    async function pickThenOverwrite(lockText: string) {
      const dir = mkdtempSync(join(tmpdir(), "lw-exist-"));
      const [x, lock] = [join(dir, "x.urdf"), join(dir, "lockwire.yaml")];
      [writeFileSync(x, "<robot/>"), writeFileSync(join(dir, "b1.urdf"), "<robot/>"), writeFileSync(lock, lockText)];
      pickRobotMock.mockResolvedValueOnce(x);
      callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: lock, written: false, revision: "a".repeat(64) }) })
        .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
      await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined);
      callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: lock, written: true, revision: "b".repeat(64) }) })
        .mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
      return { x, overwrite: () => dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf: x, ...request }) };
    }
    it("refuses to overwrite a lockfile that names a different model", async () => {
      const { overwrite } = await pickThenOverwrite("model:\n  source: b1.urdf\n");
      await expect(overwrite()).rejects.toThrow("invalid overwrite");
    });
    it("overwrites a lockfile that names the picked model", async () => {
      const { x, overwrite } = await pickThenOverwrite("model:\n  source: x.urdf\n");
      await overwrite();
      expect(callSidecarMock.mock.calls[2]?.[1].body).toBe(JSON.stringify({ command: "start", args: { urdf: x, overwrite: true, expected_revision: request.expected_revision } }));
    });
    it("overwrites a lockfile that names no model, as before", async () => {
      const { overwrite } = await pickThenOverwrite("robot: x\n");
      await overwrite();
      expect(callSidecarMock).toHaveBeenCalledTimes(4);
    });
  });
  describe("pinned: which model may overwrite a lockfile that was already there", () => {
    const rev = "a".repeat(64);
    const gap = { missing: 1, total: 1, example: "package://p/m.stl" };
    const startReply = (path: string, written: boolean, extra = {}) => ({ json: async () => runReply({ path, written, revision: rev, ...extra }) });
    const checkReply = () => ({ json: async () => runReply(checkPayload("GO", 0)) });
    // x.urdf was started without its meshes (so Choose folder applies); the chosen folder holds `lockText` (or no lockfile).
    async function chooseFolder(lockText: string | null) {
      const dir = mkdtempSync(join(tmpdir(), "lw-choose-"));
      const [x, lock] = [join(dir, "x.urdf"), join(dir, "lockwire.yaml")];
      [writeFileSync(x, "<robot/>"), writeFileSync(join(dir, "b1.urdf"), "<robot/>"), writeFileSync(join(dir, "first.yaml"), "robot: {}\n")];
      if (lockText !== null) writeFileSync(lock, lockText);
      pickRobotMock.mockResolvedValueOnce(x);
      callSidecarMock.mockResolvedValueOnce(startReply(join(dir, "first.yaml"), true, { mesh_gap: gap })).mockResolvedValueOnce(checkReply());
      await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined);
      showOpenDialog.mockResolvedValueOnce({ canceled: false, filePaths: [dir] });
      callSidecarMock.mockResolvedValueOnce(startReply(lock, false)).mockResolvedValueOnce(checkReply());
      await dispatch(TRUSTED_EVENT, "file:choose-package-folder", undefined);
      callSidecarMock.mockResolvedValueOnce(startReply(lock, true)).mockResolvedValueOnce(checkReply());
      return { x, calls: callSidecarMock.mock.calls.length, overwrite: () => dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf: x, expected_revision: rev }) };
    }
    const sentOverwrite = (x: string) => JSON.stringify({ command: "start", args: { urdf: x, overwrite: true, expected_revision: rev } });
    it.each([
      ["names no model", "robot: {}\n", true],
      ["names the same model", "model:\n  source: x.urdf\n", true],
      ["names another model", "model:\n  source: b1.urdf\n", false],
    ])("Choose folder into a folder whose lockfile %s: overwrite of the restarted robot accepted is %s", async (_name, text, accepted) => {
      const { x, calls, overwrite } = await chooseFolder(text);
      if (!accepted) return void (await expect(overwrite()).rejects.toThrow("invalid overwrite"));
      await overwrite();
      expect(callSidecarMock.mock.calls[calls]?.[1].body).toContain(sentOverwrite(x).slice(0, -2));
    });
    it("Choose folder into a folder with no lockfile: the overwrite of the restarted robot is accepted", async () => {
      const { x, calls, overwrite } = await chooseFolder(null);
      await overwrite();
      expect(callSidecarMock.mock.calls[calls]?.[1].body).toContain(sentOverwrite(x).slice(0, -2));
    });
    it("a start still in flight whose lockfile names no model: another lockfile opened meanwhile is not overwritable, the started robot is", async () => {
      const dir = mkdtempSync(join(tmpdir(), "lw-flight-"));
      const [w, wLock, o, oLock] = [join(dir, "w", "w.urdf"), join(dir, "w", "lockwire.yaml"), join(dir, "o", "o.urdf"), join(dir, "o", "lockwire.yaml")];
      for (const d of ["w", "o"]) mkdirSync(join(dir, d));
      [writeFileSync(w, "<robot/>"), writeFileSync(wLock, "robot: {}\n"), writeFileSync(o, "<robot/>"), writeFileSync(oLock, "model:\n  source: o.urdf\n")];
      let finish!: (v: unknown) => void;
      pickRobotMock.mockResolvedValueOnce(w);
      callSidecarMock.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; })).mockResolvedValueOnce(checkReply()).mockResolvedValueOnce(checkReply());
      const flight = dispatch(TRUSTED_EVENT, "file:start-urdf", undefined);
      await vi.waitFor(() => expect(callSidecarMock).toHaveBeenCalledTimes(1));
      await dispatch(TRUSTED_EVENT, "file:open", { contract: oLock });
      finish(startReply(wLock, false));
      await flight;
      await expect(dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf: o, expected_revision: rev })).rejects.toThrow("invalid overwrite");
      callSidecarMock.mockResolvedValueOnce(startReply(wLock, true)).mockResolvedValueOnce(checkReply());
      await dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf: w, expected_revision: rev });
      expect(callSidecarMock.mock.calls[3]?.[1].body).toBe(sentOverwrite(w));
    });
  });
  describe("linked folder", () => {
    // The real engine answers with the resolved real path of the lockfile, not the linked path it was given.
    function linked() {
      const real = realpathSync(mkdtempSync(join(tmpdir(), "lw-real-")));
      const link = join(realpathSync(mkdtempSync(join(tmpdir(), "lw-link-"))), "robot-link");
      symlinkSync(real, link);
      writeFileSync(join(real, "arm.urdf"), "<robot/>");
      writeFileSync(join(real, "lockwire.yaml"), "model:\n  source: arm.urdf\n");
      return { real, link };
    }
    const startReply = (path: string) => ({ json: async () => runReply({ path, written: true, revision: "b".repeat(64) }) });
    const checkReply = () => ({ json: async () => runReply(checkPayload("GO", 0)) });
    const request = { expected_revision: "a".repeat(64) };
    it("a lockfile opened through a linked folder can update from its model file", async () => {
      const { real, link } = linked();
      callSidecarMock.mockResolvedValueOnce(checkReply()).mockResolvedValueOnce(startReply(join(real, "lockwire.yaml"))).mockResolvedValueOnce(checkReply());
      expect(await dispatch(TRUSTED_EVENT, "file:open", { contract: join(link, "lockwire.yaml") })).toMatchObject({ model: join(link, "arm.urdf") });
      expect(await dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf: join(link, "arm.urdf"), ...request })).toMatchObject({ started: true, opened: { opened: true } });
    });
    it("a robot first started through a linked folder can update from its model file", async () => {
      const { real, link } = linked();
      pickRobotMock.mockResolvedValueOnce(join(link, "arm.urdf"));
      callSidecarMock.mockResolvedValueOnce({ json: async () => runReply({ path: join(real, "lockwire.yaml"), written: false, revision: "a".repeat(64) }) }).mockResolvedValueOnce(checkReply());
      const first = await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined) as { urdf: string };
      callSidecarMock.mockResolvedValueOnce(startReply(join(real, "lockwire.yaml"))).mockResolvedValueOnce(checkReply());
      expect(await dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf: first.urdf, ...request })).toMatchObject({ started: true, opened: { opened: true } });
    });
    it("the start result says the lock is beside its model when the engine's real path and the model's linked path name one folder", async () => {
      const { real, link } = linked();
      callSidecarMock.mockResolvedValueOnce(startReply(join(real, "lockwire.yaml"))).mockResolvedValueOnce(checkReply());
      pickRobotMock.mockResolvedValueOnce(join(link, "arm.urdf"));
      expect(await dispatch(TRUSTED_EVENT, "file:start-urdf", undefined)).toMatchObject({ started: true, beside: true });
    });
    it("a linked folder does not let a re-lock name a different model, even one reached through a link", async () => {
      const { real, link } = linked();
      writeFileSync(join(real, "other.urdf"), "<robot/>");
      const elsewhere = join(realpathSync(mkdtempSync(join(tmpdir(), "lw-else-"))), "other-link");
      symlinkSync(real, elsewhere);
      callSidecarMock.mockResolvedValueOnce(checkReply());
      await dispatch(TRUSTED_EVENT, "file:open", { contract: join(link, "lockwire.yaml") });
      for (const urdf of [join(link, "other.urdf"), join(elsewhere, "other.urdf")]) {
        await expect(dispatch(TRUSTED_EVENT, "file:start-urdf", { urdf, ...request })).rejects.toThrow("invalid overwrite");
      }
    });
  });
  it("a lockfile naming a model that would start into a different lockfile offers no model", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lw-recent-"));
    const [urdf, lock] = [join(dir, "arm.urdf"), join(dir, "copy.yaml")]; // arm.urdf starts into lockwire.yaml, not copy.yaml
    [writeFileSync(urdf, "<robot/>"), writeFileSync(lock, "model:\n  source: arm.urdf\n")];
    callSidecarMock.mockResolvedValueOnce({ json: async () => runReply(checkPayload("GO", 0)) });
    expect(await dispatch(TRUSTED_EVENT, "file:open", { contract: lock })).not.toHaveProperty("model");
  });
  it("refuses a relative path before any sidecar call", async () => {
    await expect(dispatch(TRUSTED_EVENT, "file:open-dropped", { path: "../x.urdf" })).rejects.toThrow("full path");
    expect(callSidecarMock).not.toHaveBeenCalled();
  });
  it("refuses a missing file before any sidecar call", async () => {
    await expect(dispatch(TRUSTED_EVENT, "file:open-dropped", { path: "/nonexistent-lw-dir/x.urdf" })).rejects.toThrow("full path");
    expect(callSidecarMock).not.toHaveBeenCalled();
  });
  function checkPayload(verdict: CheckPayload["verdict"], exit_code: number): CheckPayload {
    return {
      format_version: "1",
      schema_version: "1",
      cli_line: "lockwire check /tmp/robot/lockwire.yaml",
      robot: "Test Robot",
      verdict,
      exit_code,
      counts: { violation: 0, warning: 0, not_scored: 0 },
      scored: 0,
      headline: "Measured headline",
      findings: [],
      artifact_type: "lockwire-check-report",
      forces: EMPTY_FORCES,
    };
  }

  it("file:open without a contract path is refused before the sidecar", async () => {
    await expect(dispatch(TRUSTED_EVENT, "file:open", undefined)).rejects.toThrow("file:open: invalid request");
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it("test_a_chosen_path_is_checked_and_the_real_payload_is_mapped_to_a_check_face", async () => {
    callSidecarMock.mockResolvedValueOnce({
      json: () =>
        Promise.resolve({
          version: "0.1.0",
          cli_line: "lockwire check /tmp/robot/lockwire.yaml",
          exit_code: 0,
          verdict: "GO",
          refusal: null,
          payload: {
            format_version: "1",
            schema_version: "1",
            cli_line: "lockwire check /tmp/robot/lockwire.yaml",
            robot: "Test Robot",
            verdict: "GO",
            exit_code: 0,
            counts: { violation: 0, warning: 0, not_scored: 0 },
            scored: 0,
            headline: "Nothing could be compared yet",
            findings: [],
            artifact_type: "lockwire-check-report",
            forces: EMPTY_FORCES,
          },
        }),
    });

    const result = await dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS);
    expect(callSidecarMock).toHaveBeenCalledWith(
      "/v1/run",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ command: "check", args: { contract: "/tmp/robot/lockwire.yaml" } }),
      }),
    );
    expect(result).toEqual({
      opened: true,
      path: "/tmp/robot/lockwire.yaml",
      payload: {
        robot: "Test Robot",
        verdict: "GO",
        headline: "Nothing could be compared yet",
        qualifier: "",
        scored: 0,
        violations: 0,
        warnings: 0,
        unchecked: 0,
        findings: [],
        cards: [],
              cli_line: "lockwire check /tmp/robot/lockwire.yaml",
      },
      // The raw sidecar reply rides along unabridged (scene/graph included when
      // present) so the Design tab reads the SAME open, never a second round trip.
      checkPayload: {
        format_version: "1",
        schema_version: "1",
        cli_line: "lockwire check /tmp/robot/lockwire.yaml",
        robot: "Test Robot",
        verdict: "GO",
        exit_code: 0,
        counts: { violation: 0, warning: 0, not_scored: 0 },
        scored: 0,
        headline: "Nothing could be compared yet",
        findings: [],
        artifact_type: "lockwire-check-report",
        forces: EMPTY_FORCES,
      },
    });
  });

  it.each([
    ["GO", 0],
    ["GO_WITH_NOTES", 0],
    ["NO-GO", 1],
    ["REFUSED", 2],
    ["NOT_SCORED", 3],
  ] as const)("preserves the schema-valid %s domain result at exit %i", async (verdict, exit_code) => {
    callSidecarMock.mockResolvedValueOnce({
      json: () => Promise.resolve(runReply(checkPayload(verdict, exit_code))),
    });

    await expect(dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS)).resolves.toMatchObject({
      opened: true,
      payload: { verdict },
      checkPayload: { verdict, exit_code },
    });
  });

  it("a reply to an open, a drop or Open Recent that began before File > Close robot leaves no robot open, so the menu stays greyed", async () => {
    const lock = join(mkdtempSync(join(tmpdir(), "lw-close-")), "lockwire.yaml");
    writeFileSync(lock, "robot: {}\n");
    const win = { isDestroyed: () => false, webContents: { send: vi.fn() } } as never;
    const starts = [() => dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS), () => dispatch(TRUSTED_EVENT, "file:open-dropped", { path: lock }), () => openRecentFromMenu(win, lock)];
    for (const start of starts) {
      let reply!: (v: unknown) => void;
      callSidecarMock.mockReturnValueOnce(new Promise((r) => { reply = r; }));
      const pending = start();
      closeRobot();
      reply({ json: async () => runReply(checkPayload("GO", 0)) });
      await pending;
      expect(currentRobot()).toBeNull(); // the menu's Undo, Export and Save a Copy are enabled only with a current robot
    }
  });

  it("a page reply that lands after File > Close robot does not make that robot current again", async () => {
    let reply!: (v: unknown) => void;
    callSidecarMock.mockReturnValueOnce(new Promise((r) => { reply = r; }));
    const pending = dispatch(TRUSTED_EVENT, "contract:page", { contract: OPEN_ARGS.contract }).catch(() => undefined);
    closeRobot();
    reply({ json: async () => runReply(PAGE_PAYLOAD) });
    await pending;
    expect(currentRobot()).toBeNull();
  });

  it("an opened lockfile becomes the open robot the menu acts on", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(checkPayload("GO", 0))) });
    await dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS);
    expect(currentRobot()).toBe(OPEN_ARGS.contract);
  });

  it("Edit > Undo steps the open lockfile in the sidecar, then tells the window to refresh it in place", async () => {
    const send = vi.fn();
    const before = callSidecarMock.mock.calls.length;
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply({ undone: true })) });
    await stepFromMenu({ isDestroyed: () => false, webContents: { send } } as never, "undo-edit");
    expect(callSidecarMock.mock.calls.slice(before).map((c) => JSON.parse(c[1].body))).toEqual([{ command: "undo-edit", args: { contract: OPEN_ARGS.contract } }]); // no check: the window's reload runs it
    expect(send.mock.calls).toEqual([["lockwire:opened-from-menu", { stepped: OPEN_ARGS.contract }]]); // not a reopen, which sent the user to Check
  });

  it("Edit > Undo targets the robot the window shows, not the last one main opened", async () => {
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(checkPayload("GO", 0))) });
    await dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS);
    callSidecarMock.mockRejectedValueOnce(new Error("stop"));
    await dispatch(TRUSTED_EVENT, "contract:page", { contract: "/tmp/window/lockwire.yaml" }).catch(() => {});
    expect(currentRobot()).toBe("/tmp/window/lockwire.yaml");
  });

  it("an undo failure says what failed; only an empty journal reads Nothing to undo", async () => {
    const win = { isDestroyed: () => false, webContents: { send: vi.fn() } } as never;
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve({ ...runReply(null), exit_code: 2, payload: null, refusal: "the file moved since" }) });
    await stepFromMenu(win, "undo-edit");
    expect(showMessageBox).toHaveBeenLastCalledWith(expect.objectContaining({ message: "Could not undo", detail: "the file moved since" }));
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve({ ...runReply(null), exit_code: 2, payload: null, refusal: "nothing to undo" }) });
    await stepFromMenu(win, "undo-edit");
    expect(showMessageBox).toHaveBeenLastCalledWith(expect.objectContaining({ message: "Nothing to undo" }));
  });

  it("Open Recent opens the path clicked, as a lockfile check", async () => {
    const send = vi.fn();
    callSidecarMock.mockResolvedValueOnce({ json: () => Promise.resolve(runReply(checkPayload("GO", 0))) });
    await openRecentFromMenu({ isDestroyed: () => false, webContents: { send } } as never, "/tmp/other/lockwire.yaml");
    expect(JSON.parse(callSidecarMock.mock.calls.at(-1)![1].body)).toEqual({ command: "check", args: { contract: "/tmp/other/lockwire.yaml" } });
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("rejects a contradictory GO document and envelope at exit 1", async () => {
    callSidecarMock.mockResolvedValueOnce({
      json: () => Promise.resolve(runReply(checkPayload("GO", 1))),
    });

    await expect(dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS)).rejects.toThrow("sidecar: invalid run reply");
  });

  it("rejects a run envelope missing its required payload", async () => {
    callSidecarMock.mockResolvedValueOnce({
      json: () => Promise.resolve({
        version: "0.1.0",
        cli_line: "lockwire check /tmp/robot/lockwire.yaml",
        exit_code: 0,
        verdict: "GO",
        refusal: null,
      }),
    });

    await expect(dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS)).rejects.toThrow("sidecar: invalid run reply");
  });

  it.each(["", "   ", "\t\n"])("rejects a check document with a blank headline", async (headline) => {
    callSidecarMock.mockResolvedValueOnce({
      json: () => Promise.resolve(runReply({ ...checkPayload("GO", 0), headline })),
    });

    await expect(dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS)).rejects.toThrow("file:open: invalid payload");
  });

  it("keeps a transport failure distinct from a valid non-GO document", async () => {
    callSidecarMock.mockRejectedValueOnce(new Error("sidecar transport unavailable"));

    await expect(dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS)).rejects.toThrow("sidecar transport unavailable");
  });

  it("test_a_sidecar_refusal_surfaces_as_an_error_not_a_thrown_exception", async () => {
    callSidecarMock.mockResolvedValueOnce({
      json: () =>
        Promise.resolve({
          version: "0.1.0",
          cli_line: "lockwire check /tmp/robot/lockwire.yaml",
          exit_code: 2,
          verdict: null,
          refusal: "no lockfile at /tmp/robot/lockwire.yaml",
          payload: null,
        }),
    });

    await expect(dispatch(TRUSTED_EVENT, "file:open", OPEN_ARGS)).resolves.toEqual({
      opened: true,
      path: "/tmp/robot/lockwire.yaml",
      error: "no lockfile at /tmp/robot/lockwire.yaml",
    });
  });
});

describe("dispatch: the plan chooser always use the native dialog", () => {
  it("test_LOCKWIRE_E2E_env_cannot_fabricate_a_plan_choice", async () => {
    const env = { LOCKWIRE_E2E_HIDDEN: "1", LOCKWIRE_E2E_OPEN_PATH: "/tmp/e2e/contract.yaml",
      LOCKWIRE_E2E_PLAN_PATH: "/tmp/e2e/plan.yaml", LOCKWIRE_E2E_RECORDING_PATH: "/tmp/e2e/recording.ulg" };
    for (const [key, value] of Object.entries(env)) vi.stubEnv(key, value);
    try {
      showOpenDialog.mockResolvedValueOnce({ canceled: false, filePaths: ["/native/plan.yaml"] });
      await expect(dispatch(TRUSTED_EVENT, "file:choose-plan", undefined)).resolves.toBe("/native/plan.yaml");
      expect(showOpenDialog).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllEnvs();
    }
  });
});

describe("dispatch: argument validation runs in the main process", () => {
  it("rejects a contract:edit payload missing contents even from a trusted sender", async () => {
    await expect(dispatch(TRUSTED_EVENT, "contract:edit", { path: "a.json" })).rejects.toThrow(
      "contract:edit: invalid arguments",
    );
  });

  it.each([
    ["contract:edit", { path: "a.json", contents: "{}" }],
    ["contract:probe", { probe: "battery" }],
    ["robot:command", { commandName: "__hostile_unknown_command__", params: { token: "guessed" } }],
  ])("refuses the unimplemented %s command instead of claiming it was accepted", async (command, args) => {
    await expect(dispatch(TRUSTED_EVENT, command, args)).rejects.toThrow(`${command}: not supported`);
    expect(callSidecarMock).not.toHaveBeenCalled();
  });

  it("rejects a robot:command payload with no commandName", async () => {
    await expect(dispatch(TRUSTED_EVENT, "robot:command", { params: {} })).rejects.toThrow(
      "robot:command: invalid arguments",
    );
  });
});

describe("dispatch: file:new-robot starter check", () => {
  const sentCommands = () => callSidecarMock.mock.calls.map(([, init]) => JSON.parse(init.body).command);

  beforeEach(() => {
    pickNewRobotLocationMock.mockReset().mockResolvedValue("/tmp/out");
    callSidecarMock.mockImplementation((_path: string, init: { body: string }) => {
      const { command } = JSON.parse(init.body);
      const payload =
        command === "starters"
          ? { starters: [{ name: "drone", title: "Drone", based_on: "..." }] }
          : command === "start"
            ? { path: "/tmp/out/lockwire.yaml", revision: "r", written: true }
            : null;
      return Promise.resolve({ json: () => Promise.resolve(runReply(payload)) });
    });
  });

  it.each(["../etc", "nope"])("refuses starter %j without calling start", async (starter) => {
    await expect(dispatch(TRUSTED_EVENT, "file:new-robot", { starter })).rejects.toThrow("no starter named");
    expect(sentCommands()).not.toContain("start");
  });

  it("opens a listed starter from the app's data folder with no Save dialog; a copy asks where", async () => {
    expect(await dispatch(TRUSTED_EVENT, "file:new-robot", { starter: "drone" })).toMatchObject({ example: "/tmp/out" });
    expect(pickNewRobotLocationMock).not.toHaveBeenCalled();
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", expect.objectContaining({
      body: JSON.stringify({ command: "start", args: { example: "drone", out: join("/userdata", "examples", "drone", "lockwire.yaml") } }),
    }));
    expect(await dispatch(TRUSTED_EVENT, "file:new-robot", { starter: "drone", copy: true })).not.toHaveProperty("example");
    expect(callSidecarMock).toHaveBeenCalledWith("/v1/run", expect.objectContaining({
      body: JSON.stringify({ command: "start", args: { example: "drone", out: "/tmp/out" } }),
    }));
  });
});

describe("registerIpc wires the one channel through ipcMain.handle", () => {
  it("registers RUN_CHANNEL and nothing else", () => {
    registerIpc();
    expect(Array.from(handlers.keys())).toEqual([RUN_CHANNEL]);
  });

  it("the registered handler is dispatch itself, exercised end to end", async () => {
    registerIpc();
    const handle = handlers.get(RUN_CHANNEL)!;
    getSidecarStateMock.mockReturnValue({ phase: "ready", port: 4321 });
    await expect(handle(TRUSTED_EVENT, "sidecar:state", undefined)).resolves.toEqual({
      phase: "ready",
      port: 4321,
    });
    await expect(handle(TRUSTED_EVENT, "constructor", {})).rejects.toThrow(/permission denied/);
  });
});
