/**
 * Which link a drawn body rides on, so the pose can move it. A body named for a link exactly is that link's.
 * A mesh model file often names its bodies its own way ("front-left-upper-leg" for FL_UPPER_LEG, "left_hip_roll_link"
 * for left_hip_roll_body): the same name once case, separators, a leading front/hind + left/right (as f/h + l/r) and a
 * trailing _link or _body are ignored. A name that fits no link, or two, is no link's and the body stays put.
 */
import type { RobotJoint, RobotLink } from "../../shared/api.gen";

const key = (s: string): string =>
  s.toLowerCase().replace(/[^a-z0-9]+/g, "_")
    .replace(/^(front|hind|rear|back)_(left|right)_/, (_, a: string, b: string) => `${a === "front" ? "f" : "h"}${b[0]}_`)
    .replace(/_(link|body)$/, "");

/** A function from a body's name to the link it rides on (undefined when none). */
export function linkResolver(joints: Pick<RobotJoint, "parent" | "child">[]): (name: string | null | undefined) => string | undefined {
  const names = new Set(joints.flatMap((j) => [j.parent, j.child]));
  const byKey = new Map<string, string | null>();
  for (const n of names) byKey.set(key(n), byKey.has(key(n)) ? null : n);
  return (name) => (!name ? undefined : names.has(name) ? name : byKey.get(key(name)) ?? undefined);
}

/**
 * The joints that move something drawn: the joints above a link that has a drawn body (a primitive shape, or a mesh part
 * that resolves to it). With nothing drawn but the skeleton, every joint moves it. Used to offer "Show this pose" only
 * where the 3D view can show it.
 */
export function movingJoints<J extends Pick<RobotJoint, "name" | "parent" | "child">>(
  joints: J[], links: Pick<RobotLink, "name" | "solids">[], parts: { mount_frame?: string | null; node: string }[],
): J[] {
  const link = linkResolver(joints);
  const bodies = [...links.filter((l) => l.solids?.length).map((l) => l.name), ...parts.map((p) => link(p.mount_frame ?? p.node) ?? "")];
  if (!bodies.some(Boolean) && !parts.length) return joints;
  const byChild = new Map(joints.map((j) => [j.child, j]));
  const moving = new Set<string>();
  for (const b of bodies) for (let j = byChild.get(b), n = 0; j && n < joints.length; j = byChild.get(j.parent), n++) moving.add(j.name);
  return joints.filter((j) => moving.has(j.name));
}
