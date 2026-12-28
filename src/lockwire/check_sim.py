"""`lockwire check-sim`: a simulator's model file read beside the lock, value by value.

Lockwire never runs a simulation; this only reads the sim file the way a
reviewer would and says where it agrees with the lock and where it does not
("sim file says 1.2 kg, lock says 0.9 kg"). Agreement is never a claim that the
sim matches the real robot. The failure it exists for: a vendor's sim
file kept old masses after their URDF changed.

Formats: MuJoCo MJCF (`<mujoco>` root) and SDF, stdlib XML only. An MJCF `<include>` is read as
`lockwire start` reads it (top level only, inside the sim file's own folder), else refused. MJCF semantics
from the MuJoCo XML reference (https://mujoco.readthedocs.io/en/stable/XMLreference.html,
read 2026-11-05): `body/inertial` has `mass`, `pos` (COM in the body frame),
`diaginertia` or `fullinertia` (order M11 M22 M33 M12 M13 M23); without an
inertial, mass and inertia are inferred from geoms (`compiler/inertiafromgeom`,
"true" overrides every inertial). `joint` has `type` (default hinge), `range`
(default "0 0" = no limit; hinge range is in `compiler/angle` units, default
DEGREE), `damping`, `frictionloss`, `armature`. Actuators (`motor`, `general`, ...)
name a `joint` and carry `gear` (first of 6), `ctrlrange`, `forcerange` (clamps the actuator
force; joint torque = force x gear, so effort = forcerange x gear[0]; `motor`, `general` and
`position` all take both). `<default>` classes (read 2026-11-05, same page, "default"): a child
element named for a tag sets that tag's attributes for elements with `class="..."`, else those
under a body's `childclass`, else the top-level (`main`) class; nested classes inherit their
parent's; explicit attributes win. `limited="false"` ignores `range`; with
`compiler/autolimits="false"` (default true) a range counts only when `limited="true"`.
"""

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lockwire.api import verdict_document
from lockwire.checks import _mass_band
from lockwire.cli_line import cli_line
from lockwire.report import Finding, RecordReport, ScoredRecord
from lockwire.schema import Contract
from lockwire.sdf import parse_sdf
from lockwire.urdf import _principal, _refuse_doctype_entity

ARTIFACT_TYPE = "lockwire-check-sim-report"
_SUFFIXES = ("_link", "_body", "_joint")
_COM_MM = 1.0  # COM agrees within 1 mm per axis
_DEFAULT_PCT = 1.0  # mass/inertia/limit tolerance when the lock declares none


@dataclass(frozen=True)
class Words:
    """What a finding calls the compared file. The default is check-sim's own words ("the sim
    file"); a listed copy passes its name, so its sentences are built with that name and are never
    rewritten afterwards. `again` is the command a finding tells the user to run again (default:
    the check-sim line)."""

    name: str | None = None
    again: str | None = None

    def the_file(self) -> str:
        return self.name or "the sim file"

    def says(self) -> str:
        return f"{self.name} says" if self.name else "sim file says"

    def lock_says(self) -> str:
        return "the lock says" if self.name else "lock says"

    def declares(self) -> str:
        return f"{self.name} declares" if self.name else "sim declares"

    def sim_body(self) -> str:
        return f"the body in {self.name}" if self.name else "the sim body"

    def q(self, part: str) -> str:
        """A body, link or joint name inside a sentence."""
        return f"'{part}'" if self.name else repr(part)

    def disagree(self, limit: str) -> str:
        who = f"the lock and {self.name}" if self.name else "the sim file and the lock"
        return f"{who} disagree by more than {limit}; fix whichever is stale"

    def no_mass(self) -> str:
        return f"{self.the_file()} gives this body no mass"

    def no_actuator(self) -> str:
        return f"no actuator drives this joint in {self.the_file()}"


@dataclass
class _Body:
    mass: float | None = None
    com: tuple[float, ...] | None = None
    moments: tuple[float, ...] | None = None
    shapes: bool = False  # MJCF: the mass is the sum of the body's shape masses, no <inertial>
    why: str = ""  # empty: the file gives it no mass (Words.no_mass says so)


@dataclass
class _Joint:
    lower: float | None = None
    upper: float | None = None
    effort: float | None = None
    velocity: float | None = None
    no_effort: str = ""  # empty: no actuator drives it (Words.no_actuator says so)
    extras: dict[str, float] = field(default_factory=dict)  # damping/friction/armature
    gear: float | None = None  # MJCF actuator: the first gear number, as written (signed)
    ctrl_range: tuple[float, float] | None = None  # MJCF actuator ctrlrange, when it sets one
    frc_limit: float | None = None  # MJCF: the joint's own actuatorfrcrange, when in force
    spring: dict[str, float] = field(default_factory=dict)  # MJCF stiffness/spring_ref/ref_pos


def _floats(text: str | None) -> list[float]:
    return [float(x) for x in text.split()] if text else []


def _classes(root: ET.Element) -> dict[str, dict[str, dict[str, str]]]:
    """class name -> element tag -> attributes, each class inheriting its parent's."""
    out: dict[str, dict[str, dict[str, str]]] = {}

    def walk(default: ET.Element, inherited: dict[str, dict[str, str]]) -> None:
        mine = {t: dict(a) for t, a in inherited.items()}
        for child in default:
            if child.tag != "default":
                mine[child.tag] = {**mine.get(child.tag, {}), **child.attrib}
        out[default.get("class", "main")] = mine
        for child in default.findall("default"):
            walk(child, mine)

    for top in root.findall("default"):
        walk(top, {})
    return out


def _resolve(classes: dict, el: ET.Element, childclass: str | None) -> dict[str, str]:
    """el's attributes over its class's: `class`, else the enclosing body's `childclass`, else main."""
    base = classes.get(el.get("class") or childclass or "main", {}).get(el.tag, {})
    return {**base, **el.attrib}


def _joints(el: ET.Element, childclass: str | None):
    for child in el:
        if child.tag == "joint":
            yield child, childclass
        elif child.tag == "body":
            yield from _joints(child, child.get("childclass", childclass))
        elif child.tag == "worldbody":
            yield from _joints(child, childclass)


def _read_mjcf(root: ET.Element) -> tuple[dict[str, _Body], dict[str, _Joint], str]:
    compiler = root.find("compiler")
    degrees = compiler is None or compiler.get("angle", "degree") == "degree"
    from_geoms = compiler is not None and compiler.get("inertiafromgeom") == "true"
    autolimits = compiler is None or compiler.get("autolimits", "true") != "false"
    classes = _classes(root)
    bodies: dict[str, _Body] = {}
    joints: dict[str, _Joint] = {}
    group_lo, group_hi = (
        _floats(compiler.get("inertiagrouprange") if compiler is not None else None) or [0, 5]
    )[:2]
    # discardvisual, settotalmass and boundmass change the masses MuJoCo ends with: no shape sum
    discard = compiler is not None and (
        compiler.get("discardvisual") == "true"
        or float(compiler.get("settotalmass", "-1")) >= 0
        or float(compiler.get("boundmass", "0")) > 0
    )
    body_class: dict[ET.Element, str | None] = {}

    def _classes_of(el: ET.Element, cc: str | None) -> None:
        for b in el.findall("body"):
            body_class[b] = b.get("childclass", cc)
            _classes_of(b, body_class[b])

    for world in root.findall("worldbody"):
        _classes_of(world, None)
    for body_el in root.iter("body"):
        inertial = body_el.find("inertial")
        if inertial is None or from_geoms:
            geoms = body_el.findall("geom")
            why = "mass from density" if geoms else ""
            mass = None
            # A body with no inertial: MuJoCo sums its geoms. Counted only when every geom
            # carries an explicit mass (own or class); one density-only geom leaves it unscored,
            # as does a <frame> (its geoms are not read) or anything that changes the sum.
            if (
                geoms
                and body_el in body_class
                and not discard
                and body_el.find("frame") is None
                and not body_el.get("_lw_frame_geom")
            ):
                got = [_resolve(classes, g, body_class[body_el]) for g in geoms]
                got = [g for g in got if group_lo <= int(g.get("group", "0")) <= group_hi]
                if got and all(g.get("mass") is not None for g in got):
                    mass = sum(float(g["mass"]) for g in got)
            bodies[body_el.get("name", "?")] = _Body(
                mass, shapes=mass is not None, why=why
            )
            continue
        diag, full = _floats(inertial.get("diaginertia")), _floats(inertial.get("fullinertia"))
        moments = sorted(diag) if diag else None
        if len(full) == 6:  # MJCF order M11 M22 M33 M12 M13 M23 -> _principal's order
            moments = list(
                _principal(full[0], full[3], full[4], full[1], full[5], full[2]).moments_kgm2
            )
        com = tuple(_floats(inertial.get("pos")) or (0.0, 0.0, 0.0))
        bodies[body_el.get("name", "?")] = _Body(
            float(inertial.get("mass", "0")), com, moments and tuple(moments)
        )
    for raw, childclass in _joints(root, None):
        joint_el = _resolve(classes, raw, childclass)
        if joint_el.get("name") is None or joint_el.get("type") == "free":
            continue
        joint = joints.setdefault(joint_el["name"], _Joint())
        lo_hi = _floats(joint_el.get("range"))
        limited = joint_el.get("limited") == "true" or (
            autolimits and joint_el.get("limited") != "false"
        )
        if lo_hi and lo_hi != [0.0, 0.0] and limited:
            scale = math.pi / 180 if degrees and joint_el.get("type", "hinge") == "hinge" else 1.0
            joint.lower, joint.upper = lo_hi[0] * scale, lo_hi[1] * scale
        frc, on = (
            _floats(joint_el.get("actuatorfrcrange")),
            joint_el.get("actuatorfrclimited", "auto"),
        )
        if (
            len(frc) == 2
            and frc != [0.0, 0.0]
            and (on == "true" or (on == "auto" and autolimits and frc[0] < frc[1]))
        ):
            joint.frc_limit = max(abs(x) for x in frc)
        kind = joint_el.get("type", "hinge")
        for attr, key in (("stiffness", "stiffness"), ("springref", "spring_ref"), ("ref", "ref_pos")):
            if key != "stiffness" and kind in ("ball", "free"):
                continue  # a ball joint's positions are quaternions: not recorded
            if float(joint_el.get(attr, "0")):  # a hinge's two positions are angles, like a range
                turn = math.pi / 180 if degrees and kind == "hinge" and key != "stiffness" else 1.0
                joint.spring[key] = float(joint_el[attr]) * turn
        for attr, key in (
            ("damping", "damping"),
            ("frictionloss", "friction"),
            ("armature", "armature"),
        ):
            if float(joint_el.get(attr, "0")):
                joint.extras[key] = float(joint_el.get(attr, "0"))
    for raw in root.findall("actuator/*"):
        act = _resolve(classes, raw, None)
        joint = joints.get(act.get("joint", ""))
        if joint is None:
            continue

        def in_force(flag: str, rng: str) -> list[float]:
            """The written range only when MuJoCo applies it: `<flag>` true, or auto (unset) with
            autolimits on and a range that is not empty."""
            got, on = _floats(act.get(rng)), act.get(flag, "auto")
            return (
                got
                if len(got) == 2
                and (on == "true" or (on == "auto" and autolimits and got[0] < got[1]))
                else []
            )

        force, ctrl = in_force("forcelimited", "forcerange"), in_force("ctrllimited", "ctrlrange")
        gear = abs((_floats(act.get("gear")) or [1.0])[0])  # first of 6 = the joint transmission
        if act.get("gear"):  # two actuators on one joint: the last one that gives it wins
            joint.gear = _floats(act["gear"])[0]
        if len(ctrl) == 2 and ctrl != [0.0, 0.0]:
            joint.ctrl_range = (ctrl[0], ctrl[1])
        if force and force != [0.0, 0.0] and raw.tag in ("motor", "general", "position"):
            joint.effort = max(abs(x) for x in force) * gear  # joint torque = force * gear
        elif raw.tag in ("motor", "general") and ctrl and ctrl != [0.0, 0.0]:
            joint.effort = max(abs(x) for x in ctrl) * gear
        else:
            joint.no_effort = f"<{raw.tag}> actuator declares no force limit"
        if joint.frc_limit:  # MuJoCo applies both limits: the smaller is the one in force
            joint.effort = min(joint.effort or joint.frc_limit, joint.frc_limit)
    return bodies, joints, "MJCF"


def _read_sdf(path: Path, root: ET.Element) -> tuple[dict[str, _Body], dict[str, _Joint], str]:
    model = parse_sdf(path)
    bodies = {
        link.name: _Body(
            link.mass.base() if link.mass else None,
            link.com,
            link.inertia.moments_kgm2 if link.inertia else None,
        )
        for link in model.links
    }
    joints: dict[str, _Joint] = {}
    for joint in model.joints:
        lim = joint.limits
        effort = lim.effort if lim and lim.effort and lim.effort > 0 else None  # SDF -1 = none
        joints[joint.name] = _Joint(
            lim and lim.lower,
            lim and lim.upper,
            effort,
            lim and lim.velocity,
            "the SDF gives no effort",
        )
    for joint_el in root.iter("joint"):
        dyn = joint_el.find("axis/dynamics")
        for key in ("damping", "friction"):
            value = float(dyn.findtext(key) or 0) if dyn is not None else 0.0
            if value and joint_el.get("name") in joints:
                joints[joint_el.get("name", "")].extras[key] = value
    return bodies, joints, "SDF"


def _merge_compilers(root: ET.Element) -> None:
    """One <compiler> holding every attribute, so an included file's setting (angle, autolimits,
    inertiafromgeom) is read as well as the top level's. Two different values for one attribute
    are refused: which one MuJoCo takes is not settled here."""
    compilers = root.findall("compiler")
    merged: dict[str, str] = {}
    for el in compilers:
        for key, value in el.attrib.items():
            if merged.setdefault(key, value) != value:
                raise ValueError(
                    f"<compiler {key}> is {merged[key]!r} in one file and {value!r} in another; "
                    "check-sim does not guess which one MuJoCo uses"
                )
    for extra in compilers[1:]:
        root.remove(extra)
    if compilers:
        compilers[0].attrib.update(merged)


class UnsupportedSim(ValueError):
    """The file is not MJCF or SDF, so check-sim cannot read it (a URDF, say)."""

    def __init__(self, path: Path, root: str) -> None:
        super().__init__(f"{path}: root is <{root}>; check-sim reads MJCF <mujoco> or SDF <sdf>")
        self.root = root


def _read_urdf(path: Path) -> tuple[dict[str, _Body], dict[str, _Joint], str]:
    """A URDF copy, read with the URDF reader the lock uses, into what the comparison takes."""
    from lockwire.urdf import parse_urdf  # noqa: PLC0415

    model = parse_urdf(path)
    bodies = {
        link.name: _Body(
            link.mass.base() if link.mass else None,
            link.com,
            link.inertia.moments_kgm2 if link.inertia else None,
            why="the URDF gives this link no mass",
        )
        for link in model.links
    }
    joints = {
        j.name: _Joint(
            j.limits and j.limits.lower,
            j.limits and j.limits.upper,
            j.limits and j.limits.effort_limit,
            j.limits and j.limits.velocity,
            "the URDF gives no effort",
        )
        for j in model.joints
    }
    return bodies, joints, "URDF"


def read_sim(path: Path, urdf: bool = False) -> tuple[dict[str, _Body], dict[str, _Joint], str]:
    """`urdf=True` (a listed copy): a plain `<robot>` file is read too; `check-sim` still refuses it."""
    raw = path.read_bytes()
    _refuse_doctype_entity(raw, path)
    root = ET.fromstring(raw)
    if root.tag == "mujoco":
        from lockwire.mjcf import _splice_includes  # noqa: PLC0415  (mjcf imports this module)

        included = root.find(".//include") is not None
        _splice_includes(root, path.resolve().parent)  # as `start` and `check` read the same file
        if included:
            _merge_compilers(root)
        return _read_mjcf(root)
    if root.tag == "sdf":
        return _read_sdf(path, root)
    if urdf and root.tag == "robot" and path.suffix.lower() != ".xacro":
        return _read_urdf(path)
    raise UnsupportedSim(path, root.tag)


def _match(sim: list[str], lock: list[str]) -> tuple[dict[str, str], list[str], list[str]]:
    """sim name -> lock name: exact, then case-insensitive, then a common suffix stripped."""

    def stripped(name: str) -> str:
        low = name.lower()
        return next((low[: -len(s)] for s in _SUFFIXES if low.endswith(s)), low)

    pairs: dict[str, str] = {}
    for key in (str, str.lower, stripped):
        free = [n for n in lock if n not in pairs.values()]
        index: dict[str, list[str]] = {}
        for name in free:
            index.setdefault(key(name), []).append(name)
        for name in sim:
            hits = index.get(key(name), [])
            if name not in pairs and len(hits) == 1:  # two candidates is a guess: leave it
                pairs[name] = hits[0]
                index[key(name)] = []
    return pairs, [n for n in sim if n not in pairs], [n for n in lock if n not in pairs.values()]


def _cannot_express(c: Contract, sim_bodies: set[str], fmt: str) -> list[dict[str, str]]:
    rows = []
    topo = c.topology
    if topo and topo.rails:
        rows.append(("topology/rails", f"{len(topo.rails)} power rail(s)"))
    if topo and topo.battery:
        rows.append(("topology/battery", f"battery {topo.battery.capacity}"))
    if topo and topo.buses:
        rows.append(("topology/buses", f"{len(topo.buses)} data bus(es) and their loads"))
    powered = [d.id for d in c.devices if d.power]
    if powered:
        rows.append(("devices/power", f"power draw of {len(powered)} device(s)"))
    if any(d.thermal for d in c.devices):
        rows.append(("devices/thermal", "thermal limits"))
    if c.gearboxes or c.actuator_cases:
        rows.append(("actuators", "actuator electrical model (gearboxes, motor cases)"))
    if fmt == "MJCF" and c.model and any(j.limits and j.limits.velocity for j in c.model.joints):
        rows.append(("model/joints/velocity", "joint velocity limits (MJCF has no field for them)"))
    for d in c.devices:
        phys = d.physical
        if phys and phys.mass and phys.mount_frame and d.id not in sim_bodies:
            rows.append(
                (
                    f"devices/{d.id}/physical/mass",
                    f"{d.id} ({phys.mass}) mounted on {phys.mount_frame}",
                )
            )
    return [{"quantity": q, "lock_has": what} for q, what in rows]


def _lockwire_added(kind: str, name: str, c: Contract) -> bool:
    """A link or joint the lock holds only because `start` built it from a MuJoCo file: the
    massless "world" link and the `<body>_fixed` / `<body>_floating` joint to it."""
    model = c.model
    if model is None:
        return False
    if kind == "link":
        link = next((x for x in model.links if x.name == name), None)
        return name == "world" and link is not None and link.mass is None and not link.inertia
    joint = next((x for x in model.joints if x.name == name), None)
    return bool(
        joint
        and joint.type in ("fixed", "floating")
        and joint.name == f"{joint.child}_{joint.type}"
        and joint.parent == "world"
    )


def check_sim(
    sim: Path,
    c: Contract,
    lock: Path,
    *,
    copy: bool = False,
    unmatched: dict | None = None,
    words: Words = Words(),
) -> tuple[RecordReport, list[dict[str, str]]]:
    """`copy=True`: the file is a listed copy checked by `lockwire check`, so parts Lockwire
    itself added to the lock are not reported against it, and the unmatched names are not rows
    but handed back in `unmatched` (keys lock_links, lock_joints, sim_bodies, sim_joints).
    `words`: what the sentences call the file (a copy passes its listed name)."""
    bodies, joints, fmt = read_sim(sim, urdf=copy)
    again = words.again or cli_line("lockwire", "check-sim", sim, "--lock", lock)
    findings: list[Finding] = []
    passed: list[ScoredRecord] = []
    keys: set[str] = set()

    def row(severity: str, quantity: str, observed: str, expected: str, action: str) -> None:
        findings.append(
            Finding(
                severity=severity,  # type: ignore[arg-type]
                quantity=quantity,
                observed=observed,
                expected=expected,
                source=str(sim),
                action=action,
                # Re-running the same command does nothing for a row the files cannot score.
                next_command=None if severity == "not_scored" else again,
                next_tool=None if words.name else "check_sim_config",
            )
        )

    def compare(
        quantity: str,
        element: str,
        sim_v: float,
        lock_v: float,
        unit: str,
        pct: float,
        band: tuple[float, float, str] | None = None,
        together: str | None = None,
    ) -> None:
        keys.add(quantity)
        ok = (
            band[0] <= sim_v <= band[1]
            if band
            else abs(sim_v - lock_v) <= abs(lock_v) * pct / 100 + 1e-12
        )
        said = f"{words.says()} {sim_v:.6g} {unit}".rstrip()
        has = f"{words.lock_says()} {lock_v:.6g} {unit}".rstrip()
        if together:
            has = f"the lock's {together} together say {lock_v:.6g} {unit}".rstrip()
        if ok:
            passed.append(
                ScoredRecord(
                    quantity=quantity,
                    observed=said,
                    expected=band[2] if band else has,
                    margin="inside the band" if band else f"within {pct:g} %",
                )
            )
        else:
            row(
                "violation",
                quantity,
                f"{fmt} {element}: {said}",
                f"{words.lock_says()} {band[2]}" if band else has,
                words.disagree(band[2] if band else f"{pct:g} %"),
            )

    model = c.model
    links = {link.name: link for link in model.links} if model else {}
    pairs, sim_only, lock_only = _match(list(bodies), list(links))
    tol = {e.quantity: e.tolerance.rel_pct for e in c.edges if e.tolerance.rel_pct is not None}
    merged: dict[str, list[str]] = {}  # copy only: matched lock link -> massive fixed links in it
    if copy:
        by_child = {j.child: j for j in model.joints} if model else {}
        matched = set(pairs.values())
        gone = set(_match(list(joints), [j.name for j in model.joints] if model else [])[2])
        kept: list[str] = []
        for lname in lock_only:
            if _lockwire_added("link", lname, c):
                continue
            at, covered = lname, False
            while True:  # up through fixed joints to a link the copy has
                joint = by_child.get(at)
                if joint is None:
                    break
                if joint.type != "fixed":
                    covered = joint.name in gone and joint.type != "floating"
                    break
                at = joint.parent
                if at in matched:
                    mass = links[lname].mass
                    if mass is not None and mass.base() > 0:
                        merged.setdefault(at, []).append(lname)
                    covered = True
                    break
            if not covered:
                kept.append(lname)
        lock_only = kept
    for sim_name, name in pairs.items():
        body, link, base = bodies[sim_name], links[name], f"model/links/{name}"
        el = f"<body name={words.q(sim_name)}>" if fmt == "MJCF" else f"<link name={words.q(sim_name)}>"
        pct = tol.get(f"{base}/mass", _DEFAULT_PCT)
        if link.mass is None:
            continue
        if body.mass is None:
            row(
                "not_scored",
                f"{base}/mass",
                f"not compared: {body.why or words.no_mass()}",
                f"{words.lock_says()} {link.mass}",
                f"give {words.sim_body()} an explicit <inertial mass=...> to compare it",
            )
            continue
        band = _mass_band(link.mass, link.mass_tolerance) if link.mass_tolerance else None
        if merged.get(name):
            names = [name, *sorted(merged[name])]
            total = link.mass.base() + sum(links[x].mass.base() for x in merged[name])
            compare(
                f"{base}/mass", el, body.mass, total, "kg", pct, None,
                ", ".join(names[:-1]) + " and " + names[-1],
            )
            row(
                "not_scored",
                f"sim/merged/{sim_name}",
                f"not compared: body {words.q(sim_name)} holds {', '.join(sorted(merged[name]))} as well",
                "centre of mass and inertia of the merged body",
                "nothing to do; they are compared only for a body that is not merged",
            )
            continue
        compare(f"{base}/mass", el, body.mass, link.mass.base(), "kg", pct, band)
        if link.com and body.com:
            q = f"{base}/com"
            keys.add(q)
            off = max(abs(a - b) for a, b in zip(body.com, link.com)) * 1000
            said = f"{words.says()} COM " + " ".join(f"{v * 1000:.4g}" for v in body.com) + " mm"
            has = f"{words.lock_says()} COM " + " ".join(f"{v * 1000:.4g}" for v in link.com) + " mm"
            if off <= _COM_MM:
                passed.append(
                    ScoredRecord(
                        quantity=q, observed=said, expected=has, margin=f"within {_COM_MM:g} mm"
                    )
                )
            else:
                row(
                    "violation",
                    q,
                    f"{fmt} {el}: {said}",
                    has,
                    f"COM differs by {off:.3g} mm; fix whichever is stale",
                )
        if link.inertia and body.moments:
            for i, (s, lk) in enumerate(zip(sorted(body.moments), link.inertia.moments_kgm2)):
                compare(f"{base}/inertia/{i}", el, s, lk, "kg m^2", pct)
    locked_joints = {j.name: j for j in model.joints} if model else {}
    jpairs, sim_joints_only, lock_joints_only = _match(list(joints), list(locked_joints))
    damping = {d.joint: d for d in (c.simulation.damping if c.simulation else []) if d.joint}
    for sim_name, name in jpairs.items():
        joint, lim, base = joints[sim_name], locked_joints[name].limits, f"model/joints/{name}"
        el = f"<joint name={words.q(sim_name)}>"
        free: list[str] = []  # position limits the lock records and the sim file leaves free
        for what in ("lower", "upper", "effort", "velocity"):
            lock_v, sim_v = getattr(lim, what) if lim else None, getattr(joint, what)
            if copy and what == "effort" and lock_v is None and sim_v is not None:
                row(  # a limit on one side only: never a violation, never silence
                    "not_scored",
                    f"{base}/effort",
                    f"not compared: the lock has no torque limit for {name}; the file says {sim_v:g}",
                    "a torque limit in the lock",
                    "re-lock from the model that has the limit to compare it",
                )
            if lock_v is None or (what == "velocity" and fmt == "MJCF"):
                continue
            if (
                sim_v is None
                and what in ("lower", "upper")
                and locked_joints[name].type in ("revolute", "prismatic")
            ):  # a fixed or continuous joint may carry limits that do not bind it
                free.append(what)
            elif sim_v is None:
                reason = (
                    (joint.no_effort or words.no_actuator())
                    if what == "effort"
                    else f"{words.the_file()} sets no {what} limit"
                )
                row(
                    "not_scored",
                    f"{base}/{what}",
                    f"not compared: {reason}",
                    f"{words.lock_says()} {lock_v:g}",
                    f"declare the {what} limit in {words.the_file()} to compare it",
                )
            else:
                force = locked_joints[name].type == "prismatic"
                unit = ("N" if force else "N*m") if copy and what == "effort" else ""
                compare(f"{base}/{what}", el, sim_v, lock_v, unit, _DEFAULT_PCT)
        if free:  # one warning per joint, not two not-scored rows (054-157)
            unit = "m" if locked_joints[name].type == "prismatic" else "rad"
            both = len(free) == 2
            has = (
                f"{lim.lower:g}..{lim.upper:g} {unit}"
                if both
                else f"{free[0]} {getattr(lim, free[0]):g} {unit}"
            )
            row(
                "warning",
                f"{base}/limits",
                f"{words.the_file()} leaves joint {words.q(sim_name)} free"
                + ("" if both else f" (no {free[0]} limit)"),
                f"the lockfile limits it to {has}" if both else f"the lockfile sets {has}",
                f"declare the limit in {words.the_file()}; as it is, the simulator lets the joint "
                "swing past the real robot's stop",
            )
        for key, sim_v in joint.extras.items():
            locked = damping.get(name) if key == "damping" else None
            quantity = locked and (locked.rotational or locked.translational)
            if quantity is not None:
                compare(f"{base}/{key}", el, sim_v, quantity.base(), "", _DEFAULT_PCT)
            else:
                row(
                    "not_scored",
                    f"{base}/{key}",
                    f"{words.declares()} {key} {sim_v:g}, lock has no value",
                    "no locked value",
                    f"{key} is not compared (the lockfile does not record it); nothing to do",
                )
    if copy and unmatched is not None:
        unmatched.update(
            lock_links=[n for n in lock_only if not _lockwire_added("link", n, c)],
            lock_joints=[n for n in lock_joints_only if not _lockwire_added("joint", n, c)],
            sim_bodies=[n for n in sim_only if n != "world"],
            sim_joints=list(sim_joints_only),
        )
        sim_only = sim_joints_only = lock_only = lock_joints_only = []
    for kind, names in (
        ("sim body", sim_only),
        ("sim joint", sim_joints_only),
        ("locked link", lock_only),
        ("locked joint", lock_joints_only),
    ):
        for name in names:
            if copy and kind.startswith("locked") and _lockwire_added(kind.split()[1], name, c):
                continue
            side = "the lock" if kind.startswith("sim") else words.the_file()
            row(
                "not_scored",
                f"sim/unmatched/{kind.replace(' ', '_')}/{name}",
                f"not compared: {kind} {name!r} has no match in {side}",
                "a name match",
                "rename one side so the names match; check-sim never guesses a pairing",
            )
    report = RecordReport(
        findings, scored=len(keys), scored_keys=frozenset(keys), scored_records=passed
    )
    return report, _cannot_express(c, set(bodies), fmt)


def sim_document(
    sim: Path, c: Contract, lock: Path, deploy: Path | None = None
) -> tuple[RecordReport, dict[str, Any]]:
    """The one document both doors (CLI `--json`, MCP `check_sim_config`) return."""
    if sim.is_dir():  # a training run's folder: its settings against the lock
        from lockwire.policy_handoff import policy_document

        return policy_document(sim, c, lock, deploy)
    if deploy is not None:
        raise ValueError(
            f"a deploy file goes with a training run folder, and {sim} is not a folder; "
            "point check-sim at the run folder, then add the deploy file"
        )
    report, cannot = check_sim(sim, c, lock)
    document = verdict_document(c, report, ARTIFACT_TYPE)
    document["sim_file"] = str(sim)
    document["cannot_express"] = cannot
    return report, document
