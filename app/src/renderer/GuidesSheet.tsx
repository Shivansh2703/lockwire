import { useState } from "react";

import type { GuideEntry } from "../shared/ipc-contract";
import { useDismiss } from "./MoreMenu";
import { Button } from "./kit";

/** Help > Lockwire Guides: the guides Lockwire ships, listed, each readable as plain text. Local files: no robot, key or network needed.
 * Esc, a click away or Close shuts it. */
export function GuidesSheet({ guides, onClose }: { guides: GuideEntry[]; onClose: () => void }) {
  const ref = useDismiss(true, onClose);
  const [open, setOpen] = useState<GuideEntry | null>(null);
  return (
    <div className="shortcuts-sheet guides-sheet" role="dialog" aria-label="Lockwire guides" ref={ref}>
      <h2>{open ? open.title : "Lockwire guides"}</h2>
      {open ? <pre className="guides-text">{open.text}</pre> : (
        <ul className="guides-list">
          {guides.map((g) => (
            <li key={g.name}><button type="button" className="guides-item" onClick={() => setOpen(g)}><strong>{g.title}</strong><span>{g.line}</span></button></li>
          ))}
        </ul>
      )}
      <div className="guides-actions">
        {open && <Button variant="quiet" onClick={() => setOpen(null)}>All guides</Button>}
        <Button variant="quiet" onClick={onClose} autoFocus>Close</Button>
      </div>
    </div>
  );
}
