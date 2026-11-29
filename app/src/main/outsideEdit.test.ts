import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// menuState (electron) and watch (real stat poll) are replaced: the test drives "robot opened / closed" and "file changed" by hand.
let current: string | null = null;
let menuListener: () => void = () => undefined;
vi.mock("./menuState", () => ({ currentRobot: () => current, onMenuState: (cb: () => void) => { menuListener = cb; } }));
const watches: { path: string; fire: () => void; stopped: boolean }[] = [];
vi.mock("./watch", () => ({
  watchContractMtime: (path: string, fire: () => void) => {
    const w = { path, fire, stopped: false };
    watches.push(w);
    return { stop: () => { w.stopped = true; } };
  },
}));

import { followOpenRobot, ownWrite, rebaseOutsideEdit, watchIncluded } from "./outsideEdit";

const pushed: string[] = [];
let model = "/a/robot.urdf";
const live = () => watches.filter((w) => !w.stopped).map((w) => w.path);
const open = (path: string | null) => { current = path; menuListener(); };

beforeEach(() => {
  vi.useFakeTimers();
  pushed.length = 0;
  watches.length = 0;
  current = null;
  model = "/a/robot.urdf";
  followOpenRobot({ push: (c) => pushed.push(c), modelOf: (lock) => (lock === "/a/lock.yaml" ? model : undefined) });
  open(null);
});
afterEach(() => { open(null); vi.useRealTimers(); });

describe("following the open robot for outside edits", () => {
  it("watches the lock and its model, and one burst of changes is one push after the last", () => {
    open("/a/lock.yaml");
    expect(live()).toEqual(["/a/lock.yaml", "/a/robot.urdf"]);
    watches[0]!.fire(); vi.advanceTimersByTime(100);
    watches[1]!.fire(); vi.advanceTimersByTime(100);
    watches[0]!.fire(); vi.advanceTimersByTime(299);
    expect(pushed).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(pushed).toEqual(["/a/lock.yaml"]);
  });

  it("an outside edit of the lock that names another model file moves the watch to it", () => {
    open("/a/lock.yaml");
    model = "/a/b.urdf"; // the lock now names model B
    watches[0]!.fire(); vi.advanceTimersByTime(300);
    expect(pushed).toEqual(["/a/lock.yaml"]);
    expect(live()).toEqual(["/a/lock.yaml", "/a/b.urdf"]);
    watches.find((w) => !w.stopped && w.path === "/a/b.urdf")!.fire(); vi.advanceTimersByTime(300);
    expect(pushed).toEqual(["/a/lock.yaml", "/a/lock.yaml"]); // an edit of B re-checks
  });

  it("the app's own save re-arms the watchers on the new content: the old ones are stopped, new ones watch the same files", () => {
    open("/a/lock.yaml");
    const first = [...watches];
    rebaseOutsideEdit();
    expect(first.every((w) => w.stopped)).toBe(true);
    expect(live()).toEqual(["/a/lock.yaml", "/a/robot.urdf"]);
    first[0]!.fire(); // a late tick of a stopped watcher cannot happen; a fresh one must still fire
    watches.at(-2)!.fire(); vi.advanceTimersByTime(300);
    expect(pushed.length).toBe(1);
  });

  it("the app's own save drops a push already waiting from an earlier tick", () => {
    open("/a/lock.yaml");
    watches[0]!.fire();
    vi.advanceTimersByTime(100);
    rebaseOutsideEdit();
    vi.advanceTimersByTime(1000);
    expect(pushed).toEqual([]);
  });

  it("closing the robot, or opening another, stops the old watch and drops a pending push", () => {
    open("/a/lock.yaml");
    watches[0]!.fire();
    open(null);
    vi.advanceTimersByTime(1000);
    expect(pushed).toEqual([]);
    expect(live()).toEqual([]);
    open("/b/lock.yaml");
    expect(live()).toEqual(["/b/lock.yaml"]);
    rebaseOutsideEdit(); // with nothing open it must not throw or watch
    open(null);
    rebaseOutsideEdit();
    expect(live()).toEqual([]);
  });
});

describe("files the model includes", () => {
  it("a change in an included file re-checks like a change in the model", () => {
    open("/a/lock.yaml");
    watchIncluded("/a/lock.yaml", ["/a/parts/arm.xacro"]);
    expect(live()).toEqual(["/a/lock.yaml", "/a/robot.urdf", "/a/parts/arm.xacro"]);
    watches.find((w) => !w.stopped && w.path === "/a/parts/arm.xacro")!.fire(); vi.advanceTimersByTime(300);
    expect(pushed).toEqual(["/a/lock.yaml"]);
  });

  it("an include dropped from the model is no longer watched: the list is replaced at every page reply", () => {
    open("/a/lock.yaml");
    watchIncluded("/a/lock.yaml", ["/a/one.xacro", "/a/two.xacro"]);
    const one = watches.find((w) => !w.stopped && w.path === "/a/one.xacro")!;
    watchIncluded("/a/lock.yaml", ["/a/two.xacro"]);
    expect(one.stopped).toBe(true);
    expect(live()).toEqual(["/a/lock.yaml", "/a/robot.urdf", "/a/two.xacro"]);
    watchIncluded("/a/lock.yaml", undefined); // a page with no such field: none watched
    expect(live()).toEqual(["/a/lock.yaml", "/a/robot.urdf"]);
  });

  it("robot B never watches robot A's includes, and a late reply for A is ignored", () => {
    open("/a/lock.yaml");
    watchIncluded("/a/lock.yaml", ["/a/arm.xacro"]);
    open("/b/lock.yaml");
    expect(live()).toEqual(["/b/lock.yaml"]);
    watchIncluded("/a/lock.yaml", ["/a/arm.xacro"]); // A's page reply lands after B opened
    expect(live()).toEqual(["/b/lock.yaml"]);
    watchIncluded("/b/lock.yaml", ["/b/leg.xacro"]);
    expect(live()).toEqual(["/b/lock.yaml", "/b/leg.xacro"]);
    open(null);
    open("/a/lock.yaml"); // back to A: B's includes are gone, A's come with its next page reply
    expect(live()).toEqual(["/a/lock.yaml", "/a/robot.urdf"]);
  });

  it("the app's own save keeps the includes watched; a new include list does not drop a waiting push", () => {
    open("/a/lock.yaml");
    watchIncluded("/a/lock.yaml", ["/a/arm.xacro"]);
    rebaseOutsideEdit();
    expect(live()).toEqual(["/a/lock.yaml", "/a/robot.urdf", "/a/arm.xacro"]);
    watches.find((w) => !w.stopped && w.path === "/a/lock.yaml")!.fire(); vi.advanceTimersByTime(100);
    watchIncluded("/a/lock.yaml", ["/a/arm.xacro", "/a/hand.xacro"]);
    vi.advanceTimersByTime(300);
    expect(pushed).toEqual(["/a/lock.yaml"]);
  });
});

const at = (path: string) => watches.find((w) => !w.stopped && w.path === path)!;
describe("an engine command the app started", () => {
  it("its end re-arms: the first watchers are stopped and new ones watch the current content", async () => {
    open("/a/lock.yaml");
    const first = [...watches];
    await ownWrite(async () => undefined);
    expect(first.every((w) => w.stopped)).toBe(true);
    expect(live()).toEqual(["/a/lock.yaml", "/a/robot.urdf"]);
  });

  it("a rejected engine call does not leak the hold: an outside edit afterwards still pushes once, and so does a write that lands after the app gave up", async () => {
    open("/a/lock.yaml");
    await expect(ownWrite(() => Promise.reject(new Error("the engine did not answer")))).rejects.toThrow("did not answer");
    at("/a/lock.yaml").fire(); // the engine's late write (a time-out closed the bracket): the page must show what is on disk
    await vi.advanceTimersByTimeAsync(1000);
    expect(pushed).toEqual(["/a/lock.yaml"]);
  });

  it("an outside edit of the model file inside a write: no push while it is open, exactly one after it closes", async () => {
    open("/a/lock.yaml");
    let reply!: () => void;
    const write = ownWrite(() => new Promise<void>((r) => { reply = r; }));
    at("/a/robot.urdf").fire();
    await vi.advanceTimersByTimeAsync(1500);
    expect(pushed).toEqual([]);
    reply(); await write;
    await vi.advanceTimersByTimeAsync(1000);
    expect(pushed).toEqual(["/a/lock.yaml"]);
  });

  const quick = async (before: () => void, during: () => void) => { // a bracket that closes INSIDE the 300 ms debounce
    open("/a/lock.yaml");
    before();
    let reply!: () => void;
    const write = ownWrite(() => new Promise<void>((r) => { reply = r; }));
    during();
    await vi.advanceTimersByTimeAsync(100);
    reply(); await write;
    await vi.advanceTimersByTimeAsync(1000);
    return pushed.length;
  };
  it("P1: a model edit inside a quick write (closes before the debounce) is pushed once", async () => {
    expect(await quick(() => undefined, () => at("/a/robot.urdf").fire())).toBe(1);
  });
  it("P2: a model edit already waiting when a quick write opens is pushed once", async () => {
    expect(await quick(() => at("/a/robot.urdf").fire(), () => undefined)).toBe(1);
  });
  it("P3: a lock edit already waiting when a quick write opens (not the app's write) is pushed once", async () => {
    expect(await quick(() => at("/a/lock.yaml").fire(), () => undefined)).toBe(1);
  });
  it("a quick write with nothing changed pushes nothing", async () => {
    expect(await quick(() => undefined, () => undefined)).toBe(0);
  });
  it("the lock changing inside a quick write (the app's own write) pushes nothing", async () => {
    expect(await quick(() => undefined, () => at("/a/lock.yaml").fire())).toBe(0);
  });

  it("a change of the lock inside a write pushes nothing; the lock and the model together push once", async () => {
    open("/a/lock.yaml");
    let reply!: () => void;
    let write = ownWrite(() => new Promise<void>((r) => { reply = r; }));
    at("/a/lock.yaml").fire();
    await vi.advanceTimersByTimeAsync(1500);
    reply(); await write;
    await vi.advanceTimersByTimeAsync(1000);
    expect(pushed).toEqual([]);
    write = ownWrite(() => new Promise<void>((r) => { reply = r; }));
    at("/a/lock.yaml").fire(); at("/a/robot.urdf").fire();
    await vi.advanceTimersByTimeAsync(1500);
    reply(); await write;
    await vi.advanceTimersByTimeAsync(1000);
    expect(pushed).toEqual(["/a/lock.yaml"]);
  });

  it("causes no push however late it replies, and its end takes the new content as the baseline", async () => {
    open("/a/lock.yaml");
    let reply!: () => void;
    const write = ownWrite(() => new Promise<void>((r) => { reply = r; }));
    watches[0]!.fire(); // the engine wrote the lock
    await vi.advanceTimersByTimeAsync(1500); // ...and is slow to reply
    expect(pushed).toEqual([]);
    reply(); await write;
    expect(watches.filter((w) => !w.stopped).length).toBe(2); // re-armed on the new content
    await vi.advanceTimersByTimeAsync(1000);
    expect(pushed).toEqual([]);
  });

  it("a genuine outside change with no app write in flight still pushes once", async () => {
    open("/a/lock.yaml");
    await ownWrite(async () => undefined); // a finished write does not mute later edits
    watches.find((w) => !w.stopped)!.fire();
    await vi.advanceTimersByTimeAsync(1000);
    expect(pushed).toEqual(["/a/lock.yaml"]);
  });
});
