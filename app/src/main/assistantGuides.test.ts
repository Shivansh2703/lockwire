import { describe, expect, it } from "vitest";

import { guideEntries, guideTitles, listGuides } from "./assistantGuides";

describe("guides: what a person sees and what the Assistant keeps", () => {
  it("the Help sheet lists only the docs pages written for people", () => {
    const names = guideEntries().map((g) => g.name);
    expect(names.length).toBeGreaterThan(5);
    expect(names.every((n) => n.startsWith("docs/"))).toBe(true);
    expect(names).not.toContain("why-no-go");
  });

  it("the Assistant keeps its short guides and its docs pages exactly as before", async () => {
    const text = (await listGuides()).text;
    for (const g of ["why-no-go", "sizing-a-joint", "first-power-on"]) expect(text).toContain(`- ${g}:`);
    expect(text).toContain("- docs/users:");
    expect(guideTitles().length).toBe(13);
  });
});
