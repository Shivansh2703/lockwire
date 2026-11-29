/** The drawn link follows every new payload, not the one present at load. */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import * as THREE from "three";

vi.mock("three", async () => {
  const actual = await vi.importActual<typeof import("three")>("three");
  class FakeWebGLRenderer {
    domElement: HTMLCanvasElement;
    constructor(params: { canvas: HTMLCanvasElement }) { this.domElement = params.canvas; }
    setSize() {}
    setPixelRatio() {}
    render() {}
    dispose() {}
  }
  return { ...actual, WebGLRenderer: FakeWebGLRenderer };
});
vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
window.matchMedia = (() => ({ addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
vi.stubGlobal("requestAnimationFrame", () => 0);
vi.stubGlobal("cancelAnimationFrame", () => {});

import FIVEBAR from "./fixtures/fivebar-scene.json"; // engine page payload for tests/fixtures/fivebar.sdf (joints, closing_joints, links)

const { RobotView } = await import("./RobotView");
const { useScene } = await import("./Canvas");

const ROT = [1, 0, 0, 0, 1, 0, 0, 0, 1];
const links = (length: number) => [{ name: "arm", position: [0, 0, 0], solids: [{ kind: "cylinder", radius: 0.02, length, position: [0, 0, 0.1], rotation: ROT }] }] as never;

describe("RobotView link primitives", () => {
  it("test_a_size_changed_after_load_redraws_the_link_and_a_new_shape_appears", () => {
    let ctx!: ReturnType<typeof useScene>;
    const Grab = () => { ctx = useScene(); return null; };
    const root = createRoot(document.createElement("div"));
    const show = (l: unknown) => act(() => root.render(<RobotView sceneKey="k" links={l as never}><Grab /></RobotView>));
    const length = () => new THREE.Box3().setFromObject(ctx.meshes.find((m) => m.userData.primitive)!).getSize(new THREE.Vector3()).z;
    show([]);
    expect(ctx.meshes).toHaveLength(0);
    show(links(0.22));
    expect(length()).toBeCloseTo(0.22);
    show(links(0.3));
    expect(length()).toBeCloseTo(0.3);
    expect(ctx.meshes.filter((m) => m.userData.primitive)).toHaveLength(1);
    show([]);
    expect(ctx.meshes).toHaveLength(0);
    act(() => root.unmount());
  });
});

describe("RobotView closing joint", () => {
  it("draws a five-bar's closing joint like every other joint: six joint markers", () => {
    let ctx!: ReturnType<typeof useScene>;
    const Grab = () => { ctx = useScene(); return null; };
    const root = createRoot(document.createElement("div"));
    act(() => root.render(<RobotView sceneKey="fivebar" joints={FIVEBAR.joints as never} closing={FIVEBAR.closing_joints as never} links={FIVEBAR.links as never}><Grab /></RobotView>));
    const markers = ctx.meshes.filter((m) => m.userData.partId && !m.userData.bone && !m.userData.ring);
    expect(markers.map((m) => m.userData.partId).sort()).toEqual(["a", "b", "closure", "knee", "link", "tail"]);
    const pin = markers.find((m) => m.userData.partId === "closure")!;
    expect(pin.position.toArray().map((v) => +v.toFixed(6))).toEqual([0.06, 0, -0.04]); // where the file puts the pin
    expect(pin.geometry.type).toBe(markers.find((m) => m.userData.partId === "knee")!.geometry.type);
    expect(ctx.meshes.some((m) => m.userData.ring && m.userData.partId === "closure")).toBe(true);
    act(() => root.unmount());
  });
});
