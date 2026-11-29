// An edit that lands during a Re-check of the same robot never leaves the old revision's verdict shown as current.
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { DECLARE_FORM, PAGE, deferred, goMode, mockMatchMedia, picked } from "./App.testkit";
import { X500_CHECK_PAYLOAD } from "./checkFace.fixture";
import type { CheckFacePayload } from "./checkFacePayload";
import { setSelectedPartId } from "./scene/selectionStore";

vi.mock("./scene/Canvas", () => ({
  Canvas: ({ children }: { children?: React.ReactNode }) => <div data-testid="scene-canvas">{children}</div>,
  useScene: () => ({ meshes: [] }),
}));

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  mockMatchMedia();
  setSelectedPartId(null);
  localStorage.clear(); // the last robot is kept for the next launch: a test's robot must not be reopened by the next test's mount
  container = document.createElement("div");
  document.body.appendChild(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  Reflect.deleteProperty(window, "lockwire");
});

const verdict = (v: "GO" | "NO-GO"): CheckFacePayload => ({ ...X500_CHECK_PAYLOAD, verdict: v, robot: "Robot A" });
const doc = (revision: string, v: "GO" | "NO-GO") => ({ opened: true, path: "/a.yaml", payload: verdict(v), checkPayload: { ...verdict(v), scene: null, revision } });
const word = () => container.querySelector(".check-verdict-word")?.textContent;
const button = (t: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === t);

/** The file's revision moves on every write; the page always reads the file as it is now. */
function mount(openLockfile: ReturnType<typeof vi.fn>, start = "r0", extra: object = {}) {
  const file = { rev: start };
  const writeContract = vi.fn(async () => { file.rev = `${file.rev}+`; return { payload: { written: true, revision: file.rev } }; });
  const getContractPage = vi.fn(() => Promise.resolve({ ...PAGE, revision: file.rev }));
  Object.assign(window, { lockwire: {
    getDeclareForm: vi.fn().mockResolvedValue(DECLARE_FORM), getHistory: vi.fn().mockResolvedValue([]), checkPlan: vi.fn().mockResolvedValue(null),
    startFromUrdf: () => Promise.resolve(picked(doc(start, "GO"))), getContractPage, openLockfile, writeContract, ...extra,
  } });
  root = createRoot(container);
  act(() => root.render(<App />));
  return file;
}
const declare = async () => { goMode(container, "Declare"); await act(async () => container.querySelector<HTMLButtonElement>(".declare-face button")!.click()); };

describe("an edit during Re-check of the same robot", () => {
  it("two edits during one Re-check: the old revision's verdict is never shown, and it re-checks once", async () => {
    const first = deferred<unknown>();
    const openLockfile = vi.fn().mockReturnValueOnce(first.promise).mockImplementation(() => Promise.resolve(doc(file.rev, "GO")));
    const file = mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    expect(word()).toBe("GO");
    await act(async () => button("Re-check")!.click()); // the check reads r0
    await declare(); await declare(); // the file is now r0++, each edit's own reload skipped while the check runs
    await act(async () => first.resolve(doc("r0", "NO-GO")));
    expect(openLockfile).toHaveBeenCalledTimes(2); // was the bug: one call, r0's verdict shown as current
    goMode(container, "Check");
    expect(word()).toBe("GO");
    expect(container.textContent).not.toContain("changed while it was being checked");
  });

  it("one edit during one Re-check: the old revision's verdict is never shown, and it re-checks once", async () => {
    const first = deferred<unknown>();
    const openLockfile = vi.fn().mockReturnValueOnce(first.promise).mockImplementation(() => Promise.resolve(doc(file.rev, "GO")));
    const file = mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    await act(async () => button("Re-check")!.click()); // the check reads r0
    await declare(); // the file is now r0+
    await act(async () => first.resolve(doc("r0", "NO-GO")));
    expect(openLockfile).toHaveBeenCalledTimes(2);
    goMode(container, "Check");
    expect(word()).toBe("GO");
  });

  it("switching to robot B during the automatic re-run shows B, never the re-run's result for A", async () => {
    const first = deferred<unknown>(), rerun = deferred<unknown>();
    const openLockfile = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(rerun.promise);
    let menu: (reply: unknown) => void = () => undefined;
    const file = mount(openLockfile, "r0", { onOpenedFromMenu: (cb: typeof menu) => { menu = cb; return () => undefined; } });
    await act(async () => button("Open robot")!.click());
    await act(async () => button("Re-check")!.click());
    await declare();
    await act(async () => first.resolve(doc("r0", "NO-GO"))); // the re-run for A starts
    expect(openLockfile).toHaveBeenCalledTimes(2);
    await act(async () => menu({ result: picked({ ...doc(file.rev, "GO"), path: "/b.yaml" }) }));
    await act(async () => rerun.resolve(doc(file.rev, "NO-GO")));
    goMode(container, "Check");
    expect(word()).toBe("GO");
  });

  it("no edit during Re-check: exactly one check, no extra run", async () => {
    const openLockfile = vi.fn(() => Promise.resolve(doc("r0", "NO-GO")));
    mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    await act(async () => button("Re-check")!.click());
    expect(openLockfile).toHaveBeenCalledTimes(1);
    expect(word()).toBe("NO-GO");
  });

  it("a file still changing during the re-run is re-checked only once more, then marked with one tap to refresh", async () => {
    const openLockfile = vi.fn().mockResolvedValueOnce(doc("r0", "NO-GO"))
      .mockImplementation(() => { file.rev = `${file.rev}+`; return openLockfile.mock.calls.length > 4 ? new Promise(() => undefined) : Promise.resolve(doc("r1", "NO-GO")); }); // still changing on every read; a loop stalls at 5
    const file = mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    file.rev = "r1"; // written by another tool after the Re-check read the file
    await act(async () => button("Re-check")!.click());
    expect(openLockfile).toHaveBeenCalledTimes(2); // never a loop
    expect(container.textContent).toContain("The robot changed while it was being checked. Press Re-check for the current result.");
  });
});

const MODEL_GONE = "the model file robot.urdf is missing, so there is no verdict; put it back, or re-lock from the model you have with lockwire start <your model> --force";
const refused = (error: string) => ({ opened: true, path: "/a.yaml", error });

describe("a refused or failed re-check of the robot on screen", () => {
  it("shows the refusal and no verdict, then the verdict returns when the file is back", async () => {
    const openLockfile = vi.fn().mockResolvedValueOnce(refused(MODEL_GONE)).mockResolvedValueOnce(doc("r0", "GO"));
    mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    expect(word()).toBe("GO");
    await act(async () => button("Re-check")!.click());
    expect(word()).toBeUndefined();
    expect(container.textContent).not.toContain("GO");
    expect(container.textContent).toContain(MODEL_GONE);
    await act(async () => button("Retry opening")!.click());
    expect(word()).toBe("GO");
    expect(container.textContent).not.toContain(MODEL_GONE);
  });

  it("does the same when the re-check throws", async () => {
    const openLockfile = vi.fn().mockRejectedValueOnce(new Error("the engine stopped")).mockResolvedValueOnce(doc("r0", "GO"));
    mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    await act(async () => button("Re-check")!.click());
    expect(word()).toBeUndefined();
    expect(container.textContent).toContain("the engine stopped");
    await act(async () => button("Retry opening")!.click());
    expect(word()).toBe("GO");
  });

  // The rule main's menu follows: Undo and Redo are on while a verdict shows and off while only a refusal shows. The
  // window says which each time an open ends, whatever began it; the path is named either way, `true` marks refusal-only.
  describe("what the window tells main, so Undo and Redo follow the screen", () => {
    function bridge(openLockfile: ReturnType<typeof vi.fn>) {
      const shown = vi.fn().mockResolvedValue(null);
      let menu: (reply: unknown) => void = () => undefined;
      let close: () => void = () => undefined;
      mount(openLockfile, "r0", { setShownRobot: shown, onOpenedFromMenu: (cb: typeof menu) => { menu = cb; return () => undefined; }, onCloseRobot: (cb: typeof close) => { close = cb; return () => undefined; } });
      return { shown, menu: (r: unknown) => menu(r), close: () => close(), last: () => shown.mock.calls.at(-1) };
    }

    it.each([["a refused re-check", () => refused(MODEL_GONE)], ["a re-check that throws", () => Promise.reject(new Error("the engine stopped"))]])("%s: refusal only, then the verdict back after Retry", async (_name, bad) => {
      const t = bridge(vi.fn().mockImplementationOnce(() => Promise.resolve(bad())).mockResolvedValueOnce(doc("r0", "GO")));
      await act(async () => button("Open robot")!.click());
      expect(t.last()).toEqual(["/a.yaml"]);
      await act(async () => button("Re-check")!.click());
      expect(t.last()).toEqual(["/a.yaml", true]);
      await act(async () => button("Retry opening")!.click());
      expect(t.last()).toEqual(["/a.yaml"]);
    });

    it("a refusal that arrives by a menu step (Undo, an outside edit) is the same refusal-only state", async () => {
      const t = bridge(vi.fn().mockResolvedValueOnce(refused(MODEL_GONE)));
      await act(async () => button("Open robot")!.click());
      await act(async () => t.menu({ stepped: "/a.yaml" }));
      expect(word()).toBeUndefined();
      expect(t.last()).toEqual(["/a.yaml", true]);
    });

    it("Close robot after a refusal says no robot, with no refusal flag; opening another robot says a verdict shows", async () => {
      const t = bridge(vi.fn().mockResolvedValueOnce(refused(MODEL_GONE)));
      await act(async () => button("Open robot")!.click());
      await act(async () => button("Re-check")!.click());
      expect(t.last()).toEqual(["/a.yaml", true]);
      await act(async () => t.close());
      expect(t.last()).toEqual([null]);
      await act(async () => button("Open robot")!.click());
      expect(t.last()).toEqual(["/a.yaml"]);
    });

    it("a refusal of a first open names no robot at all", async () => {
      const t = bridge(vi.fn());
      Object.assign(window.lockwire, { startFromUrdf: () => Promise.resolve(picked(refused(MODEL_GONE))) });
      await act(async () => button("Open robot")!.click());
      expect(t.last()).toEqual([null]);
    });
  });
});

describe("the verdict is marked busy while a Re-check of the robot on screen runs", () => {
  const busy = () => container.querySelector(".check-headline")?.getAttribute("aria-busy");
  const recheck = () => button("Re-check") as HTMLButtonElement | undefined;

  it("busy and Re-check off until the reply; neither after", async () => {
    const reply = deferred<unknown>();
    const openLockfile = vi.fn().mockReturnValueOnce(reply.promise);
    mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    expect(busy()).toBeNull();
    expect(recheck()!.disabled).toBe(false);
    await act(async () => recheck()!.click());
    expect(word()).toBe("GO"); // the verdict and findings stay on screen
    expect(busy()).toBe("true");
    expect(recheck()!.disabled).toBe(true);
    await act(async () => reply.resolve(doc("r0", "GO")));
    expect(busy()).toBeNull();
    expect(recheck()!.disabled).toBe(false);
  });

  // The engine's real reply: the check document carries no `cards` (checkPayloadToFace leaves them []);
  // the rows come from the page read (getContractPage), as in the running app.
  const real = (rev: string, v: "GO" | "NO-GO" = "GO") => ({ opened: true, path: "/a.yaml", payload: { ...verdict(v), cards: [] }, checkPayload: { ...verdict(v), cards: undefined, scene: null, revision: rev } });
  const pressed = () => container.querySelector(".finding-card .kit-finding[aria-pressed='true']")?.textContent;
  async function openOther(second: (cards: typeof PAGE.cards, openTitle: string) => typeof PAGE.cards) {
    const reply = deferred<unknown>();
    let reads = 0;
    mount(vi.fn().mockReturnValueOnce(reply.promise), "r0", { getContractPage: () => Promise.resolve({ ...PAGE, revision: "r0", cards: reads++ ? second(PAGE.cards, openTitle) : PAGE.cards }) });
    await act(async () => button("Open robot")!.click());
    const other = [...container.querySelectorAll<HTMLButtonElement>(".finding-card .kit-finding")].find((r) => r.textContent !== pressed())!; // not the one opened first
    await act(async () => other.click());
    expect(pressed()).toBe(other.textContent);
    openTitle = other.querySelector(".kit-finding-title")!.textContent!;
    await act(async () => button("Re-check")!.click());
    await act(async () => reply.resolve(real("r0")));
    return other.textContent;
  }
  let openTitle = "";

  it("the finding a person has open is still open after the re-check (a real-shaped reply)", async () => {
    expect(await openOther((c) => c)).toBe(pressed());
  });

  it("the findings come back in another order: the same finding is open, not the same position", async () => {
    expect(await openOther((c) => [...c].reverse())).toBe(pressed());
  });

  it("the open finding is gone after the re-check: it is not shown as open", async () => {
    const was = await openOther((c, title) => c.filter((x) => !x.title.startsWith(title)));
    expect(pressed()).not.toBe(was);
  });

  it("busy belongs to the robot being re-checked: another robot opened meanwhile is not busy, and A is again when shown", async () => {
    const reply = deferred<unknown>();
    let menu: (r: unknown) => void = () => undefined;
    const docAt = (path: string) => ({ ...doc("r0", "GO"), path, payload: { ...verdict("GO"), robot: path } });
    mount(vi.fn().mockReturnValueOnce(reply.promise), "r0", { onOpenedFromMenu: (cb: typeof menu) => { menu = cb; return () => undefined; }, getContractPage: () => Promise.resolve({ ...PAGE, revision: "r0" }) });
    await act(async () => button("Open robot")!.click());
    await act(async () => recheck()!.click());
    expect(busy()).toBe("true");
    await act(async () => menu({ result: picked(docAt("/b.yaml")) })); // robot B opened from the menu while A's re-check is pending
    expect(busy()).toBeFalsy();
    expect(recheck()!.disabled).toBe(false);
    await act(async () => menu({ result: picked(docAt("/a.yaml")) })); // back to A, whose re-check has not replied
    expect(busy()).toBe("true");
    expect(recheck()!.disabled).toBe(true);
    await act(async () => reply.resolve(doc("r0", "GO")));
    expect(busy()).toBeNull();
    expect(recheck()!.disabled).toBe(false);
  });

  it("a menu reload that arrives during the re-check changes nothing: busy ends with the button's own reply, never stuck", async () => {
    const reply = deferred<unknown>();
    const openLockfile = vi.fn().mockReturnValueOnce(reply.promise);
    let menu: (r: unknown) => void = () => undefined;
    mount(openLockfile, "r0", { onOpenedFromMenu: (cb: typeof menu) => { menu = cb; return () => undefined; } });
    await act(async () => button("Open robot")!.click());
    await act(async () => recheck()!.click());
    await act(async () => menu({ stepped: "/a.yaml" })); // an Undo or file-watcher reload while the check runs
    expect(openLockfile).toHaveBeenCalledTimes(1);
    expect(busy()).toBe("true");
    await act(async () => reply.resolve(doc("r0", "GO")));
    expect(busy()).toBeNull();
  });

  it("a refusal clears it too", async () => {
    const reply = deferred<unknown>();
    const openLockfile = vi.fn().mockReturnValueOnce(reply.promise);
    mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    await act(async () => recheck()!.click());
    expect(busy()).toBe("true");
    await act(async () => reply.resolve(refused(MODEL_GONE)));
    expect(container.textContent).toContain(MODEL_GONE);
    expect(busy()).toBeFalsy(); // the verdict is gone with the refusal, so is the mark
  });

  it("the automatic re-run after an outside edit stays busy until it shows", async () => {
    const rerun = deferred<unknown>();
    const openLockfile = vi.fn().mockReturnValueOnce(Promise.resolve(doc("r0", "NO-GO"))).mockReturnValueOnce(rerun.promise);
    const file = mount(openLockfile);
    await act(async () => button("Open robot")!.click());
    file.rev = "r1";
    await act(async () => recheck()!.click()); // reads r0, the page says r1: re-runs at once
    expect(openLockfile).toHaveBeenCalledTimes(2);
    expect(busy()).toBe("true");
    await act(async () => rerun.resolve(doc("r1", "GO")));
    expect(busy()).toBeNull();
    expect(word()).toBe("GO");
  });
});

// Main acts on the robot the window shows (menu Undo, Export, the file watcher): after every open ends, and on Close,
// the window says which robot that is, so main cannot be left on a robot whose reply the window dropped.
describe("the window tells main which robot it shows", () => {
  const at = (path: string, v: "GO" | "NO-GO" = "GO") => ({ ...doc("r0", v), path });
  const drop = () => window.dispatchEvent(Object.assign(new Event("drop", { cancelable: true }), { dataTransfer: { files: [{}] } }));
  function bridge(extra: object = {}) {
    const shown = vi.fn().mockResolvedValue(null);
    const getContractPage = vi.fn(() => Promise.resolve({ ...PAGE, revision: "r0" }));
    let menu: (reply: unknown) => void = () => undefined;
    let close: () => void = () => undefined;
    mount(vi.fn(), "r0", {
      setShownRobot: shown, getContractPage, pathForFile: () => "/d.urdf",
      onOpenedFromMenu: (cb: typeof menu) => { menu = cb; return () => undefined; },
      onCloseRobot: (cb: typeof close) => { close = cb; return () => undefined; }, ...extra,
    });
    const pages = () => (extra as { getContractPage?: typeof getContractPage }).getContractPage ?? getContractPage;
    return { shown, menu: (r: unknown) => menu(r), close: () => close(), paged: () => pages().mock.calls.map((c) => (c as unknown as [{ contract: string }])[0].contract) };
  }

  it("a menu result shown, then a window open begun before it replies: the reply is dropped and the window says it shows the menu's robot", async () => {
    const slow = deferred<unknown>();
    const t = bridge({ startFromUrdf: () => slow.promise });
    await act(async () => button("Open robot")!.click());
    await act(async () => t.menu({ result: picked(at("/m.yaml")) }));
    t.shown.mockClear();
    await act(async () => slow.resolve(picked(at("/e.yaml", "NO-GO"))));
    expect(word()).toBe("GO");
    expect(t.paged()).not.toContain("/e.yaml");
    expect(t.shown.mock.calls.at(-1)).toEqual(["/m.yaml"]);
  });

  it.each([["the drop replies last", "drop"], ["the window open replies last", "window"]])("a file dropped, then a window open, %s: the window open is shown", async (_order, last) => {
    const dropped = deferred<unknown>(), opened = deferred<unknown>();
    const t = bridge({ openDroppedPath: () => dropped.promise, startFromUrdf: () => opened.promise });
    await act(async () => drop());
    await act(async () => button("Open robot")!.click());
    const replies = [() => dropped.resolve(picked(at("/d.yaml", "NO-GO"))), () => opened.resolve(picked(at("/a.yaml")))];
    for (const reply of last === "drop" ? replies.reverse() : replies) { t.shown.mockClear(); await act(async () => reply()); }
    expect(word()).toBe("GO");
    expect(t.paged()).not.toContain("/d.yaml");
    expect(t.shown.mock.calls.at(-1)).toEqual(["/a.yaml"]);
  });

  it("File > Close robot: the window says it shows no robot", async () => {
    const t = bridge();
    await act(async () => button("Open robot")!.click());
    expect(t.shown.mock.calls.at(-1)).toEqual(["/a.yaml"]);
    await act(async () => t.close());
    expect(t.shown.mock.calls.at(-1)).toEqual([null]);
  });

  it("a robot whose page is loading, overtaken by a drop that is refused: the window shows no robot and says so", async () => {
    const page = deferred<unknown>();
    const getContractPage = vi.fn(({ contract }: { contract: string }) => contract === "/x.yaml" ? page.promise : Promise.resolve({ ...PAGE, revision: "r0" }));
    const t = bridge({ getContractPage, openDroppedPath: () => Promise.reject(new Error("Can't open that file.")) });
    await act(async () => button("Open robot")!.click());
    await act(async () => t.menu({ result: picked(at("/x.yaml")) })); // the screen leaves the first robot while this page loads
    await act(async () => drop());
    await act(async () => page.resolve({ ...PAGE, revision: "r0" }));
    expect(word()).toBeUndefined();
    expect(t.shown.mock.calls.at(-1)).toEqual([null]);
  });
});
