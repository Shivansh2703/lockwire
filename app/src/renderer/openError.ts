// Display only: one plain line for a failed open, the raw engine text kept for a fold-out.
// A retry is offered only where it can succeed (transient failure, or a refresh that re-reads the page); the same file with no change fails the same way.
export type OpenFailure = { line: string; raw?: string; retry: boolean };

// Only the strings main/sidecar.ts really produces; loose words like "timeout" also appear in engine text.
const TRANSIENT = /the engine is not ready|the engine (stopped|could not be started)|the engine did not report ready|could not start the engine/;
// A missing mesh or package file inside the model is not "the file you opened is gone".
const MESHY = /mesh|package:\/\/|\.(stl|dae|obj|ply|glb|gltf)\b/i;
// The engine was stopped (killed or crashed) and has not been restarted: said in plain words, and gone once it is ready again.
const ENGINE_STOPPED = /^the engine is not ready \(stopped\)$/;
export const engineStopped = (raw: string): boolean => ENGINE_STOPPED.test(raw);
export const POSED_DROP = "Back to zero to place a part, or use Place on… in the part panel.";
export const SHOWN_DROP = "Back to drawn pose to place a part, or use Place on… in the part panel."; // the robot is posed only because a finding's pose is being shown
const OURS = /^(Drop on the robot|Back to (zero|drawn pose) to place a part|Lockfile was written)/;

// The engine's own sentences for a model file that is gone and a lockfile that is cut short; each already names the file and the remedy.
const RESTORABLE = /^the model file .+ is missing, so there is no verdict|not a lockfile, or cut short|may be cut short or not a lockfile|is not a Lockwire lockfile|looks cut short: its last line, lockfile_end: complete|something comes after lockfile_end: complete/;
/** True for a refusal the person can fix by restoring the file, so opening it again can help. */
export const restorable = (raw: string): boolean => RESTORABLE.test(raw);
// A cut-short lockfile can list every missing field first; the last line of the engine's reply is the one naming the file and the remedy.
const sentence = (raw: string): string => raw.split("\n").filter((l) => restorable(l)).pop() ?? raw;

export function explainOpenError(raw: string): OpenFailure {
  if (OURS.test(raw)) return { line: raw, retry: false };
  if (restorable(raw)) { const line = sentence(raw); return { line, raw: line === raw ? undefined : raw, retry: true }; }
  if (/^Opened the check, but document refresh failed/.test(raw)) {
    return { line: "The check opened, but its documents could not refresh. Open the file again to try once more.", raw, retry: true };
  }
  if (ENGINE_STOPPED.test(raw)) return { line: "Lockwire's engine is not running. Restart it, then check again.", raw, retry: true };
  if (TRANSIENT.test(raw)) return { line: raw, retry: true };
  if (/no (contract|lockfile) at /.test(raw) || /* an older engine says contract */ (/ENOENT|no such file/i.test(raw) && !MESHY.test(raw))) return { line: "That file is no longer there. Choose a different file.", raw, retry: false };
  if (/EACCES|EPERM|permission denied/i.test(raw)) return { line: "Lockwire is not allowed to read that file. Fix its permissions or choose a different file.", raw, retry: false };
  if (/invalid overwrite request/.test(raw)) return { line: "Lockwire lost track of this robot's model file. Open the lockfile again, then choose Update from model file.", raw, retry: false };
  if (/lockfile changed since it was opened/.test(raw)) return { line: "The lockfile changed on disk after it was opened. Open it again, then update.", raw, retry: false };
  return { line: "This file could not be opened as a robot model. Choose a different file.", raw, retry: false };
}
