import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { PAGE_WITH_SCENE, PLAN, goMode, mockMatchMedia, picked } from "./App.testkit";
import type { PagePayload, PlanPayload } from "../shared/api.gen";
import { X500_CHECK_PAYLOAD } from "./checkFace.fixture";
import { applyHighlight, focusCamera } from "./scene/robotScene";
import { getSelectedPartId, setSelectedPartId } from "./scene/selectionStore";
import fivebarPage from "./fivebar.page.recorded.json"; // the engine's whole page reply for the five-bar example (tests/fixtures/fivebar.sdf)

// The named things in the five tabs act. The canvas stub draws one pick button per part
// so a "3D pick" can be clicked like the real one (store first, then onPick).
vi.mock("./scene/Canvas", async () => {
  const store = await vi.importActual<typeof import("./scene/selectionStore")>("./scene/selectionStore");
  return {
    Canvas: ({ children, parts = [], onPick }: { children?: React.ReactNode; parts?: { id: string }[]; onPick?: (id: string) => void }) => (
      <div data-testid="scene-canvas">
        {parts.map((p) => <button key={p.id} type="button" data-pick={p.id} onClick={() => { store.setSelectedPartId(p.id); onPick?.(p.id); }} />)}
        {children}
      </div>
    ),
    useScene: () => ({ meshes: [] }),
  };
});
vi.mock("./scene/robotScene", async (orig) => ({ ...(await orig<typeof import("./scene/robotScene")>()), applyHighlight: vi.fn(), applyDim: vi.fn(), focusCamera: vi.fn() }));

const part = (id: string, label: string) => ({ ...(PAGE_WITH_SCENE.scene as { parts: object[] }).parts[0], id, node: id, name: label, group: { id, label, kind: "device" } });
const CARD = {
  ...X500_CHECK_PAYLOAD.cards[0]!,
  severity: "violation" as const, shape: "power/rail", title: "Rail 5 V overloaded", quantity: "budgets/bud.power.5v", owner: "power-integration",
  observed: { value: 9, unit: "W", kind: "derived" as const, by: "x" }, whole: false,
  // The engine's real move sentence names the device first; the typed `rail` is where the click goes.
  alternatives: [{ text: "move 'dev.cam' to rail 'rail.telem' (2.60 W free); clears the overload", value: 2.6, unit: "W", kind: "derived-by-check_budgets", rail: "rail.telem", device: "dev.cam" }],
  instead: [{ text: "Move Camera to Telem rail (2.60 W free), clears the overload", kind: "derived", rail: "rail.telem", device: "dev.cam" }],
  targets: [{ kind: "rail" as const, id: "rail.5v", label: "Rail 5 V", parts: ["rail.5v", "dev.cam"] }, { kind: "device" as const, id: "dev.cam", label: "Camera", parts: ["dev.cam"] }],
};
const PAGE = {
  ...PAGE_WITH_SCENE,
  cards: [CARD],
  scene: { ...(PAGE_WITH_SCENE.scene as object), parts: [part("dev.cam", "Camera"), part("rail.5v", "Rail 5 V"), part("rail.telem", "Telem")], labels: [{ part: "dev.cam", title: "Rail 5 V overloaded" }] },
  faces: { ...PAGE_WITH_SCENE.faces, reference: { ...PAGE_WITH_SCENE.faces.reference, drawers: [{ title: "Sheets", provenance: "", cli_line: "lockwire describe", content: "| rail | fed from |\n| --- | --- |\n| Rail 5 V | Camera |" }] } },
} as unknown as PagePayload;
const row = (path: string, group: string, short: string) => ({ path, label: short, group, short, unit: "W", kind: "declared" as const, value: 1, provenance: null });
const FORM = { revision: "revision", rows: [row("budgets/bud.power.5v/limit", "Power 5 V", "limit"), row("devices/dev.cam/power/draw", "Camera", "draw")], witness: { prefill: "Maya" } };

let container: HTMLDivElement;
let root: Root;
beforeEach(() => { mockMatchMedia(); setSelectedPartId(null); container = document.createElement("div"); document.body.appendChild(container); });
afterEach(() => { act(() => root.unmount()); container.remove(); Reflect.deleteProperty(window, "lockwire"); });

async function open(plan: PlanPayload = PLAN, page: PagePayload = PAGE, check = X500_CHECK_PAYLOAD) {
  (window as unknown as { lockwire: object }).lockwire = {
    startFromUrdf: vi.fn().mockResolvedValue(picked({ opened: true, path: "/tmp/r.yaml", payload: check, checkPayload: check })),
    getContractPage: vi.fn().mockResolvedValue(page), getDeclareForm: vi.fn().mockResolvedValue(FORM), getHistory: vi.fn().mockResolvedValue([]),
    choosePlan: vi.fn().mockResolvedValue("/tmp/plan.yaml"), checkPlan: vi.fn().mockResolvedValue(plan),
  };
  root = createRoot(container);
  act(() => root.render(<App />));
  await act(async () => [...container.querySelectorAll("button")].find((b) => b.textContent === "Open robot")!.click());
  await act(async () => {});
}
const click = (el: Element | null | undefined) => act(() => (el as HTMLElement).click());
const byLabel = (label: string) => container.querySelector(`[aria-label="${label}"]`);
const byTitle = (title: string) => container.querySelector(`.kit-link[title="${title}"]`);
const tab = (name: string) => goMode(container, name);
const activeTab = () => (container.querySelector('[role="tab"][aria-selected="true"]') ?? container.querySelector(".shell-more[data-active]"))?.textContent?.replace(" ▾", "");
const declared = () => container.querySelector(".declare-values .kit-tree-row.is-selected")?.getAttribute("data-part-id");

describe("click-through", () => {
  it("Check: a part chip lights that part; the same chip again opens it in Design", async () => {
    await open();
    click(byLabel("Show Camera"));
    expect(vi.mocked(applyHighlight).mock.lastCall?.[2]).toEqual(["dev.cam"]);
    expect(activeTab()).toBe("Check");
    click(byLabel("Show Camera"));
    expect(activeTab()).toBe("Design");
    expect(getSelectedPartId()).toBe("dev.cam");
  });

  it("Check: the observed number opens its quantity's Declare row", async () => {
    await open(); // the first problem is already open
    click(byTitle("Go to budgets/bud.power.5v"));
    expect(activeTab()).toBe("Declare");
    expect(declared()).toBe("budgets/bud.power.5v/limit");
  });

  it("Check: a not-compared row's Declare it opens Declare even with no Declare row for its quantity", async () => {
    await open(PLAN, { ...PAGE, cards: [CARD, { ...CARD, severity: "not_scored", shape: "bus", title: "Bus", quantity: "topology/buses/b/bandwidth", targets: [CARD.targets[1]] }] } as unknown as PagePayload);
    click([...container.querySelectorAll(".finding-card > .kit-btn")].find((b) => b.textContent === "Declare it"));
    expect(activeTab()).toBe("Declare");
  });

  it("Check: Compare with datasheet writes the CLI's mass budget; the result shows in the panel and as a finding (3B)", async () => {
    await open();
    const kg = (value: number) => ({ value, unit: "kg", kind: "declared" as const, by: "x" });
    const mass = { ...CARD, shape: "budget", quantity: "budgets/bud.mass/nominal", observed: kg(1.5), expected: kg(1.63), instead: [], alternatives: [] };
    const writeContract = vi.fn().mockResolvedValue({ payload: { written: true, revision: "r2" } });
    Object.assign(window.lockwire, { writeContract, openLockfile: vi.fn().mockResolvedValue({ opened: true, path: "/tmp/r.yaml", payload: X500_CHECK_PAYLOAD, checkPayload: X500_CHECK_PAYLOAD }), getContractPage: vi.fn().mockResolvedValue({ ...PAGE, cards: [mass] }) });
    click([...container.querySelectorAll(".kit-btn")].find((b) => b.textContent === "Compare with datasheet"));
    const input = byLabel("datasheet weight") as HTMLInputElement;
    act(() => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "1.63"); input.dispatchEvent(new Event("input", { bubbles: true })); });
    await act(async () => [...container.querySelectorAll(".datasheet-compare .kit-btn")].find((b) => b.textContent === "Compare")!.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    const fields = { budget_kind: "mass_total", sources: "links", nominal: "1.63 kg", tolerance_pct: 5, limit: "1.7115 kg", owner: "you" };
    expect(writeContract).toHaveBeenCalledWith({ command: "add", args: { contract: "/tmp/r.yaml", expected_revision: expect.any(String), source: "datasheet", witness: "Maya", kind: "budget", id: "bud.mass", fields } });
    const line = "Model 1.5 kg vs datasheet 1.63 kg (\u22128 %)";
    expect(container.querySelector(".datasheet-compare-result")?.textContent).toBe(line);
    expect(container.querySelector(".finding-card")?.textContent).toContain(line);
    expect([...container.querySelectorAll(".finding-card .kit-btn")].map((b) => b.textContent)).toContain("Declare it");
  });

  it("Check: a second Compare with datasheet re-declares the two numbers with no formal flag", async () => {
    await open();
    const mass = { ...CARD, shape: "budget", quantity: "budgets/bud.mass/nominal", instead: [], alternatives: [] };
    const writeContract = vi.fn().mockResolvedValueOnce({ payload: null, refusal: "budget bud.mass already exists" }).mockResolvedValue({ payload: { written: true, revision: "r2" } });
    Object.assign(window.lockwire, { writeContract, openLockfile: vi.fn().mockResolvedValue({ opened: true, path: "/tmp/r.yaml", payload: X500_CHECK_PAYLOAD, checkPayload: X500_CHECK_PAYLOAD }), getContractPage: vi.fn().mockResolvedValue({ ...PAGE, cards: [mass] }) });
    click([...container.querySelectorAll(".kit-btn")].find((b) => b.textContent === "Compare with datasheet"));
    const input = byLabel("datasheet weight") as HTMLInputElement;
    act(() => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "1.63"); input.dispatchEvent(new Event("input", { bubbles: true })); });
    await act(async () => [...container.querySelectorAll(".datasheet-compare .kit-btn")].find((b) => b.textContent === "Compare")!.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    const declares = writeContract.mock.calls.map(([r]) => r).filter((r) => r.command === "declare");
    expect(declares.map((r) => r.args.path)).toEqual(["budgets/bud.mass/nominal", "budgets/bud.mass/limit"]);
    for (const r of declares) expect(r.args).not.toHaveProperty("formal"); // a quick edit, not the Declare form
  });

  it("Check: after a swap the engine's lines show, and a GO that became NO-GO is said", async () => {
    await open(PLAN, { ...PAGE, cards: [{ ...CARD, shape: "model/joints/*/limits/effort", quantity: "model/joints/wrist/limits/effort", raw: "expected <= 1 N*m, the stall torque\n action x; in a.urdf: edit, then re-lock" }] } as PagePayload, { ...X500_CHECK_PAYLOAD, verdict: "GO" });
    Object.assign(window.lockwire, { swapPreview: vi.fn().mockResolvedValue({ joint: "wrist", current: null, load_nm: 0.15, chosen: "p", delta_g: 1, candidates: [{ id: "p", name: "P", label: "cited", status: "fit", stall_nm: 1, ratio: 3, mass_g: 5, flags: [] }], knock_on: [], notes: [] }), writeContract: vi.fn().mockResolvedValue({ refusal: null, payload: { lines: ["swapped wrist to p", "added device"] } }), openLockfile: vi.fn().mockResolvedValue({ opened: true, path: "/tmp/r.yaml", payload: X500_CHECK_PAYLOAD, checkPayload: X500_CHECK_PAYLOAD }) });
    for (const t of ["Swap", "Use this"]) await act(async () => [...container.querySelectorAll("button")].find((b) => b.textContent === t)!.click());
    expect(container.querySelector(".start-note")!.textContent).toMatch(/^swapped wrist to p\nadded device\nThe robot is now NO-GO after this swap/);
  });

  it("Check: an Instead move selects the rail it names, not the device it moves", async () => {
    await open();
    click([...container.querySelectorAll(".check-detail .kit-link")].find((b) => b.textContent?.startsWith("Move Camera")));
    expect(getSelectedPartId()).toBe("rail.telem");
  });

  it("Plan: the observed text opens the finding's Declare row", async () => {
    await open({ ...PLAN, verdict: "NO-GO", findings: [{ severity: "violation", quantity: "devices/dev.cam/power/draw", observed: "6 W", expected: "<= 5 W", action: "lower it" }] } as PlanPayload);
    tab("Plan");
    await act(async () => container.querySelector<HTMLButtonElement>(".kit-filepick button")!.click());
    click(container.querySelector(".plan-finding .kit-finding"));
    click([...container.querySelectorAll(".plan-finding .kit-link")].find((b) => b.textContent === "6 W"));
    expect(activeTab()).toBe("Declare");
    expect(declared()).toBe("devices/dev.cam/power/draw");
  });

  it("Design: the Findings count opens the card about that part in Check", async () => {
    await open();
    tab("Design");
    click(container.querySelector('[data-pick="dev.cam"]'));
    click(byTitle("Open its finding in Check"));
    expect(activeTab()).toBe("Check");
    expect(container.querySelector(".kit-finding.is-selected")?.textContent).toContain("Rail 5 V overloaded");
  });

  it("Declare: picking a part on the robot selects its row", async () => {
    await open();
    tab("Declare");
    expect(declared()).toBe("budgets/bud.power.5v/limit");
    click(container.querySelector('[data-pick="dev.cam"]'));
    expect(declared()).toBe("devices/dev.cam/power/draw");
  });

  it("Docs: a sheet cell naming a part lights it", async () => {
    await open();
    tab("Docs");
    click(byTitle("Show Camera"));
    expect(getSelectedPartId()).toBe("dev.cam");
    expect(activeTab()).toBe("Docs");
  });
});

describe("Find a part (Ctrl+F)", () => {
  const FIND_PAGE = { ...PAGE, links: [{ name: "dev.cam", position: [0, 0, 0] }] } as unknown as PagePayload;
  const find = async () => {
    act(() => { window.dispatchEvent(new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true, cancelable: true })); });
    const box = container.querySelector<HTMLInputElement>(".find-part input")!;
    act(() => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(box, "dev.cam"); box.dispatchEvent(new Event("input", { bubbles: true })); });
    act(() => { box.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true })); });
  };
  const framed = () => vi.mocked(focusCamera).mock.lastCall?.[1];

  it("Enter selects the named part and frames it", async () => {
    await open(PLAN, FIND_PAGE);
    tab("Design");
    await find();
    expect(getSelectedPartId()).toBe("dev.cam");
    expect(framed()).toEqual(["dev.cam"]);
  });

  it("finding the part that is already selected frames it again, every time", async () => {
    await open(PLAN, FIND_PAGE);
    tab("Design");
    await find();
    await find();
    expect(framed()).toEqual(["dev.cam", "dev.cam"]);
    await find();
    expect(framed()).toEqual(["dev.cam"]);
  });

  it("lists the joint that closes a loop: picking it opens the same card a click does", async () => {
    await open(PLAN, fivebarPage as unknown as PagePayload);
    tab("Design");
    act(() => setSelectedPartId("closure")); // a click in the 3D view
    const afterClick = container.querySelector(".design-face")?.textContent;
    expect(afterClick).toContain("closure");
    act(() => setSelectedPartId(null));
    act(() => { window.dispatchEvent(new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true, cancelable: true })); });
    const box = container.querySelector<HTMLInputElement>(".find-part input")!;
    act(() => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(box, "clos"); box.dispatchEvent(new Event("input", { bubbles: true })); });
    expect(container.querySelector(".find-part-none")).toBeNull();
    act(() => { box.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true })); });
    expect(getSelectedPartId()).toBe("closure");
    expect(container.querySelector(".design-face")?.textContent).toBe(afterClick);
  });
});
