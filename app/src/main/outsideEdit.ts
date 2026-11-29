// The open lockfile (and the model file it was locked from) can be changed by something outside the app:
// an editor, git, an agent in a terminal. The page must not keep showing the old verdict, so while a robot
// is open main watches both files and, on a change, pushes the SAME message Edit > Undo pushes
// ({ stepped: contract }): the window then reloads that robot through its one refresh path (page payload
// plus the revision the stale-write guard uses), exactly as after one of its own edits.
//
// Why watch.ts (stat poll + content hash) and not fs.watch: fs.watch follows one inode and goes deaf
// when an editor or `git checkout` replaces the file; a poll of the path does not. No dependency.
//
// The app's own saves change the file too. A save made through main calls `rebaseOutsideEdit()` once it
// has written, which re-arms the watchers on the new content, so the app's own write is not an outside one.
// An engine command can write the file well before it replies, so `ownWrite` holds every push while one is
// in flight and re-arms when it ends. While one is open, a change of the LOCK is taken to be the app's own and is
// absorbed; a change of the model or an included file is an outside edit and gets one push when the last one closes.
// Known limit: an outside edit of the lock itself inside that window cannot be told from the app's write and is absorbed.
// A write that lands after the app gave up on it (a time-out closes the bracket) is an ordinary change and reloads the page. A burst of changes (an editor's write-then-rename) is one push, 300 ms after the last.
import { currentRobot, onMenuState } from "./menuState";
import { watchContractMtime, type ContractWatcher } from "./watch";

const DEBOUNCE_MS = 300;

let push: (contract: string) => void = () => undefined;
let modelOf: (lock: string) => string | undefined = () => undefined;
let watched: string | null = null;
let watchers: ContractWatcher[] = [];
let watchedFiles: string[] = [];
let included: string[] = []; // files the open robot's model includes, as its last page reply listed them
let timer: NodeJS.Timeout | undefined;
let pending = false; // the debounce timer is waiting: a change was seen and not yet pushed
let ownWrites = 0; // app-started engine commands that may write the open lock and have not replied yet
let outsideDuringWrite = false; // a file other than the lock changed while one was open: pushed when the last closes

function cancel(): void {
  clearTimeout(timer);
  pending = false;
}

function stop(): void {
  for (const w of watchers) w.stop();
  watchers = [];
}

const listFor = (lock: string): string[] => [lock, modelOf(lock), ...included].filter((f): f is string => Boolean(f));

function arm(): void {
  cancel();
  watch();
}

function watch(): void {
  stop();
  if (watched === null) return;
  const lock = watched;
  const fire = (file: string): void => {
    if (ownWrites > 0) { // inside an own write: the lock is the app's own (its end re-arms on the new content); any other file is an outside edit, pushed once it closes
      if (file !== lock) outsideDuringWrite = true;
      return;
    }
    clearTimeout(timer);
    pending = true;
    timer = setTimeout(() => {
      pending = false;
      if (currentRobot() !== lock || ownWrites > 0) return;
      push(lock);
      // An outside edit of the lock may name a different model file: follow it.
      if (listFor(lock).join("\n") !== watchedFiles.join("\n")) watch();
    }, DEBOUNCE_MS);
  };
  watchedFiles = listFor(lock);
  watchers = watchedFiles.map((f) => watchContractMtime(f, () => fire(f)));
}

/** Start following whichever robot is open (the menu state says when it changes or closes). Call once. */
export function followOpenRobot(deps: { push: (contract: string) => void; modelOf: (lock: string) => string | undefined }): void {
  push = deps.push;
  modelOf = deps.modelOf;
  onMenuState(() => {
    const now = currentRobot();
    if (now === watched) return;
    cancel();
    outsideDuringWrite = false;
    watched = now;
    included = []; // another robot (or none): the old robot's includes are not watched
    arm();
  });
}

/** A page reply for `lock` listed the files its model includes: watch them beside the lock and the model, in place of the last list.
 * A reply for a robot that is no longer the open one is ignored. A push already waiting stays. */
export function watchIncluded(lock: string, files: readonly string[] | undefined): void {
  if (lock !== watched) return;
  const next = [...new Set(files ?? [])].sort();
  if (next.join("\n") === included.join("\n")) return;
  included = next;
  watch();
}

/** The app just wrote the open lockfile itself: take its new content as the baseline. */
export function rebaseOutsideEdit(): void {
  if (watched !== null) arm();
}

/** Run an engine command the app itself started that may write the open lockfile (a save, an undo, an update from the model file).
 * No push is made while it runs, however late it replies; when it ends the watchers take the new content as the baseline.
 * An outside edit that lands inside the same window is absorbed with it (the content cannot be told apart). */
export async function ownWrite<T>(run: () => Promise<T>): Promise<T> {
  if (ownWrites++ === 0 && pending) outsideDuringWrite = true; // a change already waiting to be pushed is an outside one: the re-arm at close would drop it
  try {
    return await run();
  } finally {
    ownWrites--;
    if (ownWrites === 0) {
      rebaseOutsideEdit();
      if (outsideDuringWrite && watched !== null && currentRobot() === watched) push(watched);
      outsideDuringWrite = false;
    }
  }
}
