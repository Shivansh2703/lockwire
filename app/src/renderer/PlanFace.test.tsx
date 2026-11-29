import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { PlanPayload, RobotJoint } from "../shared/api.gen";
import { PlanFace } from "./PlanFace";
import { setUnits } from "./units";
import { PlanInput, planName } from "./PlanInput";

const PAYLOAD: PlanPayload = {
  format_version: "2",
  schema_version: "1",
  robot: "X500",
  verdict: "NOT_SCORED",
  exit_code: 3,
  counts: { violation: 0, warning: 0, not_scored: 1 },
  scored: 0,
  findings: [],
  artifact_type: "lockwire-plan-report",
  steps: [
    {
      path: "plan/steps/0/joint_target/joint",
      status: "UNSCORED",
      not_scored_reason: "declare the joint before validating this target",
    },
  ],
};

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })) as unknown as typeof window.matchMedia;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  setUnits({ length: "mm", angle: "deg" });
});

const JOINTS = [{ name: "elbow", parent: "upper", child: "forearm" }] as RobotJoint[];
const FINDING: PlanPayload["findings"][number] = {
  severity: "not_scored", quantity: "plan/steps/0/elbow/joint",
  observed: "joint missing", expected: "declared joint", action: "declare joint",
  source: "model/arm.urdf", witness: "model owner",
  alternatives: [{ text: "use elbow joint", value: 1, unit: "count", kind: "model" }],
};

function render(payload: PlanPayload = PAYLOAD, extra: Partial<Parameters<typeof PlanFace>[0]> = {}) {
  act(() => root.render(<PlanFace payload={payload} joints={JOINTS} {...extra} />));
}
const openRow = () => act(() => container.querySelector<HTMLButtonElement>(".kit-finding")!.click());

describe("PlanFace", () => {
  it("shows each step by a plain name, its status word, and the unscored reason as visible text", () => {
    render();
    const row = container.querySelector(".plan-outcome-row")!;
    expect(row.querySelector(".plan-outcome-path")!.textContent).toBe("Joint target");
    expect(row.querySelector(".kit-pill")!.textContent).toBe("Not scored");
    expect(row.querySelector(".plan-outcome-reason")!.textContent).toBe("declare the joint before validating this target");
  });

  it("an unscored reason carries one Declare link", () => {
    const onJump = Object.assign(vi.fn(), { can: () => true });
    render(PAYLOAD, { onJump });
    act(() => [...container.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === "Declare it")!.click());
    expect(onJump).toHaveBeenCalledWith({ declare: true, targets: [] });
  });

  it("titles a finding with the engine's label and chips its typed targets; the path moves to the detail", () => {
    const labels = [{ label: "Rail not declared", targets: [{ kind: "rail" as const, id: "rail.servo-motor", label: "servo-motor" }] }];
    render({ ...PAYLOAD, findings: [FINDING], finding_labels: labels });
    const row = container.querySelector(".kit-finding")!;
    expect(row.querySelector(".kit-finding-title")!.textContent).toBe("Rail not declared");
    expect(row.querySelector(".kit-chip")!.textContent).toBe("servo-motor");
    expect(row.querySelector(".kit-chip")!.getAttribute("title")).toBe("rail.servo-motor");
    openRow();
    expect(container.querySelector(".finding-path")!.textContent).toBe(FINDING.quantity);
  });

  it("shows a not-scored step once, as its step row with the reason visible", () => {
    render({ ...PAYLOAD, findings: [{ ...FINDING, quantity: PAYLOAD.steps![0]!.path }] });
    expect(container.querySelector(".kit-finding")).toBeNull();
    expect(container.querySelectorAll(".plan-outcome-row")).toHaveLength(1);
    expect(container.querySelector(".plan-outcome-reason")?.textContent).toBe(PAYLOAD.steps![0]!.not_scored_reason);
  });

  it("a typed overload reads as a mode header; the engine string waits under the exact finding", () => {
    const path = "plan/steps/0/set_power_mode/draw";
    render({ ...PAYLOAD, verdict: "NO-GO", exit_code: 1, counts: { violation: 1, warning: 0, not_scored: 0 }, scored: 1,
      findings: [{ severity: "violation", quantity: path, observed: "194.40 W rolled-up draw on rail.a at mode 'stall'", expected: "<= 60.00 W capacity", action: "shed load", alternatives: [],
        observed_quantity: { value: 194.4, unit: "W" }, expected_quantity: { value: 60, unit: "W" } }],
      steps: [{ path, status: "FAIL", not_scored_reason: null, targets: [] }],
      finding_labels: [{ label: "Power draw", targets: [], whole: false, instead: [], fix: "Lower the mode" }] });
    openRow();
    expect(container.querySelector("summary")?.textContent).toBe("Stall · 194.4 W of 60 W");
    expect(container.querySelector(".check-detail .kit-kv")?.textContent).not.toContain("rolled-up");
    expect(container.textContent).toContain("194.40 W rolled-up draw");
  });

  it("two failing steps of one kind are one row, counted once", () => {
    const steps = ["0", "1"].map((n) => ({ path: `plan/steps/${n}/rail_load/draw`, status: "FAIL" as const, not_scored_reason: null, targets: [] }));
    render({ ...PAYLOAD, verdict: "NO-GO", exit_code: 1, findings: [], steps });
    expect(container.querySelector(".plan-total")?.textContent).toBe("1 step · 1 failed");
  });

  it("two servos on one overloaded rail are one block whose single Fix names both", () => {
    const f = (n: string) => ({ severity: "violation" as const, quantity: `plan/steps/${n}/rail_load/draw`, observed: "194.40 W (draw mode: stall)", expected: "<= 60.00 W", observed_quantity: { value: 194.4, unit: "W" }, expected_quantity: { value: 60, unit: "W" }, action: "x", alternatives: [] });
    const fix = (who: string) => ({ label: "Power draw", targets: [], whole: false, instead: [], fix: `Pick a lower power mode for ${who} or shed other load` });
    render({ ...PAYLOAD, verdict: "NO-GO", exit_code: 1, findings: [f("0"), f("1")], steps: [], finding_labels: [fix("Gripper Servo"), fix("Shoulder Lift Servo")] });
    openRow();
    const text = container.textContent!;
    expect(text).toContain("for Gripper Servo and Shoulder Lift Servo or shed other load");
    expect(text.match(/Show the exact finding/g)).toHaveLength(1);
  });

  it("a failed step its violation names is one Fails row whose detail holds the path and numbers (packaged e2e reads this)", () => {
    const path = "plan/steps/0/rail_load/draw";
    render({ ...PAYLOAD, verdict: "NO-GO", exit_code: 1, counts: { violation: 1, warning: 0, not_scored: 0 }, scored: 1,
      findings: [{ severity: "violation", quantity: path, observed: "501.00 W rolled-up draw on rail.12v", expected: "<= 20.00 W capacity", action: "shed load", alternatives: [] }],
      steps: [{ path, status: "FAIL", not_scored_reason: null, targets: [] }],
      finding_labels: [{ label: "Draw", targets: [], whole: false, instead: [], fix: "Use less power on 12 V, or raise its limit" }] });
    expect(container.querySelector(`.plan-outcome-row[title="${path}"]`)).toBeNull();
    const row = container.querySelector(".plan-finding")!;
    expect(row.querySelector(".kit-finding-title")?.textContent).toBe("Draw");
    expect(row.querySelector(".kit-finding-word")?.textContent).toBe("Fails");
    openRow();
    expect(row.querySelector(".finding-path")?.textContent).toBe(path);
    expect(row.textContent).toContain("501 W");
    expect(row.textContent).toContain("20 W");
  });

  it("lists findings as the same rows Check uses, chipped with the joint they name", () => {
    render({ ...PAYLOAD, findings: [FINDING] });
    const row = container.querySelector(".kit-finding")!;
    expect(row.textContent).toContain("plan/steps/0/elbow/joint");
    expect(row.querySelector(".kit-chip")?.textContent).toBe("elbow");
    expect(container.querySelector(".kit-kv")).toBeNull();
  });

  it("opens a row to its citations, evidence class and alternatives", () => {
    render({ ...PAYLOAD, findings: [FINDING] });
    openRow();
    const text = container.querySelector(".plan-finding")?.textContent ?? "";
    for (const part of ["joint missing", "declared joint", "model/arm.urdf", "model owner", "declare joint", "use elbow joint"]) expect(text).toContain(part);
    expect(container.querySelector(".plan-finding [data-kind]")?.getAttribute("data-kind")).toBe("model");
    render({ ...PAYLOAD, findings: [{ ...FINDING, source: null, witness: null }] });
    expect(container.querySelector(".plan-finding")?.textContent).toContain("no source recorded");
    expect(container.querySelector(".plan-finding")?.textContent).toContain("Checked byno name on record");
    expect(container.querySelector(".plan-finding")?.textContent).not.toContain("Checked byunknown");
    render({ ...PAYLOAD, findings: [{ ...FINDING, witness: "w0" }] });
    expect(container.querySelector(".plan-finding")?.textContent).toContain("Checked bynone named (declared, not measured)");
  });

  it("jumps to the docs only through the quiet View citation button", () => {
    const onSelectFinding = vi.fn();
    render({ ...PAYLOAD, findings: [FINDING] }, { onSelectFinding });
    openRow();
    const cite = [...container.querySelectorAll("button")].find((b) => b.textContent === "View citation")!;
    expect(cite.className).toContain("kit-btn-quiet");
    act(() => cite.click());
    expect(onSelectFinding).toHaveBeenCalledWith(FINDING);
  });
});

describe("PlanInput", () => {
  const picked = { path: "/plans/pick-and-place.yaml", payload: PAYLOAD };

  it("one Panel: Choose plan shows the file chip, the verdict pill and the rows", async () => {
    const onPlan = vi.fn();
    act(() => root.render(<PlanInput onChoosePlan={async () => picked} payload={null} onPlan={onPlan} />));
    expect(container.querySelector(".kit-panel-title")?.textContent).toBe("Plan");
    expect(container.querySelector(".kit-filepick .kit-cli")).toBeNull();
    await act(async () => container.querySelector<HTMLButtonElement>(".kit-filepick button")!.click());
    expect(onPlan).toHaveBeenCalledWith(PAYLOAD);
    expect(container.querySelector(".kit-filepick .kit-cli-text")?.textContent).toBe("pick and place plan");
    expect(container.querySelector(".kit-filepick .kit-cli")?.getAttribute("title")).toBe("pick-and-place.yaml");
    act(() => root.render(<PlanInput onChoosePlan={async () => picked} payload={PAYLOAD} onPlan={onPlan} />));
    expect(container.querySelector(".verdict-word .kit-pill")?.textContent).toBe("Not scored");
    expect(container.querySelector(".plan-outcome-reason")?.textContent).toBe(PAYLOAD.steps?.[0]?.not_scored_reason);
    expect(container.querySelector(".titlebar, .mode-tabs")).toBeNull();
  });

  it("with no plan the empty state says what a plan is and offers Start a plan; pressing it asks the engine once and the page shows the plan", async () => {
    const onPlan = vi.fn();
    const onStartPlan = vi.fn().mockResolvedValue({ path: "/r/lockwire.plan.yaml", payload: PAYLOAD, written: true });
    act(() => root.render(<PlanInput onChoosePlan={async () => null} onStartPlan={onStartPlan} payload={null} onPlan={onPlan} />));
    expect(container.querySelector(".kit-empty")?.textContent).toContain("A plan is a file listing the moves you want");
    const start = [...container.querySelectorAll("button")].find((b) => b.textContent === "Start a plan")!;
    await act(async () => start.click());
    expect(onStartPlan).toHaveBeenCalledTimes(1);
    expect(onPlan).toHaveBeenCalledWith(PAYLOAD);
    expect(container.querySelector(".kit-filepick .kit-cli-text")?.textContent).toBe("lockwire plan");
    expect(container.textContent).not.toContain("already beside");
    expect(container.querySelector("[role=status].plan-total")?.textContent).toBe("Started with one example step. Edit it to match the moves you want.");
  });

  it("a plan file that was already there is opened and the page says so", async () => {
    const onStartPlan = vi.fn().mockResolvedValue({ path: "/r/lockwire.plan.yaml", payload: PAYLOAD, written: false });
    act(() => root.render(<PlanInput onChoosePlan={async () => null} onStartPlan={onStartPlan} payload={null} onPlan={vi.fn()} />));
    await act(async () => [...container.querySelectorAll("button")].find((b) => b.textContent === "Start a plan")!.click());
    expect(container.textContent).toContain("Opened the plan that was already beside this robot.");
    expect(container.textContent).not.toContain("Started with one example step");
  });

  it("a plan with no steps says so in one line", () => {
    const empty = { ...PAYLOAD, steps: [], findings: [{ ...FINDING, quantity: "plan/steps", severity: "not_scored" }] } as never;
    act(() => root.render(<PlanInput onChoosePlan={async () => null} payload={empty} onPlan={vi.fn()} />));
    expect(container.textContent).toContain("This plan has no steps yet. Add a step to check it.");
  });

  it("a GO with a not-scored step says so next to the verdict", () => {
    act(() => root.render(<PlanInput onChoosePlan={async () => null} payload={{ ...PAYLOAD, verdict: "GO" }} onPlan={vi.fn()} />));
    expect(container.querySelector(".verdict-word")?.textContent).toContain("1 step not scored");
  });

  it("the plan result is named for the plan, never a bare GO that reads as the robot verdict", () => {
    const word = (verdict: string) => { act(() => root.render(<PlanInput onChoosePlan={async () => null} payload={{ ...PAYLOAD, verdict } as never} onPlan={vi.fn()} />)); return container.querySelector(".verdict-word")!.textContent; };
    expect([word("GO"), word("NO-GO")]).toEqual([expect.stringMatching(/^Plan passes/), "Plan fails"]);
  });

  it("planName never doubles or leads with a space", () => {
    expect(["plan.yaml", "plan-.yaml", ".yaml", "plan-x500.yaml"].map((f) => planName(f))).toEqual(["Plan", "Plan", "Plan", "x500 plan"]);
    expect(planName("plan-x500.yaml", "X500")).toBe("X500 plan");
  });

  it("removing the file chip clears the result", async () => {
    const onPlan = vi.fn();
    act(() => root.render(<PlanInput onChoosePlan={async () => picked} payload={null} onPlan={onPlan} />));
    await act(async () => container.querySelector<HTMLButtonElement>(".kit-filepick button")!.click());
    act(() => container.querySelector<HTMLButtonElement>('[title="Remove file"]')!.click());
    expect(onPlan).toHaveBeenLastCalledWith(null);
    expect(container.querySelector(".kit-filepick .kit-cli")).toBeNull();
  });

  it("shows a rejection as an error Notice and stays ready to retry", async () => {
    const onChoosePlan = vi.fn().mockRejectedValueOnce(new Error("plan refused")).mockResolvedValue(picked);
    const onPlan = vi.fn();
    act(() => root.render(<PlanInput onChoosePlan={onChoosePlan} payload={null} onPlan={onPlan} />));
    await act(async () => container.querySelector<HTMLButtonElement>(".kit-filepick button")!.click());
    expect(container.querySelector(".kit-notice-error")?.textContent).toContain("plan refused");
    await act(async () => container.querySelector<HTMLButtonElement>(".kit-filepick button")!.click());
    expect(onPlan).toHaveBeenCalledWith(PAYLOAD);
    expect(container.querySelector(".kit-notice-error")).toBeNull();
  });

  it("keeps the picker and no verdict when selection is cancelled", async () => {
    const onChoosePlan = vi.fn().mockResolvedValue(null);
    act(() => root.render(<PlanInput onChoosePlan={onChoosePlan} payload={null} onPlan={vi.fn()} />));
    await act(async () => container.querySelector<HTMLButtonElement>(".kit-filepick button")!.click());
    expect(container.querySelector(".kit-filepick button")?.textContent).toBe("Choose plan");
    expect(container.querySelector(".verdict-word")).toBeNull();
  });
});

describe("PlanFace motion preview", () => {
  // One joint, 0.1 s steps: torque crosses its 9 N·m limit at 0.2 s; speed and acceleration never do.
  const MOTION: PlanPayload = {
    ...PAYLOAD,
    motion: {
      time_s: [0, 0.1, 0.2, 0.3],
      joints: [{ name: "elbow", velocity: [0, 0.4, 0.8, 1], acceleration: [0, 3, 3, 0], torque: [2, 7, 12.5, 4],
        velocity_limit: 2, acceleration_limit: 4, torque_limit: 9 }],
    },
  };
  const chart = (title: string) => [...container.querySelectorAll(".chart")].find((c) => c.querySelector(`[aria-label="${title}"]`))!;
  const column = (title: string) => [...chart(title).querySelectorAll(`table[aria-label="${title}, data"] tbody tr td:nth-child(2)`)].map((td) => td.textContent);

  it("plots each quantity on its own axis: torque holds torque values, not speed", () => {
    setUnits({ angle: "rad" });
    render(MOTION);
    expect(column("Torque needed")).toEqual(["2", "7", "12.5", "4"]);
    expect(column("Speed")).toEqual(["0", "0.4", "0.8", "1"]);
    expect(chart("Torque needed").textContent).toContain("elbow (N·m)");
  });

  it("draws each joint's own limit and names the first sample that crosses it", () => {
    render(MOTION);
    expect(chart("Torque needed").querySelector(".sr-only[aria-label='Torque needed, limits and bands']")?.textContent).toContain("elbow limit: max limit 9 N·m");
    expect(container.textContent).toContain("Torque needed goes over its limit first at 0.2 s: elbow reaches 12.5 N·m, its limit is 9 N·m.");
    expect(container.textContent).toContain("Speed stays inside every limit.");
  });

  it("moves the Now marker on every chart when the scrub bar moves, and shows nothing without a motion", () => {
    render(MOTION);
    const bar = container.querySelector<HTMLInputElement>("input[aria-label='Move to a time']")!;
    const nowOf = () => [...container.querySelectorAll(".sr-only li")].filter((li) => li.textContent!.startsWith("Now")).map((li) => li.textContent);
    expect(nowOf()).toHaveLength(3);
    const before = nowOf()[0];
    act(() => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(bar, "0.2"); bar.dispatchEvent(new Event("input", { bubbles: true })); });
    expect(nowOf()[2]).not.toBe(before);
    render(PAYLOAD);
    expect(container.querySelector(".plan-motion")).toBeNull();
  });
});

describe("planName", () => {
  it("drops the .plan the starter's file name carries", () => {
    expect([planName("/r/arm.plan.yaml"), planName("/r/lockwire.plan.yaml"), planName("plan-x500.yaml")]).toEqual(["arm plan", "lockwire plan", "x500 plan"]);
  });
});
