import { createHash } from "node:crypto";
import { existsSync, readFileSync, realpathSync, statSync, unlinkSync } from "node:fs";
import { basename, dirname, isAbsolute, join, relative, resolve } from "node:path";

import { app, dialog, ipcMain, type BrowserWindow, type IpcMainInvokeEvent } from "electron";

import type { CheckFacePayload } from "../renderer/checkFacePayload";
import { type CheckPayload, type DeclareFormPayload, type DiffPayload, type LogPayload, type PagePayload, type PlanPayload, type StartersPayload, type SwapPreviewPayload, type WhatIfPayload } from "../shared/api.gen";
import {
  PERMITTED_COMMAND_CLASSES,
  MENU_OPENED_CHANNEL,
  RUN_CHANNEL,
  SIDECAR_STATE_CHANGED_CHANNEL,
  type CommandClass,
  type StartUrdfRequest,
  type ContractWhatIfRequest,
  type SwapPreviewRequest,
  type ContractPageRequest,
  type DeclareFormRequest,
  type DiffRequest,
  type HistoryRefusal,
  type HistoryRequest,
  type PlanRequest,
  type ContractUndoRequest,
  type ContractWriteRequest,
} from "../shared/ipc-contract";
import { handleApply, handleCancel, handleSend, handleSettingsGet, handleSettingsSet, handleShowFinding } from "./assistant";
import { withShown } from "./assistantShow";
import { checkPayloadToFace } from "./checkPayload";
import { pickNewRobotLocation, pickRobot } from "./dialogs";
import { savePicture } from "./exports";
import { printPart } from "./printPart";
import { asRequest, currentRobot, noteOpened, setCurrentRobot, shownRefusalOnly } from "./menuState";
import { ownWrite, watchIncluded } from "./outsideEdit";
import { hasOnlyKeys, hasStrings, isRecord, isStringArray, runSidecarCommand, samePlace, type SidecarRunReply } from "./ipcKit";
import {
  validateCheckPayload,
  validateStartPayload,
  validateStartersPayload,
  validateDeclareFormPayload,
  validateDiffPayload,
  validateEditPayload,
  validateLogPayload,
  validatePagePayload,
  validatePlanPayload,
  validateWhatIfPayload,
  validateSwapPreviewPayload,
} from "./pagePayload";
import { handleTerminalKill, handleTerminalResize, handleTerminalStart, handleTerminalWrite } from "./terminal";
import { proMain } from "./proRegistry";
import { rendererUrl } from "./renderer-protocol";
import { callSidecar, getSidecarState, onSidecarState, startSidecar, type SidecarState } from "./sidecar";

type ContractEditArgs = { path: string; contents: string };
type ProbeArgs = { probe: string };
type RobotCommandArgs = { commandName: string; params?: Record<string, unknown> };

function isContractEditArgs(args: unknown): args is ContractEditArgs {
  const a = args as Record<string, unknown> | null;
  return typeof a === "object" && a !== null && typeof a.path === "string" && typeof a.contents === "string";
}
function isProbeArgs(args: unknown): args is ProbeArgs {
  const a = args as Record<string, unknown> | null;
  return typeof a === "object" && a !== null && typeof a.probe === "string";
}
function isRobotCommandArgs(args: unknown): args is RobotCommandArgs {
  const a = args as Record<string, unknown> | null;
  return typeof a === "object" && a !== null && typeof a.commandName === "string";
}


function hasOptionalFields(value: Record<string, unknown>): boolean {
  return (
    (value.note === undefined || typeof value.note === "string") &&
    (value.locked_at === undefined || typeof value.locked_at === "string") &&
    (value.dry_run === undefined || typeof value.dry_run === "boolean")
  );
}

function hasExpectedRevision(value: Record<string, unknown>): boolean {
  return typeof value.expected_revision === "string";
}

function isDeclareArgs(value: Record<string, unknown>): boolean {
  return (
    hasOnlyKeys(value, ["contract", "path", "value", "source", "witness", "formal", "note", "locked_at", "dry_run", "expected_revision"]) &&
    hasStrings(value, ["contract", "path", "source"]) &&
    (value.witness === undefined || value.witness === null || typeof value.witness === "string") &&
    (value.formal === undefined || typeof value.formal === "boolean") &&
    Object.hasOwn(value, "value") &&
    value.value !== undefined &&
    hasOptionalFields(value) && hasExpectedRevision(value)
  );
}

function isAddArgs(value: Record<string, unknown>): boolean {
  return (
    hasOnlyKeys(value, ["contract", "kind", "id", "fields", "source", "witness", "note", "locked_at", "dry_run", "expected_revision"]) &&
    hasStrings(value, ["contract", "kind", "source", "witness"]) &&
    (value.id === undefined || typeof value.id === "string") &&
    (value.fields === undefined || isRecord(value.fields)) &&
    hasOptionalFields(value) && hasExpectedRevision(value)
  );
}

function isReviewArgs(value: Record<string, unknown>): boolean {
  return (
    hasOnlyKeys(value, ["contract", "path", "state", "witness", "note", "locked_at", "dry_run", "expected_revision"]) &&
    hasStrings(value, ["contract", "path", "witness"]) &&
    (value.state === "approved" || value.state === "questioned") &&
    hasOptionalFields(value) && hasExpectedRevision(value)
  );
}

function isTriple(value: unknown): boolean {
  return Array.isArray(value) && value.length === 3 && value.every((item) => typeof item === "number" && Number.isFinite(item));
}

function hasWriteProvenance(value: Record<string, unknown>): boolean {
  return hasStrings(value, ["contract", "target", "source", "witness"]) && hasOptionalFields(value) && hasExpectedRevision(value);
}

function isPlaceArgs(value: Record<string, unknown>): boolean {
  return (
    hasOnlyKeys(value, ["contract", "target", "on", "offset", "unit", "source", "witness", "note", "locked_at", "dry_run", "expected_revision"]) &&
    hasWriteProvenance(value) &&
    hasStrings(value, ["on", "unit"]) &&
    isTriple(value.offset)
  );
}

function isMoveArgs(value: Record<string, unknown>): boolean {
  return (
    hasOnlyKeys(value, ["contract", "target", "offset", "unit", "source", "witness", "note", "locked_at", "dry_run", "expected_revision"]) &&
    hasWriteProvenance(value) &&
    typeof value.unit === "string" &&
    isTriple(value.offset)
  );
}

function isRotateArgs(value: Record<string, unknown>): boolean {
  return (
    hasOnlyKeys(value, ["contract", "target", "rpy", "unit", "source", "witness", "note", "locked_at", "dry_run", "expected_revision"]) &&
    hasWriteProvenance(value) &&
    typeof value.unit === "string" &&
    isTriple(value.rpy)
  );
}

function isReparentArgs(value: Record<string, unknown>): boolean {
  return (
    hasOnlyKeys(value, ["contract", "target", "to", "source", "witness", "note", "locked_at", "dry_run", "expected_revision"]) &&
    hasWriteProvenance(value) &&
    typeof value.to === "string"
  );
}

function isMountShapeArgs(value: Record<string, unknown>): boolean {
  if (
    !hasOnlyKeys(value, ["contract", "target", "shape", "source", "witness", "note", "locked_at", "dry_run", "expected_revision"]) ||
    !hasWriteProvenance(value) ||
    !isRecord(value.shape)
  ) return false;
  const shape = value.shape;
  return (
    hasOnlyKeys(shape, ["kind", "dimensions_mm", "fastener_pattern", "mesh_path"]) &&
    (shape.kind === "plate" || shape.kind === "bracket" || shape.kind === "tube" || shape.kind === "custom-mesh") &&
    isTriple(shape.dimensions_mm) &&
    (shape.fastener_pattern === undefined || typeof shape.fastener_pattern === "string") &&
    (shape.mesh_path === undefined || typeof shape.mesh_path === "string")
  );
}

function isCommitArgs(value: Record<string, unknown>): boolean {
  return (
    hasOnlyKeys(value, ["contract", "message", "paths", "expected_revision", "dry_run"]) &&
    hasStrings(value, ["contract", "message", "expected_revision"]) &&
    Array.isArray(value.paths) &&
    value.paths.every((path) => typeof path === "string") &&
    (value.dry_run === undefined || typeof value.dry_run === "boolean")
  );
}

function isContractWriteRequest(value: unknown): value is ContractWriteRequest {
  if (!isRecord(value) || !hasOnlyKeys(value, ["command", "args"]) || !isRecord(value.args)) return false;
  switch (value.command) {
    case "declare":
      return isDeclareArgs(value.args);
    case "add":
      return isAddArgs(value.args);
    case "review":
      return isReviewArgs(value.args);
    case "commit":
      return isCommitArgs(value.args);
    case "place":
      return isPlaceArgs(value.args);
    case "move":
      return isMoveArgs(value.args);
    case "rotate":
      return isRotateArgs(value.args);
    case "reparent":
      return isReparentArgs(value.args);
    case "mount-shape":
      return isMountShapeArgs(value.args);
    case "delete":
      return hasOnlyKeys(value.args, ["contract", "kind", "name", "source", "witness", "note", "locked_at", "dry_run", "expected_revision"]) && hasStrings(value.args, ["contract", "name", "source", "witness"]) && (value.args.kind === "link" || value.args.kind === "joint" || value.args.kind === "device") && hasOptionalFields(value.args) && hasExpectedRevision(value.args);
    case "undo-edit":
    case "redo-edit":
      return hasOnlyKeys(value.args, ["contract"]) && hasStrings(value.args, ["contract"]);
    case "set-witness":
      return hasOnlyKeys(value.args, ["name"]) && hasStrings(value.args, ["name"]);
    case "swap-apply":
      return hasOnlyKeys(value.args, ["contract", "joint", "part_id", "expected_revision"]) && hasStrings(value.args, ["contract", "joint", "part_id", "expected_revision"]);
    default:
      return false;
  }
}

function isContractUndoRequest(args: unknown): args is ContractUndoRequest {
  return (
    isRecord(args) &&
    hasOnlyKeys(args, ["contract", "source", "apply", "expected_revision", "mode"]) &&
    (args.mode === undefined || args.mode === "last" || args.mode === "version") &&
    typeof args.contract === "string" &&
    typeof args.expected_revision === "string" &&
    (args.source === undefined || typeof args.source === "string") &&
    (args.apply === undefined || typeof args.apply === "boolean")
  );
}

function isContractPageRequest(args: unknown): args is ContractPageRequest {
  return isRecord(args) && hasOnlyKeys(args, ["contract"]) && typeof args.contract === "string";
}

function isDeclareFormRequest(args: unknown): args is DeclareFormRequest {
  return isRecord(args) && hasOnlyKeys(args, ["contract"]) && typeof args.contract === "string";
}



function isContractWhatIfRequest(args: unknown): args is ContractWhatIfRequest {
  if (!isRecord(args) || !hasOnlyKeys(args, ["contract", "expected_revision", "change"]) || !hasStrings(args, ["contract", "expected_revision"]) || !isRecord(args.change)) return false;
  return hasOnlyKeys(args.change, ["path", "value", "source", "witness"]) && hasStrings(args.change, ["path", "value", "source", "witness"]);
}

function isSwapPreviewRequest(args: unknown): args is SwapPreviewRequest {
  return isRecord(args) && hasOnlyKeys(args, ["contract", "joint", "part_id"]) && hasStrings(args, ["contract", "joint"]) && (args.part_id === undefined || typeof args.part_id === "string");
}

function isPlanRequest(args: unknown): args is PlanRequest {
  return isRecord(args) && hasOnlyKeys(args, ["contract", "plan"]) && hasStrings(args, ["contract", "plan"]);
}


function isDiffRequest(args: unknown): args is DiffRequest {
  return (
    isRecord(args) &&
    hasOnlyKeys(args, ["contract", "a", "b"]) &&
    typeof args.contract === "string" &&
    (args.a === undefined || typeof args.a === "string") &&
    (args.b === undefined || typeof args.b === "string")
  );
}

function isHistoryRequest(args: unknown): args is HistoryRequest {
  return (
    isRecord(args) &&
    hasOnlyKeys(args, ["contract", "revision_range"]) &&
    typeof args.contract === "string" &&
    (args.revision_range === undefined || args.revision_range === null || typeof args.revision_range === "string")
  );
}






function isCommitPayload(value: unknown): boolean {
  return (
    isRecord(value) &&
    hasOnlyKeys(value, ["argv", "committed", "sha", "untouched", "reason"]) &&
    isStringArray(value.argv) &&
    typeof value.committed === "boolean" &&
    (value.sha === null || typeof value.sha === "string") &&
    isStringArray(value.untouched) &&
    (value.reason === undefined || typeof value.reason === "string")
  );
}

function isUndoPayload(value: unknown): boolean {
  return (
    isRecord(value) &&
    hasOnlyKeys(value, ["kind", "argv", "scope", "repo", "sentence", "removes_lock", "blocked"]) &&
    (value.removes_lock === undefined || typeof value.removes_lock === "boolean") &&
    (value.blocked === undefined || typeof value.blocked === "boolean") &&
    typeof value.kind === "string" &&
    isStringArray(value.argv) &&
    isStringArray(value.scope) &&
    typeof value.repo === "string" &&
    typeof value.sentence === "string"
  );
}


// A free save with no saved name records no name: the blank witness is dropped, so the engine stamps nothing.
// Declare and review are sign-offs: a blank name goes through and the engine refuses it.
const ANONYMOUS_OK = new Set(["add", "place", "move", "rotate", "reparent", "mount-shape", "declare", "delete"]);
function withoutBlankWitness(request: ContractWriteRequest): ContractWriteRequest {
  const { witness, ...rest } = request.args as { witness?: string | null; formal?: boolean };
  if (!ANONYMOUS_OK.has(request.command) || (request.args as { formal?: boolean }).formal) return request; // the Declare form's name is required: the engine refuses a blank one
  if (witness === null || (typeof witness === "string" && !witness.trim())) return { ...request, args: rest } as ContractWriteRequest;
  return request;
}

async function handleContractWrite(args: unknown): Promise<SidecarRunReply> {
  if (!isContractWriteRequest(args)) throw new Error("contract:write: invalid arguments");
  const reply = await ownWrite(() => runSidecarCommand(withoutBlankWitness(args))); // the app's own save is not an outside edit
  if (!reply.refusal && (args.command === "undo-edit" || args.command === "redo-edit")) {
    if (!isRecord(reply.payload) || (reply.payload.undone !== true && reply.payload.redone !== true)) throw new Error(`contract:write: invalid ${args.command} payload`);
  } else if (!reply.refusal && args.command !== "commit" && args.command !== "set-witness") validateEditPayload(reply.payload);
  if (!reply.refusal && args.command === "commit" && !isCommitPayload(reply.payload)) {
    throw new Error("contract:write: invalid commit payload");
  }
  return reply;
}

async function handleContractUndo(args: unknown): Promise<SidecarRunReply> {
  if (!isContractUndoRequest(args)) throw new Error("contract:undo: invalid arguments");
  const reply = await ownWrite(() => runSidecarCommand({ command: "undo", args }));
  if (!reply.refusal && !isUndoPayload(reply.payload)) throw new Error("contract:undo: invalid payload");
  return reply;
}

// A Pro app on the free engine fails the Pro validators; say that, not "Reinstall the app" (no Pro label in copy: noProLabel.test).
async function proValid<T>(validate: (p: unknown) => T, payload: unknown): Promise<T> {
  try {
    return validate(payload);
  } catch (e) {
    const hello = (await (await callSidecar("/v1/hello")).json().catch(() => null)) as { commands?: { name?: string }[] } | null;
    if (hello?.commands && !hello.commands.some((c) => c.name === "preflight")) {
      throw new Error("This app expects the paid engine; this engine is the free one.");
    }
    throw e;
  }
}

async function handleContractPage(args: unknown): Promise<PagePayload> {
  if (!isContractPageRequest(args)) throw new Error("contract:page: invalid arguments");
  setCurrentRobot(args.contract); // the window loads its robot's page on every open: main's current robot follows it
  const reply = await runSidecarCommand({ command: "page", args });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "the engine returned no page");
  const page = proMain ? await proValid(proMain.validators.page, reply.payload) : validatePagePayload(reply.payload);
  watchIncluded(args.contract, page.included_files); // the files its model includes: watched beside the model, replaced on every page
  return page;
}

// The window says which robot it shows (or none) after every open ends and on Close. Main's open robot is exactly that,
// whichever way the window's opens and main's replies crossed on the way.
async function handleContractShown(args: unknown): Promise<null> {
  if (!isRecord(args) || !hasOnlyKeys(args, ["contract", "refusedOnly"]) || !(args.contract === null || typeof args.contract === "string") || !(args.refusedOnly === undefined || typeof args.refusedOnly === "boolean")) {
    throw new Error("contract:shown: expected { contract: string | null, refusedOnly?: boolean }");
  }
  setCurrentRobot(args.contract, args.refusedOnly === true); // the window says all of it each time: no flag means a verdict shows
  return null;
}

async function handleDeclareForm(args: unknown): Promise<DeclareFormPayload> {
  if (!isDeclareFormRequest(args)) throw new Error("contract:declare-form: invalid arguments");
  const reply = await runSidecarCommand({ command: "declare-form", args });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "the engine returned no declare-form result");
  return validateDeclareFormPayload(reply.payload);
}


async function handleWhatIf(args: unknown): Promise<WhatIfPayload> {
  if (!isContractWhatIfRequest(args)) throw new Error("contract:what-if: invalid arguments");
  const reply = await runSidecarCommand({ command: "what-if", args });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "the engine returned no what-if result");
  return proMain ? await proValid(proMain.validators.whatIf, reply.payload) : validateWhatIfPayload(reply.payload);
}

async function handleSwapPreview(args: unknown): Promise<SwapPreviewPayload> {
  if (!isSwapPreviewRequest(args)) throw new Error("contract:swap-preview: invalid arguments");
  const reply = await runSidecarCommand({ command: "swap-preview", args });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "the engine returned no swap result");
  return validateSwapPreviewPayload(reply.payload);
}

/** An empty `plan` means "the one beside the lockfile": `<lockfile stem>.plan.yaml`, or null when absent. */
async function handlePlan(args: unknown): Promise<PlanPayload | null> {
  if (!isPlanRequest(args)) throw new Error("contract:plan: invalid arguments");
  if (args.plan === "") {
    const sibling = args.contract.replace(/\.[^./\\]*$/, "") + ".plan.yaml";
    if (!existsSync(sibling)) return null;
    args = { contract: args.contract, plan: sibling };
  }
  const reply = await runSidecarCommand({ command: "plan", args });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "the engine returned no plan");
  return validatePlanPayload(reply.payload);
}


/** Plan > Start a plan: the engine writes a starter plan beside the open robot's lockfile, never over a plan that is there. Only the robot on screen. */
async function handlePlanStart(args: unknown): Promise<{ path: string; written: boolean }> {
  if (!isRecord(args) || !hasOnlyKeys(args, ["contract"]) || !hasStrings(args, ["contract"])) throw new Error("contract:plan-start: invalid arguments");
  if (args.contract !== currentRobot()) throw new Error("contract:plan-start: not the open robot");
  const reply = await runSidecarCommand({ command: "plan-start", args });
  const made = reply.payload as { path?: unknown; written?: unknown } | null | undefined;
  if (reply.refusal || typeof made?.path !== "string" || typeof made.written !== "boolean") throw new Error(reply.refusal ?? "the engine returned no plan file");
  return { path: made.path, written: made.written };
}

/** `lockwire.0.9.yaml` beside the lock, or the next free `lockwire.0.9.2.yaml`: never a name already taken. */
export function copyBeside(lock: string, taken: (path: string) => boolean = existsSync): string {
  const ext = /\.[^./\\]*$/.exec(lock)?.[0] ?? "";
  const stem = lock.slice(0, lock.length - ext.length);
  for (let n = 1; ; n++) {
    const out = `${stem}.0.9${n > 1 ? `.${n}` : ""}${ext}`;
    if (!taken(out)) return out;
  }
}

/** The "Upgrade a copy" action of an old-format refusal: the engine writes a current-format COPY beside the open lock; the original is never changed. */
async function handleUpgradeCopy(args: unknown): Promise<{ path: string; notes: string[] }> {
  if (!isRecord(args) || !hasOnlyKeys(args, ["contract", "expected_revision"]) || !hasStrings(args, ["contract", "expected_revision"]) || !/^[a-f0-9]{64}$/.test(args.expected_revision as string)) {
    throw new Error("This robot's file could not be checked. Nothing was saved.");
  }
  const contract = args.contract as string;
  if (contract !== currentRobot()) throw new Error("This robot is no longer the open one. Nothing was saved.");
  let real = contract; // a linked lock: the copy goes beside the file the link points at, where the engine looks
  try { real = realpathSync(contract); } catch { /* missing: the engine says so */ }
  const reply = await runSidecarCommand({ command: "upgrade", args: { contract, out: copyBeside(real), expected_revision: args.expected_revision } });
  if (reply.refusal) throw new Error(reply.refusal);
  const made = reply.payload as { path?: unknown; written?: unknown; notes?: unknown } | null;
  if (!isRecord(made) || typeof made.path !== "string" || typeof made.written !== "boolean" || !isStringArray(made.notes)) {
    throw new Error("The copy was not saved. Nothing changed.");
  }
  if (made.written !== true) throw new Error("The copy was not saved. Nothing changed.");
  // the engine says it wrote, so a file may exist: say that, not "nothing changed"
  if (!samePlace(dirname(made.path), dirname(real))) throw new Error("The copy may have been saved in an unexpected place. This robot's file is unchanged.");
  return { path: made.path, notes: made.notes };
}

async function handleDiff(args: unknown): Promise<DiffPayload> {
  if (!isDiffRequest(args)) throw new Error("contract:diff: invalid arguments");
  const reply = await runSidecarCommand({ command: "diff", args });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "the engine returned no diff");
  return validateDiffPayload(reply.payload);
}

async function handleHistory(args: unknown): Promise<LogPayload | HistoryRefusal> {
  if (!isHistoryRequest(args)) throw new Error("contract:history: invalid arguments");
  const reply = await runSidecarCommand({ command: "log", args });
  if (reply.refusal) return { refusal: reply.refusal }; // the engine's line, for the drawer to show as given
  if (!reply.payload) throw new Error("the engine returned no history");
  return validateLogPayload(reply.payload);
}









async function handleChoosePlan(_args: unknown): Promise<string | null> {
  const result = await dialog.showOpenDialog({
    properties: ["openFile"],
    filters: [{ name: "Plan", extensions: ["yaml", "yml", "json"] }],
  });
  return result.canceled ? null : (result.filePaths[0] ?? null);
}


/** Save picture: the renderer sends the 3D view's PNG (base64) and a name; the path comes from a native save dialog. True when written. */
async function handleSavePicture(args: unknown): Promise<boolean> {
  if (!isRecord(args) || !hasOnlyKeys(args, ["name", "png"]) || !hasStrings(args, ["name", "png"])) throw new Error("file:save-picture: invalid arguments");
  return savePicture(args.name as string, Buffer.from(args.png as string, "base64"));
}

/** Print this part: the selected link's STL (mm) goes to the system's default .stl app. Returns one plain line. */
async function handlePrintPart(args: unknown): Promise<string> {
  if (!isRecord(args) || !hasOnlyKeys(args, ["contract", "link"]) || !hasStrings(args, ["contract", "link"])) throw new Error("file:print-part: invalid arguments");
  return printPart(args.contract as string, args.link as string);
}

// These legacy preload methods have no implementation or renderer caller. Keep their API shape
// for compatibility, but fail closed until a real handler and supported operation are defined.
async function handleContractEdit(args: unknown) {
  if (!isContractEditArgs(args)) throw new Error("contract:edit: invalid arguments");
  throw new Error("contract:edit: not supported");
}
async function handleProbe(args: unknown) {
  if (!isProbeArgs(args)) throw new Error("contract:probe: invalid arguments");
  throw new Error("contract:probe: not supported");
}
async function handleRobotCommand(args: unknown) {
  if (!isRobotCommandArgs(args)) throw new Error("robot:command: invalid arguments");
  throw new Error("robot:command: not supported");
}

// The renderer is sandboxed (contextIsolation + no nodeIntegration, window-options.ts)
// and cannot import "./sidecar" itself -- that direct import is what made `npm run build`
// resolve main-process code with browser externals and fail. These two handlers are the whole
// fix: the renderer's only legal path to the sidecar's state is through this same dispatch gate
// every other command already goes through.
async function handleSidecarState(_args: unknown): Promise<SidecarState> {
  return getSidecarState();
}

// Rate limit: sidecar:restart is state-changing and reachable from the
// renderer, so it needs a rate limit enforced HERE, in the main process -- a limit the renderer
// enforced on itself would not be a limit, since the renderer is the untrusted side. The knob is
// this one named constant (same pattern as sidecar.ts's STARTUP_TIMEOUT_MS): a slow machine that
// needs a longer cooldown tunes it in one place. A refused call throws, same as every other
// dispatch-level refusal in this file -- the caller sees a rejected promise, never a lied-about
// `{ accepted: true }`.
const SIDECAR_RESTART_MIN_INTERVAL_MS = 2_000;
let lastSidecarRestartAt = -Infinity;

/** Test-only: the rate limiter's state is module-level (it has to persist across separate
 * dispatch() calls, which is the whole point), so tests that exercise it back-to-back need a
 * way to reset it instead of inheriting whatever an earlier test left behind. */
export function __resetSidecarRestartRateLimitForTests(): void {
  lastSidecarRestartAt = -Infinity;
}

async function handleSidecarRestart(_args: unknown) {
  const now = Date.now();
  const elapsed = now - lastSidecarRestartAt;
  if (elapsed < SIDECAR_RESTART_MIN_INTERVAL_MS) {
    throw new Error(
      `sidecar:restart: rate limited, wait ${SIDECAR_RESTART_MIN_INTERVAL_MS - elapsed}ms before retrying`,
    );
  }
  lastSidecarRestartAt = now;
  startSidecar();
  return { accepted: true as const };
}

export type FileOpenResult =
  | { opened: false }
  | { opened: true; path: string; payload: CheckFacePayload; checkPayload: CheckPayload; /** the model "Update from model file" re-locks */ model?: string }
  | { opened: true; path: string; error: string };

/** Open a lockfile at a given path: ask the sidecar to `check`
 * it and hand the renderer a real `CheckFacePayload` (`checkPayloadToFace` fills only
 * the half `lockwire.api.check` emits -- see that file for the known gap). A
 * cancelled dialog never reaches the sidecar.
 *
 * `checkPayload` is the SAME sidecar reply `checkPayloadToFace` narrows --
 * carried through unabridged, scene/graph included, so the Design tab has one source for the
 * same open rather than a second round trip or the test-only `window.__lockwireLoadCheckPayload`
 * door. */
async function handleFileOpen(args: unknown): Promise<FileOpenResult> {
  const mine = beginOpen();
  if (!isRecord(args) || !hasOnlyKeys(args, ["contract"]) || !hasStrings(args, ["contract"])) {
    throw new Error("file:open: invalid request");
  }
  return openContract((args as ContractPageRequest).contract, mine);
}

// The window keeps only the open that began last and drops an older open's reply, so main records a robot as open
// only while no newer open has begun: a late reply for the robot the window left must not become the open robot.
// Every handler that opens a robot takes its ticket here, at the top, before any await (a start or a dialog can run
// first and finish in any order), and carries it to openContract; a menu open takes its ticket on arrival instead. A refused or cancelled open keeps its ticket
// unrecorded, as the window drops what it had in flight when that action began.
let opensBegun = 0;
const beginOpen = () => ++opensBegun;

async function openContract(path: string, mine: number): Promise<FileOpenResult> {
  // A re-check of the robot on screen keeps its own model, so "Update from model file" works while it runs. Any other
  // open forgets the earlier robot's: only a lockfile that opens and names its model (lockedModel) sets it again.
  if (currentRobot() === path) lockedModel(path); else pendingUrdf = null;
  const reply = await runSidecarCommand({ command: "check", args: { contract: path } }).catch((error: unknown) => { pendingUrdf = null; throw error; });
  if (reply.refusal || !reply.payload) {
    pendingUrdf = null;
    return { opened: true, path, error: reply.refusal ?? "the engine returned no check result" };
  }
  const checked = proMain ? await proValid(proMain.validators.check, reply.payload) : validateCheckPayload(reply.payload);
  if (mine === opensBegun) noteOpened(path, checked.robot);
  return {
    opened: true,
    path,
    payload: checkPayloadToFace(checked, reply.cli_line),
    checkPayload: checked,
    ...lockedModel(path),
  };
}

/** The model a lockfile was locked from, when starting it again would rewrite this same lockfile.
 * Main remembers it as the one model the renderer may re-lock ("Update from model file"). */
function lockedModel(lock: string): { model?: string } {
  const source = lockSource(lock);
  const model = source && resolve(dirname(lock), source);
  if (!model || !existsSync(model) || !samePlace(ownLockfile(model) ?? join(dirname(model), "lockwire.yaml"), lock)) {
    pendingUrdf = null;
    return {};
  }
  pendingUrdf = model;
  return { model };
}

// ponytail: reads the first key under `model:` as save_contract writes it; a hand-reordered file is not found.
export function lockSource(lock: string): string | undefined {
  try {
    return /^model:\n {2}source: "?([^"\n]+?)"?$/m.exec(readFileSync(lock, "utf8"))?.[1];
  } catch {
    return undefined;
  }
}

export type StartUrdfResult =
  | { started: false; /** a lockfile was picked: opened and checked, no start */ opened?: FileOpenResult; /** the example's folder, when one was opened */ example?: string }
  | { started: true; urdf: string; start: import("../shared/api.gen").StartPayload; /** the lockfile sits in its model's own folder (by what the folders point at, not their text) */ beside: boolean; opened: FileOpenResult; /** the app's own earlier lockfile, removed by the move */ removed?: string };

let pendingUrdf: string | null = null;

// Chosen (dialog or drop) path -> lockfile check, or remembered URDF + the start call below.
async function startFromPath(selected: string, mine: number): Promise<StartUrdfResult> {
  if (/\.ya?ml$/i.test(selected)) return { started: false, opened: await openContract(selected, mine) };
  pendingUrdf = selected;
  return runStart(selected, undefined, mine, ownLockfile(selected));
}

/** The lockfile a move put in a folder above the model (its recorded `model.source` is this file), so a
 * reopen opens it instead of starting a second one. One beside the model wins: `start` opens that itself. */
function ownLockfile(model: string): string | undefined {
  if (existsSync(join(dirname(model), "lockwire.yaml"))) return undefined;
  for (let dir = dirname(model); dir !== dirname(dir);) {
    dir = dirname(dir);
    const lock = join(dir, "lockwire.yaml");
    const source = lockSource(lock);
    if (source && resolve(dir, source) === resolve(model)) return lock;
  }
  return undefined;
}

async function readStarters(): Promise<StartersPayload["starters"]> {
  const reply = await runSidecarCommand({ command: "starters", args: {} });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "starters returned no payload");
  return validateStartersPayload(reply.payload).starters;
}

async function handleStarters(_args: unknown): Promise<StartersPayload["starters"]> {
  return readStarters();
}

/** "New robot": a starter (named from the sidecar's own list, never a path) or null for blank. It opens from
 * the app's own data folder (written once, kept after); `copy` asks where to save an editable copy instead. */
async function handleNewRobot(args: unknown): Promise<StartUrdfResult> {
  const mine = beginOpen();
  if (!isRecord(args) || !hasOnlyKeys(args, ["starter", "copy"]) || !(args.starter === null || typeof args.starter === "string") ||
      !(args.copy === undefined || typeof args.copy === "boolean")) {
    throw new Error("file:new-robot: expected { starter: string | null, copy?: boolean }");
  }
  const starter = args.starter;
  if (starter !== null && !(await readStarters()).some((s) => s.name === starter)) {
    throw new Error(`file:new-robot: no starter named ${JSON.stringify(starter)}`);
  }
  const out = args.copy
    ? await pickNewRobotLocation(starter ?? "blank")
    : join(app.getPath("userData"), "examples", starter ?? "blank", "lockwire.yaml");
  if (out === null) return { started: false };
  const reply = await runSidecarCommand({
    command: "start",
    args: starter === null ? { blank: true, out } : { example: starter, out },
  });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "start returned no payload");
  const path = validateStartPayload(reply.payload).path;
  return { started: false, opened: await openContract(path, mine), ...(args.copy ? {} : { example: dirname(path) }) };
}

const DROPPABLE = /\.(urdf|sdf|xacro|xml|mjcf|wbt|proto|ya?ml)$/i;

async function handleOpenDropped(args: unknown): Promise<StartUrdfResult> {
  const mine = beginOpen();
  if (!isRecord(args) || !hasOnlyKeys(args, ["path"]) || !hasStrings(args, ["path"])) {
    throw new Error("file:open-dropped: expected { path }");
  }
  const path = args.path as string;
  if (!DROPPABLE.test(path)) {
    throw new Error("Can't open that file. Drop a .urdf, .sdf, .xacro, .xml, .mjcf, .wbt, .proto or .yaml robot file.");
  }
  let isFile = false;
  try {
    isFile = isAbsolute(path) && statSync(path).isFile();
  } catch {
    // missing or unreadable: refused below
  }
  if (!isFile) throw new Error("Can't open that file. It must be an existing file given by its full path.");
  return startFromPath(path, mine);
}

/** A menu action that opens a robot: the result (or error) is pushed to the window. */
async function pushOpened(win: Pick<BrowserWindow, "isDestroyed" | "webContents">, open: () => Promise<StartUrdfResult>): Promise<void> {
  let payload: { result: StartUrdfResult } | { error: string };
  try {
    payload = { result: await asRequest(async () => arrived(await open())) };
  } catch (error) {
    payload = { error: error instanceof Error ? error.message : String(error) };
  }
  if (!win.isDestroyed()) win.webContents.send(MENU_OPENED_CHANNEL, payload);
}

// The window counts a menu open when its result arrives (it cannot see when the menu began), so main takes that open's
// ticket when it sends the result: one that carries an open (checked or refused) is the newest open, as the window
// will count it; a cancelled chooser or a refused start takes no ticket and leaves an open still in flight alone.
const ON_ARRIVAL = -1;
function arrived(result: StartUrdfResult): StartUrdfResult {
  const opened = result.opened;
  if (opened?.opened) {
    beginOpen();
    if (!("error" in opened)) noteOpened(opened.path, opened.checkPayload.robot);
  }
  return result;
}

type MenuWindow = Pick<BrowserWindow, "isDestroyed" | "webContents">;

/** File > Open Robot...: the same flow as the Open robot button, result pushed to the window. */
export const openRobotFromMenu = (win: MenuWindow) => pushOpened(win, () => handleStartUrdf(undefined, ON_ARRIVAL));

/** File > Open Recent > a robot. */
export const openRecentFromMenu = (win: MenuWindow, path: string) => pushOpened(win, () => startFromPath(path, ON_ARRIVAL));

/** Edit > Undo / Redo: the sidecar steps the open lockfile, then the window refreshes it in place (APP-3: no reopen, no tab change). */
export async function stepFromMenu(win: MenuWindow, command: "undo-edit" | "redo-edit"): Promise<void> {
  const contract = currentRobot();
  if (contract === null || shownRefusalOnly()) return; // only a refusal shows: the lockfile on screen is not the one this would write to
  try {
    const reply = await ownWrite(() => runSidecarCommand({ command, args: { contract } }));
    if (reply.refusal) throw new Error(reply.refusal);
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    const verb = command === "undo-edit" ? "undo" : "redo";
    // "Nothing to undo" only when the engine says its journal is empty; any other refusal or failure is passed through.
    await dialog.showMessageBox({ type: "info", message: new RegExp(`^nothing to ${verb}`, "i").test(detail) ? `Nothing to ${verb}` : `Could not ${verb}`, detail });
    return;
  }
  if (!win.isDestroyed()) win.webContents.send(MENU_OPENED_CHANNEL, { stepped: contract });
}

async function handleStartUrdf(args: unknown, mine = beginOpen()): Promise<StartUrdfResult> {
  let urdf: string;
  let request: StartUrdfRequest | undefined;
  if (args === undefined) {
    const selected = await pickRobot();
    if (selected === null) return { started: false };
    return startFromPath(selected, mine);
  } else {
    if (!isRecord(args) || !hasOnlyKeys(args, ["urdf", "expected_revision"]) ||
        !hasStrings(args, ["urdf", "expected_revision"]) || !samePlace(args.urdf as string, pendingUrdf) ||
        !/^[a-f0-9]{64}$/.test(args.expected_revision as string)) {
      throw new Error("file:start-urdf: invalid overwrite request; choose the URDF again");
    }
    request = args as StartUrdfRequest;
    urdf = request.urdf;
  }
  return runStart(urdf, request, mine, ownLockfile(urdf));
}

// The model whose last start could not find its meshes, and its lockfile: the one robot "Choose folder…" may re-start.
let meshUrdf: string | null = null;
let meshLock: string | null = null;
// Lockfiles this app created in this session (never one that was already there), with the bytes'
// revision it wrote: a move deletes one only while it is still exactly that.
const created = new Map<string, string>();

/** Where a lockfile pins the meshes inside its folder: the model's ancestor (≤3 up) that is the
 * `package://<name>` folder or holds it, checked by the first missing mesh being really there. */
function packageHome(urdf: string, example: string): string | null {
  const [, name, rel] = /^package:\/\/([^/]+)\/(.+)$/.exec(example) ?? [];
  if (!name || !rel) return null;
  for (let dir = dirname(urdf), up = 0; up <= 3; dir = dirname(dir), up++) {
    if (existsSync(join(basename(dir) === name ? dir : join(dir, name), rel))) return dir;
  }
  return null;
}

async function runStart(urdf: string, request: StartUrdfRequest | undefined, mine: number, out?: string, from?: string): Promise<StartUrdfResult> {
  // a start may rewrite the open lockfile (Update from model file): the app's own write is not an outside edit
  const reply = await ownWrite(async () => { const r = await runSidecarCommand({ command: "start", args: {
    urdf, ...(request ? { overwrite: true, expected_revision: request.expected_revision } : {}), ...(out ? { out } : {}),
  } }); return r; });
  if (reply.refusal || !reply.payload) throw new Error(reply.refusal ?? "start returned no payload");
  const start = validateStartPayload(reply.payload);
  if (start.written) pendingUrdf = null;
  if (start.written && !request) created.set(start.path, start.revision); // `request` overwrote a file that was already there
  // A move takes the app's own earlier lockfile with it: one robot, one lockfile.
  const removed = from && from !== start.path && moveAway(from) ? from : undefined;
  const home = start.mesh_gap && !out ? packageHome(urdf, start.mesh_gap.example) : null;
  // Never into another lockfile already there: that one could be a different robot's; the user chooses.
  if (home && !existsSync(join(home, "lockwire.yaml"))) return runStart(urdf, undefined, mine, join(home, "lockwire.yaml"), start.path);
  meshUrdf = start.mesh_gap ? urdf : null;
  meshLock = start.mesh_gap ? start.path : null;
  const extra = { beside: samePlace(dirname(start.path), dirname(urdf)), ...(removed ? { removed } : {}) };
  try {
    return { started: true, urdf, start, opened: await openContract(start.path, mine), ...extra };
  } catch (error) {
    return { started: true, urdf, start, opened: { opened: true, path: start.path, error: String(error) }, ...extra };
  } finally {
    // Opening the lockfile already there forgot the model when it names none; the picked one stays. A lock naming a different model keeps that one, so it is not re-locked from another model.
    if (!start.written && pendingUrdf === null) pendingUrdf = urdf;
  }
}

/** Deletes `path` (and its sibling write lock) only if this app created it and nobody changed it since. */
function moveAway(path: string): boolean {
  const wrote = created.get(path);
  if (!wrote || !existsSync(path) || createHash("sha256").update(readFileSync(path)).digest("hex") !== wrote) return false;
  created.delete(path);
  for (const f of [path, join(dirname(path), `.${basename(path)}.lock`)]) if (existsSync(f)) unlinkSync(f);
  return true;
}

/** Meshes not found: the user names the robot's package folder (native dialog, never a renderer
 * path) and the lockfile is started there, so the meshes sit inside the folder it pins them to. */
async function handleChoosePackageFolder(_args: unknown): Promise<StartUrdfResult> {
  const mine = beginOpen();
  const urdf = meshUrdf;
  if (urdf === null) throw new Error("file:choose-package-folder: no robot is missing meshes");
  const result = await dialog.showOpenDialog({ title: "Choose the robot's package folder", properties: ["openDirectory"] });
  const folder = result.canceled ? undefined : result.filePaths[0];
  if (!folder) return { started: false };
  const rel = relative(folder, urdf);
  let isDir = false;
  try {
    isDir = isAbsolute(folder) && statSync(folder).isDirectory();
  } catch {
    // missing or unreadable: refused below
  }
  if (!isDir || rel.startsWith("..") || isAbsolute(rel)) {
    throw new Error("Choose the folder that holds the robot's model file and its meshes.");
  }
  return runStart(urdf, undefined, mine, join(folder, "lockwire.yaml"), meshLock ?? undefined);
}

/**
 * The whole permission contract in one object: every command class the renderer's enumerated
 * preload API may ever name, each bound to its own validator+handler. `PERMITTED_COMMAND_CLASSES`
 * (shared/ipc-contract.ts) is the list this is built from and is checked against at import time
 * (the `satisfies` below), so the two can't drift -- add a class to one and not the other and
 * TypeScript refuses to build.
 */
const HANDLERS = {
  "contract:edit": handleContractEdit,
  "contract:write": handleContractWrite,
  "contract:undo": handleContractUndo,
  "contract:probe": handleProbe,
  "contract:page": handleContractPage,
  "contract:shown": handleContractShown,
  "contract:declare-form": handleDeclareForm,
  "contract:what-if": handleWhatIf,
  "contract:swap-preview": handleSwapPreview,
  "contract:plan": handlePlan,
  "contract:plan-start": handlePlanStart,
  "contract:upgrade-copy": handleUpgradeCopy,
  "contract:diff": handleDiff,
  "contract:history": handleHistory,
  "robot:command": handleRobotCommand,
  "file:open": handleFileOpen,
  "file:start-urdf": handleStartUrdf,
  "file:open-dropped": handleOpenDropped,
  "file:new-robot": handleNewRobot,
  "file:starters": handleStarters,
  "file:choose-plan": handleChoosePlan,
  "file:save-picture": handleSavePicture,
  "file:print-part": handlePrintPart,
  "file:choose-package-folder": handleChoosePackageFolder,
  "sidecar:state": handleSidecarState,
  "sidecar:restart": handleSidecarRestart,
  "assistant:settings-get": handleSettingsGet,
  "assistant:settings-set": handleSettingsSet,
  "assistant:send": withShown(handleSend),
  "assistant:apply": handleApply,
  "assistant:cancel": handleCancel,
  "assistant:show-finding": handleShowFinding,
  "terminal:start": handleTerminalStart,
  "terminal:write": handleTerminalWrite,
  "terminal:resize": handleTerminalResize,
  "terminal:kill": handleTerminalKill,
} satisfies Record<CommandClass, (args: unknown) => Promise<unknown>>;

// Exhaustiveness check: every name in the shared list must be a key of HANDLERS (and vice versa,
// since HANDLERS is typed Record<CommandClass, ...>). This line only exists to fail the build if
// PERMITTED_COMMAND_CLASSES ever grows a name HANDLERS doesn't.
const _exhaustive: Record<CommandClass, unknown> = HANDLERS;
void _exhaustive;

// The paid classes join only by name: main/pro/ exports its explicit class list and one handler
// per class (never a glob over handlers), and a build without pro/ has exactly the free surface.
const REGISTERED: Record<string, (args: unknown) => Promise<unknown>> = { ...HANDLERS };
for (const commandClass of proMain?.classes ?? []) REGISTERED[commandClass] = proMain!.handlers[commandClass]!;

export function isPermittedCommand(commandClass: string): boolean {
  // Object.hasOwn, never a bare `HANDLERS[x]` truthiness check: indexing a plain object with a
  // renderer-controlled string also resolves inherited names ("constructor", "toString", ...) to
  // something callable, which would let an unlisted command class silently succeed instead of
  // being refused. hasOwn is what makes PERMITTED_COMMAND_CLASSES the actual gate.
  return Object.hasOwn(REGISTERED, commandClass);
}

export function isTrustedSender(event: Pick<IpcMainInvokeEvent, "senderFrame">): boolean {
  const frame = event.senderFrame;
  if (!frame) return false;
  try {
    const frameUrl = new URL(frame.url);
    const trustedUrl = new URL(rendererUrl());
    // URL.origin is "null" for custom schemes, so compare every authority component directly.
    if (
      frameUrl.protocol !== trustedUrl.protocol ||
      frameUrl.host !== trustedUrl.host ||
      frameUrl.username !== trustedUrl.username ||
      frameUrl.password !== trustedUrl.password
    ) {
      return false;
    }
    // Frame's path must equal or be under the trusted path (at / boundary)
    const framePathname = frameUrl.pathname;
    const trustedPathname = trustedUrl.pathname;
    return framePathname === trustedPathname || framePathname.startsWith(trustedPathname.replace(/\/$/, "") + "/");
  } catch {
    return false;
  }
}

/**
 * The single entry point every exposed preload method funnels into. Both checks run in the main
 * process regardless of what the renderer already validated: an untrusted sender is refused
 * before the command class is even looked at, and a command class outside HANDLERS is refused
 * before any handler runs.
 */
export async function dispatch(event: IpcMainInvokeEvent, commandClass: string, args: unknown): Promise<unknown> {
  if (!isTrustedSender(event)) {
    throw new Error(`permission denied: untrusted sender for "${commandClass}"`);
  }
  if (!isPermittedCommand(commandClass)) {
    throw new Error(`permission denied: unknown command "${commandClass}"`);
  }
  return asRequest(() => REGISTERED[commandClass]!(args));
}

export function registerIpc(): void {
  ipcMain.handle(RUN_CHANNEL, (event, commandClass: string, args: unknown) => dispatch(event, commandClass, args));
}

/** The push half of the sidecar bridge: forwards every state change to this one window,
 * unprompted (the renderer's `sidecar:state` invoke above only answers when asked). Never
 * sends to a destroyed window -- the sidecar can outlive the window by a tick on quit. */
export function forwardSidecarState(win: Pick<BrowserWindow, "isDestroyed" | "webContents">): () => void {
  return onSidecarState((state) => {
    if (!win.isDestroyed()) win.webContents.send(SIDECAR_STATE_CHANGED_CHANNEL, state);
  });
}

export { RUN_CHANNEL };
