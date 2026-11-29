import type { ReactNode } from "react";

import { INLINE, plainReading } from "../shared/answerMarks";

// The few marks an answer may use, drawn as React elements only (never HTML, never a link or an image): **bold**, `inline code`,
// "- " list lines, and a line starting with #, ## or ### as one bold line. Everything else is shown exactly as written; a mark
// with no closing mark yet (an answer cut off or half-written) stays plain text.
// `marker` writes the dotted unverified marks: it gets the text of every run of one line or item and returns one node per run,
// so a match is found on the joined plain reading and may cross a mark boundary ("**9** kg").
export type Marker = (runs: string[]) => ReactNode[];
const HEADING = /^ {0,3}#{1,3} +(\S.*)$/;
const ITEM = /^- (.*)$/;
// ponytail: above this many characters the answer is drawn as plain text with no formatting pass (a 200 kB answer of repeated marks took seconds); raise it if real answers get this long.
export const FORMAT_LIMIT = 20_000;

function inline(text: string, marker: Marker): ReactNode[] {
  const runs: { text: string; tag: "span" | "strong" | "code" }[] = [];
  let at = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > at) runs.push({ text: text.slice(at, m.index), tag: "span" });
    runs.push(m[1] !== undefined ? { text: m[1], tag: "code" } : { text: m[2]!, tag: "strong" });
    at = m.index + m[0].length;
  }
  if (at < text.length) runs.push({ text: text.slice(at), tag: "span" });
  const nodes = marker(runs.map((r) => r.text));
  return runs.map((r, i) => (r.tag === "strong" ? <strong key={i}>{nodes[i]}</strong> : r.tag === "code" ? <code key={i}>{nodes[i]}</code> : <span key={i}>{nodes[i]}</span>));
}

export function FormattedAnswer({ text, marker }: { text: string; marker: Marker }) {
  // Above the cap the answer is the plain reading (marks taken off), so a split number ("**9** kg") is still found and dotted.
  if (text.length > FORMAT_LIMIT) return <>{marker([plainReading(text.replace(/\r\n?/g, "\n"))])}</>;
  const blocks: ReactNode[] = [];
  let plain: string[] = [], items: string[] = [];
  const flush = () => {
    if (plain.length) blocks.push(<span key={blocks.length}>{inline(plain.join("\n"), marker)}</span>);
    if (items.length) blocks.push(<ul key={blocks.length} className="assistant-fmt-list">{items.map((s, i) => <li key={i}>{inline(s, marker)}</li>)}</ul>);
    plain = []; items = [];
  };
  for (const line of text.replace(/\r\n?/g, "\n").split("\n")) {
    const head = HEADING.exec(line), item = ITEM.exec(line);
    if (head) { flush(); blocks.push(<p key={blocks.length} className="assistant-fmt-head"><strong>{inline(head[1]!, marker)}</strong></p>); }
    else if (item) { if (plain.length) flush(); items.push(item[1]!); }
    else { if (items.length) flush(); plain.push(line); }
  }
  flush();
  return <>{blocks}</>;
}
