import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { THEME_CSS_PATH } from "./contrast.mjs";

const dir = join(THEME_CSS_PATH, "..");
const theme = readFileSync(THEME_CSS_PATH, "utf8");
const polish = readFileSync(join(dir, "polish.css"), "utf8");
const shell = readFileSync(join(dir, "Shell.tsx"), "utf8");

// Layout cannot be measured without a browser; the screenshots of the three looks are the proof.
// These pin the rules the pictures depend on, so a later rule cannot silently drop them.
describe("three looks found in the real app", () => {
  it("test_start_card_clears_the_refusal_banner_by_its_measured_height", () => {
    expect(shell).toContain('"--notices-h"');
    expect(polish).toMatch(/\.shell:has\(\.open-face-error\) \.shell-center \{[^}]*var\(--notices-h/);
    expect(polish).not.toContain("padding-top: 120px");
    expect(polish).toMatch(/\.shell:has\(\.open-face-error\) \.shell-center \{[^}]*padding-top: max\(120px, calc\(var\(--head\) \+ var\(--notices-h/); // no banner height: the card sits where it always sat, 120px
    expect(polish).toMatch(/max-width: 900px\) \{\s*\.shell:has\(\.open-face-error\) \.shell-center \{\s*padding-top: var\(--head\);\s*padding-bottom: calc\(var\(--stack-bottom, 56px\) \+ var\(--notices-h, 0px\) \+ var\(--sp-3\)\);/); // narrow rule as approved in the pictures: 102px top
    expect(shell).toMatch(/!!notices\]\); \/\/ eslint-disable-line/); // the measuring effect re-runs when a notice appears or goes
  });

  it("test_hint_and_narrow_notice_clear_the_bottom_bars", () => {
    expect(shell).toContain('"--stack-bottom"');
    expect(theme).toMatch(/\.shell-hint \{[^}]*bottom: var\(--stack-bottom/);
    expect(theme).toMatch(/max-width: 900px\) \{ \.shell-notices \{[^}]*bottom: var\(--stack-bottom/);
    expect(theme).toMatch(/max-width: 900px\) \{ \.shell-hint\[style\] \{[^}]*var\(--notices-h/);
  });

  it("test_run_file_chip_wraps_under_the_button_and_rows_clear_the_fade", () => {
    expect(theme).toMatch(/\.run-controls-inline \.kit-filepick \{ flex-wrap: wrap/);
    expect(theme).toMatch(/\.run-rows \{[^}]*padding-bottom: var\(--sp-5\)/);
  });
});
