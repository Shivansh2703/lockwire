"""A MuJoCo MJCF file as the same `ModelRecord` the URDF and SDF readers make, for `lockwire check`.

The values come from `check_sim._read_mjcf` (masses, COMs, inertia moments, joint ranges,
default classes); this adds the body tree, joint types and axes. Files read: the model and
the `<include file>` entries directly under `<mujoco>`, each inside the model's own folder
(resolved, so a symlink or `..` out of it is refused). Mesh files are never opened.
"""

import datetime as dt
from dataclasses import dataclass, field
import hashlib
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

from lockwire.check_sim import _classes, _floats, _read_mjcf, _resolve
from lockwire.schema import (
    Joint,
    ActuatorRecord,
    JointDynamics,
    JointSpring,
    JointLimits,
    JointOrigin,
    Link,
    ModelRecord,
    PoseRecord,
    Provenance,
    Quantity,
    _model_structure_hash,
)
from lockwire.urdf import UrdfTopology, _note_included, _principal, _refuse_doctype_entity

_UNREAD = ("axisangle", "xyaxes", "zaxis")  # rotations named in the not-compared note


def _rotation(el: ET.Element, degrees: bool, seq: str) -> np.ndarray | None:
    """`quat` (w x y z, normalised) or `euler` (`eulerseq`: lowercase turns with the frame)."""
    if q := _floats(el.get("quat")):
        w, x, y, z = np.array(q) / np.linalg.norm(q)
        return np.array(
            [
                [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
            ]
        )
    if not (angles := _floats(el.get("euler"))):
        return None
    out = np.eye(3)
    for axis, angle in zip(seq, angles):
        a, i = math.radians(angle) if degrees else angle, "xyz".index(axis.lower())
        j, k = (i + 1) % 3, (i + 2) % 3
        turn = np.eye(3)
        turn[j, j] = turn[k, k] = math.cos(a)
        turn[k, j], turn[j, k] = math.sin(a), -math.sin(a)
        out = out @ turn if axis.islower() else turn @ out
    return out


def _rpy(r: np.ndarray | None) -> tuple[float, float, float]:
    """URDF roll-pitch-yaw (fixed axes x, y, z) of `r`, rounded so a re-read hashes alike."""
    if r is None:
        return (0.0, 0.0, 0.0)
    pitch = math.asin(max(-1.0, min(1.0, -r[2, 0])))
    rpy = (math.atan2(r[2, 1], r[2, 2]), pitch, math.atan2(r[1, 0], r[0, 0]))
    return tuple(round(v, 12) + 0.0 for v in rpy)


def _num(values) -> str:
    """Composed numbers, rounded as `_rpy` does, so a frame's float noise never reaches the lock."""
    return " ".join(repr(round(float(v), 12) + 0.0) for v in values)


_TYPES = {"hinge": "revolute", "slide": "prismatic", "ball": "ball"}


def _read_root(path: Path) -> ET.Element:
    raw = path.read_bytes()
    _refuse_doctype_entity(raw, path)
    root = ET.fromstring(raw)
    if root.tag != "mujoco":
        raise ValueError(f"{path}: root element is <{root.tag}>, expected <mujoco>")
    return root


def _splice_includes(root: ET.Element, folder: Path) -> None:
    for inc in root.findall("include"):
        target = (folder / inc.get("file", "")).resolve()
        if not target.is_relative_to(folder) or not target.is_file():
            raise ValueError(f"<include file={inc.get('file')!r}> is not a file inside {folder}")
        _note_included(target)
        at = list(root).index(inc)
        root.remove(inc)
        for i, el in enumerate(_read_root(target)):
            root.insert(at + i, el)
    if root.find(".//include") is not None:
        raise ValueError("an <include> inside an included file or a body is not read")


def _name_all(el: ET.Element, parent: str) -> None:
    """Give unnamed bodies and joints a stable name, so each can be told apart."""
    for i, body in enumerate(el.findall("body")):
        name = body.get("name") or f"{parent}_body{i}"
        body.set("name", name)
        for j, joint in enumerate(body.findall("joint")):
            joint.set("name", joint.get("name") or f"{name}_joint{j}")
        _name_all(body, name)


@dataclass
class PoseReading:
    """Out-parameter of `parse_mjcf`: the saved poses and the ranges they are checked against."""

    poses: list[PoseRecord] = field(default_factory=list)
    joint_ranges: dict[str, tuple[float, float]] = field(default_factory=dict)
    target_ranges: dict[str, tuple[float, float]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)  # poses whose numbers could not be mapped


def _read_poses(root, classes, slots, degrees, autolimits, out: PoseReading) -> None:
    """Each <key>: joint positions by joint (file order; a free joint takes 7 numbers, a ball 4)
    and actuator targets by actuator (file order, tendon and site ones counted but not named)."""
    joints: list[tuple[str, int]] = []

    def walk(el: ET.Element, body: str, cc: str | None) -> None:
        for child in el:
            if child.tag == "body":
                walk(child, child.get("name", ""), child.get("childclass", cc))
            elif child.tag in ("joint", "freejoint"):
                j = _resolve(classes, child, cc)
                kind = "free" if child.tag == "freejoint" else j.get("type", "hinge")
                name = child.get("name") or f"{body} free joint"
                joints.append((name, {"free": 7, "ball": 4}.get(kind, 1)))
                rng = _floats(j.get("range"))
                limited = j.get("limited") == "true" or (autolimits and j.get("limited") != "false")
                if kind in ("hinge", "slide") and len(rng) == 2 and rng != [0.0, 0.0] and limited:
                    k = math.pi / 180 if degrees and kind == "hinge" else 1.0
                    out.joint_ranges[name] = (rng[0] * k, rng[1] * k)
                # a free or ball joint's numbers are not range-checked: they are a position and
                # a turn (quaternion), not one value with a range

    walk(root.find("worldbody"), "world", None)
    # MuJoCo reads a saved pose's angles as radians even when the file is in degrees
    reserved = {k.get("name") for k in root.findall("keyframe/key") if k.get("name")}
    taken: set[str] = set()
    total = sum(n for _, n in joints)
    for i, key in enumerate(root.findall("keyframe/key"), 1):
        name = key.get("name") or f"saved pose {i}"
        if not key.get("name") or name in taken:  # generated names never meet any other name
            base, n = name, 1
            while name in reserved or name in taken:
                n += 1
                name = f"{base} #{n}"
        taken.add(name)
        positions: dict[str, list[float]] = {}
        targets: dict[str, float] = {}
        qpos, ctrl = _floats(key.get("qpos")), _floats(key.get("ctrl"))
        if qpos and len(qpos) == total:
            at = 0
            for jn, n in joints:
                positions[jn] = qpos[at : at + n]
                at += n
        elif qpos:
            out.notes.append(
                f"saved pose {name} gives {len(qpos)} joint position number"
                f"{'' if len(qpos) == 1 else 's'} but the model has {total}, "
                "so its positions were not read"
            )
        if ctrl and len(ctrl) == len(slots):
            targets = {x: v for x, v in zip(slots, ctrl) if x is not None}
        elif ctrl:
            out.notes.append(
                f"saved pose {name} gives {len(ctrl)} actuator target"
                f"{'' if len(ctrl) == 1 else 's'} but the model has {len(slots)} "
                f"actuator{'' if len(slots) == 1 else 's'}, so its targets were not read"
            )
        out.poses.append(PoseRecord(name=name, positions=positions, targets=targets))


_POSE_UNREAD = (
    ("qvel", "saved-pose velocities"),
    ("act", "saved-pose actuator activations"),
    ("mpos", "saved-pose mocap positions"),
    ("mquat", "saved-pose mocap orientations"),
    ("time", "saved-pose times"),
)


def parse_mjcf(
    path: Path,
    warnings: list[str] | None = None,
    dynamics: dict[str, JointDynamics] | None = None,
    shape_mass: set[str] | None = None,
    actuators: list[ActuatorRecord] | None = None,
    poses: "PoseReading | None" = None,
    springs: dict[str, JointSpring] | None = None,
) -> ModelRecord:
    """`warnings` gets one line naming what the file has that `check` does not compare.

    `dynamics` gets joint -> its torque limit (forcerange x gear), damping, armature, friction
    loss, gear and control range, only the ones the file gives. The record never holds them: an
    effort in a joint's limits is part of the structure hash, which would drift every MJCF lock
    written before.
    """
    raw = path.read_bytes()
    root = _read_root(path)
    _splice_includes(root, path.resolve().parent)
    world = root.find("worldbody")
    if world is None:
        raise ValueError(f"{path}: no <worldbody> element found")
    compiler = root.find("compiler")
    compiler = {} if compiler is None else compiler.attrib
    degrees, seq = compiler.get("angle", "degree") == "degree", compiler.get("eulerseq", "xyz")
    turned: dict[ET.Element, np.ndarray | None] = {}  # a body's rotation once a <frame> folds in

    def rot(el: ET.Element) -> np.ndarray | None:
        return turned[el] if el in turned else _rotation(el, degrees, seq)

    classes = _classes(root)

    def fold_frames(el: ET.Element, cc: str | None) -> None:
        """A <frame> is transparent, as in MuJoCo: its bodies, inertials and joints become the
        parent's, posed through the frame. Geoms, sites, cameras and lights in it are not read."""
        cc = el.get("childclass", cc)
        for child in list(el):
            fold_frames(child, cc)
        for fr in el.findall("frame"):
            if any(fr.get(a) for a in _UNREAD):  # never lock a value posed through a wrong turn
                raise ValueError(
                    "a <frame> rotated by axisangle, xyaxes or zaxis: a form lockwire does not read; write it as quat or euler"
                )
            at, rf, fcc = list(el).index(fr), rot(fr), fr.get("childclass", cc)
            pf = np.array(_floats(fr.get("pos")) or (0.0, 0.0, 0.0))
            el.remove(fr)
            if fr.find("geom") is not None or fr.get("_lw_frame_geom"):
                el.set("_lw_frame_geom", "1")  # its geoms are dropped: the body's mass stays unscored
            held = [c for c in fr if c.tag in ("body", "inertial", "joint", "freejoint")]
            for i, c in enumerate(held):
                pc, rc = np.array(_floats(c.get("pos")) or (0.0, 0.0, 0.0)), rot(c)
                c.set("pos", _num(pf + (pc if rf is None else rf @ pc)))
                turned[c] = rc if rf is None else rf if rc is None else rf @ rc
                if fcc and not c.get("class" if c.tag == "joint" else "childclass"):
                    c.set("class" if c.tag == "joint" else "childclass", fcc)
                if c.tag == "joint" and rf is not None:
                    axis = _floats(_resolve(classes, c, fcc).get("axis")) or (0.0, 0.0, 1.0)
                    c.set("axis", _num(rf @ np.array(axis)))
                el.insert(at + i, c)
        for extra in el.findall("inertial")[:-1]:  # MuJoCo keeps the last one written
            el.remove(extra)

    fold_frames(world, None)
    _name_all(world, "world")
    bodies, joint_values, _ = _read_mjcf(root)
    if shape_mass is not None:  # bodies whose mass is the sum of their shapes' masses
        shape_mass.update(n for n, b in bodies.items() if b.shapes)
    if actuators is not None or poses is not None:  # joint-driving actuators in file order
        reserved = {e.get("name") for e in root.findall("actuator/*") if e.get("name")}
        taken: set[str] = set()
        slots: list[str | None] = []  # one per actuator in the file: its name, None if no joint
        compiler_el = root.find("compiler")
        autolimits = compiler_el is None or compiler_el.get("autolimits", "true") != "false"
        for el in root.findall("actuator/*"):
            act = _resolve(classes, el, None)
            if act.get("joint") not in joint_values:
                slots.append(None)
                continue
            gains = {
                k: act[k] if k.endswith("type") else _floats(act[k])
                for k in ("kp", "kv", "gaintype", "gainprm", "biastype", "biasprm")
                if k in act
            }
            name = act.get("name") or f"{el.tag}:{act['joint']}"
            if not act.get("name") or name in taken:  # generated names never meet any other name
                base, n = name, 1
                while name in reserved or name in taken:
                    n += 1
                    name = f"{base} #{n}"
            taken.add(name)
            slots.append(name)
            if actuators is not None:
                actuators.append(ActuatorRecord(name=name, joint=act["joint"], gains=gains))
            cr, on = _floats(act.get("ctrlrange")), act.get("ctrllimited", "auto")
            if poses is not None and len(cr) == 2 and cr != [0.0, 0.0]:
                if on == "true" or (on == "auto" and autolimits and cr[0] < cr[1]):
                    poses.target_ranges[name] = (cr[0], cr[1])
        if poses is not None:
            _read_poses(root, classes, slots, degrees, autolimits, poses)
    if springs is not None:
        springs.update({n: JointSpring(**v.spring) for n, v in joint_values.items() if v.spring})
    if dynamics is not None:
        for n, v in joint_values.items():
            got = JointDynamics(
                effort=v.effort or None,
                damping=v.extras.get("damping"),
                armature=v.extras.get("armature"),
                friction_loss=v.extras.get("friction"),
                gear=v.gear,
                ctrl_range=v.ctrl_range,
            )
            if got.model_dump(exclude_none=True):
                dynamics[n] = got
    links: dict[str, Link] = {}
    joints: list[Joint] = []

    def walk(el: ET.Element, parent: str, childclass: str | None) -> None:
        for body in el.findall("body"):
            name = body.get("name", "")
            read = bodies[name]
            link = Link(name=name)
            if read.mass:
                inertia = None
                if read.moments:  # the body-frame tensor, turned by the inertial's own rotation
                    el = body.find("inertial")
                    d, f = _floats(el.get("diaginertia")), _floats(el.get("fullinertia"))
                    t = np.diag(d) if d else np.array(f)[[[0, 3, 4], [3, 1, 5], [4, 5, 2]]]
                    r = rot(el)
                    t = t if r is None else r @ t @ r.T
                    inertia = _principal(t[0, 0], t[0, 1], t[0, 2], t[1, 1], t[1, 2], t[2, 2])
                link = Link(
                    name=name,
                    mass=Quantity(value=read.mass, unit="kg"),
                    com=read.com,
                    frame=name,
                    inertia=inertia or None,
                )
            links[name] = link
            cc = body.get("childclass", childclass)
            xyz = tuple(_floats(body.get("pos")) or (0.0, 0.0, 0.0))
            origin = JointOrigin(xyz=xyz, rpy=_rpy(rot(body)))
            made, free = [], body.find("freejoint") is not None
            for raw_joint in body.findall("joint"):
                joint = _resolve(classes, raw_joint, cc)
                kind = joint.get("type", "hinge")
                free = free or kind == "free"
                if kind == "free":
                    continue  # a floating base: one floating joint to the world, below
                lim = joint_values[joint.get("name", "")]
                limits = None
                if lim.lower is not None and kind != "ball":
                    limits = JointLimits(lower=lim.lower, upper=lim.upper)
                axis = None
                if kind != "ball":
                    axis = tuple(_floats(joint.get("axis")) or (0.0, 0.0, 1.0))
                made.append(
                    Joint(
                        name=joint.get("name", ""),
                        type="continuous" if kind == "hinge" and not limits else _TYPES[kind],
                        parent=parent,
                        child=name,
                        origin=origin if not made else JointOrigin(),
                        axis=axis,
                        limits=limits,
                    )
                )
            if not made:  # welded to its parent, or a free body floating on the world
                jtype = "floating" if free else "fixed"
                made.append(
                    Joint(
                        name=f"{name}_{jtype}", type=jtype, parent=parent, child=name, origin=origin
                    )
                )
            if parent == "world":  # every top-level body hangs off one world link: one tree
                links.setdefault("world", Link(name="world"))
            joints.extend(made)
            walk(body, name, cc)

    walk(world, "world", None)
    if warnings is not None:
        every = list(root.iter("body"))
        has = {
            "tendons": root.find("tendon") is not None,
            "rotations as axisangle, xyaxes or zaxis": any(
                e.get(a)
                for e in root.iter()
                if e.tag in ("body", "inertial", "frame")
                for a in _UNREAD
            ),
            "masses MuJoCo computes from geoms": any(not bodies[b.get("name")].mass for b in every),
            "mesh files": root.find("asset/mesh") is not None,
        }
        # a saved pose is read for qpos and ctrl only; name the rest when a pose sets one
        for attr, said in _POSE_UNREAD:
            if any(k.get(attr) for k in root.findall("keyframe/key")):
                has[said] = True
        if skipped := [k for k, v in has.items() if v]:
            warnings.append(f"MJCF file: not compared: {', '.join(skipped)}.")
    rows = list(links.values())
    return ModelRecord(
        source=str(path),
        source_sha256=hashlib.sha256(raw).hexdigest(),
        structure_hash=_model_structure_hash(rows, joints),
        links=rows,
        joints=joints,
        zero_mass_links=sorted(k.name for k in rows if k.mass is None),
        provenance=Provenance(witness="w2", source=str(path), locked_at=dt.date.today()),
    )


def looped_joints(path: Path) -> list[str]:
    """Joints a body-tree walk would score wrongly because an `<equality>` constraint (connect,
    weld, joint) closes a loop or couples them: every joint of each top-level piece the constraint
    touches, all pieces when it names something else (a site, a tendon). Empty when none."""
    root = _read_root(path)
    _splice_includes(root, path.resolve().parent)
    if (eq := root.find("equality")) is None or not len(eq):
        return []
    model = parse_mjcf(path)
    up = {j.child: j for j in model.joints}
    owner = {j.name: j.child for j in model.joints}

    def piece(link: str) -> str:
        while link in up and up[link].parent != "world":
            link = up[link].parent
        return link

    hit: set[str] = set()
    for c in eq:
        named = [c.get(a) for a in ("body1", "body2")]
        named += [owner.get(c.get(a) or "") for a in ("joint1", "joint2") if c.get(a)]
        named = [n for n in named if n]
        if not named or any(n not in up for n in named):
            return [j.name for j in model.joints if j.type != "fixed"]
        hit |= {piece(n) for n in named}
    return [j.name for j in model.joints if j.type != "fixed" and piece(j.child) in hit]


def is_mjcf(path: Path) -> bool:
    """A `.xml`/`.mjcf` file whose root is `<mujoco>`; a `.xml` URDF stays on the URDF path."""
    try:
        return path.suffix.lower() in (".xml", ".mjcf") and bool(_read_root(path) is not None)
    except (OSError, ET.ParseError, ValueError):
        return False


def read_mjcf_topology(path: Path) -> UrdfTopology:
    """MJCF twin of `sdf.read_sdf_topology`, for `checks.check_urdf_drift`."""
    model = parse_mjcf(path)
    return UrdfTopology(
        link_names=frozenset(k.name for k in model.links),
        joints=tuple(model.joints),
        topology_hash=model.structure_hash,
        record_hash=model.structure_hash,
    )


def urdf_view(path: Path) -> ET.Element:
    """The MJCF as a URDF-shaped `<robot>`, for the checks that read URDF XML.

    Inertial only where the MJCF declares a mass. Axes are written unit length (MuJoCo
    normalises them) and a missing velocity limit is -1, unlimited, as the SDF view does.
    A body's second joint gets its own child name so it never reads as a kinematic loop.
    """
    shaped: set[str] = set()  # mass summed from shapes: no <inertial> there, as before 0.5.5
    model = parse_mjcf(path, shape_mass=shaped)
    robot = ET.Element("robot", name=path.stem)
    for k in model.links:
        link = ET.SubElement(robot, "link", name=k.name)
        if k.mass and k.name not in shaped:
            inertial = ET.SubElement(link, "inertial")
            ET.SubElement(inertial, "mass", value=str(k.mass.base()))
            ET.SubElement(inertial, "origin", xyz=" ".join(map(str, k.com or (0, 0, 0))))
            if k.inertia:
                xx, yy, zz = k.inertia.moments_kgm2
                tensor = dict(ixx=xx, iyy=yy, izz=zz, ixy=0, ixz=0, iyz=0)
                ET.SubElement(inertial, "inertia", {a: str(b) for a, b in tensor.items()})
    seen: set[str] = set()
    for j in model.joints:
        out = ET.SubElement(robot, "joint", name=j.name, type=j.type)
        ET.SubElement(out, "parent", link=j.parent)
        ET.SubElement(out, "child", link=f"{j.child}/{j.name}" if j.child in seen else j.child)
        seen.add(j.child)
        if j.axis:
            norm = sum(v * v for v in j.axis) ** 0.5 or 1.0
            ET.SubElement(out, "axis", xyz=" ".join(str(v / norm) for v in j.axis))
        lim = {
            k: str(v)
            for k, v in (j.limits or JointLimits()).model_dump().items()
            if k in ("lower", "upper") and v is not None
        }
        ET.SubElement(out, "limit", lim, velocity="-1")
    return robot
