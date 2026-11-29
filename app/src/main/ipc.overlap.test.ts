import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, join } from "node:path";

import type { IpcMainInvokeEvent } from "electron";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { CheckPayload } from "../shared/api.gen";

// Two opens close together, the first one's check reply arriving last. The window keeps the newest open and
// drops the older reply, so main must end up following the robot the window shows.
vi.mock("electron", () => ({
  app: { isPackaged: false, getPath: () => "/userdata" },
  dialog: { showOpenDialog: vi.fn(), showMessageBox: vi.fn() },
  ipcMain: { handle: vi.fn() },
}));
vi.mock("./proRegistry", () => ({ proMain: null }));
vi.mock("./dialogs", () => ({ pickRobot: vi.fn(), pickNewRobotLocation: vi.fn() }));
const callSidecarMock = vi.fn();
vi.mock("./sidecar", () => ({
  callSidecar: (...args: unknown[]) => callSidecarMock(...args),
  getSidecarState: vi.fn(),
  startSidecar: vi.fn(),
  onSidecarState: vi.fn(),
}));
const watched: string[] = [];
vi.mock("./watch", () => ({
  watchContractMtime: (path: string) => { watched.push(path); return { stop: () => undefined }; },
}));
vi.mock("./menuState", async (orig) => { const m = await orig<typeof import("./menuState")>(); return { ...m, noteOpened: vi.fn(m.noteOpened) }; });

import { dispatch, openRecentFromMenu, openRobotFromMenu, stepFromMenu } from "./ipc";
import { pickRobot } from "./dialogs";
import { closeRobot, currentRobot, noteOpened, shownRefusalOnly } from "./menuState";
import { followOpenRobot } from "./outsideEdit";

const EVENT = { senderFrame: { url: "http://localhost:5173/" } } as IpcMainInvokeEvent;
const HUMANOID = "/tmp/humanoid/lockwire.yaml";
const DRONE = "/tmp/drone/lockwire.yaml";

function check(robot: string): CheckPayload {
  return {
    format_version: "1", schema_version: "1", cli_line: "lockwire check", robot, verdict: "GO", exit_code: 0,
    counts: { violation: 0, warning: 0, not_scored: 0 }, scored: 0, headline: "ok", findings: [],
    artifact_type: "lockwire-check-report",
    forces: { gravity: { value: null, unit: "m/s^2", kind: "derived" }, mass_total: { value: null, unit: "kg", kind: "derived" }, cg: { value: null, unit: "m", kind: "derived" }, masses: [], mounts: [], mount_shapes: [], not_scored: [] },
  } as CheckPayload;
}
const reply = (payload: unknown) => ({ json: async () => ({ version: "0", cli_line: "x", exit_code: 0, verdict: (payload as { verdict?: string } | null)?.verdict ?? null, payload, refusal: null }) });

beforeEach(() => { process.env.ELECTRON_RENDERER_URL = "http://localhost:5173/"; callSidecarMock.mockReset(); watched.length = 0; vi.mocked(noteOpened).mockClear(); });

describe("two opens, the first one's reply last", () => {
  it("main follows the robot the window shows: current robot, watcher, recent list and Undo", async () => {
    followOpenRobot({ push: () => undefined, modelOf: () => undefined });
    let humanoid!: (v: unknown) => void;
    let drone!: (v: unknown) => void;
    callSidecarMock.mockReturnValueOnce(new Promise((r) => { humanoid = r; })).mockReturnValueOnce(new Promise((r) => { drone = r; }));
    const first = dispatch(EVENT, "file:open", { contract: HUMANOID });
    const second = dispatch(EVENT, "file:open", { contract: DRONE });
    drone(reply(check("Drone")));
    await second;
    callSidecarMock.mockRejectedValueOnce(new Error("page not needed")); // the window's page read for the robot it kept
    await dispatch(EVENT, "contract:page", { contract: DRONE }).catch(() => undefined);
    humanoid(reply(check("Humanoid"))); // the older reply lands last; the window drops it and reads no page for it
    await first;

    expect(currentRobot()).toBe(DRONE);
    expect(watched.at(-1)).toBe(DRONE);
    expect(vi.mocked(noteOpened).mock.calls.map((c) => c[0]).at(-1)).toBe(DRONE); // the last robot recorded is the top of Recent
    callSidecarMock.mockResolvedValueOnce(reply({ undone: true }));
    await stepFromMenu({ isDestroyed: () => false, webContents: { send: vi.fn() } } as never, "undo-edit");
    expect(JSON.parse(callSidecarMock.mock.calls.at(-1)?.[1].body).args.contract).toBe(DRONE);
  });
});

// The same overlap through the doors whose engine `start` runs before the check: the order they reach the check is the
// order their starts finish, not the order the person began them. Each test holds the FIRST action's step back.
const lockOf = (name: string) => `/tmp/${name}/lockwire.yaml`;
function engine(held: { start?: string; check?: string }) {
  const release: Record<string, () => void> = {};
  const hold = (key: string) => new Promise<void>((r) => { release[key] = r; });
  const gates = { start: held.start ? hold(held.start) : undefined, check: held.check ? hold(held.check) : undefined };
  callSidecarMock.mockImplementation(async (_path: string, init: { body: string }) => {
    const { command, args } = JSON.parse(init.body);
    if (command === "starters") return reply({ starters: ["humanoid", "drone"].map((name) => ({ name, title: name, based_on: "x" })) });
    if (command === "start") {
      const name = (args.example ?? basename(dirname(args.urdf))) as string;
      if (name === held.start) await gates.start;
      return reply({ path: lockOf(name), revision: "r", written: true });
    }
    if (command === "check") {
      const name = basename(dirname(args.contract));
      if (name === held.check) await gates.check;
      return reply(check(name));
    }
    return reply({ undone: true });
  });
  return release;
}

async function expectDroneHeld() {
  expect(currentRobot()).toBe(lockOf("drone"));
  expect(watched.at(-1)).toBe(lockOf("drone"));
  expect(vi.mocked(noteOpened).mock.calls.map((c) => c[0]).at(-1)).toBe(lockOf("drone"));
  await stepFromMenu({ isDestroyed: () => false, webContents: { send: vi.fn() } } as never, "undo-edit");
  expect(JSON.parse(callSidecarMock.mock.calls.at(-1)?.[1].body).args.contract).toBe(lockOf("drone"));
}

describe("overlapping opens whose engine start finishes in the other order", () => {
  beforeEach(() => { followOpenRobot({ push: () => undefined, modelOf: () => undefined }); closeRobot(); watched.length = 0; });

  it("two examples: the first one's start finishes last", async () => {
    const release = engine({ start: "humanoid" });
    const first = dispatch(EVENT, "file:new-robot", { starter: "humanoid" });
    const second = dispatch(EVENT, "file:new-robot", { starter: "drone" });
    await second;
    release.humanoid?.();
    await first;
    await expectDroneHeld();
  });

  it("two model files: the first one's start finishes last", async () => {
    const release = engine({ start: "humanoid" });
    vi.mocked(pickRobot).mockResolvedValueOnce("/tmp/humanoid/robot.urdf").mockResolvedValueOnce("/tmp/drone/robot.urdf");
    const first = dispatch(EVENT, "file:start-urdf", undefined);
    const second = dispatch(EVENT, "file:start-urdf", undefined);
    await second;
    release.humanoid?.();
    await first;
    await expectDroneHeld();
  });

  it("an example begins first and is slow, a file:open begins second and finishes first", async () => {
    const release = engine({ start: "humanoid" });
    const first = dispatch(EVENT, "file:new-robot", { starter: "humanoid" });
    await dispatch(EVENT, "file:open", { contract: lockOf("drone") });
    release.humanoid?.();
    await first;
    await expectDroneHeld();
  });

  it("a file:open begins first and is slow, an example begins second and finishes first", async () => {
    const release = engine({ check: "humanoid" });
    const first = dispatch(EVENT, "file:open", { contract: lockOf("humanoid") });
    await dispatch(EVENT, "file:new-robot", { starter: "drone" });
    release.humanoid?.();
    await first;
    await expectDroneHeld();
  });

  it("a refused newer open keeps the older reply from becoming the open robot", async () => {
    const release = engine({ check: "humanoid" });
    const first = dispatch(EVENT, "file:open", { contract: lockOf("humanoid") });
    await expect(dispatch(EVENT, "file:new-robot", { starter: "nope" })).rejects.toThrow("no starter named");
    release.humanoid?.();
    await first;
    expect(vi.mocked(noteOpened)).not.toHaveBeenCalled();
  });
});

// The window orders a menu open by when its result arrives, and every other open (a drop too) by when it began. When a
// window open and a menu result cross on the way, only the window knows its order: it says which robot it shows after
// every open ends, and main takes that as the open robot.
describe("menu opens, drops and window opens in every order", () => {
  const win = { isDestroyed: () => false, webContents: { send: vi.fn() } } as never;
  const recorded = () => vi.mocked(noteOpened).mock.calls.map((c) => c[0]);
  const shows = (contract: string | null) => dispatch(EVENT, "contract:shown", { contract });
  const pageRead = (contract: string) => dispatch(EVENT, "contract:page", { contract }).catch(() => undefined);
  async function expectHeld(name: string) {
    expect(currentRobot()).toBe(lockOf(name));
    expect(watched.at(-1)).toBe(lockOf(name));
    await stepFromMenu(win, "undo-edit");
    expect(JSON.parse(callSidecarMock.mock.calls.at(-1)?.[1].body).args.contract).toBe(lockOf(name));
  }
  beforeEach(() => { followOpenRobot({ push: () => undefined, modelOf: () => undefined }); closeRobot(); watched.length = 0; vi.mocked(noteOpened).mockClear(); });

  it("menu then window, the menu result first: an Open Recent result shown, then an example begun before it lands last", async () => {
    const release = engine({ check: "humanoid", start: "drone" });
    const menu = openRecentFromMenu(win, lockOf("humanoid"));
    const example = dispatch(EVENT, "file:new-robot", { starter: "drone" });
    release.humanoid?.();
    await menu; // the window counts the menu open when its result arrives: newer than the example, which it drops
    await pageRead(lockOf("humanoid"));
    release.drone?.();
    await example;
    expect(recorded()).toEqual([lockOf("humanoid")]);
    await shows(lockOf("humanoid"));
    await expectHeld("humanoid");
  });

  it("menu then window, the window open first: the menu result arrives last and is shown", async () => {
    const release = engine({ check: "humanoid" });
    const menu = openRecentFromMenu(win, lockOf("humanoid"));
    await dispatch(EVENT, "file:new-robot", { starter: "drone" });
    release.humanoid?.();
    await menu;
    expect(recorded()).toEqual([lockOf("drone"), lockOf("humanoid")]);
    await pageRead(lockOf("humanoid"));
    await shows(lockOf("humanoid"));
    await expectHeld("humanoid");
  });

  it.each([["the menu result first", "drone"], ["the window open first", "humanoid"]])("window then menu, %s: the menu result is shown", async (_order, slow) => {
    const release = engine(slow === "drone" ? { start: "drone" } : { check: "humanoid" });
    const example = dispatch(EVENT, "file:new-robot", { starter: "drone" });
    const menu = openRecentFromMenu(win, lockOf("humanoid"));
    release[slow]?.();
    await Promise.all([example, menu]);
    expect(recorded().at(-1)).toBe(lockOf("humanoid"));
    await shows(lockOf("humanoid"));
    await expectHeld("humanoid");
  });

  it("a window open and a menu result that cross: main follows what the window says it shows", async () => {
    engine({});
    await openRecentFromMenu(win, lockOf("humanoid")); // its result is on its way to the window
    await dispatch(EVENT, "file:new-robot", { starter: "drone" }); // the window began this before the result arrived
    await shows(lockOf("humanoid")); // so the window shows the menu's robot and dropped the example
    await expectHeld("humanoid");
  });

  it.each([["the first one's result first", "drone"], ["the first one's result last", "humanoid"]])("menu then menu, %s: the result that arrives last is shown", async (_order, slow) => {
    const release = engine({ check: slow });
    const first = openRecentFromMenu(win, lockOf("humanoid"));
    const second = openRecentFromMenu(win, lockOf("drone"));
    release[slow]?.();
    await Promise.all([first, second]);
    expect(recorded().at(-1)).toBe(lockOf(slow));
    await shows(lockOf(slow));
    await expectHeld(slow);
  });

  it.each([
    ["drop then window, the drop last", "drop", "humanoid"], ["drop then window, the window open last", "drop", "drone"],
    ["window then drop, the drop last", "window", "humanoid"], ["window then drop, the window open last", "window", "drone"],
  ])("%s: the open begun last is shown", async (_name, firstDoor, slow) => {
    const dir = mkdtempSync(join(tmpdir(), "lw-drop-"));
    const lock = join(dir, "humanoid", "lockwire.yaml");
    mkdirSync(dirname(lock));
    writeFileSync(lock, "robot: {}\n");
    const release = engine(slow === "drone" ? { start: "drone" } : { check: "humanoid" });
    const drop = () => dispatch(EVENT, "file:open-dropped", { path: lock });
    const example = () => dispatch(EVENT, "file:new-robot", { starter: "drone" });
    const [a, b] = firstDoor === "drop" ? [drop(), example()] : [example(), drop()];
    release[slow]?.();
    await Promise.all([a, b]);
    const shown = firstDoor === "drop" ? lockOf("drone") : lock;
    expect(recorded()).toEqual([shown]);
    await shows(shown);
    expect(currentRobot()).toBe(shown);
    expect(watched.at(-1)).toBe(shown);
    rmSync(dir, { recursive: true, force: true });
  });

  it("an open that reaches main after File > Close robot, begun before the window closed, leaves no robot open", async () => {
    engine({});
    await dispatch(EVENT, "file:open", { contract: lockOf("drone") }); // main closed first; the window had already sent this
    await shows(null); // the window closed and dropped the open
    expect(currentRobot()).toBeNull();
  });

  it("an example loading while File > Open Robot's chooser is cancelled: the example is shown, open and on the recent list", async () => {
    const release = engine({ start: "drone" });
    vi.mocked(pickRobot).mockResolvedValueOnce(null);
    const example = dispatch(EVENT, "file:new-robot", { starter: "drone" });
    await openRobotFromMenu(win);
    release.drone?.();
    await example;
    expect(recorded()).toEqual([lockOf("drone")]);
    await expectHeld("drone");
  });
});

// Undo and Redo act on the robot the window shows, and only while a verdict shows: a window that reports only a refusal
// leaves main holding the robot (Retry and the watcher need it) but sends the engine no undo.
describe("the window shows only a refusal", () => {
  const win = { isDestroyed: () => false, webContents: { send: vi.fn() } } as never;
  const undoSent = () => callSidecarMock.mock.calls.some((c) => JSON.parse(c[1].body).command === "undo-edit");
  beforeEach(() => { followOpenRobot({ push: () => undefined, modelOf: () => undefined }); closeRobot(); });

  it("main keeps the robot, sends no Undo while only a refusal shows, and sends it again once a verdict shows", async () => {
    await dispatch(EVENT, "contract:shown", { contract: HUMANOID, refusedOnly: true });
    expect([currentRobot(), shownRefusalOnly()]).toEqual([HUMANOID, true]);
    await stepFromMenu(win, "undo-edit");
    expect(undoSent()).toBe(false);
    callSidecarMock.mockResolvedValue(reply({ undone: true }));
    await dispatch(EVENT, "contract:shown", { contract: HUMANOID });
    expect(shownRefusalOnly()).toBe(false);
    await stepFromMenu(win, "undo-edit");
    expect(JSON.parse(callSidecarMock.mock.calls.at(-1)?.[1].body)).toEqual({ command: "undo-edit", args: { contract: HUMANOID } });
  });

  it("a window reload starts blank: Undo and Redo are off until the reopen reports, then on, and a re-check keeps them on", async () => {
    const { forgetShownOnLoad } = await import("./menuState");
    let navigated: (d: { isMainFrame: boolean; isSameDocument: boolean }) => void = () => undefined;
    forgetShownOnLoad({ on: (_e, cb) => { navigated = cb; } });
    callSidecarMock.mockResolvedValue(reply({ undone: true }));
    await dispatch(EVENT, "contract:shown", { contract: HUMANOID });
    navigated({ isMainFrame: false, isSameDocument: false }); // a subframe or in-page navigation is not a reload
    navigated({ isMainFrame: true, isSameDocument: true });
    expect(currentRobot()).toBe(HUMANOID);
    navigated({ isMainFrame: true, isSameDocument: false }); // the reload: the window is blank
    expect(currentRobot()).toBeNull();
    callSidecarMock.mockClear();
    await stepFromMenu(win, "undo-edit");
    await stepFromMenu(win, "redo-edit");
    expect(callSidecarMock).not.toHaveBeenCalled();
    await dispatch(EVENT, "contract:shown", { contract: HUMANOID }); // the launch-style reopen reports after the navigation
    await stepFromMenu(win, "undo-edit");
    expect(JSON.parse(callSidecarMock.mock.calls.at(-1)?.[1].body)).toEqual({ command: "undo-edit", args: { contract: HUMANOID } });
    await dispatch(EVENT, "contract:shown", { contract: HUMANOID }); // a re-check of the shown robot
    await stepFromMenu(win, "redo-edit");
    expect(JSON.parse(callSidecarMock.mock.calls.at(-1)?.[1].body)).toEqual({ command: "redo-edit", args: { contract: HUMANOID } });
  });
  it("another robot, or none, never inherits the refusal", async () => {
    await dispatch(EVENT, "contract:shown", { contract: HUMANOID, refusedOnly: true });
    await dispatch(EVENT, "contract:shown", { contract: DRONE });
    expect([currentRobot(), shownRefusalOnly()]).toEqual([DRONE, false]);
    await dispatch(EVENT, "contract:shown", { contract: DRONE, refusedOnly: true });
    await dispatch(EVENT, "contract:shown", { contract: null, refusedOnly: true });
    expect([currentRobot(), shownRefusalOnly()]).toEqual([null, false]);
  });

  it("refuses a flag that is not a boolean", async () => {
    await expect(dispatch(EVENT, "contract:shown", { contract: HUMANOID, refusedOnly: "yes" })).rejects.toThrow("contract:shown");
  });
});
