import { readFileSync } from "node:fs";
import { join } from "node:path";

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { oldLockReason, RefusalNotice, UpgradeCopy } from "./RefusalNotice";

const REV = "b".repeat(64);
// The engine's real sentence, the one file tests/test_legacy_move.py checks the engine against: a wording change fails there, a regex that no longer matches it fails here.
const ENGINE = readFileSync(join(__dirname, "../../../tests/fixtures/legacy_move_refusal.txt"), "utf8").trim().replace("SHA", REV);
const REASON = ENGINE.slice(0, ENGINE.indexOf(" Run `"));
const asFile = (name: string, text = ENGINE) => text.replaceAll("lockwire.yaml", name);

let root: Root;
let container: HTMLDivElement;
afterEach(() => { if (root) act(() => root.unmount()); container?.remove(); root = undefined as never; });

const openCopy = vi.fn();
function mount(text: string, upgradeCopy = vi.fn().mockResolvedValue({ path: "/r/lockwire.0.8.yaml", notes: ["joint j: read <axis/> with no xyz as 0 0 1 here, reads 1 0 0 now"] }), provided = true, file = "lockwire.yaml") {
  openCopy.mockClear();
  Object.assign(window, { lockwire: { upgradeCopy } });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const note = <RefusalNotice>{text}</RefusalNotice>;
  act(() => root.render(provided ? <UpgradeCopy.Provider value={{ contract: `/r/${file}`, revision: REV, openCopy }}>{note}</UpgradeCopy.Provider> : note));
  return upgradeCopy;
}
const button = (label: string) => Array.from(container.querySelectorAll("button")).find((b) => b.textContent === label);
const click = async (label: string) => act(async () => { button(label)!.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
const said = () => container.querySelector(".kit-notice > span")?.textContent;
const labels = () => Array.from(container.querySelectorAll("button")).map((b) => b.textContent);

describe("RefusalNotice", () => {
  it("recognises the engine's real sentence: the reason without the terminal command, and one action", () => {
    mount(ENGINE);
    expect(said()).toBe(REASON);
    expect(container.textContent).not.toMatch(/lockwire upgrade|`|--out|expected-revision/);
    expect(labels()).toEqual(["Upgrade a copy"]);
  });

  it.each(["a:b.yaml", "a\\b.yaml", "my robot (v2).yaml", "a.b*c.yaml", "robot-é 機.yaml"])("offers the action for a sentence naming %s", (file) => {
    mount(asFile(file));
    expect(said()).toBe(asFile(file, REASON));
    expect(labels()).toEqual(["Upgrade a copy"]);
  });

  it("offers the action when the sentence names another file than the open one (a renamed link)", () => {
    mount(ENGINE, undefined, true, "robot.yaml");
    expect(labels()).toEqual(["Upgrade a copy"]);
  });

  it("keeps a batch edit's item prefix and still offers the action", () => {
    mount(`item 2 (add): ${ENGINE}`);
    expect(said()).toBe(`item 2 (add): ${REASON}`);
    expect(labels()).toEqual(["Upgrade a copy"]);
  });

  it("shows anything else word for word, with no action: another file, another version, other words, extra text", () => {
    for (const other of ["No link arm", ENGINE.replace("(0.4)", "(0.8)"), ENGINE.replace("empty axis", "empty something"), `${ENGINE} Extra.`, `Nothing was written:\n${ENGINE}`, ENGINE.replace("lockwire.yaml", "a\nb.yaml"), ENGINE.replace("joint with", "joint\nwith")]) {
      mount(other);
      expect(container.textContent).toBe(other);
      expect(container.querySelectorAll("button")).toHaveLength(0);
      act(() => root.unmount()); container.remove();
    }
  });

  it("recognises only the whole sentence for the named file", () => {
    expect(oldLockReason(ENGINE)).toBe(REASON);
    expect(oldLockReason(REASON)).toBeNull();
    });

  it("pressing it sends the open lock and its revision, then shows the engine's notes and both choices", async () => {
    const upgradeCopy = mount(ENGINE);
    await click("Upgrade a copy");
    expect(upgradeCopy).toHaveBeenCalledWith("/r/lockwire.yaml", REV);
    expect(container.textContent).toContain("Saved a copy as lockwire.0.8.yaml. This robot's file is unchanged.");
    expect(container.textContent).toContain("joint j: read <axis/> with no xyz as 0 0 1 here, reads 1 0 0 now");
    expect(labels()).toEqual(["Open the upgraded copy", "Stay on this robot"]);
    expect(openCopy).not.toHaveBeenCalled(); // it never switches robots by itself
  });

  it("opens the copy only when asked, and staying keeps the edit refused", async () => {
    mount(ENGINE);
    await click("Upgrade a copy");
    await click("Open the upgraded copy");
    expect(openCopy).toHaveBeenCalledWith("/r/lockwire.0.8.yaml");
    await click("Stay on this robot");
    expect(container.textContent).toContain("this edit stays refused here");
  });

  it("says plainly when the copy is refused", async () => {
    mount(ENGINE, vi.fn().mockRejectedValue(new Error("lockwire.0.8.yaml is already there")));
    await click("Upgrade a copy");
    expect(container.textContent).toBe("lockwire.0.8.yaml is already there");
  });

  it("shows the raw text where no robot is open (nothing to upgrade)", () => {
    mount(ENGINE, undefined, false);
    expect(container.textContent).toBe(ENGINE);
    expect(container.querySelectorAll("button")).toHaveLength(0);
  });
});
