import { useEffect, useState, type ReactNode } from "react";

import type { ContractUndoRequest, ContractWriteRequest } from "../shared/ipc-contract";
import type { OnJump } from "./jump";
import { Button, Disclosure, EmptyState, Field, Jumper, Notice, PanelFooter, StatusPill, type Status } from "./kit";
import { commitSummary, type LogEntry } from "./historyPayload";

const VERDICT: Record<string, Status> = { GO: "go", GO_WITH_NOTES: "warn", "NO-GO": "bad", REFUSED: "bad", NOT_SCORED: "muted" };

// Display only: "10 Sep" (the entry's own ISO date stays in the tooltip); unparseable text shows as is.
const shortDate = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : `${d.getDate()} ${d.toLocaleDateString("en-US", { month: "short" })}`;
};

export interface HistoryDrawerProps {
  entries: LogEntry[];
  /** No reply yet (a robot was just opened): the frame with no message, nothing false. */
  pending?: boolean;
  /** The engine's refusal line for the history (a missing model file), shown as given in place of the rows. */
  refusal?: string;
  /**
   * Issues `lockwire diff a [b]`, exactly the CLI's own two-argument shape (`b` omitted
   * means "the file on disk", `cli.py`'s own default) -- this component composes the args,
   * it does not hand the caller a bare sha to reinterpret (one source for the two
   * per-entry commands).
   */
  onDiff: (a: string, b?: string) => void;
  /** The loaded contract. Omitting it keeps this standalone history view read-only. */
  contract?: string;
  expectedRevision?: string;
  onApplied?: (contract: string) => Promise<void>;
  /** Extra under each saved version (the paid version diff); nothing in the free app. */
  more?: (entry: LogEntry) => ReactNode;
  /** The last compare, drawn by the caller. */
  result?: ReactNode;
}

// removes_lock: applying deletes the lock file (the save being undone created it). blocked: the engine will refuse it until other files are saved.
type UndoPlan = { kind: string; scope: string[]; sentence: string; removes_lock?: boolean; blocked?: boolean };

function undoPlan(reply: unknown): UndoPlan | null {
  if (!reply || typeof reply !== "object") return null;
  const payload = (reply as { payload?: unknown }).payload;
  if (!payload || typeof payload !== "object") return null;
  const plan = payload as Partial<UndoPlan>;
  return typeof plan.kind === "string" && typeof plan.sentence === "string" && Array.isArray(plan.scope)
    ? {
        kind: plan.kind, sentence: plan.sentence, scope: plan.scope.filter((path): path is string => typeof path === "string"),
        ...(plan.removes_lock === true && { removes_lock: true }), ...(plan.blocked === true && { blocked: true }),
      }
    : null;
}

function refusal(reply: unknown): string | null {
  return reply && typeof reply === "object" && typeof (reply as { refusal?: unknown }).refusal === "string"
    ? (reply as { refusal: string }).refusal
    : null;
}

// The Reference face's history drawer: one row per commit touching the contract.
// Every value on a row -- sha, author, date, verdict, message, the fact-diff count --
// is read off the entry (`lockwire log --json`'s own data model, `gitlog.as_json`); none
// of it is derived by parsing `message` or re-scoring the commit here (a rule
// this milestone keeps re-learning).
export function HistoryDrawer({ refusal: refused, pending, entries, onDiff, contract, expectedRevision, onApplied, result, more, onJump }: HistoryDrawerProps & { onJump?: OnJump }) {
  const [message, setMessage] = useState("");
  const [picked, setPicked] = useState("");
  const [plan, setPlan] = useState<(UndoPlan & { source: string; mode?: "version"; revision: string }) | null>(null);
  // What "undo the last change" would do now, asked of the engine (a dry run): null = nothing to undo.
  const [last, setLast] = useState<"revert" | "restore" | null>(null);
  const [probeFailed, setProbeFailed] = useState(false);
  const [probeTry, setProbeTry] = useState(0);

  // A plan belongs to the lock revision it was made for: when the lock changes, the plan is gone.
  useEffect(() => setPlan(null), [expectedRevision]);
  const [status, setStatus] = useState<string | null>(null);

  useEffect(() => {
    if (!contract || !expectedRevision || pending || refused) return;
    let live = true;
    const ask = window.lockwire?.undoContract?.({ contract, source: "HEAD", apply: false, expected_revision: expectedRevision });
    Promise.resolve(ask).then((reply) => {
      if (!live) return;
      const found = undoPlan(reply);
      setLast(found?.kind === "revert" || found?.kind === "restore" ? found.kind : null);
      // a refusal with no saved versions is the normal "never saved yet"; with versions it is a real fault
      setProbeFailed(entries.length > 0 && refusal(reply) !== null);
    }, () => { if (live) { setLast(null); setProbeFailed(true); } });
    return () => { live = false; };
  }, [contract, expectedRevision, pending, refused, probeTry, entries.length]);

  if (pending) return <div className="history-drawer-pending" />;
  if (refused) return <div className="history-drawer-refused"><EmptyState title={refused} /></div>;

  // Going back is to an OLDER listed version (the newest is what the file already is), sent as that row's own id.
  const older = entries.slice(1);
  const source = older.some((e) => e.sha === picked) ? picked : older[0]?.sha ?? "";
  const label = (entry: LogEntry) => `${shortDate(entry.date)} · ${commitSummary(entry.message) || entry.message}`;

  async function commit() {
    if (!contract || !expectedRevision) {
      setStatus("lockfile revision missing; reload before saving a version");
      return;
    }
    const request: ContractWriteRequest = {
      command: "commit",
      args: { contract, message, paths: [contract], expected_revision: expectedRevision },
    };
    const reply = await window.lockwire.writeContract(request);
    setStatus(refusal(reply) ?? "version save requested");
  }

  async function planUndo(mode?: "version") {
    if (!contract || !expectedRevision) {
      setStatus("lockfile revision missing; reload before undo");
      return;
    }
    const planSource = mode ? source : "HEAD";
    const request: ContractUndoRequest = { contract, source: planSource, apply: false, expected_revision: expectedRevision, ...(mode && { mode }) };
    const reply = await window.lockwire.undoContract(request);
    const nextPlan = undoPlan(reply);
    setPlan(nextPlan && { ...nextPlan, source: planSource, mode, revision: expectedRevision });
    setStatus(refusal(reply));
  }

  async function applyUndo() {
    if (!contract || !plan || !expectedRevision) {
      setStatus("lockfile revision missing; reload before undo");
      return;
    }
    const request: ContractUndoRequest = { contract, source: plan.source, apply: true, expected_revision: plan.revision, ...(plan.mode && { mode: plan.mode }) };
    let reply: unknown;
    try {
      reply = await window.lockwire.undoContract(request);
    } catch (error) {
      setStatus(error instanceof Error ? error.message : String(error));
      return;
    }
    const refused = refusal(reply);
    if (refused) {
      setStatus(refused);
      return;
    }
    if (onApplied) {
      try {
        await onApplied(contract);
      } catch (error) {
        const reason = error instanceof Error ? error.message : String(error);
        setStatus(`undo applied, but reload failed: ${reason}; reload before applying another edit`);
        return;
      }
    }
    setStatus("undo applied");
  }

  const history = entries.length === 0 ? (
    <div className="history-drawer-empty"><EmptyState title="No saved versions yet. Make a change and save, and it appears here." /></div>
  ) : (
    <ul className="history-drawer">
      {entries.map((entry) => (
        <li key={entry.sha} className="history-entry" data-verdict={entry.verdict}>
          <div className="history-entry-header">
            <span className="history-date" title={`${entry.date} · ${entry.sha.slice(0, 7)}`}>{shortDate(entry.date)}</span>
            <span className="history-verdict"><StatusPill status={VERDICT[entry.verdict] ?? "muted"}>{entry.verdict}</StatusPill></span>
            <span className="history-author">{entry.author}</span>
          </div>
          <p className="history-message" title={entry.message}>{commitSummary(entry.message) || entry.message}</p>
          {entry.fact_diff ? (
            <Disclosure summary={<span className="history-fact-count">{entry.fact_diff.changes.length} facts changed</span>}>
              <ul className="history-changes">
                {entry.fact_diff.changes.map((change) => (
                  <li key={change.path} className="history-change">
                    {onJump?.can({ path: change.path }) ? <Jumper label={`Go to ${change.path}`} onClick={() => onJump({ path: change.path })}><code>{change.path}</code></Jumper> : <code>{change.path}</code>}: {JSON.stringify(change.old)} {"→"} {JSON.stringify(change.new)}
                  </li>
                ))}
              </ul>
            </Disclosure>
          ) : (
            <p className="history-no-parent">first saved version of this file</p>
          )}
          <div className="history-entry-actions">
            {/* the commit against its parent, exactly as `git log -p` does */}
            <Button variant="quiet" className="kit-btn kit-btn-quiet history-diff-parent" onClick={() => onDiff(`${entry.sha}~`, entry.sha)}>
              Changes
            </Button>
            {/* that commit against the file on disk -- `b` omitted is the CLI's own default */}
            <Button variant="quiet" className="kit-btn kit-btn-quiet history-diff-disk" onClick={() => onDiff(entry.sha)}>
              Compare
            </Button>
          </div>
          {more?.(entry)}
        </li>
      ))}
    </ul>
  );

  return (
    <section className="history-drawer-panel">
      {history}
      {result}
      {contract && (
        <PanelFooter><div className="history-write-actions">
          <Field
            label="Note"
            aria-label="version note"
            placeholder="What changed"
            value={message}
            onChange={(event: { target: { value: string } }) => setMessage(event.target.value)}
          />
          <Button variant="primary" className="kit-btn kit-btn-primary history-commit" onClick={commit}>Save version</Button>
          {probeFailed && <Notice kind="error" action={{ label: "Try again", onClick: () => setProbeTry((n) => n + 1) }}>Could not read what can be undone. Try again.</Notice>}
          {(last || older.length > 0) && <div className="history-undo"><Disclosure summary="Undo or go back">
          {last && (
            <Button className="kit-btn kit-btn-secondary history-undo-last" disabled={plan !== null} onClick={() => planUndo()}>
              {last === "revert" ? "Undo the last saved change" : "Discard changes since the last saved version"}
            </Button>
          )}
          {older.length > 0 && (
            <>
              <Field
                label="Go back to an older version"
                aria-label="go back to older version"
                control="select"
                value={source}
                disabled={plan !== null}
                onChange={(event: { target: { value: string } }) => setPicked(event.target.value)}
              >
                {older.map((entry) => <option key={entry.sha} value={entry.sha}>{label(entry)}</option>)}
              </Field>
              <Button className="kit-btn kit-btn-secondary history-undo-version" disabled={plan !== null} onClick={() => planUndo("version")}>Go back to this version</Button>
            </>
          )}
          {plan && (
            <div className="history-undo-plan-result" data-removes-lock={plan.removes_lock ? "true" : undefined}>
              <p className="history-undo-scope">{plan.scope.join(", ")}</p>
              {plan.removes_lock ? <Notice kind="error"><span className="history-undo-sentence">{plan.sentence}</span></Notice> : <p className="history-undo-sentence">{plan.sentence}</p>}
              {!plan.blocked && (
                <Button variant="primary" className="kit-btn kit-btn-primary history-undo-apply" onClick={applyUndo}>
                  {plan.removes_lock ? `Remove ${plan.scope[0]?.split("/").pop() ?? "the lock file"}` : "Apply"}
                </Button>
              )}
              <Button variant="quiet" className="kit-btn kit-btn-quiet history-undo-cancel" onClick={() => setPlan(null)}>Cancel</Button>
            </div>
          )}
          </Disclosure></div>}
          {status && <p className="history-write-status">{status}</p>}
        </div></PanelFooter>
      )}
    </section>
  );
}
