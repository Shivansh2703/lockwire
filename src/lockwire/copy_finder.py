"""Find the robot's other model files near its model.

Runs only from `start` (new lock or `--force` update) and from a first `check <model>` with no
lock. A plain `check` of an existing lock never calls anything here.
"""

import os
import stat
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from lockwire.checks import _ScoreBook, check_model_copies
from lockwire.cli_line import option_value, quote
from lockwire.edit import relative_source
from lockwire.schema import Contract, ModelRecord, load_contract
from lockwire.urdf import MAX_MODEL_BYTES, _has_doctype_entity

# Folders never entered: hidden ones (a leading dot) and these.
SKIP_DIRS = frozenset(
    {"node_modules", ".venv", "venv", "build", "install", "log", "dist", "__pycache__", "site-packages", "target"}
)
SUFFIXES = (".urdf", ".sdf", ".xml")
# The most files opened in one look. Over this, the look stops and says so (spec DW8: at most 2,000).
MAX_LOOKED_AT = 1000
# At most this many differing files are named; the rest are counted.
MAX_SHOWN_DIFFERING = 3


def moving_joints(model: ModelRecord) -> set[str]:
    """The joints that move: fixed joints, mimic followers and a free base joint are out."""
    return {j.name for j in model.joints if j.type not in ("fixed", "floating") and j.mimic is None}


def same_robot(lock_moving: set[str], file_moving: set[str]) -> bool:
    """True when a file has exactly the lock's set of moving joint names, both ways.

    This is the dev lead's lean awaiting the owner (docs/findings/2026-12-15-same-robot-rule.md):
    "every lock joint is in the file" accepted 165 wrong pairs on five public repositories, this
    one 52, and a wrong accept costs little because a differing file is only shown, never listed.
    A robot with no moving joint is never matched: an empty set would match every such file.
    """
    return bool(lock_moving) and lock_moving == file_moving


def enclosing_root(model: Path) -> Path:
    """The nearest folder above the model that holds a `.git` entry (looked up on disk, no git
    command), else the model's own folder."""
    start = model.resolve().parent
    return next((p for p in (start, *start.parents) if (p / ".git").exists()), start)


def _regular(path: Path) -> bool:
    """True for a regular file, decided by lstat: never opened first, a symlink is not followed.
    A named pipe, socket, device, folder or symlink is not one (opening a pipe blocks for good)."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def candidates(model: Path, root: Path, skip: set[Path]) -> list[Path]:
    """Model-looking files under `root`, nearest to the model's folder first. Opens nothing."""
    found: list[Path] = []
    for folder, dirs, files in os.walk(root):  # followlinks stays False: a symlinked folder is not entered
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS and not os.path.islink(os.path.join(folder, d))
        )
        for name in sorted(files):
            path = Path(folder, name)
            if name.lower().endswith(SUFFIXES) and _regular(path) and path.resolve() not in skip:
                found.append(path)
    here = model.resolve().parent
    return sorted(found, key=lambda p: (len(Path(os.path.relpath(p, here)).parts), str(p)))


def _look(path: Path) -> set[str] | None:
    """The moving joint names of one candidate file, or None when it is not a model Lockwire reads.

    The one place a candidate is opened: the count the cap limits."""
    from lockwire.mjcf import parse_mjcf
    from lockwire.sdf import parse_sdf
    from lockwire.urdf import parse_urdf

    try:
        if not _regular(path) or path.stat().st_size > MAX_MODEL_BYTES:  # checked again: the file may have changed
            return None
        raw = path.read_bytes()
        if _has_doctype_entity(raw):  # the readers refuse such a file (any encoding): never parsed here
            return None
        tag = ET.fromstring(raw).tag
        model = parse_mjcf(path) if tag == "mujoco" else parse_sdf(path) if tag == "sdf" else parse_urdf(path) if tag == "robot" else None
    except Exception:  # noqa: BLE001  # not XML, cut short, a xacro, a defect: not a candidate
        return None
    return moving_joints(model) if model else None


@dataclass
class CopyScan:
    agree: list[Path] = field(default_factory=list)  # same robot, agrees with the lock
    differ: list[tuple[Path, list[str]]] = field(default_factory=list)  # same robot, differs: plain lines
    capped: bool = False
    looked: int = 0


def judge(contract: Contract, lock: Path, path: Path) -> list[str]:
    """[] when the file agrees with the lock, else the plain lines of how it differs.

    Uses the comparison `lockwire check` runs on a listed copy (one function, not a second one)."""
    name = relative_source(lock, path)
    held = contract.model_copy(deep=True)
    held.model.other_files = [name]
    scores = _ScoreBook()
    # Named as `shown` names it: a first check's lock is a throwaway one in the temp folder.
    said = shown(path)
    found = check_model_copies(held, scores=scores, contract_path=lock, called=said)
    if not found and any(n.startswith(f"{said} agrees with the lock") for n in scores.notes):
        return []
    found.sort(key=lambda f: f.severity != "violation")  # stable: values that differ first
    return [f"{f.observed}, {f.expected}" if f.severity == "violation" else f.observed for f in found] or [
        "it does not match the lock"
    ]


def find_copies(lock: Path, model: Path, *, ignore: set[Path] = frozenset()) -> CopyScan:
    """Look near `model` for files of the same robot as `lock` and compare each with it.

    `ignore`: files not to report (already listed, or just removed by name)."""
    contract = load_contract(lock)
    scan = CopyScan()
    if contract.model is None:
        return scan
    mine = moving_joints(contract.model)
    skip = {model.resolve(), *(p.resolve() for p in ignore)}
    for path in candidates(model, enclosing_root(model), skip):
        if scan.looked >= MAX_LOOKED_AT:
            scan.capped = True
            break
        scan.looked += 1
        theirs = _look(path)
        if theirs is None or not same_robot(mine, theirs):
            continue
        lines = judge(contract, lock, path)
        if lines:
            scan.differ.append((path, lines))
        else:
            scan.agree.append(path)
    return scan


def shown(path: Path) -> str:
    """A path as the user types it: relative to where they are when it is under it."""
    return os.path.relpath(path)


def _option(option: str, path: str) -> str:
    """`--option=path` for a printed command (one place: cli_line.option_value), shell-quoted."""
    return quote(option_value(option, path))


def lines_after_verdict(scan: CopyScan, start_cmd: str) -> list[str]:
    """The plain lines for files found and not listed, then the cap line. `start_cmd` is the
    command that lists one (the file name is appended)."""
    out: list[str] = []
    for path, lines in scan.differ[:MAX_SHOWN_DIFFERING]:
        out.append(f"{shown(path)} differs from the lock (it looks like this robot; not listed, so it changes no verdict):")
        out += [f"  {x}" for x in lines[:MAX_SHOWN_DIFFERING]]
        out.append(f"  To hold it to the lock: {start_cmd} {_option('--add-copy', shown(path))}")
    more = len(scan.differ) - MAX_SHOWN_DIFFERING
    if more > 0:
        out.append(f"{more} more file{'s' * (more != 1)} look{'s' * (more == 1)} like this robot and differ{'s' * (more == 1)}; not shown.")
    if scan.capped:
        out.append(f"Looked at {scan.looked} model files and stopped; copies further away were not checked. Name one with --add-copy.")
    return out


def _at(lock: Path, entry: str) -> Path:
    """Where a listed name points: an absolute name as written, else beside the lock."""
    p = Path(entry).expanduser()
    return p.resolve() if p.is_absolute() else (lock.resolve().parent / entry).resolve()


def listed_match(lock: Path, listed: list[str], typed: str) -> str | None:
    """The listed entry the user's typed name means: the same text, or the same file."""
    return next((e for e in listed if e == typed or _at(lock, e) == Path(typed).expanduser().resolve()), None)


@dataclass
class Applied:
    scan: CopyScan
    found: list[Path] = field(default_factory=list)  # newly listed because they agree
    named: list[Path] = field(default_factory=list)  # newly listed because the user named them
    removed: list[Path] = field(default_factory=list)


def apply(lock: Path, model: Path, *, add: list[str] = (), remove: list[str] = (), look: bool = True) -> Applied:
    """Update the lock's copy list from a look near `model` and from names the user gave:
    agreeing files are added, named ones added, named removals taken out. One write, only if the
    list changes. The files removed or named this time are left out of the look's report."""
    from lockwire.start_operation import set_other_files

    current = list(load_contract(lock).model.other_files or [])
    gone = [e for e in current if any(listed_match(lock, [e], r) for r in remove)]
    keep = [e for e in current if e not in gone]
    typed = [Path(a).resolve() for a in add]
    ignore = {_at(lock, e) for e in current} | set(typed)
    scan = find_copies(lock, model, ignore=ignore) if look else CopyScan()
    names = list(keep)
    result = Applied(scan=scan, removed=[_at(lock, e) for e in gone])
    for p, bucket in [*((p, result.found) for p in scan.agree), *((p, result.named) for p in typed)]:
        name = relative_source(lock, p)
        if name not in names:
            names.append(name)
            bucket.append(p)
    if names != current:
        set_other_files(lock, names)
    return result


def lines_after_wrote(done: Applied, start_cmd: str) -> list[str]:
    """The plain lines for what was listed or removed, printed right after `wrote`.
    At most three agreeing files are named, then one count line (all of them are in the lock)."""
    out = [
        f"Listed a copy of this robot: {shown(p)} agrees with the lock, so every check compares it. To stop: {start_cmd} {_option('--remove-copy', shown(p))}"
        for p in done.found[:MAX_SHOWN_DIFFERING]
    ]
    if (more := len(done.found) - MAX_SHOWN_DIFFERING) > 0:
        out.append(f"{more} more copies agree and were listed: see other_files in the lock.")
    out += [
        f"Listed {shown(p)} as a copy: every check compares it with the lock. To stop: {start_cmd} {_option('--remove-copy', shown(p))}"
        for p in done.named
    ]
    out += [
        f"Removed the copy {shown(p)} from the lock. The next update (start --force) lists it again if it still agrees with the lock."
        for p in done.removed
    ]
    return out


def lines_unlocked_agree(agree: list[Path], start_cmd: str) -> list[str]:
    """First check with no lock: agreeing files named (at most three, then a count)."""
    out = [
        f"Found a copy of this robot that agrees: {shown(p)}. {start_cmd} lists it, so every check compares it."
        for p in agree[:MAX_SHOWN_DIFFERING]
    ]
    if (more := len(agree) - MAX_SHOWN_DIFFERING) > 0:
        out.append(f"{more} more copies agree; {start_cmd} lists them all.")
    return out
