"""`lockwire check-sim <training run folder>`: the settings a training run left behind, read as
plain data and compared with the lock by joint name. Never runs a simulator and never runs or
imports anything from the folder.

The settings file is someone else's file and is treated as hostile:
- it is parsed to a YAML node tree and walked by hand; no Python object is ever built, so a
  Python-only tag cannot run anything. A tuple or list tag is read as a plain list; any other
  tagged value is dropped and named in one not-scored line;
- `.pkl` files beside it are never opened, listed or stat-ed (nothing here lists the folder);
- the file is refused over the model size limit; the walk is capped in values and depth, so a
  file of nested aliases cannot grow without bound;
- a joint-name pattern is matched only in the form `_PLAIN`, which has no repeat inside a repeat.
"""

import math
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.events import MappingEndEvent, MappingStartEvent, SequenceEndEvent, SequenceStartEvent
from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode

from lockwire.api import verdict_document
from lockwire.checks import lock_torque_limits, not_a_regular_file
from lockwire.cli_line import cli_line
from lockwire.edit import _MOVING_JOINTS
from lockwire.report import VERDICT_EXIT_CODES, Finding, RecordReport, ScoredRecord, verdict_word
from lockwire.schema import Contract

ARTIFACT_TYPE = "lockwire-check-sim-report"
ENV_RELATIVE = Path("params") / "env.yaml"

# What this check leaves out. Later tasks delete the entries they begin to compare.
NOT_COMPARED = [
    "whether the motor order matches the robot's real wiring",
    "the observation order",
    "speed limits",
    "the deploy file",
]


def not_compared_line(deploy_read: bool = False, kinds: tuple[str, ...] = ()) -> str:
    """What was left out; a deploy file that was read drops its entry, and each kind of value in it
    that could not be compared is named."""
    left = [x for x in NOT_COMPARED if not (deploy_read and x == "the deploy file")]
    left += [f"the deploy file's {k}" for k in kinds]
    return "Not compared: " + "; ".join(left) + "."


_STD = "tag:yaml.org,2002:"
_SEQ = {_STD + t for t in ("seq", "python/tuple", "python/list")}
_MAP = {_STD + t for t in ("map", "python/dict")}
_SCALAR = {_STD + t for t in ("str", "int", "float", "bool", "null")}
# A real settings file is a few tens of KB (the fixture here is under 1 KB; a published humanoid
# example is read as a page summary, not measured), so the limit is 256 KB with room to spare, and
# the value cap is far above a real file's count. The cap is checked on the parse events, before
# the tree is built, so a file of many values is refused after at most that many events.
_MAX_SETTINGS_BYTES = 256 * 1024
_MAX_VALUES, _MAX_DEPTH = 50_000, 100
_MERGE = _STD + "merge"
_VALUE_KINDS = ("binary", "set", "timestamp", "omap", "pairs")  # plain YAML value types this check does not read
# the places in the training settings this check reads; a tagged value anywhere else is folded into one line
_READ_PLACES = ("scene.robot.actuators", "scene.robot.init_state", "scene.robot.joint_sdk_names", "actions")


def _plain_place(key: str) -> str:
    if key.startswith("(top)."):
        rest = key.removeprefix("(top).")
        return ("a key that is not plain text" if rest == "(not text)" else rest) + " at the top level"
    return key.replace("(not text)", "a key that is not plain text")


def _find_key(node: Any, wanted: str, path: str = "", out: list[str] | None = None, depth: int = 0) -> list[str]:
    """The first three places under `node` where a key named `wanted` sits (a cheap look, bounded)."""
    out = [] if out is None else out
    if depth > 12 or len(out) >= 3:
        return out
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for k, v in list(items)[:200]:
        here = path if isinstance(node, list) else (f"{path}.{k}" if path else str(k))
        if k == wanted and not isinstance(node, list) and len(out) < 3:
            out.append(here)
        _find_key(v, wanted, here, out, depth + 1)
    return out


def _shown(tag: str) -> str:
    text = tag.removeprefix(_STD)
    return "".join(c if c.isprintable() else "?" for c in text)[:60]


class _Walk:
    def __init__(self, yaml: YAML, where: str) -> None:
        self.yaml, self.seen, self.unbuilt, self.where = yaml, 0, [], where

    def value(self, node: Any, path: str, depth: int = 0) -> Any:
        self.seen += 1
        if self.seen > _MAX_VALUES or depth > _MAX_DEPTH:
            raise ValueError(
                f"{self.where} holds too many values or nests too deeply once its aliases are expanded "
                "(an alias loop or an alias bomb); write the values out without anchors (&) and aliases (*), "
                "then run this again"
            )
        tag = node.tag
        if isinstance(node, ScalarNode) and tag in _SCALAR:
            return self.yaml.constructor.construct_object(node, deep=True)
        if isinstance(node, SequenceNode) and tag in _SEQ:
            return [self.value(n, f"{path}[{i}]", depth + 1) for i, n in enumerate(node.value)]
        if isinstance(node, MappingNode) and tag in _MAP:
            out = {}
            for k, v in node.value:
                where = path or "(top)"
                if isinstance(k, ScalarNode) and k.tag in _SCALAR:
                    key = str(self.yaml.constructor.construct_object(k, deep=True))
                    if key in out:
                        self.unbuilt.append((f"{path}.{key}" if path else key, "<duplicate>"))
                    out[key] = self.value(v, f"{path}.{key}" if path else key, depth + 1)
                elif isinstance(k, ScalarNode) and k.tag == _MERGE:
                    self.unbuilt.append((where, "<merge>"))
                else:
                    shown = k.value if isinstance(k, ScalarNode) else "(not text)"
                    self.unbuilt.append((f"{where}.{str(shown)[:40]}", "<key:" + _shown(k.tag) + ">"))
            return out
        self.unbuilt.append((path or "(top)", _shown(tag)))
        return None


def read_settings(path: Path, what: str = "settings file") -> tuple[Any, list[tuple[str, str]]]:
    """The file's data and the (key, tag) of every value left unbuilt."""
    refusal = f"cannot read the {what} {path} ({{}}); make it readable by you, or point check-sim at a copy you can read, then run this again"
    try:  # a folder on the way that cannot be entered: said here, before any check below asks the same path
        path.stat()
    except PermissionError as error:
        raise ValueError(refusal.format(error.strerror)) from error
    except OSError:
        pass  # missing, a broken link: named below
    if not_a_regular_file(path):
        raise ValueError(
            f"the {what} {path} is a pipe or a device, not a file, so lockwire will not open it; "
            f"point it at a regular {what}"
        )
    if not path.exists() and not path.is_symlink():
        raise ValueError(f"the {what} {path} does not exist; point it at a regular {what}")
    if not path.is_file():
        raise ValueError(f"the {what} {path} is not a regular file; point it at a regular {what}")
    if path.is_symlink():
        raise ValueError(
            f"the {what} {path} is a link; point check-sim at a run folder that holds the real file"
        )
    try:  # the one place every reader here goes through: a refused permission is a read, not a write
        size = path.stat().st_size
        raw = path.read_bytes() if size <= _MAX_SETTINGS_BYTES else b""
    except OSError as error:
        raise ValueError(refusal.format(error.strerror or error)) from error
    if size > _MAX_SETTINGS_BYTES:
        raise ValueError(
            f"the {what} {path} is too large ({size} bytes; the limit is {_MAX_SETTINGS_BYTES} bytes)"
        )
    if b"\x00" in raw or raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise ValueError(
            f"the {what} {path} is not plain text YAML (it looks like UTF-16 or holds a NUL byte); "
            "save it as UTF-8 text and run this again"
        )
    yaml = YAML(typ="safe", pure=True)
    text = raw.decode("utf-8", errors="replace")
    try:
        depth = 0
        for events, event in enumerate(yaml.parse(text), 1):
            if events > _MAX_VALUES:
                raise ValueError(f"the {what} {path} holds too many values (over {_MAX_VALUES})")
            if isinstance(event, (MappingStartEvent, SequenceStartEvent)):
                depth += 1
                if depth > _MAX_DEPTH:
                    raise ValueError(f"the {what} {path} nests too deeply (more than {_MAX_DEPTH} levels)")
            elif isinstance(event, (MappingEndEvent, SequenceEndEvent)):
                depth -= 1
        node = yaml.compose(text)
        walk = _Walk(yaml, f"the {what} {path}")
        return (walk.value(node, "") if node is not None else None), walk.unbuilt
    except RecursionError as error:
        raise ValueError(f"the {what} {path} nests too deeply") from error
    except ValueError:
        raise
    except Exception as error:  # ruamel raises several YAMLError subclasses
        first = str(error).splitlines()[0] if str(error) else type(error).__name__
        raise ValueError(f"the {what} {path} is not valid YAML ({first})") from error


# The allowed pattern form: a run of atoms, each one of a name character, `.` (alone or with one
# of `*` `+` `?`), a class `[abc]`, or a group of plain alternatives `(left|right)`. A repeat
# applies only to `.`, never to a group or class, so no repeat sits inside a repeat; at most
# `_MAX_REPEATS` repeated dots in all (`.*` `.+` `.?`), `_MAX_GROUPS` groups of at most `_MAX_ALTS`
# alternatives and a length cap bound the matching work on a short joint name.
_C = r"[A-Za-z0-9_\-]"
_PLAIN = re.compile(rf"(?:{_C}|\.[*+?]?|\[{_C}+\]|\({_C}+(?:\|{_C}+)*\))+")
_MAX_LEN, _MAX_REPEATS, _MAX_GROUPS, _MAX_ALTS, _MAX_NAME = 120, 2, 3, 4, 128
# one list of patterns, or one mapping of keys, may hold this many; more is one not-scored line
_MAX_KEYS = 200
# One file, all its lists and mappings together. Each pattern can print a finding (about 3 ms each), so
# their number is capped; and the matching is capped in steps (about 1 ns each on a 2024 laptop, measured
# on the slowest allowed patterns). A real settings file has about 43 patterns and stays under 0.1e9 steps.
_MAX_FILE_PATTERNS, _MAX_STEPS = 500, 1_500_000_000


def _prefix_free(group: str) -> bool:
    """At most `_MAX_ALTS` alternatives and none starts another, so one name position fits at most
    one of them and a group never branches the matching (`(a|aa)` is not plain, `(left|right)` is)."""
    alts = group.split("|")
    return len(alts) <= _MAX_ALTS and not any(
        i != j and b.startswith(a) for i, a in enumerate(alts) for j, b in enumerate(alts)
    )


def plain_pattern(pattern: Any) -> bool:
    if isinstance(pattern, str):  # the whole name must match anyway, so a leading ^ and a trailing $ add nothing
        pattern = pattern.removeprefix("^").removesuffix("$")
    return (
        isinstance(pattern, str)
        and len(pattern) <= _MAX_LEN
        and _PLAIN.fullmatch(pattern) is not None
        and len(re.findall(r"\.[*+?]", pattern)) <= _MAX_REPEATS
        and pattern.count("(") <= _MAX_GROUPS
        and all(_prefix_free(g) for g in re.findall(r"\(([^)]*)\)", pattern))
    )


def _file_patterns(data: Any, actuators: dict[str, Any]) -> list[Any]:
    """Every joint-name pattern in the places this check matches; a list or mapping over `_MAX_KEYS`
    is never matched, so it is left out."""
    acts = _dig(data, "actions")
    places = [_dig(data, "scene", "robot", "init_state", "joint_pos")]
    places += [_dig(t, "scale") for t in (acts.values() if isinstance(acts, dict) else ())]
    for cfg in actuators.values():
        places += [_dig(cfg, k) for k in ("joint_names_expr", "effort_limit", "effort_limit_sim", "stiffness", "damping")]
    lists = [[p] if isinstance(p, str) else list(p) if isinstance(p, (list, dict)) else [] for p in places]
    return [p for one in lists if len(one) <= _MAX_KEYS for p in one]


def _match_steps(patterns: list[Any], names: list[str]) -> int:
    """The most steps matching every pattern against every name can take. A repeated dot can stop at
    any position of the name and nothing else branches, so a try costs at most the pattern's length
    for each choice of stops; 300 more stand for the call itself."""
    by_length = Counter(len(n) for n in names if len(n) <= _MAX_NAME)
    shapes = Counter((len(p), len(re.findall(r"\.[*+?]", p))) for p in patterns if plain_pattern(p))
    return sum(
        many * count * (300 + size * n**repeats)
        for (size, repeats), many in shapes.items()
        for n, count in by_length.items()
    )


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _over(value: float, limit: float) -> bool:
    # the 1 percent check-sim allows between two equal torque limits (_DEFAULT_PCT), plus its 1e-12
    return value > limit * 1.01 + 1e-12


# ---- the deploy file against the training settings -----------------------------------------------

_KINDS = ("stiffness", "damping", "default pose", "action scale")


def _dig(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _close(a: float, b: float) -> bool:
    # the 1 percent check-sim allows between two equal limits; it also covers the 3-digit rounding
    # the public deploy-file writer applies to every number it writes
    return abs(a - b) <= 0.01 * max(abs(a), abs(b)) + 1e-9


def _resolve(entries: dict[str, Any], scope: list[str]) -> dict[str, float]:
    """{name: number} for the keys that are plain patterns with plain numbers; a name two keys
    disagree on is left out. Key problems are already said by the training-settings checks."""
    got: dict[str, list[float]] = {}
    for key, val in entries.items() if len(entries) <= _MAX_KEYS else ():
        if plain_pattern(key) and _number(val):
            rx = re.compile(key)
            for n in scope:
                if len(n) <= _MAX_NAME and rx.fullmatch(n):
                    got.setdefault(n, []).append(float(val))
    return {n: v[0] for n, v in got.items() if all(_close(v[0], x) for x in v)}


def _cover(cfg: dict[str, Any], scope: list[str]) -> list[str]:
    pats = cfg.get("joint_names_expr")
    pats = [pats] if isinstance(pats, str) else pats if isinstance(pats, list) and len(pats) <= _MAX_KEYS else []
    rxs = [re.compile(p) for p in pats if plain_pattern(p)]
    return [n for n in scope if len(n) <= _MAX_NAME and any(r.fullmatch(n) for r in rxs)]


def _train(kind: str, data: Any, actuators: dict[str, Any], scope: list[str]) -> dict[str, tuple[float, str]]:
    """What the training settings give each name in `scope` for one kind of value, with where it is
    written; a name two places disagree on, or that nothing gives, is left out."""
    got: dict[str, list[tuple[float, str]]] = {}

    def add(values: dict[str, float], label: str) -> None:
        for n, v in values.items():
            got.setdefault(n, []).append((v, label))

    if kind in ("stiffness", "damping"):
        for group, cfg in actuators.items():
            if isinstance(cfg, dict):
                hit, given = _cover(cfg, scope), cfg.get(kind)
                if _number(given):
                    add(dict.fromkeys(hit, float(given)), f"group {group!r}")
                elif isinstance(given, dict):
                    add(_resolve(given, hit), f"group {group!r}")
    elif kind == "default pose":
        pose = _dig(data, "scene", "robot", "init_state", "joint_pos")
        add(_resolve(pose, scope) if isinstance(pose, dict) else {}, "init_state.joint_pos")
    else:
        acts = _dig(data, "actions")
        term = acts.get("joint_pos") if isinstance(acts, dict) else None
        if not isinstance(term, dict) and isinstance(acts, dict):
            term = next((t for t in acts.values() if isinstance(t, dict) and "scale" in t), None)
        sc = term.get("scale") if isinstance(term, dict) else None
        if _number(sc):
            add(dict.fromkeys(scope, float(sc)), "actions.joint_pos.scale")
        elif isinstance(sc, dict):
            add(_resolve(sc, scope), "actions.joint_pos.scale")
    return {n: p[0] for n, p in got.items() if all(_close(p[0][0], x) for x, _ in p)}


def _index_problems(lists: list[tuple[str, list[int]]]) -> list[str]:
    """One sentence per index a list repeats; when none repeats, one for the first index the
    lists together skip (they should hold 0, 1, 2 ... with no gap)."""
    seen: dict[int, str] = {}
    out: list[str] = []
    for name, items in lists:
        for i in items:
            if i in seen:
                twice = "twice" if seen[i] == name else f"again (it is already in {seen[i]})"
                out.append(f"{name} lists index {i} {twice}")
            seen.setdefault(i, name)
    if not out and seen:
        gap = next((i for i in range(max(seen)) if i not in seen), None)
        if gap is not None:
            out.append(f"{' and '.join(n for n, _ in lists)} skip index {gap}")
    return out


def _counts(rows: list[list[float]], side: int) -> str:
    return ", ".join(f"{int(r[side])} at {r[0]:g}" for r in rows if r[side])


def _clusters(deploy: list[float], train: list[float]) -> list[list[float]]:
    """[value, count in the deploy file, count in training] for each distinct value (equal within 1 percent)."""
    rows: list[list[float]] = []
    for v, side in sorted([(x, 1) for x in deploy] + [(x, 2) for x in train]):
        if not rows or not _close(rows[-1][0], v):
            rows.append([v, 0, 0])
        rows[-1][side] += 1
    return rows


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _int_list(v: Any) -> bool:
    return isinstance(v, list) and all(_int(i) for i in v)


def deploy_compare(
    deploy: Any,
    data: Any,
    actuators: dict[str, Any],
    train_joints: list[str],
    sdk: list[str] | None,
    unread: set[str],
    row: Any,
    passed: list[ScoredRecord],
    keys: set[str],
) -> list[str]:
    """Compare the deploy file with the training settings. Joint by joint when the training settings
    give the joint names in motor order (`sdk`) and the file is a training run's; otherwise as sets.
    Returns the kinds of value it could not compare. `unread` holds the keys the reader left out."""
    skipped: list[str] = []
    set_reasons: list[str] = []

    def note(key: str, text: str, action: str) -> None:
        row("not_scored", f"policy/deploy/{key}", f"not compared: {text}", "plain numbers in the deploy file", action)

    def skip(kind: str, label: str, text: str, action: str) -> None:
        if kind not in skipped:
            skipped.append(kind)
        if not any(u == label or u.startswith((label + "[", label + ".")) for u in unread):
            note(label, text, action)  # a tagged value already has its own line

    def bad(key: str, observed: str, expected: str, action: str) -> None:
        row("violation", f"policy/deploy/{key}", observed, expected, action)

    hand = isinstance(deploy, dict) and any(k in deploy for k in ("kps", "kds", "leg_joint2motor_idx", "default_angles"))
    run = isinstance(deploy, dict) and any(
        k in deploy for k in ("stiffness", "damping", "default_joint_pos", "joint_ids_map")
    )
    if not (hand or run):
        row(
            "not_scored",
            "policy/deploy/file",
            "note: the deploy file was read but nothing in it was compared: it holds none of the keys of a "
            "training run's deploy.yaml (stiffness, damping, default_joint_pos) or of a hand-written deploy "
            "file (kps, kds, default_angles)",
            "plain numbers in the deploy file",
            "check that this is the deploy file of this run, then run this again",
        )
        return list(_KINDS)

    parts: list[tuple[str, list[tuple[str, Any, int | None]]]]
    ids_ok, ids, joint_ids = False, [], None
    if hand:
        idx = {k: deploy.get(k) for k in ("leg_joint2motor_idx", "arm_waist_joint2motor_idx")}
        for k, v in idx.items():
            if v is not None and not _int_list(v):
                note(k, f"{k} is not a plain list of whole numbers", f"write {k} as a list such as [0, 1, 2]")
                idx[k] = None
        for problem in _index_problems([(k, v) for k, v in idx.items() if v is not None]):
            bad("index", problem, "each motor index once, from 0 up with no gap", "fix the index list in the deploy file")
        leg, arm = idx["leg_joint2motor_idx"], idx["arm_waist_joint2motor_idx"]
        want_leg = len(leg) if leg is not None else None
        want_arm = len(arm) if arm is not None else None
        na = deploy.get("num_actions")
        if _int(na) and want_leg not in (None, na):
            bad(
                "num_actions",
                f"num_actions is {na} but leg_joint2motor_idx has {want_leg} entries",
                "the two equal, one entry for each joint the policy drives",
                "fix num_actions or the index list in the deploy file",
            )
        parts = [
            ("stiffness", [("kps", deploy.get("kps"), want_leg), ("arm_waist_kps", deploy.get("arm_waist_kps"), want_arm)]),
            ("damping", [("kds", deploy.get("kds"), want_leg), ("arm_waist_kds", deploy.get("arm_waist_kds"), want_arm)]),
            (
                "default pose",
                [
                    ("default_angles", deploy.get("default_angles"), want_leg),
                    ("arm_waist_target", deploy.get("arm_waist_target"), want_arm),
                ],
            ),
            ("action scale", [("action_scale", deploy.get("action_scale"), None)]),
        ]
        if arm is None:  # no arm list in the file: its lists are not asked for
            parts = [(k, [p for p in ps if not p[0].startswith("arm_waist")]) for k, ps in parts]
    else:
        ids = deploy.get("joint_ids_map")
        n = len(sdk) if sdk else len(ids) if _int_list(ids) else len(train_joints)
        if ids is not None and not _int_list(ids):
            note("joint_ids_map", "joint_ids_map is not a plain list of whole numbers", "write it as a list such as [1, 2, 0]")
        elif ids is not None:
            problems = _index_problems([("joint_ids_map", ids)])
            if len(ids) != n:
                bad(
                    "joint_ids_map",
                    f"joint_ids_map has {len(ids)} entries",
                    f"{n} entries, one for each joint the policy drives",
                    "fix the list in the deploy file and export again",
                )
            for problem in problems if len(ids) == n else []:  # a wrong length is said once, not twice
                bad("joint_ids_map", problem, "each index once, from 0 up with no gap", "fix the list in the deploy file")
            ids_ok = not problems and len(ids) == n
        acts = deploy.get("actions")
        name = "JointPositionAction"
        if isinstance(acts, dict) and not isinstance(acts.get(name), dict):
            name = next((k for k, t in acts.items() if isinstance(t, dict) and "scale" in t), name)
        term = _dig(acts, name)
        joint_ids = term.get("joint_ids") if isinstance(term, dict) else None
        want_scale = len(joint_ids) if isinstance(joint_ids, list) else n
        parts = [
            ("stiffness", [("stiffness", deploy.get("stiffness"), n)]),
            ("damping", [("damping", deploy.get("damping"), n)]),
            ("default pose", [("default_joint_pos", deploy.get("default_joint_pos"), n)]),
            ("action scale", [(f"actions.{name}.scale", _dig(term, "scale"), want_scale)]),
        ]
        if joint_ids == []:
            row(
                "not_scored",
                "policy/deploy/action_scale",
                f"note: actions.{name}.joint_ids is empty (the action drives no joint), so no action scale was compared",
                "a list of the simulator joints the action drives, or null for all of them",
                "write the joints the action drives, or null, then run this again",
            )
            skipped.append("action scale")
            parts = parts[:3]
        elif joint_ids is not None and not (
            _int_list(joint_ids) and all(i < n for i in joint_ids) and len(set(joint_ids)) == len(joint_ids)
        ):
            skip(
                "action scale",
                f"actions.{name}.joint_ids",
                f"actions.{name}.joint_ids is not a plain list of simulator joint numbers inside the "
                f"{n} joints, each listed once (a number listed more than once is refused), so the action scale was not tied to joints",
                "write it as a list such as [0, 1, 2], or leave it null when the action drives every joint",
            )
            parts = parts[:3]

    for kind, plist in parts:
        vals: list[Any] = []
        ok = True
        for label, v, want in plist:
            if v is None:
                skip(kind, label, f"{label} is missing from the deploy file", f"add {label} to the deploy file, then run this again")
            elif kind == "action scale" and _number(v):
                vals.append(float(v))
                continue
            elif not (isinstance(v, list) and all(_number(x) for x in v)):
                skip(kind, label, f"{label} in the deploy file is not a plain list of numbers", "write plain numbers there, then run this again")
            elif want is not None and len(v) != want:
                if kind not in skipped:
                    skipped.append(kind)
                bad(
                    label,
                    f"{label} has {len(v)} entries",
                    f"{want} entries, one for each joint the policy drives",
                    f"fix {label} in the deploy file and export again",
                )
            else:
                vals.append([float(x) for x in v])
                continue
            ok = False
        if not ok:
            continue
        # which name each position belongs to, when the file is a run's and the names are known
        names: list[str] | None = None
        if not hand and sdk:
            first = vals[0]
            if kind in ("stiffness", "damping"):
                names = sdk
            elif deploy.get("joint_ids_map") is not None and not ids_ok:
                if kind not in skipped:
                    skipped.append(kind)
                continue  # the map is wrong, which is said above
            # The writer's rule (read in its source): joint_ids_map[m] is the MOTOR index of simulator
            # joint m, so simulator joint m is named sdk[ids[m]]. Pose and scale are in simulator order.
            elif ids_ok and kind == "default pose":
                names = [sdk[ids[j]] for j in range(len(first))]
            elif ids_ok and isinstance(first, float):
                names, vals = sdk, [[first] * len(sdk)]
            elif ids_ok:
                sim = joint_ids if isinstance(joint_ids, list) else range(len(first))
                names = [sdk[ids[i]] for i in sim]
        q = kind.replace(" ", "_")
        if names is not None:
            exp = _train(kind, data, actuators, list(sdk or []))
            nodata = []
            for nm, d in zip(names, vals[0], strict=True):
                if nm not in exp:
                    nodata.append(nm)
                    continue
                t, where = exp[nm]
                keys.add(f"policy/deploy/{q}/{nm}")
                if _close(d, t):
                    passed.append(
                        ScoredRecord(
                            quantity=f"policy/deploy/{q}/{nm}",
                            observed=f"{nm}: {kind} is {d:g} in the deploy file",
                            expected=f"{t:g}, as the training settings give it",
                            margin="equal within 1 percent",
                        )
                    )
                else:
                    bad(
                        f"{q}/{nm}",
                        f"{nm}: {kind} is {d:g} in the deploy file",
                        f"{t:g}, as the training settings give it ({where})",
                        f"make {kind} for {nm} the same in both ({t:g} or {d:g}), then export or train again",
                    )
            if nodata:
                note(
                    q,
                    f"the training settings give no {kind} for {', '.join(nodata)}, "
                    "so the deploy file's value for them was not compared",
                    "add them to the training settings, then run this again",
                )
            continue
        if hand:
            set_reasons.append("this deploy file holds no joint names")
        elif sdk and not ids_ok:
            set_reasons.append("the deploy file's joint_ids_map is missing")
        else:
            set_reasons.append(
                "the training settings do not give the joint names in motor order as a plain list "
                "(scene.robot.joint_sdk_names)"
            )
        exp = _train(kind, data, actuators, train_joints)
        gone = [j for j in train_joints if j not in exp]
        if gone or not train_joints:
            skip(
                kind,
                q,
                f"the training settings give no {kind} for {', '.join(gone) or 'any joint'}, so the sets were not compared",
                "a value in the training settings for each joint the policy drives",
            )
            continue
        got = [x for v in vals for x in (v if isinstance(v, list) else [v] * len(exp))]
        rows = _clusters(got, [e[0] for e in exp.values()])
        keys.add(f"policy/deploy/{q}/set")
        if any(r[1] != r[2] for r in rows):
            bad(
                f"{q}/set",
                f"the deploy file's {kind}: {_counts(rows, 1)}",
                f"the training settings give: {_counts(rows, 2)}",
                f"make the deploy file's {kind} hold the same numbers for the same number of joints as the "
                "training settings, then export or train again",
            )
        else:
            passed.append(
                ScoredRecord(
                    quantity=f"policy/deploy/{q}/set",
                    observed=f"the deploy file's {kind}: {_counts(rows, 1)}",
                    expected=f"the training settings give: {_counts(rows, 2)}",
                    margin="same counts",
                )
            )
    if set_reasons:
        row(
            "not_scored",
            "policy/deploy/sets",
            "note: could not compare joint by joint: " + "; ".join(dict.fromkeys(set_reasons))
            + ". The values were compared as sets (how many joints share each number)",
            "the same joint-by-joint values",
            "to compare joint by joint, point at a run folder whose settings give joint_sdk_names beside its params/deploy.yaml",
        )
    return skipped


def _load(path: Path, what: str) -> tuple[Any, list[tuple[str, str]], str | None]:
    """(data, unbuilt, why): `why` is the refusal when the file cannot be used. A file that is empty
    or not a mapping holds no settings, which is a refusal like any other unreadable file."""
    try:
        data, unbuilt = read_settings(path, what)
    except ValueError as error:
        return None, [], str(error)
    if not isinstance(data, dict):
        return None, [], (
            f"the {what} {path} holds no settings (it is empty or not a mapping of keys); "
            "write the settings as keys and values, then run this again"
        )
    return data, unbuilt, None


def settings_path(folder: Path) -> Path:
    inside = folder / ENV_RELATIVE
    return folder / "env.yaml" if folder.name == "params" and not os.path.exists(inside) else inside


def _missing(path: Path) -> bool:
    """Not there. A path that may not be looked at is not missing: reading it says why."""
    try:
        path.stat()
    except PermissionError:
        return False
    except OSError:
        return True
    return False


def policy_check(
    folder: Path, c: Contract, lock: Path, deploy: Path | None = None
) -> tuple[RecordReport, str, str | None, list[str]]:
    """The report, the last line, why a deploy file could not be read (None when it could, or
    when there was none), and one note for each actuator group whose torque limit was left out because
    of a pattern this check does not read: the settings are compared first, so a refused deploy file hides nothing. `deploy` is a hand-written deploy file given as a second path;
    without it, `params/deploy.yaml` beside the settings is read when it is there."""
    env = settings_path(folder)
    if _missing(env):
        raise ValueError(
            f"no training settings file: looked for {folder / ENV_RELATIVE} "
            f"(and {folder / 'env.yaml'} if you pointed at params/); "
            "point check-sim at the run folder that holds params/env.yaml"
        )
    data, unbuilt, why = _load(env, "settings file")
    if why:  # nothing of the run can be compared: a refusal, with the same document as any other
        return RecordReport([], scored=0, scored_keys=frozenset(), scored_records=[]), not_compared_line(False, ()), why, []
    found = deploy or env.parent / "deploy.yaml"
    # lexists: a link or a pipe named deploy.yaml is there too, and read_settings refuses it by name
    deploy_data, deploy_unbuilt, refused = None, [], None
    deploy_read = bool(deploy or os.path.lexists(found))
    if deploy_read:
        deploy_data, deploy_unbuilt, why = _load(found, "deploy file")
        if why:
            refused, deploy_read = f"{why}. The deploy file was not compared", False
    extra = ("--deploy", deploy) if deploy else ()
    source, again = str(env), cli_line("lockwire", "check-sim", folder, "--lock", lock, *extra)
    findings: list[Finding] = []
    passed: list[ScoredRecord] = []
    keys: set[str] = set()

    def row(severity: str, q: str, observed: str, expected: str, action: str) -> None:
        findings.append(
            Finding(
                severity=severity,  # type: ignore[arg-type]
                quantity=q,
                observed=observed,
                expected=expected,
                source=source,
                action=action,
                next_command=None if severity == "not_scored" else again,
                next_tool="check_sim_config",
            )
        )

    folded = [
        k for k, t in unbuilt if t not in ("<merge>", "<duplicate>") and not k.startswith(_READ_PLACES)
    ]
    if folded:
        first = ", ".join(_plain_place(k) for k in folded[:3])
        many = (
            f"{len(folded)} values carry tags and were"
            if len(folded) > 1
            else "1 value carries a tag and was"
        )
        row(
            "not_scored",
            "policy/env/unread_tags",
            f"not compared: {many} not read (first: {first}); none is a value this check compares",
            "plain numbers, text, lists or mappings in the parts this check reads",
            "nothing was run; no action unless one of these is a setting you expected to be compared",
        )
    for where_from, key, tag in [("env", k, t) for k, t in unbuilt if k not in folded] + [
        ("deploy", k, t) for k, t in deploy_unbuilt
    ]:
        top = key.startswith("(top).")
        place = key.removeprefix("(top).")
        if tag == "<merge>":
            seen = f"not compared: the merge key '<<' under {key!r} was not followed, so what it brings in is missing"
        elif tag == "<duplicate>":
            seen = f"note: the key {key!r} appears twice; the later value was used"
        elif tag.startswith("<key:"):
            name = "a key that is not plain text" if place == "(not text)" else f"the key {place!r}"
            where = " at the top of the file" if top else f" under {key.rsplit('.', 1)[0]!r}"
            seen = f"not compared: {name}{where} is written with the tag {tag[5:-1]!r}, so it and its value were not read"
        elif tag in _VALUE_KINDS:
            seen = (
                f"not compared: the value under {key!r} is a {tag} value, a kind this check does not read, "
                "so it was not read"
            )
        else:
            seen = f"not compared: the value under {key!r} carries the tag {tag!r}, so it was not read"
        row(
            "not_scored",
            f"policy/{where_from}/{key}",
            seen,
            "plain numbers, text, lists or mappings, one key once, no merge keys",
            "nothing was run; if this matters, write it out as plain keys and numbers in the settings file",
        )
    actuators = None
    try:
        actuators = data["scene"]["robot"]["actuators"]
    except (KeyError, TypeError):
        pass
    if not isinstance(actuators, dict) or not actuators:
        elsewhere = [p for p in _find_key(data, "actuators") if p != "scene.robot.actuators"]
        if elsewhere:
            row(
                "not_scored",
                "policy/env/scene.robot.actuators",
                f"not compared: the layout of {env} is not one Lockwire reads yet. It looks for actuator groups "
                f"at scene.robot.actuators; actuator-like settings sit at {', '.join(elsewhere)}. "
                "No actuator group was compared",
                "actuator groups at scene.robot.actuators",
                "check those groups by hand against the lock until Lockwire reads this layout",
            )
        else:
            row(
                "not_scored",
                "policy/env/scene.robot.actuators",
                f"not compared: {env} has no actuator groups at scene.robot.actuators",
                "actuator groups naming joints",
                "check that this folder is a training run of this robot",
            )
        actuators = {}
    joints = c.model.joints
    names = [j.name for j in joints]
    # A moving joint is always tried against every pattern, so a name no pattern could be tried on
    # refuses the run: nothing may end in exit 0 on a joint that was not compared. A fixed or
    # mimic joint is not a policy joint and is ignored.
    too_long = [j.name for j in joints if len(j.name) > _MAX_NAME and j.type in _MOVING_JOINTS and j.mimic is None]
    if too_long:
        n = too_long[0]
        return (
            RecordReport(findings, scored=0, scored_keys=frozenset(), scored_records=[]),
            not_compared_line(deploy_read, ()),
            f"cannot compare this run: the joint {n[:40]}... is {len(n)} characters long and the limit is "
            f"{_MAX_NAME}; shorten the name in the model and the lock, or compare this run by hand",
            [],
        )
    # the deploy file's checks match the same patterns twice more, on the motor-order names when given
    sdk = _dig(data, "scene", "robot", "joint_sdk_names")
    if not (isinstance(sdk, list) and sdk and all(isinstance(x, str) for x in sdk) and len(set(sdk)) == len(sdk)):
        sdk = None
    patterns = _file_patterns(data, actuators)
    steps = _match_steps(patterns, names + 2 * (sdk or names) if deploy_read else names)
    if len(patterns) > _MAX_FILE_PATTERNS or steps > _MAX_STEPS:
        why = (
            f"holds {len(patterns)} joint-name patterns and the limit for one file is {_MAX_FILE_PATTERNS}"
            if len(patterns) > _MAX_FILE_PATTERNS
            else f"holds {len(patterns)} joint-name patterns that would take too long to match against the joint names"
        )
        return (
            RecordReport([], scored=0, scored_keys=frozenset(), scored_records=[]),
            not_compared_line(deploy_read, ()),
            f"the settings file {env} {why}, so nothing was compared; write fewer patterns, for example one "
            "for each family of joints, or name the joints one by one, then run this again",
            [],
        )
    if not names and actuators:
        row(
            "not_scored",
            "policy/env/joints",
            "not compared: the lock records no joints, so no pattern can be matched",
            "joints in the lock",
            "lock the robot's model first, then run this again",
        )
    covered: set[str] = set()
    group_hits: dict[str, set[str]] = {}
    unread: dict[str, str] = {}  # group: the first reason a pattern of its torque limit was not read
    limit_compared: set[str] = set()
    skipped = False
    for group, cfg in actuators.items():
        pats = cfg.get("joint_names_expr") if isinstance(cfg, dict) else None
        pats = [pats] if isinstance(pats, str) else pats
        if not isinstance(pats, list):
            continue
        if len(pats) > _MAX_KEYS:
            skipped = True
            unread[group] = f"it lists {len(pats)} joint-name patterns and the limit is {_MAX_KEYS}"
            row(
                "not_scored",
                f"policy/env/scene.robot.actuators.{group}.joint_names_expr",
                f"not compared: group {group!r} lists too many joint-name patterns ({len(pats)}; "
                f"the limit is {_MAX_KEYS}), so none of them was matched",
                f"at most {_MAX_KEYS} patterns in one list",
                "write fewer patterns, for example one pattern for each family of joints",
            )
            continue
        for pat in pats:
            q = f"policy/env/scene.robot.actuators.{group}.joint_names_expr"
            if not plain_pattern(pat):
                skipped = True
                unread.setdefault(group, f"Lockwire does not read its joint-name pattern {str(pat)[:60]!r}")
                row(
                    "not_scored",
                    q,
                    f"not compared: pattern {str(pat)[:60]!r} in group {group!r} is not a plain "
                    "joint-name pattern, so it was not matched",
                    "letters, digits, _ - and . .* .+ .? [abc] (left|right)",
                    "rewrite it with only letters, digits, _ - . .* .+ .? [abc] and (left|right) groups (no \\d, (?:...), {n} or top-level |), "
                    "or list the joint names one by one",
                )
                continue
            if not names:
                continue
            rx = re.compile(pat)
            hit = {n for n in names if len(n) <= _MAX_NAME and rx.fullmatch(n)}
            covered |= hit
            group_hits.setdefault(group, set()).update(hit)
            keys.add(q)
            if hit:
                passed.append(
                    ScoredRecord(
                        quantity=q,
                        observed=f"pattern {pat!r} in group {group!r} matches {len(hit)} joint(s)",
                        expected="a joint in the lock",
                        margin="matches",
                    )
                )
            else:
                row(
                    "violation",
                    q,
                    f"pattern {pat!r} in group {group!r} matches no joint in the lock",
                    "a joint the lock has: " + ", ".join(names[:6]) + (" ..." if len(names) > 6 else ""),
                    f"fix the pattern {pat!r} in group {group!r} (the whole name must match), "
                    "or the robot the policy was trained on is not this one",
                )
    lock_by_name = {j.name: j for j in joints}

    def spread(entries: dict[str, Any], scope: list[str], q: str, what: str, miss: str) -> dict[str, float]:
        """{joint: value} for the plain-number values in `entries` (key: joint name or pattern)
        over `scope`; one line each for a key outside the pattern form, a key that covers no joint,
        a value that is not a plain number, and joints two keys give different values."""
        per: dict[str, list[tuple[str, Any]]] = {}
        if len(entries) > _MAX_KEYS:
            row(
                "not_scored",
                q,
                f"not compared: {q} holds too many keys ({len(entries)}; the limit is {_MAX_KEYS}), "
                "so none of them was matched",
                f"at most {_MAX_KEYS} keys in one mapping",
                "write fewer keys, for example one pattern for each family of joints",
            )
            return {}
        for key, val in entries.items():
            if not plain_pattern(key):
                row(
                    "not_scored",
                    f"{q}.{key}"[:200],
                    f"not compared: the key {str(key)[:60]!r} under {q} is not a plain joint-name "
                    "pattern, so it was not matched",
                    "letters, digits, _ - and . .* .+ .? [abc] (left|right)",
                    "rewrite it with only letters, digits, _ - . .* .+ .? [abc] and (left|right) groups (no \\d, (?:...), {n} or top-level |), "
                    "or name the joint",
                )
                continue
            rx = re.compile(key)
            hit = [n for n in scope if len(n) <= _MAX_NAME and rx.fullmatch(n)]
            if not hit:
                row(
                    miss,
                    f"{q}.{key}",
                    f"key {key!r} under {q} matches no joint in the lock",
                    "a joint the lock has: " + ", ".join(scope[:6]) + (" ..." if len(scope) > 6 else ""),
                    f"fix the key {key!r} (the whole name must match), "
                    "or the robot the policy was trained on is not this one",
                )
            if val is not None and not _number(val):
                row(
                    "not_scored",
                    f"{q}.{key}",
                    f"not compared: {q}.{key} is not a plain number",
                    "a plain number",
                    "write a plain number there, then run this again",
                )
                val = None
            for n in hit:
                per.setdefault(n, []).append((key, val))
        out: dict[str, float] = {}
        clash: list[str] = []
        for n, pairs in per.items():
            nums = [v for _, v in pairs if v is not None]
            if nums and max(nums) - min(nums) > 1e-9:
                clash.append(n)
            elif nums:
                out[n] = nums[0]
        if clash:
            row(
                "not_scored",
                f"{q}/disagree",
                f"not compared: different {what} are given for {', '.join(sorted(clash))} by "
                "more than one key, so none of them was compared",
                "one value per joint",
                "keep one key per joint in the settings file, then run this again",
            )
        return out

    limit_of = lock_torque_limits(c)
    blank: set[str] = set()
    no_limit: set[str] = set()
    for group, cfg in actuators.items():
        if not isinstance(cfg, dict):
            continue
        hit = sorted(
            n
            for n in group_hits.get(group, ())
            if lock_by_name[n].type in _MOVING_JOINTS and lock_by_name[n].mimic is None
        )
        for setting in ("effort_limit", "effort_limit_sim"):
            q = f"policy/env/scene.robot.actuators.{group}.{setting}"
            given = cfg.get(setting)
            if given is None:
                continue
            if _number(given):
                values = dict.fromkeys(hit, float(given))
            elif isinstance(given, dict):
                values = spread(given, hit, q, "limits", "not_scored")
                if len(given) > _MAX_KEYS:
                    unread.setdefault(group, f"its {setting} holds {len(given)} keys and the limit is {_MAX_KEYS}")
                elif odd := next((k for k in given if not plain_pattern(k)), None):
                    unread.setdefault(group, f"Lockwire does not read the joint-name pattern {odd[:60]!r} in its {setting}")
            else:
                row(
                    "not_scored",
                    q,
                    f"not compared: scene.robot.actuators.{group}.{setting} is not a plain number "
                    "or a mapping of joint pattern to number",
                    "one number, or a mapping from joint pattern to number",
                    "write the limit as a plain number, then run this again",
                )
                continue
            for joint, value in values.items():
                lim = limit_of.get(joint)
                unit = "N" if lock_by_name[joint].type == "prismatic" else "N*m"
                if lim is None:
                    no_limit.add(joint)
                    continue
                keys.add(f"{q}/{joint}")
                limit_compared.add(group)
                if _over(value, lim):
                    row(
                        "violation",
                        f"{q}/{joint}",
                        f"{joint}: {setting} is {value:g} {unit} in group {group!r}",
                        f"at most the lock's {lim:g} {unit}",
                        f"lower {setting} for {joint} in group {group!r} to {lim:g} {unit} or less "
                        "and train again; if the motor can really give more, fix the lock first",
                    )
                else:
                    passed.append(
                        ScoredRecord(
                            quantity=f"{q}/{joint}",
                            observed=f"{joint}: {setting} is {value:g} {unit}",
                            expected=f"at most the lock's {lim:g} {unit}",
                            margin="within the lock's limit",
                        )
                    )
        # ponytail: only a group with both settings blank counts; a mapping that skips a joint is not reported
        if cfg.get("effort_limit") is None and cfg.get("effort_limit_sim") is None:
            blank |= set(hit)
    if blank:
        row(
            "not_scored",
            "policy/env/effort_limit_blank",
            f"not compared: no torque limit is set for {', '.join(sorted(blank))}, so the training "
            "tool picked the limit itself (it may be far above the real motor's)",
            "an effort_limit that is a number at or below the lock's",
            "set effort_limit for these joints in the settings file to the lock's limit, then train again",
        )
    if no_limit:
        row(
            "not_scored",
            "policy/env/lock_torque_limit",
            f"not compared: the lock has no torque limit for {', '.join(sorted(no_limit))}, so the "
            "training limit could not be checked",
            "a torque limit in the lock",
            "re-lock from a model that gives these joints a torque limit, then run this again",
        )
    pose = None
    try:
        pose = data["scene"]["robot"]["init_state"]["joint_pos"]
    except (KeyError, TypeError):
        pass
    if pose is not None and names:
        q = "policy/env/scene.robot.init_state.joint_pos"
        if not isinstance(pose, dict):
            row(
                "not_scored",
                q,
                "not compared: scene.robot.init_state.joint_pos is not a mapping of joint to value",
                "joint name or pattern: start value",
                "write the start pose as a mapping, then run this again",
            )
        else:
            no_range: list[str] = []
            for joint, value in spread(pose, names, q, "start values", "violation").items():
                j = lock_by_name[joint]
                lim = j.limits
                if j.type not in ("revolute", "prismatic") or not lim or lim.lower is None or lim.upper is None:
                    no_range.append(joint)
                    continue
                unit = "m" if j.type == "prismatic" else "rad"
                keys.add(f"{q}/{joint}")
                said = f"inside the lock's range {lim.lower:g} to {lim.upper:g} {unit}"
                if value < lim.lower - 1e-9 or value > lim.upper + 1e-9:
                    row(
                        "violation",
                        f"{q}/{joint}",
                        f"{joint}: the start value is {value:g} {unit}",
                        said,
                        f"set the start value for {joint} inside that range and train again, "
                        "or the robot the policy was trained on is not this one",
                    )
                else:
                    passed.append(
                        ScoredRecord(
                            quantity=f"{q}/{joint}",
                            observed=f"{joint}: the start value is {value:g} {unit}",
                            expected=said,
                            margin="inside the range",
                        )
                    )
            if no_range:
                row(
                    "not_scored",
                    f"{q}/no_range",
                    f"not compared: the start value of {len(no_range)} joint(s) was not checked because the lock "
                    f"gives no range for them: {', '.join(no_range)}",
                    "a lower and an upper limit in the lock",
                    "nothing to fix if these joints turn without limits; otherwise give them limits in the model and lock again",
                )
    if actuators and names:
        moving = [
            j.name
            for j in joints
            if j.type in _MOVING_JOINTS and j.mimic is None and j.name not in covered
        ]
        if moving:
            maybe = " (some patterns were not matched, so this list may be too long)" if skipped else ""
            row(
                "not_scored",
                "policy/env/uncovered_joints",
                f"note: no actuator group covers moving joint(s) {', '.join(moving)}{maybe}",
                "every moving joint in an actuator group, unless it is passive",
                "if a listed joint is driven, add it to a group; a passive joint is fine",
            )
    cannot: list[str] = []
    if deploy_read:
        train_joints = [
            j.name for j in joints if j.name in covered and j.type in _MOVING_JOINTS and j.mimic is None
        ]
        cannot = deploy_compare(
            deploy_data, data, actuators, train_joints, sdk, {k for k, _ in deploy_unbuilt}, row, passed, keys
        )
    if deploy_read and not any(k.startswith("policy/deploy/") for k in keys) and not any(
        f.quantity in ("policy/deploy/file", "policy/deploy/action_scale")
        or (f.severity == "violation" and f.quantity.startswith("policy/deploy/"))
        for f in findings
    ):
        row(
            "not_scored",
            "policy/deploy/nothing",
            "note: the deploy file was read but nothing in it was compared (its values were tagged, "
            "missing or not plain numbers; the lines above say which)",
            "plain numbers in the deploy file",
            "write the values as plain numbers, then run this again",
        )
    # one record for each scored key: a violation replaces the pass of its key, a key counts once
    violated = {f.quantity for f in findings if f.severity == "violation"}
    once: dict[str, ScoredRecord] = {}
    for r in passed:
        if r.quantity not in violated:
            once.setdefault(r.quantity, r)
    scored_keys = frozenset(once) | violated
    # render prints "x add up, y do not" as the records kept and the violations on scored keys, so the
    # total is their sum (two violations may share one key: several patterns in one group)
    bad = sum(1 for f in findings if f.severity == "violation" and f.quantity in scored_keys)
    report = RecordReport(findings, scored=len(once) + bad, scored_keys=scored_keys, scored_records=list(once.values()))
    group_notes = [
        f"note: the torque limit of actuator group {group!r} was not compared"
        + (" for some of its joints" if group in limit_compared else "")
        + f": {reason}. Name its joints one by one, then run this again"
        for group, reason in unread.items()
    ]
    return report, not_compared_line(deploy_read, tuple(cannot)), refused, group_notes


def policy_document(
    folder: Path, c: Contract, lock: Path, deploy: Path | None = None
) -> tuple[RecordReport, dict[str, Any]]:
    report, last_line, refused, group_notes = policy_check(folder, c, lock, deploy)
    document = verdict_document(c, report, ARTIFACT_TYPE)
    document["sim_file"] = str(folder)
    document["cannot_express"] = []
    document["not_compared_line"] = last_line
    document["records_kept"] = len(report.scored_records)  # the "add up" number on the summary line
    if refused:  # the document says what the process does: refused, exit 2, never a GO
        document["refused"] = refused
        document["verdict"] = verdict_word("REFUSED")
        document["exit_code"] = VERDICT_EXIT_CODES["REFUSED"]
    document["group_notes"] = group_notes
    # said without --verbose too: a GO that rests on set counts, or on nothing from the deploy file,
    # must not read like a full comparison
    document["deploy_notes"] = [
        f.observed for f in report if f.quantity.startswith("policy/deploy/") and f.observed.startswith("note:")
    ]
    return report, document
