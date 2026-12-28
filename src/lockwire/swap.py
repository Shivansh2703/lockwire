"""Part Swap: rank catalog servos for one joint by its real load, list what
the swap does to every joint above it and write an accepted swap as one edit.

Loads are `checks.gravity_loads`, the same worst-pose numbers `check` scores; a leg joint the
standing check scores uses the larger of that and its all-feet-down load at the file's pose
(`checks.standing_sweep`, the rows `check` reads). A candidate's
mass change rides on the joint's child link at its origin (the joint itself), as the same
device the accepted edit writes, so preview and check cannot disagree.
"""

from __future__ import annotations

import datetime as dt
import difflib
import math
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ruamel.yaml.comments import CommentedMap

from lockwire import standing, units
from lockwire import catalog as _catalog
from lockwire.catalog import CatalogPart, load_catalog
from lockwire.checks import _ROTARY, gravity_loads, servo_for, standing_sweep
from lockwire.edit import (
    EditRefusal,
    EditResult,
    _dump,
    _fdopen_text,
    _flow_quantity,
    _load_doc_guarded,
    _locked_write,
    _replace,
)
from lockwire.schema import (
    Contract,
    DeviceInstance,
    Physical,
    Quantity,
    _V07_ON,
    load_contract,
)

RANK = {"fit": 0, "tight": 1, "too weak": 2}


def status(stall: float, load: float) -> tuple[str, float]:
    """Fit at stall >= 2x load, tight at >= 1x, too weak below; and stall/load."""
    ratio = stall / load if load > 0 else math.inf
    return ("fit" if ratio >= 2 else "tight" if ratio >= 1 else "too weak"), ratio


def shown_ratio(r: float) -> float:
    """stall/load as printed: capped at 100 (ample) and rounded DOWN to 0.1, so 1.97 never
    reads "2.0x" next to "tight"."""
    return math.floor(min(r, 100.0) * 10 + 1e-9) / 10


@dataclass
class Candidate:
    id: str
    label: str
    stall: float
    mass_g: float
    load: float
    status: str
    ratio: float
    flags: list[str]
    name: str = ""
    drops: bool = False  # its knock-on drops some joint above it a status


@dataclass
class KnockOn:
    joint: str
    before: float | None  # None: the gravity walk did not score this joint
    after: float | None
    status: str | None = None  # None: no catalog servo with a stall torque on this joint
    ratio: float | None = None
    was: str | None = None

    @property
    def dropped(self) -> bool:
        return self.was is not None and RANK[self.status] > RANK[self.was]


@dataclass
class Preview:
    joint: str
    current: str | None
    load: float
    candidates: list[Candidate]
    chosen: Candidate | None = None
    knock_on: list[KnockOn] = field(default_factory=list)
    delta_g: float = 0.0
    notes: list[str] = field(default_factory=list)
    looped: bool = False  # the joint is driven inside a solved closed loop
    basis: str | None = None  # set when the standing load is used: says so, with the in-air load
    standing: list[str] = field(default_factory=list)  # lines shown under the header


_NOT_SCORED = {
    "unlimited": "it has no effort limit, which the standing check needs (give it one)",
    "shared": "it is shared by several legs, which the standing check does not score",
}


def _standing(c: Contract, joint: str, path: Path | None) -> tuple[float | None, float, list[str]]:
    """(all-feet-down load at the file's pose or None, the worst pose's, the lines to show) for a
    joint the standing check reaches; (None, 0, []) for a robot without feet or a joint off a leg."""
    got = standing_sweep(c, path)
    if got is None:
        return None, 0.0, []
    # feet were found but not scored, or all set aside: which joints are legs is unknown
    if reason := got["not_scored"] or standing.set_aside(got):
        line = f"the standing load was not checked for this robot ({reason}), so these ratios use the in-air load only"
        if got["not_scored"]:  # a legged robot: its leg joints carry more standing
            line += "; a leg joint carries more standing than in the air"
        return None, 0.0, [line]
    why = next((t for k, t in _NOT_SCORED.items() if joint in got[k]), None)
    rows = {r["case"]: r for r in got["rows"] if r["joint"] == joint}
    alls = rows.get("all_feet")
    if alls and alls["at_file_nm"] is None:
        why = "the check could not solve its leg at the file's pose"
    if why:
        why = f"the standing load of {joint} is not known: {why}; a leg joint carries more "
        return None, 0.0, [why + "standing than in the air, so these ratios may be too high"]
    if alls is None:
        return None, 0.0, []

    def at(r: dict) -> str:
        return "not solved" if r["at_file_nm"] is None else f"{r['at_file_nm']:.2f} N*m"

    diag = next((r for k, r in rows.items() if k.startswith("diag_")), None)
    one = rows.get("one_leg")
    harder = [f"diagonal pair {at(diag)}"] * bool(diag) + [f"one leg alone {at(one)}"] * bool(one)
    line = f"standing, from check: up to {alls['peak_nm']:.2f} N*m at the worst pose in range"
    if harder:
        line += f"; {' and '.join(harder)} at the file's pose" + (
            " (one leg is an upper bound)" if diag else " (an upper bound)"
        ) * bool(one)
    return alls["at_file_nm"], alls["peak_nm"], [line]


def _grams(part: CatalogPart | None) -> float | None:
    mass = part.numbers.get("mass") if part else None
    return units.to_base(mass.value, mass.unit) * 1000 if mass else None


def device_id(joint: str) -> str:
    return f"dev.{joint}-servo-swap"


def _with_delta(c: Contract, joint, grams: float) -> Contract:
    """``c`` with this joint's swap device carrying ``grams`` (none at <= 0)."""
    devices = [d for d in c.devices if d.id != device_id(joint.name)]
    if grams > 0:
        mass = Quantity(value=grams, unit="g")
        physical = Physical(mass=mass, mount_frame=joint.child)
        devices.append(
            DeviceInstance(id=device_id(joint.name), model="", owner="", physical=physical)
        )
    return c.model_copy(update={"devices": devices})


def _why(info: dict) -> str:
    """The check's own not-scored reason, as a ': reason' suffix (empty when it gave none)."""
    why = "; ".join(info.get("reasons", [])).replace("gravity reach not scored: ", "")
    return f": {why}" if why else ""


def _loads(c: Contract, path: Path | None, info: dict | None = None) -> dict[str, float]:
    info = {} if info is None else info
    loads = gravity_loads(c, path, info)
    if loads is None:
        raise ValueError(
            f"gravity load cannot be computed for this model{_why(info)} (see 'lockwire check')"
        )
    return loads


def _above(c: Contract, j) -> list:
    """The joints above ``j`` on the way to the root, nearest first."""
    by_child = {x.child: x for x in c.model.joints}
    out, up = [], by_child.get(j.parent)
    while up is not None and up not in out:
        out.append(up)
        up = by_child.get(up.parent)
    return out


def _same(a: dict[str, float], b: dict[str, float]) -> bool:
    return a.keys() == b.keys() and all(abs(a[k] - b[k]) <= 1e-9 * max(1.0, abs(b[k])) for k in a)


def _knock_on(
    c: Contract, j, parts: dict, before: dict, after: dict, loop: list[str] = ()
) -> list[KnockOn]:
    """One line per rotary joint above ``j``, per other driven joint of its closed loop and per
    other scored joint whose load the swap changed, load before -> after and its status."""
    rows, above = [], _above(c, j)
    beside = [
        x for x in c.model.joints
        if x.type in _ROTARY and x not in above and x is not j and x.name in before
        and (x.name in loop or abs(after.get(x.name, before[x.name]) - before[x.name]) > 1e-9)
    ]  # fmt: skip
    for up in above + beside:
        if up.type in _ROTARY:
            row = KnockOn(up.name, before.get(up.name), after.get(up.name))
            stall = parts.get(servo_for(c.servo, up.name))
            stall = stall.numbers.get("stall_torque") if stall else None
            if stall is not None and None not in (row.before, row.after):
                row.was = status(stall.value, row.before)[0]
                row.status, row.ratio = status(stall.value, row.after)
            rows.append(row)
    return rows


def _declared_supply(c: Contract, joint: str) -> tuple[float | None, str | None]:
    """The joint's supply from the contract: the rail of the device that drives it, else the
    only rail with a voltage; (None, None) when neither is declared."""
    rails = {r.id: r for r in (c.topology.rails if c.topology else []) if r.voltage is not None}
    dev = next((d for d in c.devices if d.drives_joint == joint and d.power), None)
    rail = rails.get(dev.power.rail) if dev else None
    if rail is None and len(rails) == 1:
        rail = next(iter(rails.values()))
    return (rail.voltage.base(), rail.id) if rail else (None, None)


def preview(
    c: Contract,
    joint: str,
    part_id: str | None = None,
    catalog: Path | str | None = None,
    contract_path: Path | None = None,
) -> Preview:
    """Every catalog servo with a stall torque and a mass, ranked for ``joint``, and the
    knock-on above it for ``part_id`` (default: the top candidate). Offline, writes nothing."""
    j = next((x for x in c.model.joints if x.name == joint), None) if c.model else None
    if j is None or j.type not in _ROTARY:
        names = ", ".join(x.name for x in c.model.joints if x.type in _ROTARY) if c.model else ""
        raise ValueError(f"no revolute or continuous joint {joint!r} in the model; joints: {names}")
    parts = {p.id: p for p in load_catalog(catalog).parts}
    # a part from ~/.lockwire/parts.yaml (not in the shipped seed) is private
    public = {p.id for p in load_catalog(_catalog._SEED_PATH).parts} if catalog is None else parts
    current = servo_for(c.servo, joint)
    old = parts.get(current)
    old_g = _grams(old)
    swap_dev = next((d for d in c.devices if d.id == device_id(joint)), None)
    placed = swap_dev.physical.mass.base() * 1000 if swap_dev and swap_dev.physical else 0.0
    info: dict = {}
    before = _loads(c, contract_path, info)
    if joint not in before:
        # the check says nothing about a solved loop's free pins: no servo drives them
        why = _why(info) or ": a free pin of a closed loop, which no servo drives"
        raise ValueError(f"{joint}'s gravity load is not scored{why} (see 'lockwire check')")
    pv = Preview(joint, current, before[joint], [])
    stand, worst, pv.standing = _standing(c, joint, contract_path)
    shown = stand  # its lines and marks show whenever the check has figures for the joint
    if stand is not None and stand <= pv.load:
        stand = None  # the in-air load is the larger: it stays the load, as it always was
    if stand is not None:
        pv.basis = f"standing with all feet down at the file's pose (in the air {pv.load:.2f} N*m)"
        pv.load = stand
    siblings = info.get("loop", {}).get(joint, ())
    runs: dict[str, dict[str, float]] = {}
    higher: set[str] = set()
    volts: set[str] = set()  # voltage range does not cover the supply
    unranged: set[str] = set()  # the maker gives no supply range at all: not known to run
    bus: set[str] = set()
    weak: set[str] = set()  # stall below the joint's effort limit: check would fail it
    effort = j.limits.effort if j.limits else None
    top = old.numbers.get("input_voltage_max") if old else None
    sup, rail_id = _declared_supply(c, joint)
    if sup is None and top is not None:
        sup = top.value
    deltas = {
        p.id: _grams(p) - (old_g - placed) if old_g is not None else _grams(p)
        for p in parts.values()
        if p.id != current and p.numbers.get("stall_torque") is not None and _grams(p) is not None
    }
    flat = None  # True: no candidate's mass changes any load, so every one reuses ``before``

    def cached(delta: float) -> dict[str, float]:
        nonlocal flat
        if joint not in info.get("loop", {}) or not deltas:
            return _loads(_with_delta(c, j, delta), contract_path)  # open chain: as before
        if flat is None:
            # A loop solve is ~0.75 s, so solve only the two ends of the masses tried (baseline,
            # which is delta 0, counts as one). Every mass sits at one point, so at a fixed pose a
            # load is linear in the mass and a joint's peak is a max of |linear| = convex in it.
            # Convex and equal at both ends and at 0 means equal everywhere between, so when
            # neither extreme moves any load (tight tolerance) no candidate can.
            # ponytail: assumes the check's pose search lands on the same poses for any mass; a
            # candidate that changed a load only by moving that search is missed. Loops of the
            # check are the ceiling; per-candidate solves are the fallback below.
            ends = {max(0.0, *deltas.values()), min(0.0, *deltas.values())} - {0.0}
            flat = all(
                _same(_loads(_with_delta(c, j, d), contract_path), before) for d in ends
            )
        return before if flat else _loads(_with_delta(c, j, delta), contract_path)

    for p in parts.values():
        stall, grams = p.numbers.get("stall_torque"), _grams(p)
        if p.id == current or stall is None or grams is None:
            continue
        delta = grams - (old_g - placed) if old_g is not None else grams
        runs[p.id] = loads = cached(delta)
        flags = []
        if old and old.bus and p.bus and old.bus != p.bus:
            flags.append("different bus")
            bus.add(p.id)
        plo, phi = (p.numbers.get(k) for k in ("input_voltage_min", "input_voltage_max"))
        # the joint's supply is at most the current servo's max input voltage: a stall figure
        # rated above that is not what this joint gets, so it ranks after the same-supply parts
        # of its own status
        rated = p.numbers.get("stall_torque_voltage")
        if sup and phi and phi.value < sup:
            volts.add(p.id)
            flags.append(f"max {phi.value:g} V, below your supply's {sup:g} V (needs new supply)")
        elif sup and plo and plo.value > sup:
            volts.add(p.id)
            flags.append(f"needs at least {plo.value:g} V, above your supply's {sup:g} V")
        elif sup and plo is None and phi is None:
            unranged.add(p.id)
            flags.append(f"its maker gives no supply range; check it runs on your {sup:g} V")
        elif sup and rated and rated.value > sup:
            # the supply is not outside its range (both branches above): it runs, weaker
            higher.add(p.id)
            flags.append(
                f"rated at {rated.value:g} V; your supply is {'' if rail_id else 'at most '}"
                f"{sup:g} V, expect less torque"
            )
        if effort and stall.value < effort:
            # check fails a joint whose effort limit is above its servo's stall torque
            weak.add(p.id)
            flags.append(f"below this joint's {effort:g} N*m effort limit")
        if shown is not None and stall.value < worst:
            flags.append("below worst pose")
        if p.id not in public:
            flags.append("private")
        load = max(loads.get(joint, 0.0), stand or 0.0)
        st, ratio = status(stall.value, load)
        drops = any(k.dropped for k in _knock_on(c, j, parts, before, loads, siblings))
        cand = Candidate(p.id, p.label, stall.value, grams, load, st, ratio, flags, p.name, drops)
        pv.candidates.append(cand)
    # strong enough, then a voltage range that covers the supply (over-volting can damage a
    # servo), then the same bus, then a stall at least the joint's effort limit (else check
    # fails the joint), then fit before tight, then same supply, then a candidate that
    # tips no joint above it, then cited, then lightest: the top row needs the fewest changes
    pv.candidates.sort(
        key=lambda x: (
            x.status == "too weak",
            x.id in volts,
            x.id in unranged,  # not known to run: after the parts that are, before the ones that do not
            x.id in bus,
            x.id in weak,
            RANK[x.status],
            x.id in higher,
            x.drops,
            x.label != "cited",
            x.mass_g,
        )
    )
    if any("below worst pose" in x.flags for x in pv.candidates):
        pv.standing.append(
            "servos marked 'below worst pose' cannot hold that pose: keep the leg out of it, or "
            f"choose one above {worst:.2f} N*m"
        )
    if part_id is not None and part_id not in runs:
        if part_id == current:
            raise ValueError(
                f"{part_id!r} is already the servo installed on {joint}; name a different one"
            )
        raise ValueError(f"{part_id!r} is not a catalog servo with a stall torque and a mass")
    pv.chosen = next((x for x in pv.candidates if x.id == part_id), None) or (
        pv.candidates[0] if pv.candidates else None
    )
    if pv.chosen is None:
        return pv
    after = runs[pv.chosen.id]
    if rail_id:
        pv.notes.append(f"supply {sup:g} V, as declared for its power rail")
    elif sup is not None:
        pv.notes.append(
            f"supply taken as at most {sup:g} V, {current}'s max input voltage"
            " (declare a rail voltage to use the real one)"
        )
    else:
        who = "no current servo" if old is None else f"{current} has no input voltage"
        pv.notes.append(
            f"{who}, so supply voltage is unknown: stall figures are at each servo's rated voltage"
        )
    if sup and all(x.id in volts or x.id in unranged for x in pv.candidates):
        if not volts:  # nothing is known to fail: it is unchecked
            pv.notes.append(
                f"none of these servos is known to run on your {sup:g} V supply; "
                "their makers give no supply range"
            )
        else:
            pv.notes.append(
                f"none of these servos runs on your {sup:g} V supply; "
                + (
                    "those with no supply range from their maker are unchecked, the rest need a new supply"
                    if unranged
                    else "each needs a new supply"
                )
            )
    pv.delta_g = pv.chosen.mass_g - (old_g - placed) if old_g is not None else pv.chosen.mass_g
    if old_g is None:
        pv.notes.append(
            f"the current servo's mass is unknown, so the swap adds the full {pv.chosen.mass_g:g} g"
        )
    elif pv.delta_g < 0:
        pv.notes.append(
            "the new servo is lighter; no mass is removed, so loads are slightly overstated"
        )
    pv.knock_on = _knock_on(c, j, parts, before, after, siblings)
    pv.looped = joint in info.get("loop", {})
    if pv.looped:
        pv.notes.append(
            f"{joint} is in a closed loop: the servo's mass is put on its {j.child} link and the "
            "loop is solved again; the loop's other driven joints are listed with their loads"
        )
    return pv


def swap_text(
    contract_path: Path,
    joint: str,
    part_id: str,
    *,
    catalog: Path | str | None = None,
    pv: Preview | None = None,
) -> tuple[Preview, EditResult, str, str, Contract]:
    """The swap as text, nothing written: the joint's exact `servo:` entry and one device on the
    child link with the new-minus-old servo mass (replacing an earlier swap's device for this
    joint; none when the new servo is lighter). Returns (preview, result with the diff, the text
    read, the text a swap writes, that text's contract). ``pv`` is a preview already made for this
    part. The version line is never touched (an old file moves up only through `lockwire upgrade`)."""
    pv = pv or preview(load_contract(contract_path), joint, part_id, catalog, contract_path)
    original_text, doc, style = _load_doc_guarded(contract_path)
    contract = Contract.model_validate(doc)
    j = next(x for x in contract.model.joints if x.name == joint)
    servo = CommentedMap([(joint, part_id)])
    old = doc.get("servo")
    if isinstance(old, dict):
        servo.update((k, v) for k, v in old.items() if k != joint)
    elif old:
        servo["*"] = old
    doc["servo"] = servo
    devices = doc.get("devices")
    if devices is None:  # an explicit empty list is kept: it is the one in the file
        devices = []
    at = next((i for i, d in enumerate(devices) if d.get("id") == device_id(joint)), None)
    if at is not None:
        del devices[at]
    if pv.delta_g > 0:
        # the model of the device driving this joint only when that device IS the servo being
        # replaced (its model id ends in the catalog id's name, e.g. mdl.servo.sts3215 for
        # feetech.sts3215); else the generic mass-only model: never an unrelated part's model
        host = next(
            (d for d in contract.devices if d.id != device_id(joint) and d.drives_joint == joint),
            None,
        )
        same = host and pv.current and host.model.rsplit(".", 1)[-1] == pv.current.rsplit(".")[-1]
        model = host.model if same else "mdl.part-swap.servo-mass"
        if not same and model not in {m.id for m in contract.device_models}:
            fam = "fam.part-swap.servo-mass"
            doc["families"] = doc.get("families") or []
            if fam not in {f.id for f in contract.families}:
                doc["families"].append(CommentedMap([("id", fam), ("name", "Servo mass")]))
            doc["device_models"] = doc.get("device_models") or []
            doc["device_models"].append(CommentedMap([("id", model), ("family", fam)]))
            pv.notes.append(
                "added a mass-only part so the new servo's weight is counted (no limits or signals)"
            )
        parts = {p.id: p for p in load_catalog(catalog).parts}
        # the difference when the old servo's mass is known, else the full new mass
        what = "mass difference" if _grams(parts.get(pv.current)) is not None else "full mass"
        pv.notes.append(f"the {j.child} link now carries the servo's {what}")
        owner = host.owner if host else next((d.owner for d in contract.devices), "you")
        sources = [
            p.numbers["mass"].source
            for p in (parts[part_id], parts.get(pv.current))
            if p and "mass" in p.numbers
        ]
        entry = CommentedMap()
        entry["id"] = device_id(joint)
        entry["model"] = model
        entry["physical"] = CommentedMap(
            [("mass", _flow_quantity(round(pv.delta_g, 3), "g")), ("mount_frame", j.child)]
        )
        entry["owner"] = owner
        # a current lockfile records no witness for this derived part; older formats need one
        witness = [] if contract.schema_version in _V07_ON else [("witness", "w0")]
        entry["provenance"] = CommentedMap(
            [
                *witness,
                ("source", "; ".join(sources)),
                ("locked_at", dt.date.today()),
                (
                    "note",
                    f"Part Swap: {part_id} replaces {pv.current or 'an unknown servo'} on "
                    f"{joint}; this device is the servo {what}, not a part.",
                ),
            ]
        )
        devices.insert(len(devices) if at is None else at, entry)
        if doc.get("devices") is None:
            doc["devices"] = devices
    moved: list[str] = []
    new_text = _dump(doc, style, moved, contract_path)
    try:
        swapped = Contract.model_validate(doc)
    except Exception as error:  # noqa: BLE001 - refuse, never write an invalid file
        raise EditRefusal(f"swap of {joint}: {error}") from error
    diff = "".join(
        difflib.unified_diff(
            original_text.replace("\r\n", "\n").splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=str(contract_path),
            tofile=str(contract_path),
        )
    )
    if "private" in pv.chosen.flags:
        pv.notes.append(
            f"{pv.chosen.name or part_id} is a private part: teammates without it in their parts file will see "
            "'no catalog servo'"
        )
    result = EditResult(
        diff=diff, lines=[f"swapped {joint} to {pv.chosen.name or part_id}", *moved, *pv.notes]
    )
    return pv, result, original_text, new_text, swapped


@_locked_write
def apply_swap(
    contract_path: Path,
    joint: str,
    part_id: str,
    *,
    catalog: Path | str | None = None,
    dry_run: bool = False,
    expected_revision: str | None = None,
) -> tuple[Preview, EditResult]:
    """Write ``swap_text`` as one edit."""
    pv, result, original_text, new_text, _ = swap_text(contract_path, joint, part_id, catalog=catalog)
    if dry_run:  # nothing is written, so no "format moved" notice
        result.lines = [ln for ln in result.lines if not ln.startswith("format moved to ")]
        return pv, result
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{contract_path.name}.", suffix=".tmp", dir=str(contract_path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with _fdopen_text(fd, original_text) as handle:
            handle.write(new_text)
        _replace(tmp_path, contract_path)
        result.written = True
        return pv, result
    finally:
        tmp_path.unlink(missing_ok=True)
