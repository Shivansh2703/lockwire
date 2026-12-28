// Guides the Assistant loads on demand: the short ones in ./guides, written for it, and Lockwire's own docs/guides pages (the public ones; Pro adds its own).
// Both are bundled as text at build time. A guide is found by its name in a map, never by a path, and no guide is sent with every turn:
// the system text carries only the titles.
import type { GuideEntry } from "../shared/ipc-contract";
import type { LocalResult } from "./assistantTools";

const named = (found: Record<string, string>, prefix: string): [string, string][] =>
  Object.keys(found).sort().map((path) => [prefix + path.split("/").pop()!.replace(/\.md$/, ""), found[path]!]);
const GUIDES = new Map(named(import.meta.glob<string>("./guides/*.md", { query: "?raw", import: "default", eager: true }), ""));
// Lockwire's own pages: an explicit allow-list of the public ones, so a page added to docs/guides stays out of a free build until it is named here
// (main/pro/guides.test.ts fails until a new page is named as public or paid). Pro's pages arrive through `registerDocs` from main/pro/guides.ts.
// A Vite glob must be literal, so the list is written once, here.
const DOCS = new Map(named(import.meta.glob<string>("../../../docs/guides/{agents,app,checks,ci,closed-loops,index,isaac,lerobot,mujoco,onshape,part-swap,parts,servo-recorder,upgrading,users}.md", { query: "?raw", import: "default", eager: true }), "docs/"));

/** Pro's pages join the same map, the way a Pro tool joins the tool table (a glob's result: path to text). */
export const registerDocs = (found: Record<string, string>): void => { for (const [name, text] of named(found, "docs/")) DOCS.set(name, text); };

/** Pro's short guides join the free ones (a glob's result: path to text). A name already taken would silently replace a free guide, so it throws. */
export const registerGuides = (found: Record<string, string>): void => {
  for (const [name, text] of named(found, "")) { if (GUIDES.has(name)) throw new Error(`guide "${name}" is registered twice`); GUIDES.set(name, text); }
};

/** A guide's title and its one line: `# Title` then the next line, or a docs page's `title:` and `description:`. */
const head = (text: string): [string, string] => {
  const page = /^---\ntitle: (.*)\ndescription: (.*)\n/.exec(text);
  const [title = "", line = ""] = page ? page.slice(1) : text.split("\n").filter(Boolean);
  return [title.replace(/^# /, ""), line];
};
const lines = (guides: Map<string, string>) => [...guides].map(([name, text]) => `- ${name}: ${head(text).join(". ")}`).join("\n");

/** The titles of the short guides, for the system text. */
export const guideTitles = (): string[] => [...GUIDES.values()].map((text) => head(text)[0]);

/** The pages written for people, for Help > Lockwire Guides: the docs pages only (never the short guides, which are instructions to the Assistant). Local text, so it needs no key and no robot. A docs page front matter is dropped. */
export const guideEntries = (): GuideEntry[] =>
  [...DOCS].map(([name, text]) => { const [title, line] = head(text); return { name, title, line, text: text.replace(/^---\n[\s\S]*?\n---\n/, "").trim() }; });

export const listGuides = async (): Promise<LocalResult> => ({
  own: true,
  text: `Short guides (name: title. what it covers):\n${lines(GUIDES)}\n\nLockwire's own documentation pages:\n${lines(DOCS)}\n\nCall read-guide with a name.`,
});

export const readGuide = async (input: Record<string, unknown>): Promise<LocalResult> => {
  const name = typeof input.name === "string" ? input.name.trim() : "";
  const text = GUIDES.get(name) ?? DOCS.get(name);
  return text ? { text, own: true } : { text: `There is no guide called "${name.slice(0, 80)}". Call list-guides to see the names.`, error: true, own: true };
};
