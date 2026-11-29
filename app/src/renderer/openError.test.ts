import { describe, expect, it } from "vitest";
import { explainOpenError } from "./openError";

const MISSING = "That file is no longer there. Choose a different file.";
const DENIED = "Lockwire is not allowed to read that file. Fix its permissions or choose a different file.";
const GENERIC = "This file could not be opened as a robot model. Choose a different file.";
const REFRESH = "Opened the check, but document refresh failed: ";

describe("explainOpenError", () => {
  it.each([
    ["no lockfile at /x/arm.lock", MISSING, false],
    ["no contract at /x/arm.lock", MISSING, false], // an older engine's wording
    ["ENOENT: no such file or directory, open '/x/arm.urdf'", MISSING, false],
    ["EACCES: permission denied, open '/x/arm.urdf'", DENIED, false],
    ["ENOENT: no such file or directory, open '/x/meshes/link0.stl'", GENERIC, false],
    ["the URDF mesh is unavailable, restart the file after a timeout", GENERIC, false],
    ["the engine is not ready (starting)", "the engine is not ready (starting)", true],
    ["the engine is not ready (stopped)", "Lockwire's engine is not running. Restart it, then check again.", true],
    ["the engine stopped", "the engine stopped", true],
    ["Error invoking remote method 'start': Error: the engine could not be started", undefined, true],
    ["the engine did not report ready within 20000ms", undefined, true],
    ["could not start the engine (ENOENT); check the app installation and the engine program", undefined, true],
    ["Drop on the robot's body, or use Place on… in the part panel.", "Drop on the robot's body, or use Place on… in the part panel.", false],
    ["Back to zero to place a part, or use Place on… in the part panel.", "Back to zero to place a part, or use Place on… in the part panel.", false],
    ["Back to drawn pose to place a part, or use Place on… in the part panel.", "Back to drawn pose to place a part, or use Place on… in the part panel.", false],
    ["Lockfile was written, but opening failed: the engine is not ready (starting)", "Lockfile was written, but opening failed: the engine is not ready (starting)", false],
    ["the model file robot.urdf is missing, so there is no verdict; put it back, or re-lock from the model you have with lockwire start <your model> --force", "the model file robot.urdf is missing, so there is no verdict; put it back, or re-lock from the model you have with lockwire start <your model> --force", true],
    ["lockwire.yaml: line 30, column 1: expected ',' or ']' (not a lockfile, or cut short: restore it or run lockwire start <robot.urdf>)", "lockwire.yaml: line 30, column 1: expected ',' or ']' (not a lockfile, or cut short: restore it or run lockwire start <robot.urdf>)", true],
    ["lockwire.yaml looks cut short: its last line, lockfile_end: complete, is missing. Restore it from git. If you removed that line yourself, put it back as the last line.", "lockwire.yaml looks cut short: its last line, lockfile_end: complete, is missing. Restore it from git. If you removed that line yourself, put it back as the last line.", true],
    ["lockwire.yaml: something comes after lockfile_end: complete. Move `lockfile_end: complete` to the end of the file.", "lockwire.yaml: something comes after lockfile_end: complete. Move `lockfile_end: complete` to the end of the file.", true],
  ])("%s", (raw, line, retry) => {
    const f = explainOpenError(raw);
    if (line) expect(f.line).toBe(line);
    expect(f.retry).toBe(retry);
  });

  it("a lockfile cut short in the middle shows the one engine line that names the file and the remedy, the full reply under Details", () => {
    const raw = "lockwire.yaml: model/links is missing\nlockwire.yaml: model/joints is missing\nlockwire.yaml may be cut short or not a lockfile: restore it from version control, or make a new one with lockwire start <robot.urdf>";
    expect(explainOpenError(raw)).toEqual({ line: raw.split("\n")[2], raw, retry: true });
  });

  it("an update refused for a lost model file says so, not that the model is unreadable", () => {
    expect(explainOpenError("file:start-urdf: invalid overwrite request; choose the URDF again")).toMatchObject({
      line: "Lockwire lost track of this robot's model file. Open the lockfile again, then choose Update from model file.", retry: false });
  });

  it("an edit refused because the lockfile changed (Place on, Undo) says so, not that the model is unreadable", () => {
    expect(explainOpenError("lockfile changed since it was opened; reload before applying this edit")).toMatchObject({
      line: "The lockfile changed on disk after it was opened. Open it again, then update.", retry: false });
  });

  it("an update refused for a changed lockfile says so", () => {
    expect(explainOpenError("lockfile changed since it was opened")).toMatchObject({
      line: "The lockfile changed on disk after it was opened. Open it again, then update.", retry: false });
  });

  it("a refresh failure wins over transient words in its inner text and keeps its fold", () => {
    const raw = REFRESH + "the engine stopped (timeout)";
    const f = explainOpenError(raw);
    expect(f.line).toContain("Open the file again to try once more.");
    expect([f.retry, f.raw]).toEqual([true, raw]);
  });
});
