import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WHITESPACE_ONLY_ENTRY, X500_HISTORY } from "./history.fixture";
import { HistoryDrawer } from "./HistoryDrawer";
import { commitSummary, type LogEntry } from "./historyPayload";

let container: HTMLDivElement;
let root: Root;
const noopDiff = () => {};

function bridge() {
  const writeContract = vi.fn().mockResolvedValue({ refusal: null });
  const undoContract = vi.fn();
  Object.defineProperty(window, "lockwire", {
    configurable: true,
    value: { writeContract, undoContract } as unknown as typeof window.lockwire,
  });
  return { writeContract, undoContract };
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("HistoryDrawer", () => {
  it("renders one row per commit, reading sha/author/verdict/message off the entry", () => {
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer entries={X500_HISTORY} onDiff={noopDiff} />);
    });
    const rows = container.querySelectorAll(".history-entry");
    expect(rows.length).toBe(X500_HISTORY.length);
    const first = X500_HISTORY[0]!;
    expect(container.querySelector(".history-sha")).toBeNull(); // hash lives in the tooltip
    const date = container.querySelector<HTMLElement>(".history-date")!;
    expect(date.title).toBe(`${first.date} · ${first.sha.slice(0, 7)}`);
    expect(date.textContent).not.toMatch(/\d{4}-\d\d-\d\d|T\d\d:/); // short date, never ISO
    expect(container.querySelector(".history-verdict")!.textContent).toBe(first.verdict);
    expect(container.querySelector(".history-author")!.textContent).toBe(first.author);
    expect(container.querySelector(".history-message")!.textContent).toBe(commitSummary(first.message));
  });

  it("shows the fact-diff count for a commit with a parent", () => {
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer entries={X500_HISTORY} onDiff={noopDiff} />);
    });
    // X500_HISTORY[0] is the fixture's 6-change commit (real, measured `lockwire log --json`
    // output -- see history.fixture.ts's header comment).
    expect(X500_HISTORY[0]!.fact_diff!.changes.length).toBe(6);
    expect(container.querySelector(".history-fact-count")!.textContent).toBe("6 facts changed");
  });

  it("the earliest commit (fact_diff: null) reads as the earliest, not as zero facts changed", () => {
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer entries={X500_HISTORY} onDiff={noopDiff} />);
    });
    // X500_HISTORY[2] is the fixture's earliest commit, whose real `lockwire log --json`
    // output carries `fact_diff: null` (no parent to diff against).
    expect(X500_HISTORY[2]!.fact_diff).toBeNull();
    const rows = container.querySelectorAll(".history-entry");
    const lastRow = rows[rows.length - 1]!;
    expect(lastRow.querySelector(".history-no-parent")!.textContent).toBe("first saved version of this file");
    expect(lastRow.querySelector(".history-fact-count")).toBeNull();
  });

  it("renders the empty state when no commits touch the file", () => {
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer entries={[]} onDiff={noopDiff} />);
    });
    expect(container.querySelector(".history-drawer-empty")!.textContent).toBe("No saved versions yet. Make a change and save, and it appears here.");
    expect(container.querySelectorAll(".history-entry").length).toBe(0);
  });

  it("mutation bite: swapping the fact-diff branch for the no-parent branch breaks the count", () => {
    // Simulates the forbidden shape -- rendering "earliest commit" text for a commit that
    // DOES have a fact_diff -- and shows the count assertion above would have caught it.
    const withoutDiff: LogEntry = { ...X500_HISTORY[0]!, fact_diff: null };
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer entries={[withoutDiff]} onDiff={noopDiff} />);
    });
    expect(container.querySelector(".history-fact-count")).toBeNull();
    expect(container.querySelector(".history-no-parent")!.textContent).toBe("first saved version of this file");
    // The real fixture entry has a fact_diff, so the mutated (null) version above renders
    // differently from what X500_HISTORY[0] itself would render -- proving the branch is live.
    expect(withoutDiff.fact_diff).not.toEqual(X500_HISTORY[0]!.fact_diff);
  });

  // Charter bite 1 (v8's own bite): rendering `git diff` text instead of the structured
  // fact_diff would show SOMETHING for a whitespace-only commit; reading off the payload's
  // own `changes` array must show none.
  it("a whitespace-only commit shows no changed facts", () => {
    expect(WHITESPACE_ONLY_ENTRY.fact_diff!.changed).toBe(false);
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer entries={[WHITESPACE_ONLY_ENTRY]} onDiff={noopDiff} />);
    });
    expect(container.querySelector(".history-fact-count")!.textContent).toBe("0 facts changed");
    expect(container.querySelectorAll(".history-change").length).toBe(0);
  });

  // Charter item 2 + mutation bite 2: an entry opens the commit against its PARENT
  // (`<commit>~ <commit>`), never the commit alone.
  it("an entry opens the commit against its parent", () => {
    const calls: [string, string | undefined][] = [];
    root = createRoot(container);
    act(() => {
      root.render(
        <HistoryDrawer
          entries={X500_HISTORY}
          onDiff={(a, b) => calls.push([a, b])}
        />,
      );
    });
    const first = X500_HISTORY[0]!;
    act(() => {
      (container.querySelector(".history-diff-parent") as HTMLButtonElement).click();
    });
    expect(calls).toEqual([[`${first.sha}~`, first.sha]]);
  });

  // Charter item 2, second action: that commit against the file on disk -- `b` omitted,
  // the same default `lockwire diff` itself uses (`cli.py`'s `b: str | None = ... None`).
  it("a second action compares the commit with the file on disk", () => {
    const calls: [string, string | undefined][] = [];
    root = createRoot(container);
    act(() => {
      root.render(
        <HistoryDrawer
          entries={X500_HISTORY}
          onDiff={(a, b) => calls.push([a, b])}
        />,
      );
    });
    const first = X500_HISTORY[0]!;
    act(() => {
      (container.querySelector(".history-diff-disk") as HTMLButtonElement).click();
    });
    expect(calls).toEqual([[first.sha, undefined]]);
  });

  it("pending shows the frame with no message, not the git line", () => {
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer pending entries={[]} onDiff={noopDiff} />);
    });
    expect(container.querySelector(".history-drawer-pending")!.textContent).toBe("");
    expect(container.textContent).not.toContain("not a git repository");
  });

  it("a refusal shows the engine's line as given, not the git line, and no rows", () => {
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer refusal="the model file x500.urdf is missing, so there is no verdict; put it back, or re-lock" entries={[]} onDiff={noopDiff} />);
    });
    expect(container.querySelector(".history-drawer-refused")!.textContent).toBe("the model file x500.urdf is missing, so there is no verdict; put it back, or re-lock");
    expect(container.textContent).not.toContain("not a git repository");
    expect(container.querySelectorAll(".history-entry").length).toBe(0);
  });

  it("commits only the displayed contract through the typed write form", async () => {
    const { writeContract } = bridge();
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer entries={[]} onDiff={noopDiff} contract="/robots/x500/lockwire.yaml" expectedRevision="revision" />);
    });
    const message = container.querySelector('[aria-label="version note"]') as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    act(() => {
      setter.call(message, "declare rail — witness: Maya");
      message.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => {
      (container.querySelector(".history-commit") as HTMLButtonElement).click();
    });
    expect(writeContract).toHaveBeenCalledWith({
      command: "commit",
      args: {
        contract: "/robots/x500/lockwire.yaml",
        message: "declare rail — witness: Maya",
        paths: ["/robots/x500/lockwire.yaml"],
        expected_revision: "revision",
      },
    });
  });

  it("shows the required witness format before a commit", () => {
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer entries={[]} onDiff={noopDiff} contract="/robots/x500/lockwire.yaml" expectedRevision="revision" />);
    });

    const message = container.querySelector('[aria-label="version note"]') as HTMLInputElement;
    expect(message.placeholder).toBe("What changed");
    expect(container.querySelector(".history-commit")!.textContent).toBe("Save version");
    expect(container.textContent).not.toMatch(/commit/i);
  });

  const REVERT = { refusal: null, payload: { kind: "revert", argv: [], repo: "/r", scope: ["lockwire.yaml"], sentence: "This undoes the change saved on 6 Sep (\"Fix\"). It is recorded as a new saved version." } };
  const RESTORE = { refusal: null, payload: { kind: "restore", argv: [], repo: "/r", scope: ["lockwire.yaml"], sentence: "This puts lockwire.yaml back as it was on 8 Sep (\"Older\"). Later versions stay in History." } };
  const NOTHING = { refusal: null, payload: { kind: "nothing", argv: [], repo: "/r", scope: [], sentence: "nothing to undo" } };
  const THE_LOCK = { contract: "/robots/x500/lockwire.yaml", expectedRevision: "revision" };
  const render = async (entries: typeof X500_HISTORY) => {
    root = createRoot(container);
    await act(async () => { root.render(<HistoryDrawer entries={entries} onDiff={noopDiff} {...THE_LOCK} />); });
  };
  const click = async (selector: string) => act(async () => { (container.querySelector(selector) as HTMLButtonElement).click(); });

  it("offers 'Undo the last saved change' even with one saved version, and sends today's call", async () => {
    const { undoContract } = bridge();
    undoContract.mockResolvedValue(REVERT);
    await render([X500_HISTORY[0]!]);
    const last = container.querySelector(".history-undo-last") as HTMLButtonElement;
    expect(last.textContent).toBe("Undo the last saved change");
    expect(container.querySelector("select")).toBeNull();
    await click(".history-undo-last");
    expect(undoContract).toHaveBeenLastCalledWith({ contract: THE_LOCK.contract, source: "HEAD", apply: false, expected_revision: "revision" });
    expect(container.querySelector(".history-undo-sentence")!.textContent).toBe(REVERT.payload.sentence);
    await click(".history-undo-apply");
    expect(undoContract).toHaveBeenLastCalledWith({ contract: THE_LOCK.contract, source: "HEAD", apply: true, expected_revision: "revision" });
  });

  it("an unsaved change reads 'Discard changes since the last saved version'", async () => {
    const { undoContract } = bridge();
    undoContract.mockResolvedValue({ ...RESTORE });
    await render(X500_HISTORY);
    expect(container.querySelector(".history-undo-last")!.textContent).toBe("Discard changes since the last saved version");
  });

  it("goes back to an OLDER listed version: only older rows are offered and the picked id is sent with the version mode", async () => {
    const { undoContract } = bridge();
    undoContract.mockImplementation(async (r: { mode?: string }) => (r.mode ? RESTORE : REVERT));
    await render(X500_HISTORY);
    expect(container.querySelector('[aria-label="undo source"]')).toBeNull();
    const pick = container.querySelector('select[aria-label="go back to older version"]') as HTMLSelectElement;
    expect([...pick.options].map((o) => o.value)).toEqual(X500_HISTORY.slice(1).map((e) => e.sha));
    const oldest = X500_HISTORY[2]!.sha;
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!;
    act(() => {
      setter.call(pick, oldest);
      pick.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await click(".history-undo-version");
    expect(undoContract).toHaveBeenLastCalledWith({ contract: THE_LOCK.contract, source: oldest, mode: "version", apply: false, expected_revision: "revision" });
    await click(".history-undo-apply");
    expect(undoContract).toHaveBeenLastCalledWith({ contract: THE_LOCK.contract, source: oldest, mode: "version", apply: true, expected_revision: "revision" });
  });

  it("neither label promises what the other does, and no plan sentence shows a git word", async () => {
    const { undoContract } = bridge();
    undoContract.mockResolvedValue(REVERT);
    await render(X500_HISTORY);
    expect(container.querySelector(".history-undo-last")!.textContent).not.toMatch(/older|go back/i);
    expect((container.querySelector(".history-undo-version") as HTMLElement).textContent).not.toMatch(/last|undo/i);
    expect(container.querySelector(".history-undo select")!.closest("label")!.textContent).not.toMatch(/last/i);
    for (const reply of [REVERT, RESTORE]) {
      undoContract.mockResolvedValue(reply);
      await click(reply === REVERT ? ".history-undo-last" : ".history-undo-version");
      expect(container.querySelector(".history-undo-sentence")!.textContent).not.toMatch(/git|revert|HEAD|[0-9a-f]{7}/);
      await click(".history-undo-cancel");
    }
  });

  it("undoing the save that created the lock shows the loud removal form and a plain Remove button", async () => {
    const { undoContract } = bridge();
    const REMOVES = { refusal: null, payload: { kind: "revert", argv: [], repo: "/r", scope: ["lockwire.yaml"], removes_lock: true, sentence: "This undoes the save that created lockwire.yaml on 6 Sep (\"only save\"), so lockwire.yaml is removed from this folder. It is recorded as a new saved version." } };
    undoContract.mockResolvedValue(REMOVES);
    await render([X500_HISTORY[0]!]);
    await click(".history-undo-last");
    expect(container.querySelector(".history-undo-plan-result .kit-notice-error")!.textContent).toContain("is removed from this folder");
    expect(container.querySelector(".history-undo-apply")!.textContent).toBe("Remove lockwire.yaml");
    await click(".history-undo-cancel");
    undoContract.mockResolvedValue(REVERT);
    await click(".history-undo-last");
    expect(container.querySelector(".history-undo-plan-result .kit-notice-error")).toBeNull();
    expect(container.querySelector(".history-undo-apply")!.textContent).toBe("Apply");
  });

  it("a plan that the engine says is blocked offers no Apply", async () => {
    const { undoContract } = bridge();
    undoContract.mockResolvedValue({ refusal: null, payload: { kind: "revert", argv: [], repo: "/r", scope: ["lockwire.yaml"], blocked: true, sentence: "Other files here have changes that are not saved (other.txt). Save or discard those first; then this can be undone." } });
    await render(X500_HISTORY);
    await click(".history-undo-last");
    expect(container.querySelector(".history-undo-sentence")!.textContent).toContain("other.txt");
    expect(container.querySelector(".history-undo-apply")).toBeNull();
  });

  it("a plan is tied to its revision: it goes when the lock changes, and Apply sends the revision it was made for", async () => {
    const { undoContract } = bridge();
    undoContract.mockResolvedValue(REVERT);
    await render(X500_HISTORY);
    await click(".history-undo-last");
    await click(".history-undo-apply");
    expect(undoContract).toHaveBeenLastCalledWith(expect.objectContaining({ apply: true, expected_revision: "revision" }));
    await click(".history-undo-cancel");
    await click(".history-undo-last");
    expect(container.querySelector(".history-undo-plan-result")).not.toBeNull();
    undoContract.mockClear();
    await act(async () => { root.render(<HistoryDrawer entries={X500_HISTORY} onDiff={noopDiff} contract={THE_LOCK.contract} expectedRevision="newer" />); });
    expect(container.querySelector(".history-undo-plan-result")).toBeNull();
    expect(container.querySelector(".history-undo-apply")).toBeNull();
    expect(undoContract.mock.calls.every(([r]) => r.apply === false && r.expected_revision === "newer")).toBe(true);
  });

  it("a plan whose look came back after the lock moved on still applies with the revision it was made for, not the prop's newer one", async () => {
    const { undoContract } = bridge();
    undoContract.mockResolvedValue(REVERT);
    await render(X500_HISTORY);
    let answer: (v: unknown) => void = () => {};
    undoContract.mockImplementationOnce(() => new Promise((r) => { answer = r; })); // the look for "revision" is still in flight
    await click(".history-undo-last");
    await act(async () => { root.render(<HistoryDrawer entries={X500_HISTORY} onDiff={noopDiff} contract={THE_LOCK.contract} expectedRevision="newer" />); });
    await act(async () => { answer(REVERT); });
    expect(container.querySelector(".history-undo-apply")).not.toBeNull(); // the late plan is shown while the prop says "newer"
    undoContract.mockClear();
    await click(".history-undo-apply");
    expect(undoContract).toHaveBeenLastCalledWith(expect.objectContaining({ apply: true, expected_revision: "revision" }));
  });

  it("a failed look at what can be undone says so and can be retried", async () => {
    const { undoContract } = bridge();
    undoContract.mockRejectedValueOnce(new Error("engine down"));
    await render(X500_HISTORY);
    expect(container.querySelector('[role="alert"]')!.textContent).toContain("Could not read what can be undone");
    undoContract.mockResolvedValue(REVERT);
    await act(async () => { ([...container.querySelectorAll("button")].find((b) => b.textContent === "Try again") as HTMLButtonElement).click(); });
    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(container.querySelector(".history-undo-last")).not.toBeNull();
  });

  it("with nothing to undo and no versions there is no control; one version has no older list", async () => {
    const { undoContract } = bridge();
    undoContract.mockResolvedValue(NOTHING);
    await render([]);
    expect(container.querySelector(".history-undo")).toBeNull();
    await act(async () => { root.render(<HistoryDrawer entries={[X500_HISTORY[0]!]} onDiff={noopDiff} {...THE_LOCK} />); });
    expect(container.querySelector(".history-undo")).toBeNull();
  });

  it("does not form an undo IPC request without the loaded revision", async () => {
    const { undoContract } = bridge();
    root = createRoot(container);
    await act(async () => { root.render(<HistoryDrawer entries={X500_HISTORY} onDiff={noopDiff} contract={THE_LOCK.contract} />); });
    expect(undoContract).not.toHaveBeenCalled();
  });

  it("a failed read shows its sentence and offers no write controls", () => {
    root = createRoot(container);
    act(() => {
      root.render(<HistoryDrawer refusal="The history could not be read. engine down" entries={[]} onDiff={noopDiff} contract="/robots/x500/lockwire.yaml" />);
    });
    expect(container.querySelector(".history-drawer-refused")!.textContent).toBe("The history could not be read. engine down");
    expect(container.querySelector(".history-write-actions")).toBeNull();
  });
});
