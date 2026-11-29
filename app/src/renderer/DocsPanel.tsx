import { useState } from "react";

import type { DiffPayload, Finding, LogPayload, PagePayload } from "../shared/api.gen";
import { HistoryDrawer } from "./HistoryDrawer";
import type { OnJump } from "./jump";
import { EmptyState, Jumper, Panel, Segmented } from "./kit";
import { pro } from "./proRegistry";
import { ReferenceFace } from "./ReferenceFace";
import { WaysFace } from "./WaysFace";

export type HistoryState = { entries: LogPayload; refusal?: string; pending?: boolean };
/** The starting value: the app does not know yet (no reply for this robot), which is not "no repository". */
export const NO_REPLY_YET: HistoryState = { entries: [], pending: true };

type View = "docs" | "ways" | "history";
const VIEWS: { value: View; label: string }[] = [{ value: "docs", label: "Sheets" }, { value: "ways", label: "Ways" }, { value: "history", label: "History" }];
const show = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v));

// What a compare changed, one row per fact: path: old -> new (the payload's own values).
// A row naming a quantity opens its Declare row.
function DiffRows({ diff, onJump }: { diff: DiffPayload; onJump?: OnJump }) {
  const rows: [string, string | null][] = [
    ...diff.changes.map((c) => [`${c.path}: ${show(c.old)} → ${show(c.new)}`, c.path] as [string, string]),
    ...diff.added.map((e) => [`added ${e.kind} ${e.id}`, null] as [string, null]),
    ...diff.removed.map((e) => [`removed ${e.kind} ${e.id}`, null] as [string, null]),
    ...diff.findings_new.map((f) => [`new finding: ${f.quantity} (${f.severity})`, f.quantity] as [string, string]),
    ...diff.findings_gone.map((f) => [`finding gone: ${f.quantity} (${f.severity})`, f.quantity] as [string, string]),
  ];
  return (
    <div className="history-diff-result" data-changed={diff.changed}>
      {rows.length === 0 ? <EmptyState title="No changes between these two versions. Pick another to compare." /> : rows.map(([r, path], i) => (
        <code key={i} className="history-diff-row">{path && onJump?.can({ path }) ? <Jumper label={`Go to ${path}`} onClick={() => onJump({ path })}>{r}</Jumper> : r}</code>
      ))}
    </div>
  );
}

// Docs: one wide panel, Docs | History. The shell dims the robot behind it.
export function DocsPanel({
  page, selectedPlanFinding, history, contract, expectedRevision, diff, onDiff, onApplied, names, onJump,
}: {
  page: PagePayload;
  selectedPlanFinding: Finding | null;
  history: HistoryState;
  contract?: string;
  expectedRevision?: string;
  diff: DiffPayload | null;
  onDiff: (a: string, b?: string) => void;
  onApplied: (contract: string) => Promise<void>;
  names?: Set<string>;
  onJump?: OnJump;
}) {
  const [view, setView] = useState<View>("docs");
  const HistoryMore = pro?.HistoryMore;
  return (
    <Panel title={VIEWS.find((v) => v.value === view)!.label} actions={<Segmented label="Docs view" options={VIEWS} value={view} onChange={setView} />}>
      {view === "docs" ? (
        <ReferenceFace payload={page.faces.reference} selectedPlanFinding={selectedPlanFinding} names={names} onJump={onJump} />
      ) : view === "ways" ? (
        <WaysFace />
      ) : (
        <>
          <HistoryDrawer
            refusal={history.refusal}
            pending={history.pending}
            entries={history.entries}
            contract={contract}
            expectedRevision={expectedRevision}
            onDiff={onDiff}
            onApplied={onApplied}
            onJump={onJump}
            more={HistoryMore ? (e) => <HistoryMore page={page} contract={contract} sha={e.sha} /> : undefined}
            result={diff && <DiffRows diff={diff} onJump={onJump} />}
          />
        </>
      )}
    </Panel>
  );
}
