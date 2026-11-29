import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { GuidesSheet } from "./GuidesSheet";
import { mockMatchMedia } from "./App.testkit";

const GUIDES = [
  { name: "why-no-go", title: "Why a robot reads NO-GO", line: "Read the first finding.", text: "Start with the first finding." },
  { name: "docs/users", title: "Using Lockwire", line: "The command line way.", text: "Run lockwire check." },
];
let container: HTMLDivElement;
let root: Root;
beforeEach(() => { mockMatchMedia(); container = document.createElement("div"); document.body.appendChild(container); });
afterEach(() => { act(() => root.unmount()); container.remove(); Reflect.deleteProperty(window, "lockwire"); });
const click = (label: string) => act(() => { [...container.querySelectorAll("button")].find((b) => b.textContent?.includes(label))!.click(); });

describe("Help > Lockwire Guides sheet", () => {
  it("lists the guides, opens one as text, goes back and closes", () => {
    const onClose = vi.fn();
    root = createRoot(container);
    act(() => root.render(<GuidesSheet guides={GUIDES} onClose={onClose} />));
    expect(container.querySelector("[role=dialog]")?.getAttribute("aria-label")).toBe("Lockwire guides");
    expect(container.querySelectorAll(".guides-item")).toHaveLength(2);
    click("Why a robot reads NO-GO");
    expect(container.querySelector(".guides-text")?.textContent).toBe("Start with the first finding.");
    click("All guides");
    expect(container.querySelector(".guides-text")).toBeNull();
    click("Close");
    expect(onClose).toHaveBeenCalled();
  });

  it("the app shows the sheet when Help pushes the guides, with no robot open and no Assistant bridge", () => {
    let push: ((g: typeof GUIDES) => void) | undefined;
    Object.assign(window, { lockwire: { onShowGuides: (cb: typeof push) => { push = cb; return () => undefined; } } });
    root = createRoot(container);
    act(() => root.render(<App />));
    expect(container.querySelector(".guides-sheet")).toBeNull();
    act(() => push!(GUIDES));
    expect(container.querySelector(".guides-sheet")).not.toBeNull();
    expect(container.textContent).toContain("Using Lockwire");
  });
});
