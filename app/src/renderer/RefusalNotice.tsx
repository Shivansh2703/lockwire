import { createContext, useContext, useState } from "react";

import { Button, Notice } from "./kit";

// The engine's refusal of a write to an old lock whose model would be read differently (edit.py, `_refuse_a_move_that_changes_the_check`).
// The sentence is recognised, never the file name (the engine prints the real file's name, which a link or a rename can make differ from the open path's):
// an optional batch "item N (op): ", any one-line name, the engine's fixed words, anchored at both ends. The reason is kept, the terminal command after it is dropped.
// A false match is harmless: the button only asks main to upgrade a copy of the open robot, which main checks.
// tests/fixtures/legacy_move_refusal.txt is the engine's real sentence; the engine test and RefusalNotice.test.tsx both read it.
const OLD_LOCK = /^((?:item \d+ \([\w-]+\): )?.+? is in an older format \(0\.[234]\) and its model has a joint with an empty axis \([^)\n]*\), which newer Lockwire reads differently, so saving it in the new format would change this robot's check\.) Run `lockwire upgrade [^`\n]+` to see what changes, then make this edit\.$/;
export const oldLockReason = (raw: string): string | null => OLD_LOCK.exec(raw)?.[1] ?? null;

/** What "Upgrade a copy" needs: the open robot's lock and revision, and how to open a file as the robot. App provides it; without it the notice has no action. */
export const UpgradeCopy = createContext<{ contract: string; revision: string; openCopy: (path: string) => void } | undefined>(undefined);

type Step = { at: "idle" } | { at: "busy" } | { at: "made"; path: string; notes: string[] } | { at: "stayed" } | { at: "failed"; why: string };

/** True when `text` is that refusal for the open robot (for a place that shows it in its own style). */
export const useIsOldLock = (text: string | null): boolean => !!useContext(UpgradeCopy) && !!text && oldLockReason(text) !== null;

/** An edit's refusal. Every form shows its refusals through this one place: the old-lock refusal gets its action, any other shows word for word. */
export function RefusalNotice({ children }: { children: string }) {
  const up = useContext(UpgradeCopy);
  const [step, setStep] = useState<Step>({ at: "idle" });
  const reason = up ? oldLockReason(children) : null;
  if (reason === null) return <Notice kind="error">{children}</Notice>;
  async function upgrade() {
    setStep({ at: "busy" });
    try {
      const made = await window.lockwire.upgradeCopy(up!.contract, up!.revision);
      setStep({ at: "made", path: made.path, notes: made.notes });
    } catch (error) {
      setStep({ at: "failed", why: error instanceof Error ? error.message : String(error) });
    }
  }
  if (step.at === "made") {
    return (
      <>
        <Notice kind="info">
          <div>Saved a copy as {step.path.split(/[\\/]/).pop()}. This robot's file is unchanged.</div>
          <div>{step.notes.length ? "What changes in the copy:" : "Nothing else changes in the copy."}</div>
          {step.notes.map((note) => <div key={note}>{note}</div>)}
        </Notice>
        <div className="kit-notice-choices">
          <Button variant="primary" onClick={() => up!.openCopy(step.path)}>Open the upgraded copy</Button>
          <Button variant="quiet" onClick={() => setStep({ at: "stayed" })}>Stay on this robot</Button>
        </div>
      </>
    );
  }
  if (step.at === "failed") return <Notice kind="error">{step.why}</Notice>;
  if (step.at === "stayed") return <Notice kind="error">{`${reason} Staying on this robot: this edit stays refused here.`}</Notice>;
  return <Notice kind="error" action={up ? { label: step.at === "busy" ? "Upgrading..." : "Upgrade a copy", onClick: () => { if (step.at === "idle") void upgrade(); } } : undefined}>{reason}</Notice>;
}
