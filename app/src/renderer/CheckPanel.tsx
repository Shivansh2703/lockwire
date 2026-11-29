import { Fragment, createContext, useContext, useEffect, useState, type ReactNode } from "react";

import type { AddsUpRow, Figure as ApiFigure, ForceDocument, RequirementRow, RobotGraph, RobotJoint } from "../shared/api.gen";
import type { Card, CheckFacePayload } from "./checkFacePayload";
import { FindingList, ModeBlocks, VERDICT, WHOLE, capChips, chipJump, linkTo, liveChips, modeHeads, targetChips, type Chip, type FindingItem } from "./FindingList";
import { insteadJump, type Jump, type OnJump } from "./jump";
import { graphLabels, partNames } from "./partNames";
import { Button, CommandLine, Disclosure, Figure, FindingDetail, FindingRow, Panel, StatusPill } from "./kit";
import { MASS_NOMINAL, massLine } from "./MeasureCompareDeclare";
import { witnessWords } from "../shared/witness";
import { backToDrawn, poseTarget, showPose, useViewState } from "./scene/viewState";
import { useShown } from "./shown";
import { SwapPanel } from "./SwapPanel";

// Check: the verdict, one row per finding, the selected one open inline. Every
// word is the payload's own; the only fixed words are the panel title, the verdict label,
// the count caption and the row captions.
const fig = (f: ApiFigure) => (
  <span title={f.by}>
    <Figure value={f.value} unit={f.unit || undefined} kind={f.kind} />
  </span>
);

// Owner ids are engine slugs; show them as words ("power-integration" -> "Power").
const ownerWord = (o: string) => { const w = o.replace(/-integration$/, "").replace(/[-_]/g, " "); return w.replace(/^./, (c) => c.toUpperCase()); };

// GO whose only scored item is the lock agreeing with itself: the page payload's adds_up is empty
// (nothing physical compared) while the verdict stays GO. Say so beside the word.
const SELF_ONLY = "Locked. Nothing physical compared yet. Declare the robot's mass or a part's datasheet figure to compare it.";
export const selfAgreementOnly = (p: Pick<CheckFacePayload, "verdict" | "adds_up">) => p.verdict === "GO" && p.adds_up?.length === 0;

export function CheckPanel({
  payload, graph, forces, joints, selected, onSelect, onRecheck, rechecking, pills, more, onJump, onCompare, notice, saved, contract, expectedRevision, onSwapped,
}: {
  payload: CheckFacePayload;
  /** The robot graph: its nodes carry each part's display name (what GraphView shows). */
  graph?: RobotGraph | null;
  /** SHOW-POSE: the page's forces (each joint's worst pose) and the joints the 3D view draws; without both, no finding offers its pose. */
  forces?: Pick<ForceDocument, "joint_torques" | "standing"> | null;
  joints?: RobotJoint[];
  selected: number | null;
  onSelect: (index: number | null) => void;
  onRecheck?: () => void;
  /** A re-check of this robot is running: the verdict is marked busy and Re-check is off until the reply. */
  rechecking?: boolean;
  /** Extra header pills from the optional pro/ slot. */
  pills?: ReactNode;
  /** Extra section under the findings from the optional pro/ slot. */
  more?: ReactNode;
  /** Chips, numbers, fixes and alternatives lead to the part or the Declare row they name. */
  onJump?: OnJump;
  /** "Compare with datasheet": the whole-robot button on the verdict card (part rows say "Declare it"). */
  onCompare?: () => void;
  /** One row under the verdict (the mesh-folder fixer): inside the panel, never over the verdict. */
  notice?: ReactNode;
  /** Where the lockfile was just saved ("saved beside your model"): the count line's last item. */
  saved?: string;
  /** The open lockfile and its revision: with `onSwapped`, a servo finding offers Part Swap. */
  contract?: string;
  expectedRevision?: string;
  /** A swap was written: re-check. */
  onSwapped?: (lines: string[]) => void;
}) {
  const [swapJoint, setSwapJoint] = useState<string | null>(null);
  // Display only: the verdict, its count and the selection still speak for every finding.
  const [sev, setSev] = useState("");
  const [part, setPart] = useState("");
  const [verdictStatus, verdictLabel] = VERDICT[payload.verdict] ?? ["muted", payload.verdict];
  const owners = [...new Set(payload.findings.map((f) => f.owner).filter((o): o is string => Boolean(o)))];
  // "Frames without mass" is normal on a fresh robot: a row like any warning (the count line counts it), never opened first.
  const isNote = (i: number) => payload.cards[i]!.quantity === MASSLESS;
  const groups = groupCards(payload.cards);
  const problem = (g: Group) => ["violation", "warning"].includes(payload.cards[g.members[0]!]!.severity) && !isNote(g.members[0]!);
  const firstProblem = groups.find(problem)?.members[0];
  // As on the command line: advice with no source yet, and a check `lockwire check` never runs (the 3D view's
  // placement), are drawn but not counted. Each such row says so, and the count line names the advice.
  const finding = (c: Card) => payload.findings.find((f) => f.quantity === c.quantity);
  const outside = (c: Card) => c.severity === "warning" && finding(c)?.advice_unsourced ? "Advice, not yet sourced" : c.quantity && !finding(c) ? OUTSIDE : undefined;
  const isAdvice = (c: Card) => outside(c)?.startsWith("Advice") ?? false;
  // What a row is, in the count line's words: an advice card is advice, not a warning.
  const kind = (c: Card) => (isAdvice(c) ? "advice" : c.severity);
  const advice = groups.filter((g) => isAdvice(payload.cards[g.members[0]!]!)).length;
  const { problems, quiet } = countWords(payload, advice);
  // The parts the engine says findings involve (Card.involves), named by a target's label when one matches.
  const nameOf = partNames([...payload.cards.flatMap((c) => c.targets.map((t) => [t.id, t.label] as const)), ...graphLabels(graph)]);
  const parts = [...new Set(groups.flatMap((g) => g.members.flatMap((i) => payload.cards[i]!.involves ?? [])))].map((id) => ({ id, name: nameOf(id) }));
  // Two part ids can read the same ("Battery"): the filter lists each name once and keeps every id that reads so.
  const partOptions = parts.filter((p, i) => parts.findIndex((q) => q.name === p.name) === i);
  const keep = (g: Group) => (!sev || kind(payload.cards[g.members[0]!]!) === sev) && (!part || g.members.some((i) => payload.cards[i]!.involves?.some((id) => nameOf(id) === nameOf(part))));
  const shown = groups.filter(keep).length;
  // The list title counts what the count line counts, over the rows the filters keep.
  const notScored = groups.filter(keep).flatMap((g) => g.members.map((i) => payload.cards[i]!)).filter((c) => c.severity === "not_scored" && !outside(c)).reduce((n, c) => n + c.count, 0);
  // Passed joint torques (the page payload's own rows): only under "Passed torques", never in the default view.
  const torques = torqueRows(payload.adds_up);
  const [passedSel, setPassedSel] = useState<number | null>(null);
  const accepted = payload.accepted ?? [];
  // the command line's split: "N accepted" (scored comparisons) and "M other accepted"; the engine's numbers, not a recount
  const scoredAccepted = payload.accepted_scored ?? accepted.length;
  const count = [...problems, quiet, scoredAccepted ? `${scoredAccepted} accepted` : "", accepted.length - scoredAccepted ? `${accepted.length - scoredAccepted} other accepted` : "", saved].filter(Boolean)
    .flatMap((c, i) => [...(i ? [" · "] : []), <Fragment key={i}>{c}</Fragment>]);
  // Check lands on the first problem, already open: nothing to tap to see what is wrong (mockup 2B).
  useEffect(() => { if (selected === null && firstProblem !== undefined) onSelect(firstProblem); }, [payload.cards]);
  const onSwap = contract && expectedRevision && onSwapped ? setSwapJoint : undefined;
  const items = groups.flatMap((g, gi) => {
    if (!keep(g)) return [];
    const out = outside(payload.cards[g.members[0]!]!);
    const item = groupItem(payload.cards, g, selected, onSelect, onJump, payload.cli_line, onSwap, finding(payload.cards[g.members[0]!]!)?.next_command);
    const tip = out?.startsWith("Advice");
    return [{ ...item, note: tip ? out : undefined, advice: tip, className: tip ? "finding-card severity-advice" : item.className, placement: out === OUTSIDE, noWord: out === OUTSIDE, word: isNote(g.members[0]!) ? "Note" : undefined, index: gi }];
  });
  if (swapJoint && contract && expectedRevision && onSwapped) {
    return <SwapPanel contract={contract} revision={expectedRevision} joint={swapJoint} onClose={() => setSwapJoint(null)} onApplied={(lines) => { setSwapJoint(null); onSwapped(lines); }} />;
  }
  return (
    <PoseFor.Provider value={{ forces: forces ?? null, joints: joints ?? [] }}>
    <Panel>
      <div className={`check-verdict check-verdict-${verdictStatus}`}>
        <div className={`check-headline verdict-${payload.verdict.toLowerCase().replace(/_/g, "-")}`} role="status" aria-busy={rechecking || undefined} title={payload.headline}>
          <span className="check-verdict-kicker">Verdict</span>
          <span className="check-verdict-word">{verdictLabel}</span>
          <span className="check-count">{count}</span>
          {selfAgreementOnly(payload) && <span className="check-count check-count-note">{SELF_ONLY}</span>}
        </div>
        {/* One wrapping group: at 1280x800 the pair drops under the headline instead of clipping. */}
        {(onCompare || onRecheck) && (
          <div className="check-verdict-actions">
            {onCompare && <Button variant="quiet" onClick={onCompare}>Compare with datasheet</Button>}
            {onRecheck && <Button variant="primary" disabled={rechecking} onClick={onRecheck}>Re-check</Button>}
          </div>
        )}
      </div>
      {notice}
      {(payload.notes ?? []).map((n, i) => <p key={i} className="check-note">{n}</p>)}
      {(pills || owners.length > 1) && (
        <div className="check-pills">
          {pills}
          {owners.map((o) => {
            // An owner pill selects that owner's first card (stays in Check: who owns it, then what it is).
            const card = payload.cards.findIndex((c) => c.owner === o);
            const pill = <><span className="kit-sr">Owner: </span><StatusPill status="muted">{ownerWord(o)}</StatusPill></>;
            return card < 0
              ? <span key={o} title="Who owns these findings">{pill}</span>
              : <button key={o} type="button" className="kit-pill-btn" title={`Show ${ownerWord(o)}'s finding`} aria-pressed={selected === card} onClick={() => onSelect(selected === card ? null : card)}>{pill}</button>;
          })}
        </div>
      )}
      {firstProblem !== undefined && <h3 className="check-section">Findings</h3>}
      {(groups.length > 1 || torques.length > 0) && (
        <div className="check-filter">
          <label><span className="kit-sr">Show</span>
            <select value={sev} onChange={(e) => setSev(e.target.value)}>
              <option value="">All</option><option value="violation">Violations</option><option value="warning">Warnings</option>{advice > 0 && <option value="advice">Advice</option>}<option value="not_scored">Not scored</option>{torques.length > 0 && <option value="passed">Passed torques</option>}
            </select>
          </label>
          {parts.length > 0 && (
            <label><span className="kit-sr">Part</span>
              <select value={part} onChange={(e) => setPart(e.target.value)}>
                <option value="">Any part</option>
                {partOptions.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
          )}
          {(sev || part) && <><span className="check-filter-count">{sev === "passed" ? `${torques.length} passed` : `Showing ${shown} of ${groups.length}`}</span><Button variant="quiet" onClick={() => { setSev(""); setPart(""); }}>Clear</Button></>}
        </div>
      )}
      {sev === "passed" ? <FindingList selected={passedSel} onSelect={setPassedSel} items={torques.map(passedItem)} /> : <FindingList selected={groupOf(groups, selected)} onSelect={(g) => onSelect(g === null ? null : groups[g]!.members[0]!)} items={items.filter((it) => !it.placement)} quietSummary={() => `Not scored (${notScored})`} />}
      {/* The placement row is not a finding of `lockwire check`: its own heading, no count that reads as checks. */}
      {sev !== "passed" && items.some((it) => it.placement) && <FindingList selected={groupOf(groups, selected)} onSelect={(g) => onSelect(g === null ? null : groups[g]!.members[0]!)} items={items.filter((it) => it.placement)} quietSummary={() => OUTSIDE} />}
      {accepted.length > 0 && (
        // Accepted on record: muted, never red, never hidden.
        <Disclosure summary={`Accepted (${accepted.length})`}>
          {accepted.map((a, i) => <p key={i} className="check-note">{a.title}: {a.reason.replace(/\.$/, "")}. Witness: {witnessWords(a.witness)}, {a.date}</p>)}
        </Disclosure>
      )}
      {(payload.requirements ?? []).length > 0 && <Requirements rows={payload.requirements!} />}
      {more}
    </Panel>
    </PoseFor.Provider>
  );
}

/** The mode header ("Stall · 194.4 W of 60 W") from the card's typed figures; null without them. */
const headOf = (card: Card) => modeHeads([{ observed: card.raw, observed_quantity: card.observed, expected_quantity: card.expected }], [card.targets.find((t) => t.kind === "rail")?.label])?.[0];

/** One card opened: with typed numbers, the mode header, one Fix line, and the figures behind
 * "Show the exact finding"; without, the figures lead as before. */
/** A servo-stall card (page.py's own test: the effort shape, a stall torque expected): its joint
 * and the exact model-file edit from the finding's action line (`fix` is reworded). */
export function servoStall(card: Card): { joint: string; edit: string } | null {
  if (card.shape !== "model/joints/*/limits/effort" || !/expected\s.*stall torque/.test(card.raw)) return null;
  const edit = /action\s.*?; (in .+?), then re-lock/.exec(card.raw)?.[1];
  const joint = /^model\/joints\/(.+)\/limits\/effort$/.exec(card.quantity ?? "")?.[1]; // a joint name may contain "/"
  return edit && joint ? { joint, edit } : null;
}

/** Swap opens the panel; "Set limit" only shows the edit to make in the model file (the app never writes it). */
function ServoActions({ joint, edit, onSwap }: { joint: string; edit: string; onSwap?: (joint: string) => void }) {
  const [shown, setShown] = useState(false);
  const here = useShown(); // the edit as shown; Copy copies it as the engine wrote it
  return (
    <div className="check-servo">
      <div className="check-verdict-actions">
        {onSwap && <Button variant="primary" onClick={() => onSwap(joint)}>Swap</Button>}
        <Button variant="quiet" onClick={() => setShown(true)}>{"Set limit to servo's stall"}</Button>
      </div>
      {shown && (
        <p className="check-edit">
          <code>{here(edit)}</code>
          <Button variant="quiet" onClick={() => void navigator.clipboard?.writeText(edit)}>Copy</Button>
        </p>
      )}
    </div>
  );
}

const NO_NUMBERS = /^Numbers not shown/;

function Detail({ card, onJump, cli, bare, onSwap }: { card: Card; onJump?: OnJump; cli?: string | null; bare?: boolean; onSwap?: (joint: string) => void }) {
  const servo = servoStall(card);
  // Display only: servoStall, barOf and Copy read the engine's own text; the screen never prints this machine's path.
  const shown = useShown();
  // The "i" opens the exact finding, where the note is written out.
  const [exact, setExact] = useState(false);
  // "Numbers not shown" is filler: say it only when nothing else is there to read.
  const note = card.figure_note && (!NO_NUMBERS.test(card.figure_note) || (!card.observed && !card.expected && !card.body)) ? shown(card.figure_note) : null;
  const info = note ? <button type="button" className="finding-info" aria-label={note!} title={note!} onClick={() => setExact(true)}>i</button> : null;
  // A number or the fix leads to the quantity's Declare row (else the card's parts light).
  const own: Jump = { path: card.quantity, targets: card.targets };
  // Nowhere to go: the link opens the exact finding (while it is shut), else the text stays plain.
  const to = (label: string, node: ReactNode, jump: Jump = own) => linkTo(onJump, label, node, jump, exact ? undefined : () => setExact(true));
  const at = card.quantity ? `Go to ${card.quantity}` : "Show its parts";
  const head = headOf(card);
  const figures: { label: string; value: ReactNode }[] = [
    card.observed && { label: "Observed", value: <>{to(at, fig(card.observed))}{info}</> },
    card.expected && { label: "Expected", value: <>{to(at, fig(card.expected))}{card.observed ? null : info}</> },
  ].flatMap((r) => (r ? [r] : []));
  const instead = [
    ...card.instead.map((a, i) => ({ label: i === 0 ? "Instead" : "", value: to(`Show ${a.text}`, <span className="finding-alt" title={shown(a.text)}>{shown(a.text)}</span>, insteadJump(a)) })),
  ];
  const fix = { label: "Fix", value: to(at, <span className="finding-fix">{shown(card.fix)}</span>) };
  // A found fault with no drawn figures states its measured and needed values in the open: no tap.
  const showBody = !!card.body && !card.observed && !card.expected && card.severity !== "not_scored";
  const body = (
    <div className="check-detail">
      <LimitBar card={card} />
      <FindingDetail rows={head ? [fix, ...instead] : [...figures, ...instead, fix]} />
      {showBody && <p className="finding-body">{shown(card.body!)}</p>}
      <ShowPose quantity={card.quantity} />
      {servo && <ServoActions joint={servo.joint} edit={servo.edit} onSwap={onSwap} />}
      <Disclosure summary="Show the exact finding" open={exact || undefined}>
        {head && <FindingDetail rows={figures} />}
        {!card.observed && !card.expected && card.body && !showBody && <p className="finding-body">{shown(card.body)}</p>}
        {note && <p className="finding-note">{note}</p>}
        <Disclosure summary="Raw output"><pre className="finding-raw">{shown(card.raw)}</pre></Disclosure>
        {cli && <CommandLine command={cli} />}
      </Disclosure>
    </div>
  );
  return head && !bare ? <ModeBlocks heads={[head]} details={[body]} /> : body;
}

/** Value against its limit: width = value/limit (drawn at most to twice the limit), the part past the limit in red.
 * Needs both typed figures in one unit and a positive limit; otherwise nothing is drawn. */
export function barOf(card: Pick<Card, "observed" | "expected"> & { raw?: string }) {
  // A finding without typed figures (the servo-stall one) still states "observed 0.40 N*m" / "expected <= 0.226 N*m" in its own lines.
  const read = (word: string) => { const m = new RegExp(`\\b${word}\\s+(?:<=\\s*)?(\\d+(?:\\.\\d+)?)\\s+([^\\s,;]+)`).exec(card.raw ?? ""); return m ? { value: Number(m[1]), unit: m[2]! } : null; };
  const o = card.observed ?? read("observed"), e = card.expected ?? read("expected");
  if (!o || !e || o.unit !== e.unit || !(e.value > 0) || !Number.isFinite(o.value) || o.value < 0) return null;
  // "expected >= N" is a floor (a servo's torque against what the joint needs): short of it is the bad side.
  const floor = /expected\s+>=/.test(card.raw ?? "");
  if (floor && !(o.value > 0)) return null;
  const ratio = floor ? e.value / o.value : o.value / e.value;
  const drawn = Math.min(ratio, 2), good = ratio > 1 ? 1 / drawn : ratio, fill = ratio > 1 ? 1 : ratio;
  const n = (v: number) => String(+v.toPrecision(3));
  const words = floor ? `${n(o.value)} ${o.unit} available against ${n(e.value)} ${e.unit} needed` : `${n(o.value)} ${o.unit} against a limit of ${n(e.value)} ${e.unit}`;
  return { ratio, good, fill, words: words.trim(), over: floor ? "short by " : "over by ", pct: Math.round(floor ? (1 - 1 / ratio) * 100 : (ratio - 1) * 100) };
}

/** SHOW-POSE: the degrees the engine found a joint's worst torque at, for a finding on that joint's effort or standing torque (null for any other). */
export function worstPose(forces: Pick<ForceDocument, "joint_torques" | "standing"> | null | undefined, quantity: string): Record<string, number> | null {
  const m = /^model\/joints\/(.+)\/(limits\/effort|standing_torque|standing\/([^/]+))$/.exec(quantity);
  if (!m || !forces) return null;
  if (m[2] === "limits/effort") return forces.joint_torques?.find((r) => r.joint === m[1])?.pose_deg ?? null;
  const rows = (forces.standing ?? []).filter((r) => r.joint === m[1] && (!m[3] || r.case === m[3]));
  return rows.sort((a, b) => b.share - a.share)[0]?.peak_pose_deg ?? null;
}

/** The numbers the Show-this-pose control reads, and the joints the 3D view can pose (none when it has no body to draw). */
const PoseFor = createContext<{ forces: Pick<ForceDocument, "joint_torques" | "standing"> | null; joints: RobotJoint[] }>({ forces: null, joints: [] });

/** "Show this pose": the 3D robot eases to the pose where this finding's joint is worst, and back. Hidden when the view cannot pose it. View only. */
function ShowPose({ quantity }: { quantity: string | null | undefined }) {
  const { forces, joints } = useContext(PoseFor);
  const view = useViewState();
  const deg = quantity ? worstPose(forces, quantity) : null;
  const target = deg ? poseTarget(deg, joints, view.pose) : {};
  if (!quantity || !Object.keys(target).length) return null;
  const on = view.shown?.key === quantity;
  return (
    <div className="check-verdict-actions">
      <Button variant="quiet" onClick={() => (on ? backToDrawn() : showPose(quantity, target))}>{on ? "Back to drawn pose" : "Show this pose"}</Button>
      {on && <p className="check-note">Posed for viewing only. Not saved.</p>}
    </div>
  );
}

/** The passed torque comparisons in the page payload, each the engine's `--all` line word for word. */
export const torqueRows = (rows: AddsUpRow[] = []) => rows.filter((r) => /^model\/joints\/.+\/(?:limits\/effort|standing\/[^/\n]+)\n/.test(r.raw));

/** A joint's passed torque against its effort limit in the engine's numbers ("0.81 N*m of 1.50 N*m, 0.69 N*m headroom"); null without one. */
export function jointTorque(rows: AddsUpRow[] | undefined, joint: string): string | null {
  const head = `model/joints/${joint}/limits/effort\n`;
  // The torque-needed row (its limit is the joint's), not the limit-against-the-servo's-stall row on the same path.
  const m = (rows ?? []).map((x) => x.raw.startsWith(head) && /^ {2}observed: (.+)\n {2}expected: <= (.+) joint effort limit\n {2}margin: (.+)$/.exec(x.raw.slice(head.length))).find(Boolean);
  return m ? `${m[1]} of ${m[2]}, ${m[3]}` : null;
}

/** A passed torque in the failing torque row's shape: the row, its bar against the limit, the exact finding. */
function passedItem(r: AddsUpRow, i: number): FindingItem {
  const read = (word: string) => { const m = new RegExp(`${word}:\\s+(?:<=\\s*)?(\\d+(?:\\.\\d+)?)\\s+(\\S+)`).exec(r.raw); return m ? { value: Number(m[1]), unit: m[2]! } : null; };
  return {
    key: `passed-${i}`, severity: "go", title: r.name, className: "finding-card severity-passed", index: i,
    detail: (
      <div className="check-detail">
        <LimitBar card={{ observed: read("observed"), expected: read("expected") } as Pick<Card, "observed" | "expected">} words={r.margin} />
        <ShowPose quantity={r.raw.split("\n")[0]} />
        <Disclosure summary="Show the exact finding"><pre className="finding-raw">{r.raw}</pre></Disclosure>
      </div>
    ),
  };
}

/** `words` replaces the bar's own words (a passed row says its margin as the engine wrote it). */
function LimitBar({ card, words }: { card: Pick<Card, "observed" | "expected"> & { raw?: string }; words?: string }) {
  const b = barOf(card);
  if (!b) return null;
  const over = b.ratio > 1;
  const bg = `linear-gradient(to right, var(--go) ${b.good * 100}%, var(--bad) 0 ${b.fill * 100}%, var(--line) 0)`;
  return (
    <div className="check-limit" data-ratio={b.ratio.toFixed(3)}>
      <p className={`check-limit-words${over ? " is-over" : ""}`}>{words ?? b.words}{over ? `, ${b.over}${b.pct}%` : ""}</p>
      <i className={`conn-bar${over ? " is-over" : ""}`} style={{ background: bg, height: 6, display: "block" }} aria-hidden="true" />
    </div>
  );
}

const REQUIREMENT_WORDS = { proven: "Proven", unproven: "Unproven: no check proves it yet", failing: "Failing" } as const;

/** Pro: each plan requirement with the check behind it. A requirement no check covers says so. */
function Requirements({ rows }: { rows: RequirementRow[] }) {
  return (
    <div className="check-requirements">
      <h3 className="check-section">Requirements</h3>
      {rows.map((r) => (
        <p key={r.id} className={`check-note check-req check-req-${r.status}`} title={r.why}>
          <b>{r.text}</b>: {REQUIREMENT_WORDS[r.status]}
        </p>
      ))}
    </div>
  );
}

const MASSLESS = "model/links/massless_frames";
/** A row `lockwire check` never makes (the 3D view's placement check): its own list, under this heading. */
const OUTSIDE = "Not part of the check";
/** A count, never the link ids: the engine's raw line names them ("observed  2 massless frames (...): a, b"). */
const noteWords = (c: Card) => {
  const n = /observed\s+(\d+) massless/.exec(c.raw)?.[1];
  return `${n ?? "Some"} ${n === "1" ? "frame" : "frames"} without mass, normal for sensor and mount frames`;
};

// Repeated findings (same check, same wording) are one row: "Drives joint x12". Grouping keys are
// the engine's own (shape, severity, title); `members` are indices into `cards` so selection,
// and the robot's highlight, still speak in card indices.
interface Group { members: number[] }

/** "Supply 5 V rail overloaded in the 7W mode" and "... in the stall mode" are one rail's one fault. */
const noMode = (title: string) => title.replace(/( rail (?:overloaded|load)) in the .+ mode$/, "$1");

/** A weak-servo card's own title is "<Part>: <numbers>", its row's title (one line per joint, no shared note). */
const rowTitled = (c: Card) => !!c.group_title && c.label === "Servo too weak";

const groupCards = (cards: Card[]): Group[] => {
  const byKey = new Map<string, Group>();
  const out: Group[] = [];
  cards.forEach((c, i) => {
    // A rail's budget and current-limit cards are one fact (the engine's cluster_root): one row.
    const key = c.cluster_root ? `${c.severity}|cluster|${c.cluster_root}` : `${c.severity}|${c.shape}|${c.group_title || noMode(c.title)}`;
    const hit = byKey.get(key);
    if (hit) hit.members.push(i);
    else { const g = { members: [i] }; byKey.set(key, g); out.push(g); }
  });
  return out;
};

/** Plain words, one rule: a red count for violations, an amber count for warnings, then the rest ("1 violation · 1 warning · 5 not scored"), the words of `lockwire check`.
 * The numbers are the engine's own (`lockwire check`'s counts), never a count of the rows drawn: rows fold repeats together. */
const countWords = ({ violations, warnings, unchecked }: { violations: number; warnings: number; unchecked: number }, advice: number) => {
  const fault = violations ? <span className="check-count-violation">{violations} {violations === 1 ? "violation" : "violations"}</span> : null;
  const warn = warnings ? <span className="check-count-warn">{warnings} {warnings === 1 ? "warning" : "warnings"}</span> : null;
  // "no findings" (the command line's words) only when no row is a violation, a warning or advice: never beside one.
  const problems = [fault, warn, advice ? `${advice} advice` : null].filter(Boolean);
  return { problems: problems.length ? problems : ["no findings"], quiet: unchecked ? `${unchecked} not scored` : "" };
};

const groupOf = (groups: Group[], selected: number | null) =>
  selected === null ? null : groups.findIndex((g) => g.members.includes(selected));

function groupItem(cards: Card[], g: Group, selected: number | null, onSelect: (index: number | null) => void, onJump?: OnJump, cli?: string | null, onSwap?: (joint: string) => void, next?: string | null): FindingItem {
  const first = cards[g.members[0]!]!;
  const item = groupRow(cards, g, selected, onSelect, onJump, cli, onSwap);
  // A not-compared row offers the next step its finding names: a command other than declare
  // (re-lock from the model: `lockwire start <urdf>`) is shown as that command, never as Declare it.
  if (first.severity === "not_scored" && next && !/^lockwire declare\b/.test(next)) return { ...item, action: <CommandLine command={next} /> };
  // Otherwise its next step is Declare it (part rows too).
  const declare: Jump = { path: first.quantity, targets: first.targets, declare: true };
  // The datasheet-mass result reads as the comparison it is, and offers Declare it (mockup 3B).
  const mass = first.quantity === MASS_NOMINAL ? massLine(first) : null;
  if ((first.severity !== "not_scored" && !mass) || !onJump?.can(declare)) return item;
  return { ...item, title: mass || item.title, action: <Button variant="quiet" onClick={() => onJump(declare)}>Declare it</Button> };
}

function groupRow(cards: Card[], g: Group, selected: number | null, onSelect: (index: number | null) => void, onJump?: OnJump, cli?: string | null, onSwap?: (joint: string) => void): FindingItem {
  const first = cards[g.members[0]!]!;
  const onChip = onJump && ((c: Chip) => onJump(chipJump(c)));
  const severity = first.severity === "violation" ? "bad" : first.severity === "warning" ? "warn" : "muted";
  const className = `finding-card severity-${first.severity}`;
  if (g.members.length === 1) {
    return { key: `${first.shape}-${g.members[0]!}`, severity, title: first.quantity === MASSLESS ? noteWords(first) : headOf(first) ? noMode(first.title) : first.title, chips: liveChips(first.whole && severity !== "muted" ? WHOLE : capChips(targetChips(first.targets)), onJump), onChip, className, shape: first.shape, detail: <Detail card={first} onJump={onJump} cli={cli} onSwap={onSwap} /> };
  }
  const heads = modeHeads(g.members.map((i) => ({ observed: cards[i]!.raw, observed_quantity: cards[i]!.observed, expected_quantity: cards[i]!.expected })), g.members.map((i) => cards[i]!.targets.find((t) => t.kind === "rail")?.label));
  const targets = g.members.flatMap((i) => cards[i]!.targets).filter((t, n, all) => all.findIndex((u) => u.id === t.id && u.kind === t.kind) === n);
  const merged = !first.group_title && heads && (!!first.cluster_root || g.members.some((i) => noMode(cards[i]!.title) !== cards[i]!.title));
  if (merged) {
    return { key: `${first.shape}-${g.members[0]!}`, severity, title: noMode(first.title), chips: liveChips(capChips(targetChips(targets)), onJump), onChip, className, shape: first.shape, detail: <ModeBlocks heads={heads} details={g.members.map((i) => <Detail key={i} card={cards[i]!} onJump={onJump} cli={cli} onSwap={onSwap} bare />)} /> };
  }
  return {
    key: `${first.shape}-${g.members[0]!}`,
    severity,
    title: first.group_title ? first.group_title.replace("{n}", String(g.members.length)) : `${first.label} x${g.members.length}`,
    chips: liveChips(capChips(targetChips(targets)), onJump),
    onChip,
    className,
    shape: first.shape,
    detail: (
      <div className="check-group">
        {!rowTitled(first) && <p className="check-group-note">{first.title}</p>}
        {g.members.map((i) => (
          <div key={i}>
            <FindingRow severity={severity} title={rowTitled(cards[i]!) ? cards[i]!.title : cards[i]!.targets[0]?.label ?? cards[i]!.label} chips={liveChips(targetChips(cards[i]!.targets.slice(1)), onJump)} selected={selected === i} onSelect={() => onSelect(selected === i ? g.members[0]! : i)} onChip={onChip && ((c) => onChip(c as Chip))} />
            {selected === i && <Detail card={cards[i]!} onJump={onJump} cli={cli} onSwap={onSwap} />}
          </div>
        ))}
      </div>
    ),
  };
}

/** The verdict card while the findings are still being worked out: never a stale or a guessed verdict. */
export function CheckPending() {
  return (
    <Panel>
      <div className="check-verdict check-verdict-muted">
        <div className="check-headline verdict-pending" role="status">
          <span className="check-verdict-kicker">Verdict</span>
          <span className="check-verdict-word">Checking…</span>
        </div>
      </div>
    </Panel>
  );
}
