/**
 * A drop stores mount_xyz in the frame's own axes: the engine draws a mounted part at origin + R * mount_xyz
 * (R = the link row's `rotation`, row-major, robot frame), so the drop stores R^T * (hit - origin).
 * The rows and world points below are the engine's own (tests/test_page.py checks the file is current).
 */
import { describe, expect, it } from "vitest";

import type { RobotLink } from "../../shared/api.gen";
import { validatePagePayload } from "../../main/pagePayload";
import recordedArm from "../../main/page-rotated-link.recorded.json"; // the engine's whole page reply for an arm whose forearm is turned 90 degrees about z
import cases from "./fixtures/rotated-links.recorded.json";
import { dropEdit } from "./placeOnBody";

const prov = { contract: "c.yaml", source: "placed in the app", witness: "me", expected_revision: "r1" };
type Case = { links: RobotLink[]; frame: string; mount: number[]; world: number[] };
const argsOf = (r: ReturnType<typeof dropEdit>) => (r as { args: { offset: number[]; on: string } }).args;

describe("a drop on a rotated link", () => {
  // hand-checked: the point (0.1, 0.2, 0.3) in the link's own axes; the engine's world point for it is in the file
  it.each(Object.entries(cases as Record<string, Case>))("%s: the stored mount point is the one the engine draws at the drop point", (_name, c) => {
    const args = argsOf(dropEdit("dev.new", { id: c.frame, point: c.world }, { joints: [], links: c.links }, prov));
    expect(args.on).toBe(c.frame);
    expect(args.offset.length).toBe(3);
    args.offset.forEach((v, i) => expect(Math.abs(v - c.mount[i]!)).toBeLessThanOrEqual(1e-4)); // the request rounds to 0.1 mm
  });

  it("the engine's whole page reply opens, and a drop on its turned forearm joint stores the point in the forearm's axes", () => {
    const page = validatePagePayload(recordedArm);
    const forearm = page.links.find((l) => l.name === "forearm")!;
    expect(forearm.rotation![1]).toBeCloseTo(-1, 6); // the forearm's y axis points along robot x
    const elbow = page.joints.find((j) => j.child === "forearm")!;
    // origin (0.12, 0, 0.01); the point (0.1, 0.2, 0.3) in the forearm's axes is at origin + (-0.2, 0.1, 0.3)
    const args = argsOf(dropEdit("dev.new", { id: "elbow", point: [-0.08, 0.1, 0.31] }, page, prov));
    expect([args.on, ...args.offset]).toEqual([elbow.child, 0.1, 0.2, 0.3]);
  });

  it("an older reply (no rotation on any link) still opens, and a drop stores the plain difference as before", () => {
    const old = { ...recordedArm, links: recordedArm.links.map(({ rotation: _r, ...rest }) => rest) };
    const page = validatePagePayload(old);
    expect(page.links.every((l) => l.rotation === undefined)).toBe(true);
    const args = argsOf(dropEdit("dev.new", { id: "forearm", point: [0.2, 0.1, 0.4] }, page, prov));
    expect(args.offset).toEqual([0.08, 0.1, 0.39]);
  });

  it("an unrotated link stores the hit minus the origin", () => {
    const args = argsOf(dropEdit("dev.new", { id: "upper-arm", point: [0.1, 0.2, 0.3] }, validatePagePayload(recordedArm), prov));
    expect(args.offset).toEqual([0.1, 0.2, 0.29]);
  });
});
