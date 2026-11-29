import { useEffect, useRef, useState } from "react";

import type { Finding, PlanPayload, RobotJoint } from "../shared/api.gen";
import { VERDICT } from "./FindingList";
import { Button, EmptyState, IconButton, Notice, Panel, StatusPill } from "./kit";
import type { OnJump } from "./jump";
import { PlanFace } from "./PlanFace";

/** The plan's own result, never the robot's verdict word: "Plan passes" cannot be read as the robot being GO. */
const PLAN_WORD: Record<string, string> = { GO: "Plan passes", GO_WITH_NOTES: "Plan passes with notes", "NO-GO": "Plan fails" };
const planPill = (verdict: string) => {
  const [status, label] = VERDICT[verdict] ?? ["muted", verdict];
  return <StatusPill status={status}>{PLAN_WORD[verdict] ?? label}</StatusPill>;
};

export interface PlanInputProps {
  /** The router supplies the real file-picker and served-plan request. */
  onChoosePlan: () => Promise<{ path: string; payload: PlanPayload } | null>;
  /** Writes a starter plan beside the robot's lock (never over one that is there) and checks it; `written` is false when the file was already there. */
  onStartPlan?: () => Promise<{ path: string; payload: PlanPayload; written: boolean } | null>;
  /** The plan file chosen and not removed, kept for this robot above the panel; reported again when the panel goes away. */
  draft?: string;
  onKeepDraft?: (plan: string | null) => void;
  /** Checks a kept plan again against the robot as it is now (the result shown before is gone). */
  onCheckPlan?: (plan: string) => Promise<PlanPayload | null>;
  payload: PlanPayload | null;
  /** Chip text for a plan the app loaded itself from beside the lockfile. */
  autoName?: string;
  /** The robot's display name: a chosen plan named after it is titled with it. */
  robotName?: string;
  /** Why that plan could not be read, when one sat beside the lockfile. */
  autoError?: string | null;
  onPlan: (payload: PlanPayload | null) => void;
  onSelectFinding?: (finding: Finding) => void;
  joints?: RobotJoint[];
  selected?: number | null;
  onSelect?: (index: number | null) => void;
  onJump?: OnJump;
}

/** Shown once, after Start a plan wrote the file: its one step is an example, not a plan anyone chose. */
const STARTED = "Started with one example step. Edit it to match the moves you want.";
const baseName = (path: string) => path.split(/[\\/]/).pop() || path;
/** "plan-x500.yaml" -> "x500 plan": the chip speaks plainly, the file name is its tooltip. */
export const planName = (path: string, robot?: string) => {
  const stem = baseName(path).replace(/\.[^.]*$/, "").replace(/^plan([-_]|$)|([-_.]|^)plan$/i, "").replace(/[-_]/g, " ").trim();
  // The robot's display name ("ANYmal") wins over the file's lowercase stem ("anymal").
  return robot && robot.replace(/\W/g, "").toLowerCase() === stem.replace(/\W/g, "").toLowerCase() ? `${robot} plan` : stem ? `${stem} plan` : "Plan";
};

/** One right-hand Panel: pick a plan, see the verdict and its findings. The producer owns every
 * displayed result; the router keeps it across tab changes. */
export function PlanInput({ onStartPlan, draft, onKeepDraft, onCheckPlan, onChoosePlan, payload, autoName, robotName, autoError, onPlan, onSelectFinding, joints, selected, onSelect, onJump }: PlanInputProps) {
  const [error, setError] = useState<string | null>(null);
  const [plan, setPlan] = useState<string | null>(draft ?? null);
  const [note, setNote] = useState<string | null>(null);
  const kept = useRef(plan);
  kept.current = plan;
  useEffect(() => () => onKeepDraft?.(kept.current), []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { // the kept file comes back with a fresh result, never the one shown before the robot was read again
    if (draft && !payload && onCheckPlan) onCheckPlan(draft).then((next) => { if (next) onPlan(next); }, (error) => setError(error instanceof Error ? error.message : String(error)));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  async function choosePlan() {
    setError(null);
    try {
      const next = await onChoosePlan();
      if (!next) return;
      setPlan(next.path);
      onSelect?.(null);
      onPlan(next.payload);
    } catch (error) {
      setError(error instanceof Error ? error.message : String(error));
    }
  }

  async function startPlan() {
    setError(null);
    try {
      const next = await onStartPlan!();
      if (!next) return;
      setPlan(next.path);
      setNote(next.written ? STARTED : "Opened the plan that was already beside this robot.");
      onSelect?.(null);
      onPlan(next.payload);
    } catch (error) {
      setError(error instanceof Error ? error.message : String(error));
    }
  }

  const unscored = payload?.steps?.filter((st) => st.status === "UNSCORED").length ?? 0;
  const firstProblem = payload?.findings.findIndex((f) => f.severity === "violation" || f.severity === "warning") ?? -1;
  return (
    <Panel title="Plan" actions={payload && <span className="verdict-word" role="status">{firstProblem >= 0 && onSelect && selected !== firstProblem
      ? <button type="button" className="kit-pill-btn" aria-label="Show the first finding" onClick={() => onSelect(firstProblem)}>{planPill(payload.verdict)}</button>
      : planPill(payload.verdict)}{payload.verdict === "GO" && unscored > 0 && <small className="plan-unscored"> {unscored} step{unscored > 1 ? "s" : ""} not scored</small>}</span>}>
      <div className="plan-input">
        <span className="kit-filepick">
        <Button variant="quiet" onClick={choosePlan}>Choose plan</Button>
        {(plan || (payload && autoName)) && (
          <span className="kit-cli" title={plan ? baseName(plan) : autoName}>
            <span className="kit-cli-text">{plan ? planName(plan, robotName) : autoName}</span>
            <IconButton icon="close" label="Remove file" onClick={() => { setPlan(null); setNote(null); onSelect?.(null); onPlan(null); }} />
          </span>
        )}
        </span>
      </div>
      {!plan && !payload && !error && <EmptyState title="No plan chosen yet. A plan is a file listing the moves you want, step by step. Click Choose plan above to check one against this robot." action={onStartPlan ? { label: "Start a plan", onClick: startPlan } : undefined} />}
      {note && !(note === STARTED && payload?.findings.some((f) => f.quantity === "plan/steps")) && <p className="plan-total" role="status">{note}</p>}
      {payload?.findings.some((f) => f.quantity === "plan/steps") && <p className="plan-total">This plan has no steps yet. Add a step to check it.</p>}
      {autoError && !payload && !plan && <p className="plan-total">The example plan couldn't be read: {autoError}</p>}
      {error && <Notice kind="error">Plan failed: {error}</Notice>}
      {payload && <PlanFace payload={payload} joints={joints} selected={selected} onSelect={onSelect} onSelectFinding={onSelectFinding} onJump={onJump} />}
    </Panel>
  );
}
