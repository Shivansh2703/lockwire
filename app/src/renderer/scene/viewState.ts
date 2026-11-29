/**
 * VIEW-1: what the person has done to the 3D view (hidden parts, only-these parts, see-through,
 * wireframe, frames, centre of mass). View state only: it is never sent anywhere or written to the
 * lockfile. One tiny store, like `designView.ts`, so the View menu, the keys and the canvas agree.
 */
import { useSyncExternalStore } from "react";

import type { RobotJoint, WiringWire } from "../../shared/api.gen";
import type { ScenePart } from "./buildScene";
import type { CameraView } from "../shortcuts";
import { getSelectedGroup, getSelectedPartId } from "./selectionStore";

/** An older revision laid over this one. Drawn only; the Pro diff fills it, nothing else writes it. */
export interface Comparison {
  /** The older revision's sha: which history row is showing. */
  sha: string;
  /** The older revision's parts; `mark` is null for a part that did not move (drawn plain). */
  ghost: { part: ScenePart; mark: "moved" | "removed" | null }[];
  wires: { added: string[]; removed: WiringWire[] };
  /** Mass change, in plain numbers, ready to show. */
  mass: { total: string | null; parts: string[] };
}
export interface ViewState { hidden: string[]; only: string[]; seeThrough: boolean; wireframe: boolean; frames: boolean; com: boolean; ortho: boolean;
  /** POSE-1: each posed joint's value, radians or metres. For viewing only; never written anywhere. */
  pose: Record<string, number>;
  /** SHOW-POSE: which finding's worst pose is on screen, and the pose drawn right now (eased); null when none. `pose` stays the person's own and is never written while this is set. */
  shown: { key: string; pose: Record<string, number> } | null;
  /** The version diff, or null. */
  compare: Comparison | null }
export type ViewAction = "hide" | "only" | "seeThrough" | "wireframe" | "frames" | "ortho" | "showAll";

const INITIAL: ViewState = { hidden: [], only: [], seeThrough: false, wireframe: false, frames: false, com: true, ortho: false, pose: {}, shown: null, compare: null };
let state = INITIAL;
const listeners = new Set<() => void>();
const set = (next: ViewState) => { state = next; for (const l of listeners) l(); };

export const getViewState = (): ViewState => state;
export const useViewState = (): ViewState => useSyncExternalStore((l) => { listeners.add(l); return () => listeners.delete(l); }, getViewState);

/** True when anything differs from the plain view (what "Show everything" would undo). */
export const viewChanged = (v: ViewState): boolean => !!(v.hidden.length || v.only.length || v.seeThrough || v.wireframe || v.frames || v.ortho || !v.com || isPosed(v) || !!v.compare);

const selection = (): string[] => getSelectedGroup()?.members ?? (getSelectedPartId() ? [getSelectedPartId()!] : []);
const flip = (list: string[], ids: string[]) => (ids.every((i) => list.includes(i)) ? list.filter((i) => !ids.includes(i)) : [...new Set([...list, ...ids])]);

/** Run one View action; the menu and the keys both come through here. */
export function viewAction(a: ViewAction): void {
  const ids = selection();
  if (a === "hide" && ids.length) set({ ...state, hidden: flip(state.hidden, ids) });
  else if (a === "only" && ids.length) set({ ...state, only: flip(state.only, ids) });
  else if (a === "seeThrough") set({ ...state, seeThrough: !state.seeThrough });
  else if (a === "wireframe") set({ ...state, wireframe: !state.wireframe });
  else if (a === "frames") set({ ...state, frames: !state.frames });
  else if (a === "ortho") set({ ...state, ortho: !state.ortho });
  else if (a === "showAll") { stopEase(); set(INITIAL); }
}
/** GAP-views: the menu asks the mounted 3D view to look from here (the keys reach the same place). */
export const CAMERA_VIEW_EVENT = "lockwire-camera-view";
export const cameraView = (v: CameraView): void => { window.dispatchEvent(new CustomEvent(CAMERA_VIEW_EVENT, { detail: v })); };
export const setCentreOfMass = (com: boolean): void => set({ ...state, com });

/** The part ids to keep drawn: GRAPH-1's list and the person's "only" list together (both apply). null keeps all. */
export function keepIds(graph: string[] | null, only: string[]): string[] | null {
  if (!only.length) return graph;
  return graph ? graph.filter((id) => only.includes(id)) : only;
}

/** GRAPH-2: keep only these parts (the graph's "only these"); an empty list brings everything back. */
export const setOnlyParts = (ids: string[]): void => set({ ...state, only: [...new Set(ids)] });

/** POSE-1: the joints a slider can move, and how far (radians or metres). A joint with no declared limit gets a plain half turn, or 100 mm. */
export const isMovable = (j: Pick<RobotJoint, "type">): boolean => j.type === "revolute" || j.type === "continuous" || j.type === "prismatic";
export const poseRange = (j: Pick<RobotJoint, "type" | "lower" | "upper">): [number, number] => {
  const wide = j.type === "prismatic" ? 0.1 : Math.PI;
  return [j.lower ?? -wide, j.upper ?? wide];
};
/** What the 3D view draws: a finding's shown pose when there is one, else the person's own. */
export const displayedPose = (v: ViewState): Record<string, number> => v.shown?.pose ?? v.pose;
export const isPosed = (v: ViewState): boolean => Object.keys(displayedPose(v)).length > 0;

/** Pose one joint, held inside its limits. Zero drops it from the pose. */
export function setJointPose(j: Pick<RobotJoint, "name" | "type" | "lower" | "upper">, q: number): void {
  const [lo, hi] = poseRange(j);
  const v = Math.min(hi, Math.max(lo, q));
  stopEase();
  const { [j.name]: _drop, ...rest } = state.pose;
  set({ ...state, shown: null, pose: v === 0 ? rest : { ...rest, [j.name]: v } }); // a slider moved by hand is the person's pose again
}
/** Lay an older revision over this one (null clears it). */
export const setComparison = (compare: Comparison | null): void => set({ ...state, compare });
export const zeroPose = (): void => { stopEase(); set({ ...state, pose: {}, shown: null }); };

let ease = 0;
const stopEase = (): void => { if (ease) cancelAnimationFrame(ease); ease = 0; };
/** Ease what is drawn to `to` and then run `done` (a short ease; straight there when the system asks for reduced motion). Zero drops a joint, as setJointPose does. Writes only `shown`, never the person's pose. */
function easeTo(to: Record<string, number>, done?: () => void, ms = 500): void {
  stopEase();
  const from = displayedPose(state), names = [...new Set([...Object.keys(from), ...Object.keys(to)])];
  const at = (t: number): Record<string, number> => Object.fromEntries(names.flatMap((n) => { const v = t >= 1 ? to[n] ?? 0 : (from[n] ?? 0) + ((to[n] ?? 0) - (from[n] ?? 0)) * t; return v === 0 ? [] : [[n, v]]; }));
  const draw = (pose: Record<string, number>) => { if (state.shown) set({ ...state, shown: { ...state.shown, pose } }); };
  if (window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) { draw(at(1)); done?.(); return; }
  const t0 = performance.now();
  const step = (now: number): void => {
    const t = Math.min(1, (now - t0) / ms);
    draw(at(t < 0.5 ? 2 * t * t : 1 - 2 * (1 - t) * (1 - t)));
    if (t < 1) ease = requestAnimationFrame(step); else { ease = 0; done?.(); }
  };
  ease = requestAnimationFrame(step);
}
const TURN = 2 * Math.PI;
/**
 * The joints (name -> radians) a finding's worst pose (degrees) sets, drawn as the same orientation by the shortest turn from `near`
 * (the person's drawn pose): the equivalent angle (whole turns added or taken) inside the joint's limits that is nearest `near`;
 * with none inside, the angle held to the nearer limit. A joint with no declared limit takes the equivalent angle nearest `near`.
 * Joints the model lacks, or that do not turn, are left out.
 */
export function poseTarget(deg: Record<string, number>, joints: Pick<RobotJoint, "name" | "type" | "lower" | "upper">[], near: Record<string, number> = {}): Record<string, number> {
  const out: Record<string, number> = {};
  for (const j of joints) {
    if (!(j.name in deg) || !isMovable(j) || j.type === "prismatic") continue;
    const q = (deg[j.name]! * Math.PI) / 180, at = near[j.name] ?? 0, [lo, hi] = poseRange(j);
    if (j.lower == null || j.upper == null) { out[j.name] = q + TURN * Math.round((at - q) / TURN); continue; }
    const inside: number[] = [];
    for (let n = Math.ceil((lo - q) / TURN); q + n * TURN <= hi; n++) inside.push(q + n * TURN);
    out[j.name] = inside.length ? inside.reduce((a, b) => (Math.abs(b - at) < Math.abs(a - at) ? b : a)) : Math.min(hi, Math.max(lo, q));
  }
  return out;
}
/** SHOW-POSE: ease the 3D robot to `target` (the joints it names; the rest stay as the person drew them). The person's own pose is untouched. */
export function showPose(key: string, target: Record<string, number>): void {
  set({ ...state, shown: { key, pose: displayedPose(state) } });
  easeTo({ ...state.pose, ...target });
}
/** Ease back to the pose the person drew, then drop the shown pose. */
export function backToDrawn(): void {
  if (!state.shown) return;
  easeTo(state.pose, () => set({ ...state, shown: null }));
}
/** 054-159: hidden and only-these parts name this robot's parts; another robot must not inherit them. */
export const clearPartViews = (): void => set({ ...state, hidden: [], only: [] });
