import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CheckPanel, worstPose } from "./CheckPanel";
import { X500_CHECK_PAYLOAD } from "./checkFace.fixture";
import { backToDrawn, displayedPose, getViewState, poseTarget, setJointPose, zeroPose } from "./scene/viewState";
import { JointSlider } from "./PoseControls";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const joint = (name: string, over: object = {}) => ({ name, type: "revolute", parent: "base", child: `${name}_link`, position: [0, 0, 0], axis: [0, 0, 1], lower: null, upper: null, effort: null, ...over });
const JOINTS = [joint("shoulder"), joint("elbow")];
// shoulder's worst pose: shoulder 90, elbow -45 degrees, and a joint the 3D model does not have
const forces = {
  joint_torques: [{ joint: "shoulder", peak: 1, unit: "N*m", limit: 2, headroom: 1, pose_deg: { shoulder: 90, elbow: -45, ghost: 10 }, passed: true }],
  standing: [
    { joint: "elbow", case: "all_feet", share: 0.4, peak_pose_deg: { elbow: 10 } },
    { joint: "elbow", case: "one_leg", share: 0.9, peak_pose_deg: { elbow: 20 } },
  ],
} as never;
const card = (quantity: string) => ({ ...X500_CHECK_PAYLOAD.cards[0]!, severity: "violation" as const, quantity, targets: [] });
const page = (quantity: string) => ({ ...X500_CHECK_PAYLOAD, cards: [card(quantity)], findings: [], adds_up: [] }) as never;

let container: HTMLDivElement;
let root: Root;
const reduced = (on: boolean) => { window.matchMedia = vi.fn().mockReturnValue({ matches: on }) as never; };
const draw = (quantity: string, over: { forces?: never; joints?: never } = {}) => {
  root = createRoot(container);
  act(() => root.render(<CheckPanel payload={page(quantity)} forces={"forces" in over ? over.forces : forces} joints={"joints" in over ? over.joints : (JOINTS as never)} selected={0} onSelect={() => {}} />));
};
const button = () => [...container.querySelectorAll("button")].find((b) => /this pose|drawn pose/.test(b.textContent ?? ""));
const press = () => act(() => button()!.click());

beforeEach(() => { reduced(true); container = document.createElement("div"); document.body.appendChild(container); });
afterEach(() => { act(() => { root?.unmount(); zeroPose(); }); container.remove(); vi.unstubAllGlobals(); });

describe("worstPose", () => {
  it("reads a joint's effort row, and the worst standing row for its standing torque", () => {
    expect(worstPose(forces, "model/joints/shoulder/limits/effort")).toEqual({ shoulder: 90, elbow: -45, ghost: 10 });
    expect(worstPose(forces, "model/joints/elbow/standing_torque")).toEqual({ elbow: 20 });
    expect(worstPose(forces, "model/joints/elbow/standing/all_feet")).toEqual({ elbow: 10 });
    expect(worstPose(forces, "model/tip_margin")).toBeNull();
    expect(worstPose(null, "model/joints/shoulder/limits/effort")).toBeNull();
  });
});

describe("Show this pose", () => {
  it("appears only on a finding that carries a pose the view can draw", () => {
    draw("model/joints/shoulder/limits/effort");
    expect(button()!.textContent).toBe("Show this pose");
    act(() => root.unmount());
    draw("model/tip_margin");
    expect(button()).toBeUndefined();
    act(() => root.unmount());
    draw("model/joints/shoulder/limits/effort", { joints: [] as never }); // no 3D body
    expect(button()).toBeUndefined();
    act(() => root.unmount());
    draw("model/joints/shoulder/limits/effort", { joints: [joint("wrist")] as never }); // none of its joints
    expect(button()).toBeUndefined();
  });

  it("poses the view at the finding's angles in radians, leaves out joints the model lacks, and pressing again restores the drawn pose", () => {
    setJointPose(JOINTS[1] as never, 0.3); // the drawn pose: elbow at 0.3 rad
    draw("model/joints/shoulder/limits/effort");
    press();
    const pose = displayedPose(getViewState());
    expect(pose.shoulder).toBeCloseTo(Math.PI / 2, 9); // 90 degrees
    expect(pose.elbow).toBeCloseTo(-Math.PI / 4, 9);
    expect(Object.keys(pose).sort()).toEqual(["elbow", "shoulder"]);
    expect(button()!.textContent).toBe("Back to drawn pose");
    press();
    expect(getViewState().shown).toBeNull();
    expect(displayedPose(getViewState())).toEqual({ elbow: 0.3 });
    expect(button()!.textContent).toBe("Show this pose");
  });

  it("holds each joint inside its limits", () => {
    draw("model/joints/shoulder/limits/effort", { joints: [joint("shoulder", { lower: -1, upper: 1 })] as never });
    press();
    expect(displayedPose(getViewState()).shoulder).toBe(1);
  });

  it("turns a joint with no declared limit to the same angle within a half turn", () => {
    draw("model/joints/shoulder/limits/effort", { forces: { joint_torques: [{ joint: "shoulder", pose_deg: { shoulder: -450 } }] } as never });
    press();
    expect(displayedPose(getViewState()).shoulder).toBeCloseTo(-Math.PI / 2, 9);
  });

  it("eases over about half a second, and jumps with no animation when reduced motion is on", () => {
    reduced(false);
    const frames: ((t: number) => void)[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: (t: number) => void) => frames.push(cb));
    vi.stubGlobal("cancelAnimationFrame", () => {});
    draw("model/joints/shoulder/limits/effort");
    press();
    expect(displayedPose(getViewState())).toEqual({}); // nothing has moved yet
    frames.shift()!(performance.now() + 250);
    expect(displayedPose(getViewState()).shoulder).toBeGreaterThan(0.1);
    expect(displayedPose(getViewState()).shoulder).toBeLessThan(Math.PI / 2);
    for (let f = frames.shift(); f; f = frames.shift()) f(performance.now() + 1000);
    expect(displayedPose(getViewState()).shoulder).toBeCloseTo(Math.PI / 2, 9);
    act(() => root.unmount());
    zeroPose();
    reduced(true);
    draw("model/joints/shoulder/limits/effort");
    press();
    expect(displayedPose(getViewState()).shoulder).toBeCloseTo(Math.PI / 2, 9); // straight there
  });

  it("is view state only: another robot (zeroPose) clears the pose and the shown mark, and a slider move takes the pose over", () => {
    draw("model/joints/shoulder/limits/effort");
    press();
    expect(getViewState().shown).not.toBeNull();
    zeroPose();
    expect(getViewState().pose).toEqual({});
    expect(getViewState().shown).toBeNull();
    press();
    setJointPose(JOINTS[0] as never, 0.2);
    expect(getViewState().shown).toBeNull();
  });

  it("never writes the person's own pose: it stays what they drew while a pose is shown, and the Design slider does not list the shown angles", () => {
    setJointPose(JOINTS[1] as never, 0.3);
    draw("model/joints/shoulder/limits/effort");
    press();
    expect(getViewState().pose).toEqual({ elbow: 0.3 });
    expect(displayedPose(getViewState()).shoulder).toBeCloseTo(Math.PI / 2, 9);
    act(() => root.unmount());
    root = createRoot(container);
    act(() => root.render(<><JointSlider joint={JOINTS[0] as never} /><JointSlider joint={JOINTS[1] as never} /></>));
    const sliders = [...container.querySelectorAll<HTMLInputElement>("input[type=range]")];
    expect(sliders.map((i) => i.value)).toEqual(["0", "17.2"]); // shoulder 0 and elbow 0.3 rad: the person's, not 90 and -45
    expect(sliders.every((i) => i.disabled)).toBe(true);
  });

  it("the person's drawn pose survives Show then Back to drawn pose, and a robot switch still clears everything", () => {
    setJointPose(JOINTS[1] as never, 0.3);
    draw("model/joints/shoulder/limits/effort");
    press();
    act(() => backToDrawn());
    expect(getViewState().pose).toEqual({ elbow: 0.3 });
    expect(getViewState().shown).toBeNull();
    press();
    zeroPose();
    expect(getViewState().pose).toEqual({});
  });
});

describe("poseTarget: the same orientation by the shortest turn", () => {
  const rev = (over: object = {}) => [{ name: "k", type: "revolute", lower: -10, upper: 10, ...over }] as never;
  it("-573 deg on a joint limited to +-10 rad, drawn at 0, is drawn at 147 deg (2.566 rad), not through 1.6 turns", () => {
    expect(poseTarget({ k: -573 }, rev(), { k: 0 }).k).toBeCloseTo(2.566, 3);
  });
  it("a pose already within half a turn is unchanged; a free joint takes the equivalent nearest the drawn one; no equivalent inside the limits is clamped", () => {
    expect(poseTarget({ k: 90 }, rev(), { k: 0 }).k).toBeCloseTo(Math.PI / 2, 9);
    expect(poseTarget({ k: -450 }, rev({ lower: null, upper: null }), { k: 0 }).k).toBeCloseTo(-Math.PI / 2, 9);
    expect(poseTarget({ k: 170 }, rev({ lower: 0, upper: 1 }), { k: 0 }).k).toBe(1);
  });
});
