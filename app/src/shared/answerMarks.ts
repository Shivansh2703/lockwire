// The inline marks the Assistant panel draws (`inline code`, **bold**), in one place: the panel finds them with INLINE to draw them,
// and main reads the answer through plainReading, so both see the same marks. An unclosed mark matches nothing and stays text.
export const INLINE = /`([^`\n]+)`|(?<![\w*])\*\*(?=\S)([^\n]{1,500}?)(?<=\S)\*\*(?![\w*])/g;

/** The answer as a person reads it: the drawn marks (bold, inline code, # heading marks) taken off, everything else as written.
 * Every check that reads an answer for numbers, units, verdict words or claims (main's `ungrounded`) reads this, never the marked text:
 * "**9** kg" must be the claim "9 kg". */
export const plainReading = (text: string): string => text.replace(INLINE, (_all, code?: string, bold?: string) => code ?? bold ?? "").replace(/^#{1,6} /gm, "");
