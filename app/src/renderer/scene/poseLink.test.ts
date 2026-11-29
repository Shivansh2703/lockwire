import { describe, expect, it } from "vitest";

import { linkResolver, movingJoints } from "./poseLink";

// the bundled quadruped: its glb names bodies "front-left-upper-leg", its lock names the links FL_UPPER_LEG
const j = (name: string, parent: string, child: string) => ({ name, parent, child });
const LEG = [j("FL_HAA", "base_link", "FL_SHOULDER"), j("FL_HFE", "FL_SHOULDER", "FL_UPPER_LEG"), j("FL_KFE", "FL_UPPER_LEG", "FL_LOWER_LEG")];

describe("a mesh file's own body names reach their link", () => {
  it("front-left-upper-leg is FL_UPPER_LEG; hind-right-lower-leg is HR_LOWER_LEG; an exact name is itself", () => {
    const at = linkResolver([...LEG, j("HR_KFE", "HR_UPPER_LEG", "HR_LOWER_LEG")]);
    expect(at("front-left-upper-leg")).toBe("FL_UPPER_LEG");
    expect(at("hind-right-lower-leg")).toBe("HR_LOWER_LEG");
    expect(at("FL_SHOULDER")).toBe("FL_SHOULDER");
    expect(at("body")).toBeUndefined();
  });
  it("ignores a trailing _link or _body (the humanoid's left_hip_roll_link is left_hip_roll_body), and two links of one reading are no link", () => {
    expect(linkResolver([j("a", "torso", "left_hip_roll_body")])("left_hip_roll_link")).toBe("left_hip_roll_body");
    expect(linkResolver([j("a", "torso", "arm_link"), j("b", "torso", "arm_body")])("arm")).toBeUndefined();
  });
});

describe("movingJoints: the joints that move something drawn", () => {
  const mesh = (node: string) => ({ node });
  it("a mesh scene whose bodies reach the links moves the joints above them; one whose names fit no link moves none", () => {
    expect(movingJoints(LEG, [], [mesh("front-left-lower-leg")]).map((x) => x.name)).toEqual(["FL_HAA", "FL_HFE", "FL_KFE"]);
    expect(movingJoints(LEG, [], [mesh("body"), mesh("something-else")])).toEqual([]);
  });
  it("a link with a drawn shape counts, and a skeleton-only view moves every joint", () => {
    expect(movingJoints(LEG, [{ name: "FL_UPPER_LEG", solids: [{}] as never }], []).map((x) => x.name)).toEqual(["FL_HAA", "FL_HFE"]);
    expect(movingJoints(LEG, [{ name: "FL_UPPER_LEG", solids: [] }], [])).toEqual(LEG);
  });
});
