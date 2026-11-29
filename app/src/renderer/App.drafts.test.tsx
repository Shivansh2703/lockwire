// Unsaved Design and Plan input is kept per robot across a refused re-check, a tab change and a switch to another robot.
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { DECLARE_FORM, PAGE, PLAN, goMode, mockMatchMedia, picked } from "./App.testkit";
import { X500_CHECK_PAYLOAD } from "./checkFace.fixture";
import { setSelectedPartId } from "./scene/selectionStore";
import { setUnits } from "./units";
import { getViewState, setJointPose, setOnlyParts, viewAction, zeroPose } from "./scene/viewState";
import type { PagePayload, RobotJoint } from "../shared/api.gen";
import fivebar from "./fivebar.joints.fixture.json"; // joints and closing_joints as the engine builds them for the five-bar example

vi.mock("./scene/Canvas", async () => {
  const THREE = await import("three");
  const ctx = { meshes: [], scene: new THREE.Scene(), camera: new THREE.PerspectiveCamera(), resolution: new THREE.Vector2(800, 600) };
  return { Canvas: ({ children }: { children?: React.ReactNode }) => <div data-testid="scene-canvas">{children}</div>, useScene: () => ctx };
});

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  mockMatchMedia();
  setSelectedPartId(null);
  container = document.createElement("div");
  document.body.appendChild(container);
});
afterEach(() => {
  setUnits({ length: "mm", angle: "deg" });
  act(() => root.unmount());
  container.remove();
  Reflect.deleteProperty(window, "lockwire");
});

const page = { ...PAGE, joints: fivebar.joints, closing_joints: fivebar.closing_joints } as unknown as PagePayload;
const doc = (path: string) => ({ opened: true, path, payload: X500_CHECK_PAYLOAD, checkPayload: X500_CHECK_PAYLOAD });
const button = (t: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === t);
const input = (label: string) => container.querySelector<HTMLInputElement>(`[aria-label="${label}"]`);
const setValue = (el: HTMLInputElement, value: string) => act(() => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
  el.dispatchEvent(new InputEvent("input", { bubbles: true, data: value }));
});
const chip = () => container.querySelector(".plan-input .kit-cli-text")?.textContent;

/** Robot A opens from the button; the menu opens any other. */
function mount(extra: object = {}) {
  let menu: (reply: unknown) => void = () => undefined;
  let close: () => void = () => undefined;
  const writeContract = vi.fn(async () => ({ payload: { written: true, revision: "r2" } }));
  const openLockfile = vi.fn().mockResolvedValue(doc("/a.yaml"));
  Object.assign(window, { lockwire: {
    startFromUrdf: () => Promise.resolve(picked(doc("/a.yaml"))), openLockfile, writeContract,
    onOpenedFromMenu: (cb: typeof menu) => { menu = cb; return () => undefined; }, onCloseRobot: (cb: () => void) => { close = cb; return () => undefined; },
    getContractPage: () => Promise.resolve(page), getDeclareForm: vi.fn().mockResolvedValue(DECLARE_FORM), getHistory: vi.fn().mockResolvedValue([]),
    choosePlan: vi.fn().mockResolvedValue("/tmp/plan-x500.yaml"), checkPlan: (r: { plan: string }) => Promise.resolve(r.plan === "" ? null : PLAN), ...extra,
  } });
  root = createRoot(container);
  act(() => root.render(<App />));
  return { openLockfile, writeContract, menu: (path: string) => act(async () => menu({ result: picked(doc(path)) })), step: () => act(async () => menu({ stepped: "/a.yaml" })), close: () => act(() => close()) };
}
const openA = async () => { await act(async () => button("Open robot")!.click()); };
/** The re-check of the robot on screen (an undo, an edit's reload) is refused where the person stands: the app lands on Check. The file comes back on Retry. */
async function refusedRecheck(m: ReturnType<typeof mount>) {
  m.openLockfile.mockResolvedValueOnce({ opened: true, path: "/a.yaml", error: "the model file robot.urdf is missing, so there is no verdict; put it back" }).mockResolvedValue(doc("/a.yaml"));
  await m.step();
  expect(container.querySelector(".design-face, .plan-input")).toBeNull(); // the app is on Check
  await act(async () => button("Retry opening")!.click());
}

describe("unsaved Design input is kept per robot", () => {
  const typeMove = () => { act(() => setSelectedPartId("tail")); setValue(input("Move by X")!, "12"); };

  it("survives a refused re-check of the same robot", async () => {
    const m = mount();
    await openA();
    goMode(container, "Design");
    typeMove();
    await refusedRecheck(m);
    goMode(container, "Design");
    act(() => setSelectedPartId("tail")); // a selection is not input: the robot's reopening drops it
    expect(input("Move by X")!.value).toBe("12");
  });

  it("is never shown on another robot, and comes back when the first one does", async () => {
    const { menu } = mount();
    await openA();
    goMode(container, "Design");
    typeMove();
    await menu("/b.yaml");
    goMode(container, "Design");
    act(() => setSelectedPartId("tail"));
    expect(input("Move by X")!.value).toBe("0");
    await menu("/a.yaml");
    goMode(container, "Design");
    act(() => setSelectedPartId("tail"));
    expect(input("Move by X")!.value).toBe("12");
  });

  it("is gone after the edit is applied", async () => {
    const m = mount();
    await openA();
    goMode(container, "Design");
    typeMove();
    await act(async () => container.querySelector<HTMLFormElement>("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    expect(m.writeContract).toHaveBeenCalledTimes(1);
    goMode(container, "Check");
    goMode(container, "Design");
    expect(input("Move by X")!.value).toBe("0");
  });

  it("is gone when the robot is closed, even when the same robot is opened again", async () => {
    const m = mount();
    await openA();
    goMode(container, "Design");
    typeMove();
    await m.close();
    await openA();
    goMode(container, "Design");
    act(() => setSelectedPartId("tail"));
    expect(input("Move by X")!.value).toBe("0");
  });
});

describe("an unsaved Plan file is kept per robot", () => {
  const choose = async () => { goMode(container, "Plan"); await act(async () => button("Choose plan")!.click()); };

  it("survives a refused re-check of the same robot", async () => {
    const m = mount();
    await openA();
    await choose();
    expect(chip()).toBe("x500 plan");
    await refusedRecheck(m);
    goMode(container, "Plan");
    await act(async () => {});
    expect(chip()).toBe("x500 plan");
    expect(container.querySelector(".verdict-word")?.textContent).toBe("Plan passes"); // checked again against the robot as it is now
  });

  it("is never shown on another robot", async () => {
    const { menu } = mount();
    await openA();
    await choose();
    await menu("/b.yaml");
    goMode(container, "Plan");
    expect(chip()).toBeUndefined();
  });

  it("is gone when the robot is closed, even when the same robot is opened again", async () => {
    const m = mount();
    await openA();
    await choose();
    await m.close();
    await openA();
    goMode(container, "Plan");
    expect(chip()).toBeUndefined();
  });
});

describe("a closing joint picked in the 3D view", () => {
  it("opens its card from the page the app was given", async () => {
    mount();
    await openA();
    goMode(container, "Design");
    act(() => setSelectedPartId("closure"));
    expect(container.querySelector(".design-face")?.textContent).toContain("closure");
    expect(container.querySelector('.design-face input[type="range"]')).toBeNull();
  });
});

describe("a kept Design draft belongs to the part it was typed for", () => {
  const select = (id: string | null) => act(() => setSelectedPartId(id));
  const submit = () => act(async () => container.querySelector<HTMLFormElement>("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  const sent = (m: ReturnType<typeof mount>) => (m.writeContract.mock.calls as unknown as [{ command: string; args: { target: string; offset: number[] } }][]).map(([r]) => ({ command: r.command, target: r.args.target, offset: r.args.offset }));
  const typeOnTail = async () => { goMode(container, "Design"); select("tail"); setValue(input("Move by X")!, "12"); };
  const kneeShowsNothingKept = async (m: ReturnType<typeof mount>) => {
    goMode(container, "Design");
    select("knee");
    expect(input("Move by X")!.value).toBe("0");
    await submit();
    expect(sent(m)).toEqual([{ command: "move", target: "shin", offset: [-40, 0, 0] }]); // as with nothing typed anywhere
  };

  it("is not shown on, or sent for, another part after another robot and back", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    await m.menu("/b.yaml");
    await m.menu("/a.yaml");
    await kneeShowsNothingKept(m);
  });

  it("is not shown on, or sent for, another part after a refused re-check", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    await refusedRecheck(m);
    await kneeShowsNothingKept(m);
  });

  it("is not shown on another part after the form was closed and another part picked", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    select(null);
    await kneeShowsNothingKept(m);
  });

  it("comes back when its own part is picked again", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    select(null);
    select("knee");
    select(null);
    select("tail");
    expect(input("Move by X")!.value).toBe("12");
    await m.menu("/b.yaml");
    await m.menu("/a.yaml");
    goMode(container, "Design");
    select("tail");
    expect(input("Move by X")!.value).toBe("12");
  });

  it("still carries the numbers to another part while the form stays mounted (as before)", async () => {
    mount();
    await openA();
    await typeOnTail();
    select("knee");
    expect(input("Move by X")!.value).toBe("12");
  });

  it("closing another robot keeps this one's Design draft and Plan file; closing this one drops them", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    goMode(container, "Plan");
    await act(async () => button("Choose plan")!.click());
    await m.menu("/b.yaml");
    goMode(container, "Design");
    select("tail");
    setValue(input("Move by X")!, "7");
    await m.close(); // B
    await m.menu("/a.yaml");
    goMode(container, "Design");
    select("tail");
    expect(input("Move by X")!.value).toBe("12");
    goMode(container, "Plan");
    expect(chip()).toBe("x500 plan");
    await m.close(); // A
    await m.menu("/a.yaml");
    goMode(container, "Design");
    select("tail");
    expect(input("Move by X")!.value).toBe("0");
    goMode(container, "Plan");
    expect(chip()).toBeUndefined();
  });

  const xOn = (id: string) => { select(id); return input("Move by X")!.value; };

  it("a direct switch back to a part does not erase its kept draft (type, other robot and back, another part, then back directly)", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    await m.menu("/b.yaml");
    await m.menu("/a.yaml");
    goMode(container, "Design");
    expect(xOn("knee")).toBe("0");
    select("tail"); // directly: the form stays mounted and carries the 0, as before
    select(null);
    expect(xOn("tail")).toBe("12");
  });

  it("a number carried to another part without typing is not stored for it, and does not erase the first part's", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    select("knee"); // directly, nothing typed
    select(null);
    expect(xOn("knee")).toBe("0");
    select(null);
    expect(xOn("tail")).toBe("12");
    void m;
  });

  it("typing on the other part keeps both: each part's own draft", async () => {
    mount();
    await openA();
    await typeOnTail();
    select("knee");
    setValue(input("Move by X")!, "5");
    select(null);
    expect(xOn("knee")).toBe("5");
    select(null);
    expect(xOn("tail")).toBe("12");
  });

  it("Apply on a part removes only that part's draft", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    select(null);
    select("knee");
    setValue(input("Move by X")!, "5");
    select(null);
    expect(xOn("tail")).toBe("12");
    await submit();
    expect(m.writeContract).toHaveBeenCalledTimes(1);
    select(null);
    expect(xOn("tail")).toBe("0");
    select(null);
    expect(xOn("knee")).toBe("5");
  });

  it("90 degrees comes back as 90 and the request carries the same radians as typing it fresh", async () => {
    const m = mount();
    await openA();
    goMode(container, "Design");
    select("tail");
    act(() => [...container.querySelectorAll<HTMLLabelElement>('[aria-label="Operation"] label')].find((l) => l.textContent === "Rotate")!.querySelector("input")!.click());
    setValue(input("Rotate by roll")!, "90");
    await refusedRecheck(m);
    goMode(container, "Design");
    select("tail");
    expect(input("Rotate by roll")!.value).toBe("90");
    await submit();
    const [[req]] = m.writeContract.mock.calls as unknown as [[{ args: { rpy: number[] } }]];
    expect(req.args.rpy[0]).toBe(1.570796327); // what base sends for 90 typed fresh
  });

  it("after an outside edit of the file, the kept number is a distance from the position as it is now", async () => {
    const edited = { ...page, joints: fivebar.joints.map((j) => (j.name === "tail" ? { ...j, origin_mm: [-90, 0, 0] } : j)) } as unknown as PagePayload;
    let shown = page;
    const m = mount({ getContractPage: () => Promise.resolve(shown) });
    await openA();
    await typeOnTail();
    shown = edited; // the file changed outside the app while the form was away
    await refusedRecheck(m);
    goMode(container, "Design");
    select("tail");
    expect(input("Move by X")!.value).toBe("12");
    await submit();
    expect(sent(m)).toEqual([{ command: "move", target: "tail", offset: [-78, 0, 0] }]); // -90 + 12, never the old -100 + 12
  });

  it("a kept number does not change size when the units change in between", async () => {
    const m = mount();
    await openA();
    await typeOnTail();
    await refusedRecheck(m);
    setUnits({ length: "m" });
    goMode(container, "Design");
    select("tail");
    expect(input("Move by X")!.value).toBe("0.012");
    await submit();
    expect(sent(m)).toEqual([{ command: "move", target: "tail", offset: [-88, 0, 0] }]);
  });
});

describe("a closing joint's card while the robot is posed", () => {
  it("keeps the posed note and its way back", async () => {
    mount();
    await openA();
    goMode(container, "Design");
    act(() => setSelectedPartId("a"));
    act(() => { const s = container.querySelector<HTMLInputElement>('input[aria-label="Pose Crank a"]')!; Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(s, "30"); s.dispatchEvent(new Event("input", { bubbles: true })); });
    act(() => setSelectedPartId("closure"));
    expect(container.textContent).toContain("Posed for viewing only");
    expect(button("Back to zero")).toBeDefined();
    expect(container.querySelector('.design-face input[type="range"]')).toBeNull();
  });
});

describe("the 3D view's pose belongs to the robot being shown (it is not kept per robot)", () => {
  const jointA = fivebar.joints.find((j) => j.name === "a")! as unknown as RobotJoint;
  const poseNote = () => container.querySelector(".pose-note");
  afterEach(() => zeroPose());

  it("is gone on another robot with a joint of the same name, and gone again back on the first", async () => {
    const { menu } = mount();
    await openA();
    goMode(container, "Design");
    act(() => setJointPose(jointA, 0.5));
    expect(poseNote()).not.toBeNull();
    await menu("/b.yaml");
    goMode(container, "Design");
    expect(getViewState().pose).toEqual({});
    expect(poseNote()).toBeNull();
    act(() => setJointPose(jointA, 0.5));
    await menu("/a.yaml");
    goMode(container, "Design");
    expect(getViewState().pose).toEqual({});
    expect(poseNote()).toBeNull();
  });

  it("is kept by a re-check of the same robot", async () => {
    const m = mount();
    await openA();
    act(() => setJointPose(jointA, 0.5));
    await m.step();
    expect(getViewState().pose).toEqual({ a: 0.5 });
  });

  it("is cleared by Close robot", async () => {
    const m = mount();
    await openA();
    act(() => setJointPose(jointA, 0.5));
    m.close();
    expect(getViewState().pose).toEqual({});
  });
});

describe("the 3D view's hidden and only-these parts belong to the robot being shown", () => {
  beforeEach(() => { act(() => viewAction("showAll")); }); // back to the initial view state, so no test leans on the one before it
  afterEach(() => { setOnlyParts([]); setSelectedPartId(null); });
  const set =() => {
    act(() => { setOnlyParts(["base", "arm"]); setSelectedPartId("arm"); viewAction("hide"); viewAction("seeThrough"); viewAction("frames"); });
    expect(getViewState()).toMatchObject({ only: ["base", "arm"], hidden: ["arm"], seeThrough: true, frames: true });
  };
  const putBack = () => act(() => { viewAction("seeThrough"); viewAction("frames"); viewAction("showAll"); });

  it("are cleared on another robot while see-through and frames stay", async () => {
    const { menu } = mount();
    await openA();
    set();
    await menu("/b.yaml");
    expect(getViewState()).toMatchObject({ only: [], hidden: [], seeThrough: true, frames: true });
    putBack();
  });

  it("are kept by a re-check of the same robot", async () => {
    const m = mount();
    await openA();
    set();
    await m.step();
    expect(getViewState()).toMatchObject({ only: ["base", "arm"], hidden: ["arm"] });
    putBack();
  });
});
