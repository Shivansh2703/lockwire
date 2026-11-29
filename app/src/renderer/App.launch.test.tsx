// At launch the app reopens the last robot, once, through the same open as a tap on the start card's recent entry.
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { DECLARE_FORM, PAGE, mockMatchMedia, picked } from "./App.testkit";
import { X500_CHECK_PAYLOAD } from "./checkFace.fixture";
import { readRecents, takeLast } from "./recents";
import { setSelectedPartId } from "./scene/selectionStore";

vi.mock("./scene/Canvas", () => ({
  Canvas: ({ children }: { children?: React.ReactNode }) => <div data-testid="scene-canvas">{children}</div>,
  useScene: () => ({ meshes: [] }),
}));

const LAST = "lockwire.lastRobot";
const ROBOT = "/r/arm/lockwire.yaml";
let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  mockMatchMedia();
  setSelectedPartId(null);
  localStorage.clear(); // the last robot is kept in localStorage: nothing a test stores reaches the next test
  container = document.createElement("div");
  document.body.appendChild(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  localStorage.clear();
  Reflect.deleteProperty(window, "lockwire");
});

const opened = (path = ROBOT) => ({ opened: true, path, payload: X500_CHECK_PAYLOAD, checkPayload: X500_CHECK_PAYLOAD });
const word = () => container.querySelector(".check-verdict-word")?.textContent;
const button = (t: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === t);
const errorShown = () => container.querySelector(".open-face-error") ?? container.querySelector("[role='alert']");
const remember = (path = ROBOT) => { localStorage.setItem(LAST, path); localStorage.setItem("lockwire.recent", JSON.stringify([{ path, name: "Arm" }])); };

async function launch(api: object = {}) {
  const lockwire = {
    openLockfile: vi.fn().mockResolvedValue(opened()), getContractPage: vi.fn().mockResolvedValue({ ...PAGE, revision: "a".repeat(64) }),
    getDeclareForm: vi.fn().mockResolvedValue(DECLARE_FORM), getHistory: vi.fn().mockResolvedValue([]), checkPlan: vi.fn().mockResolvedValue(null),
    startFromUrdf: vi.fn().mockResolvedValue(picked(opened())), setShownRobot: vi.fn().mockResolvedValue(null), ...api,
  };
  Object.assign(window, { lockwire });
  root = createRoot(container);
  await act(async () => root.render(<App />));
  return lockwire;
}

describe("launch with a last robot", () => {
  it("opens it with no tap, by the same open a Recent tap uses, and shows its verdict", async () => {
    remember();
    const t = await launch();
    expect(t.openLockfile.mock.calls).toEqual([[{ contract: ROBOT }]]);
    expect(word()).toBe("NO-GO");
    expect(t.setShownRobot.mock.calls.at(-1)).toEqual([ROBOT]);
    expect(localStorage.getItem(LAST)).toBe(ROBOT); // shown again: the next launch reopens it too
  });

  it("with no last robot the start card shows and nothing is opened", async () => {
    const t = await launch();
    expect(t.openLockfile).not.toHaveBeenCalled();
    expect(button("Open robot")).toBeDefined();
    expect(word()).toBeUndefined();
    expect(localStorage.getItem(LAST)).toBeNull();
  });

  it("a robot opened by hand is the one the next launch reopens; one that was refused is not", async () => {
    await launch({ startFromUrdf: vi.fn().mockResolvedValue(picked(opened("/b/lockwire.yaml"))) });
    await act(async () => button("Open robot")!.click());
    expect(localStorage.getItem(LAST)).toBe("/b/lockwire.yaml");
    act(() => root.unmount());
    localStorage.clear();
    await launch({ startFromUrdf: vi.fn().mockResolvedValue(picked({ opened: true, path: "/c/lockwire.yaml", error: "the model file robot.urdf is missing, so there is no verdict" })) });
    await act(async () => button("Open robot")!.click());
    expect(localStorage.getItem(LAST)).toBeNull();
  });

  it("Close robot clears it: the next launch shows the start card", async () => {
    remember();
    let close: () => void = () => undefined;
    await launch({ onCloseRobot: (cb: () => void) => { close = cb; return () => undefined; } });
    expect(word()).toBe("NO-GO");
    await act(async () => close());
    expect(localStorage.getItem(LAST)).toBeNull();
    expect(readRecents().map((r) => r.path)).toEqual([ROBOT]); // still on the start card's Recent list
    act(() => root.unmount());
    const t = await launch();
    expect(t.openLockfile).not.toHaveBeenCalled();
    expect(word()).toBeUndefined();
  });

  it.each(["lockfile", "contract"])("a robot that is gone (engine says %s) leaves the start card and its own note, once", async (w) => {
    remember();
    const t = await launch({ openLockfile: vi.fn().mockResolvedValue({ opened: true, path: ROBOT, error: `no ${w} at ${ROBOT} — run \`lockwire start <urdf>\` first` }) });
    expect(container.querySelector(".start-note")?.textContent).toBe("Arm is no longer there, so it was removed from Recent.");
    expect(errorShown()).toBeNull();
    expect(button("Retry opening")).toBeUndefined();
    expect(readRecents()).toEqual([]);
    expect(t.openLockfile).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem(LAST)).toBeNull();
  });

  it("when the open throws, the plain start card shows with no error, no loop, and the next launch does not try again", async () => {
    remember();
    const t = await launch({ openLockfile: vi.fn().mockRejectedValue(new Error("the engine stopped")) });
    expect(t.openLockfile).toHaveBeenCalledTimes(1);
    expect(word()).toBeUndefined();
    expect(button("Open robot")).toBeDefined();
    expect(errorShown()).toBeNull();
    expect(container.textContent).not.toContain("the engine stopped");
    expect(button("Retry opening")).toBeUndefined();
    expect(t.setShownRobot.mock.calls.at(-1)).toEqual([null]);
    expect(takeLast()).toBeNull();
    expect(container.querySelector(".open-face-recents")).not.toBeNull();
  });

  describe("the engine refuses the last robot at launch", () => {
    const REFUSAL = "the model file robot.urdf is missing, so there is no verdict; put it back, or re-lock from the model you have with lockwire start <your model> --force";
    const refusal = { opened: true, path: ROBOT, error: REFUSAL };

    it("shows what a tap on its Recent entry shows: the reason, Retry and a way to open another robot", async () => {
      remember();
      const launched = await launch({ openLockfile: vi.fn().mockResolvedValue(refusal) });
      const text = () => [errorShown()?.textContent, button("Retry opening") !== undefined, button("Open robot") !== undefined];
      const atLaunch = text();
      act(() => root.unmount());
      localStorage.clear();
      localStorage.setItem("lockwire.recent", JSON.stringify([{ path: ROBOT, name: "Arm" }]));
      await launch({ openLockfile: vi.fn().mockResolvedValue(refusal) }); // the same refusal reached by a tap
      await act(async () => container.querySelector<HTMLButtonElement>(".open-face-recents button")!.click());
      expect(atLaunch[0]).toContain("robot.urdf is missing");
      expect(text()).toEqual(atLaunch);
      expect(atLaunch.slice(1)).toEqual([true, true]);
      expect(launched.openLockfile).toHaveBeenCalledTimes(1);
    });

    it("Retry after the cause is fixed shows the verdict, and the robot is then the one the next launch reopens", async () => {
      remember();
      const openLockfile = vi.fn().mockResolvedValueOnce(refusal).mockResolvedValue(opened());
      await launch({ openLockfile });
      await act(async () => button("Retry opening")!.click());
      expect(word()).toBe("NO-GO");
      expect(errorShown()).toBeNull();
      expect(localStorage.getItem(LAST)).toBe(ROBOT);
    });

    it("opening another robot from there works", async () => {
      remember();
      const t = await launch({ openLockfile: vi.fn().mockResolvedValue(refusal), startFromUrdf: vi.fn().mockResolvedValue(picked(opened("/b/lockwire.yaml"))) });
      await act(async () => button("Open robot")!.click());
      expect(word()).toBe("NO-GO");
      expect(errorShown()).toBeNull();
      expect(t.setShownRobot.mock.calls.at(-1)).toEqual(["/b/lockwire.yaml"]);
    });

    it("main is told no robot is shown (Undo and Redo stay off, as after a tap on a refused Recent entry); the next launch lands on the start card", async () => {
      remember();
      const t = await launch({ openLockfile: vi.fn().mockResolvedValue(refusal) });
      expect(t.setShownRobot.mock.calls.at(-1)).toEqual([null]);
      expect(localStorage.getItem(LAST)).toBeNull(); // quit here: nothing is tried again
      act(() => root.unmount());
      const next = await launch();
      expect(next.openLockfile).not.toHaveBeenCalled();
      expect(errorShown()).toBeNull();
      expect(button("Open robot")).toBeDefined();
      expect(container.querySelector(".open-face-recents")).not.toBeNull();
    });
  });

  it("waits for the engine: not while it starts, once when it is ready, never when it failed", async () => {
    remember();
    let push: (s: { phase: string }) => void = () => undefined;
    const bridge = (phase: string) => ({ getSidecarState: vi.fn().mockResolvedValue({ phase }), onSidecarState: (cb: typeof push) => { push = cb; return () => undefined; } });
    const t = await launch(bridge("starting"));
    expect(t.openLockfile).not.toHaveBeenCalled();
    expect(localStorage.getItem(LAST)).toBe(ROBOT); // untouched: nothing was tried
    await act(async () => push({ phase: "ready" }));
    expect(t.openLockfile).toHaveBeenCalledTimes(1);
    await act(async () => push({ phase: "ready" }));
    expect(t.openLockfile).toHaveBeenCalledTimes(1);
    act(() => root.unmount());
    const failed = await launch(bridge("error"));
    expect(failed.openLockfile).not.toHaveBeenCalled();
  });
});
