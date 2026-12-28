"""The shared contract-only start operation; desktop callers never generate HTML."""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ruamel.yaml.error import YAMLError

from lockwire.edit import (
    EditRefusal,
    format_moved_line,
    refuse_read_only,
    _contract_lock,
    _dump,
    _leave_groups,
    _load_doc_bytes_guarded,
    _load_doc_guarded,
    _write_add,
    contract_revision,
    link_new,
    relative_source,
)
from lockwire.scene import SceneRefusal
from lockwire.scene_urdf import _resolve_mesh_path, mesh_root, sibling_hint, sibling_package
from lockwire.schema import (
    ArtifactRef,
    Contract,
    ActuatorRecord,
    JointDynamics,
    JointSpring,
    ModelRecord,
    RobotInfo,
    SUPPORTED_SCHEMA_VERSIONS,
    _declared_version,
    load_contract,
    save_contract,
    seal_text,
)
from lockwire.mjcf import PoseReading, parse_mjcf
from lockwire.sdf import parse_sdf
from lockwire.webots import parse_webots
from lockwire.urdf import _refuse_doctype_entity, parse_urdf, read_model_bytes


def _find_meshes(
    root: ET.Element, source: Path, target: Path
) -> tuple[list[ArtifactRef], str, dict[str, int | str] | None, bool]:
    """The model's mesh files as sha256-pinned refs inside the robot's package folder, or (the
    last item True) beside it in sibling packages of the same workspace, paths then relative to
    the workspace folder.

    All-or-nothing: the scene loader refuses a mesh it cannot verify, so a partial list
    would break the whole scene. Anything missing or outside the package comes back as a note.
    """
    uris = sorted({u for m in root.iter("mesh") if (u := m.get("filename") or m.findtext("uri"))})
    folder, found, problems, sibling = mesh_root(source, target.parent), {}, [], False
    for uri in uris:
        pkg = uri.removeprefix("package://").partition("/")[0]
        home = sibling_package(source, pkg) if uri.startswith("package://") else None
        try:
            if home is not None:  # beside this package; must stay inside that one folder
                path = (home / uri.partition("://")[2].partition("/")[2]).resolve()
                if not (path.is_file() and path.is_relative_to(home)):
                    raise ValueError(uri)
            else:
                path = _resolve_mesh_path(
                    uri, source.parent, source, (source.parent, folder, *source.parents[1:3])
                ).resolve()
                path.relative_to(folder)
            found[path], sibling = uri, sibling or home is not None
        except (SceneRefusal, ValueError):
            problems.append(uri)
    base = folder.parent if sibling else folder
    found = {p.relative_to(base).as_posix(): p for p in found}
    if problems:
        gap = {"missing": len(problems), "total": len(uris), "example": problems[0]}
        return (
            [],
            (
                f"{len(problems)} of {len(uris)} mesh files not found inside the robot's package folder "
                f"(e.g. {problems[0]}); the 3D model is not recorded."
                + sibling_hint(source, problems)
            ),
            gap,
            False,
        )
    refs = [
        ArtifactRef(path=rel, sha256=hashlib.sha256(p.read_bytes()).hexdigest())
        for rel, p in sorted(found.items())
    ]
    return refs, "", None, sibling


# Facts a person declares on a model's links and joints; no model file holds them.
_LINK_FACTS = ("payload", "mass_kind", "mass_override", "mass_tolerance", "material")
_LIMIT_FACTS = ("acceleration", *(f"{x}_enforced_by" for x in ("lower", "upper", "effort", "velocity")))


# `declare`'s record of who declared a fact: "<date>: <field> declared, witness ..., source ..."
_STAMP = re.compile(r"#?\s*(\d{4}-\d\d-\d\d: (\w+) declared.*)")


def _comment_tokens(node: Any) -> Iterator[Any]:
    """Every ruamel comment token held anywhere inside `node`."""
    ca = getattr(node, "ca", None)
    stack = [ca.comment, ca.end, *ca.items.values()] if ca is not None else []
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            stack += item
        elif hasattr(item, "value"):
            yield item
    for child in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from _comment_tokens(child)


def _stamps(link: Any, fields: tuple[str, ...] = _LINK_FACTS) -> dict[str, list[str]]:
    """The stamp comments `declare` wrote for a link's facts, by field (ruamel files a comment
    under whichever node comes before it, so the whole link is searched)."""
    found: dict[str, list[str]] = {}
    for token in _comment_tokens(link):
        for line in token.value.splitlines():
            if (m := _STAMP.match(line.strip())) and m[2] in fields and m[1] not in found.get(m[2], []):
                found.setdefault(m[2], []).append(m[1])
    return found


def _dangling(doc: Any, old: Any, links: dict, joints: dict) -> list[str]:
    """Entries `check` does not cross-check that name a link or joint now gone: kept, one line each."""

    def gone(word: str, names: list[Any], have: dict) -> list[str]:
        return list(dict.fromkeys(f"{word} {n}" for n in names if n not in have))

    kept = [("controller", c.get("joint"), gone("joint", [c.get("joint")], joints)) for c in doc.get("controllers") or []]
    kept += [
        ("gearbox", g.get("id"), gone("joint", [g.get("input_joint"), g.get("output_joint")], joints))
        for g in doc.get("gearboxes") or []
    ]
    kept += [("contact", c.get("link"), gone("link", [c.get("link")], links)) for c in doc.get("contacts") or []]
    kept += [
        (f"collision pair {p.get('link1')}-{p.get('link2')}", "", gone("link", [p.get("link1"), p.get("link2")], links))
        for p in doc.get("collision_pairs") or []
    ]
    kept += [("pattern", p.get("id"), gone("link", [p.get("of")], links)) for p in doc.get("patterns") or []]
    kept += [("printed part", name, gone("link", [name], links)) for name in doc.get("printed") or {}]
    servo = doc.get("servo")
    for pattern in servo if isinstance(servo, dict) else ():
        if not any(fnmatch.fnmatchcase(j, pattern) for j in joints):
            matched = [j.get("name") for j in old.get("joints") or [] if fnmatch.fnmatchcase(str(j.get("name")), pattern)]
            kept.append(("servo pattern", pattern, [f"joint {n}" for n in matched]))
    return [
        f"kept {' '.join(filter(None, (kind, str(ident or ''))))}, but {' and '.join(missing)} "
        f"{'is' if len(missing) == 1 else 'are'} no longer in the model"
        for kind, ident, missing in kept
        if missing
    ]


def _fact_words(keys: list[str]) -> str:
    return ", ".join(
        f"{k.removesuffix('_enforced_by')} enforcement" if k.endswith("_enforced_by") else k.replace("_", " ")
        for k in keys
    )


def _val(value: Any, unit: str = "") -> str:
    return f"{value} {unit}".strip() if value is not None else "no value"


def _replaced(path: str, declared: Any, file: Any, unit: str = "") -> str:
    return (
        f"{path}: you declared {_val(declared, unit)}, the model file says {_val(file, unit)}; "
        "the file's value was taken"
    )


def _tail(node: Any) -> tuple[Any, Any]:
    """The innermost last (container, key) of a block, where ruamel keeps a comment written below it."""
    while True:
        key = next(reversed(node)) if isinstance(node, dict) else len(node) - 1
        if not (isinstance(node[key], (dict, list)) and node[key]):
            return node, key
        node = node[key]


def _move_trailing_comment(old: Any, new: Any) -> None:
    """A comment just above the section after `model:` is stored inside the old model block."""
    if not (isinstance(old, dict) and old and new):
        return
    container, key = _tail(old)
    item = getattr(container, "ca", None) and container.ca.items.get(key)
    token = item and item[2 if isinstance(container, dict) else 0]
    if token:
        container, key = _tail(new)
        container.ca.items[key] = [None, None, token, None] if isinstance(container, dict) else [token, None]


def _merge_update(doc: Any, contract: Contract) -> list[str]:
    """Put the freshly read model into the old lock's document and keep what was declared.

    Every other top-level section stays as written, comments too. Returns one plain line per
    thing it could not keep or had to remove so the lock still loads; the caller shows them."""
    data = contract.to_file_data(mode="json", exclude_none=True)["model"]
    new = _load_doc_bytes_guarded(_dump({"model": data}).encode())[1]["model"]
    old = doc.get("model") or {}
    lines: list[str] = []
    name = (doc.get("robot") or {}).get("name")
    if name != contract.robot.name:
        lines.append(
            f"kept the robot name {name!r} from the lock; the model file names it {contract.robot.name!r}"
        )
    links = {x["name"]: x for x in new.get("links") or []}
    for link in old.get("links") or []:
        facts, target = [k for k in _LINK_FACTS if k in link], links.get(link.get("name"))
        if target is None:
            if facts:
                lines.append(
                    f"link {link['name']} is no longer in the model; its declared {_fact_words(facts)} went with it"
                )
            continue
        stamps = _stamps(link, (*_LINK_FACTS, "mass"))
        was_mass, now_mass = (link.get("mass") or {}).get("value"), (target.get("mass") or {}).get("value")
        if "mass" in stamps and was_mass != now_mass:  # declared, and the file says something else
            lines.append(_replaced(f"model/links/{link['name']}/mass", was_mass, now_mass, "kg"))
        # a kind and a band describe one mass: a different mass in the file leaves them behind
        gone = [k for k in ("mass_kind", "mass_tolerance") if k in facts and was_mass != now_mass]
        if gone:
            lines.append(
                f"dropped the {' and '.join(_fact_words([k]) for k in gone)} on link {link['name']}: "
                f"{'it describes' if len(gone) == 1 else 'they describe'} the old mass ({_val(was_mass, 'kg')}), "
                f"and the model file now says {_val(now_mass, 'kg')}"
            )
        for key in facts:
            if key in gone:
                continue
            if key == "mass_tolerance" and "mass" not in target:
                lines.append(
                    f"dropped the mass tolerance on link {link['name']}: the model file no longer gives it a mass"
                )
                continue
            target[key] = link[key]
            for stamp in stamps.get(key, ()):  # who declared it, as `declare` wrote it
                target.yaml_set_comment_before_after_key(key, before=stamp, indent=2)
    joints, carried = {x["name"]: x for x in new.get("joints") or []}, set()
    # a declared limit has a record in the model's provenance that names the field, not the joint
    was_prov = old.get("provenance") or {}
    said = {m[2] for n in str(was_prov.get("note") or "").splitlines() if (m := _STAMP.match(n))}
    said |= {s.split(" from ")[0] for s in str(was_prov.get("source") or "").split("; ") if " from " in s}
    swapped: dict[str, list[tuple[str, Any, Any]]] = {}
    dropped: list[str] = []
    for joint in old.get("joints") or []:
        held = joint.get("limits") or {}
        facts, target = [k for k in _LIMIT_FACTS if k in held], joints.get(joint.get("name"))
        if target is not None:
            now = target.get("limits") or {}
            for field in ("lower", "upper", "effort", "velocity"):
                if field in said and held.get(field) != now.get(field):
                    swapped.setdefault(field, []).append((joint["name"], held.get(field), now.get(field)))
        if target is None:
            dropped.append(joint["name"])
        if facts and target is None:
            lines.append(
                f"joint {joint['name']} is no longer in the model; its declared {_fact_words(facts)} went with it"
            )
            continue
        limits = target.get("limits") if facts else None
        for key in facts:
            limit = key.removesuffix("_enforced_by")
            if limits is not None and (key == "acceleration" or limit in limits):
                limits[key] = held[key]
                carried.add(key)
                continue
            what = "the acceleration limit" if key == "acceleration" else f"what enforces the {limit} limit"
            lines.append(f"dropped {what} on joint {joint['name']}: the model file no longer gives that limit")
    for field, rows in swapped.items():  # the record names the field, not the joint: never say which was declared
        moved = ", ".join(f"{n} {_val(was)} to {_val(now)}" for n, was, now in rows)
        lines.append(
            f"a joint's {field} limit was declared in this lock, and the lock does not record on which joint; "
            f"the model file's values were taken: {moved}"
        )
    for field in ("lower", "upper", "effort", "velocity"):  # same hedge: the record names the field, not the joint
        if field in said and dropped:
            lines.append(
                f"a joint's {field} limit was declared in this lock, and the lock does not record on which joint; "
                f"{', '.join(dropped)} {'is' if len(dropped) == 1 else 'are'} no longer in the model file, "
                f"so if it was declared on {'that joint' if len(dropped) == 1 else 'one of them'} it went with the joint"
            )
    # a joint fact's record lives in the model's provenance: carry its source and note lines
    prov, was = new.get("provenance"), old.get("provenance") or {}
    if carried and prov is not None:
        said = [s for s in str(was.get("source") or "").split("; ") if s.split(" from ")[0] in carried]
        told = [n for n in str(was.get("note") or "").splitlines() if _STAMP.match(n) and _STAMP.match(n)[2] in carried]
        if said:
            prov["source"] = "; ".join([str(prov.get("source") or ""), *said])
        if told:
            prov["note"] = "\n".join([*([prov["note"]] if prov.get("note") else []), *told])
    if new.get("joints"):  # an enforcement is part of the structure hash: derive it as the loader will
        try:
            new["structure_hash"] = ModelRecord.model_validate(new).structure_hash
        except ValueError:
            pass  # the final load refuses the update and says why
    _move_trailing_comment(old, new)
    if old.get("other_files"):  # the robot's other files are declared, not read from the model
        new["other_files"] = old["other_files"]
    doc["model"] = new
    lines += _dangling(doc, old, links, joints)
    # What would make the lock unloadable goes, each with its line.
    parts = set(links) | {d.get("id") for d in doc.get("devices") or [] if isinstance(d, dict)}
    for member in sorted({m for g in doc.get("groups") or [] for m in g.get("members") or () if m not in parts}):
        lines += _leave_groups(doc, member)
    cases = doc.get("actuator_cases") or []
    for case in list(cases):
        joint = joints.get(case.get("joint"))
        if joint is None or joint.get("type") not in ("revolute", "continuous"):
            cases.remove(case)
            why = "no longer in the model" if joint is None else "no longer rotary"
            lines.append(f"removed actuator case {case.get('id')}: joint {case.get('joint')} is {why}")
    bound = (doc.get("structural") or {}).get("model") or {}
    if doc.get("structural") and (bound.get("source_sha256"), bound.get("structure_hash")) != (
        new.get("source_sha256"),
        new.get("structure_hash"),
    ):
        del doc["structural"]
        lines.append(
            "removed the structural inputs: they belong to the old model; run them again for this one"
        )
    return lines


def start_contract(
    urdf: Path | str,
    *,
    out: Path | str | None = None,
    overwrite: bool = False,
    expected_revision: str | None = None,
    xacro_args: dict[str, str] | None = None,
    warnings: list[str] | None = None,
    fresh: bool = False,
) -> dict[str, Any]:
    """Create once, or replace only the exact bytes the caller observed.

    Replacing updates the lock from the model and keeps what was declared; ``fresh`` writes the
    model alone instead. ``warnings`` collects the model oddities a check reports (they are in
    the note too)."""
    source = Path(urdf).resolve()
    target = Path(out).resolve() if out is not None else source.parent / "lockwire.yaml"
    if source == target:
        raise ValueError("model and lockfile paths must differ")
    with _contract_lock(target):
        exists = target.exists()
        if exists and not overwrite:
            return {"path": str(target), "revision": contract_revision(target), "written": False}
        if overwrite and (
            not exists
            or expected_revision is None
            or expected_revision != contract_revision(target)
        ):
            raise ValueError("lockfile changed since it was opened; reload before overwriting")
        if overwrite:
            refuse_read_only(target)  # an update and --fresh both swap the file in
        notes: list[str] = []
        warned = warnings if warnings is not None else []
        update: list[str] = []  # the lines an update says, beside the model's own notes
        springs: dict[str, JointSpring] = {}
        dynamics: dict[str, JointDynamics] = {}  # a MuJoCo file's per-joint values, filled by parse_mjcf
        actuators: list[ActuatorRecord] = []  # a MuJoCo file's actuators, filled by parse_mjcf
        saved = PoseReading()  # a MuJoCo file's saved poses, filled by parse_mjcf
        merge = exists and not fresh
        if merge:  # an update: the old lock is the document the new model goes into
            fresh_hint = "pass --force --fresh to start over from the model"
            try:
                old_text, doc, style = _load_doc_guarded(target)
            except (ValueError, YAMLError):
                doc = None
            if not isinstance(doc, dict):
                raise ValueError(f"{target.name} is not a lockfile Lockwire can read; {fresh_hint}, or move it aside")
            was = doc.get("model") or {}
            if was.get("source") == "lockfile":
                raise ValueError(
                    "this lock's robot was designed in Lockwire, not read from a model file; "
                    f"pass --force --fresh to replace it with {urdf}"
                )
            recorded = {str(k): str(v) for k, v in (was.get("xacro_args") or {}).items()}
            if xacro_args:  # given arguments replace the recorded set
                update += [
                    f"the lock recorded {k}={v}; it was not given this time, so the model file's default is used"
                    for k, v in recorded.items()
                    if k not in xacro_args
                ]
            else:
                xacro_args = recorded or None
        try:
            webots = source.suffix.lower() in (".wbt", ".proto")  # not XML: own reader
            if not webots:
                raw = read_model_bytes(source, xacro_args)
                _refuse_doctype_entity(raw, source)
                xml = ET.fromstring(raw)
            model = (
                parse_webots(source)
                if webots
                else parse_sdf(source, warned)
                if xml.tag == "sdf"
                else parse_mjcf(source, warned, dynamics, actuators=actuators, poses=saved, springs=springs)
                if xml.tag == "mujoco"
                else parse_urdf(source, xacro_args, notes, warned)
            )
        except ValueError as error:  # name the model as the caller typed it, not resolved
            message = error.args[0] if len(error.args) == 1 else None
            if isinstance(message, str) and str(error) == message:  # a plain one-line message
                error.args = (message.replace(str(source), str(urdf)),)
            raise
        notes += warned
        spelling = relative_source(target, source)
        meshes, note, gap, sibling = (
            ([], "", None, False) if webots else _find_meshes(xml, source, target)
        )
        note = "\n".join([*notes, note] if note else notes)
        model = model.model_copy(
            update={
                "external_assets": meshes,
                **({"asset_root": "workspace"} if sibling else {}),
                "xacro_args": xacro_args or None,
                **({"joint_dynamics": dynamics, "joint_springs": springs, "actuators": actuators, "poses": saved.poses} if not webots and xml.tag == "mujoco" else {}),
                "source": spelling,
                "provenance": model.provenance.model_copy(update={"source": spelling}),
            }
        )
        contract = Contract(
            robot=RobotInfo(name=model.links[0].name if webots else xml.get("name") or source.stem),
            model=model,
        )
        if merge:
            if was.get("source") and was.get("source") != spelling:
                update.append(f"the lock was made from {was.get('source')}; it now reads {spelling}")
            lines = update + _merge_update(doc, contract)
            # Refuse even a non-cooperating writer that changed bytes during parsing.
            if contract_revision(target) != expected_revision:
                raise ValueError("lockfile changed since it was opened; reload before overwriting")
            # validated, written once and journaled, so one Undo puts the old lock back
            try:
                written = _write_add(target, doc, style, old_text, spelling, "from", lines, False, "update")
            except EditRefusal as error:
                raise EditRefusal(f"{error}; {fresh_hint}") from error
            note = "\n".join([note, *written.lines] if note else written.lines)
        else:  # a new lock, or --fresh: the model alone, nothing kept
            was_version = None
            if exists:  # --fresh over a lock: say once, after the write, if that moves it up
                try:
                    was_version = _declared_version(_load_doc_bytes_guarded(target.read_bytes(), name=target.name)[1])
                except Exception:  # noqa: BLE001 - an unreadable lock is replaced as before, no notice
                    was_version = None
            fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
            os.close(fd)
            try:
                save_contract(contract, Path(temporary))
                load_contract(Path(temporary))  # an unloadable lock never replaces the old one
                # Refuse even a non-cooperating writer that changed bytes during parsing.
                if exists and contract_revision(target) != expected_revision:
                    raise ValueError("lockfile changed since it was opened; reload before overwriting")
                if exists:
                    shutil.copymode(target, temporary)
                    os.replace(temporary, target)
                    if was_version in SUPPORTED_SCHEMA_VERSIONS and (moved := format_moved_line(was_version)):
                        note = "\n".join([note, moved] if note else [moved])
                else:
                    _plain_mode(Path(temporary))
                    # Installing a new file must never replace a writer racing this start.
                    try:
                        link_new(temporary, target)
                    except FileExistsError as exc:
                        raise ValueError(
                            "lockfile appeared during start; open it before overwriting"
                        ) from exc
            finally:
                Path(temporary).unlink(missing_ok=True)
        done: dict[str, Any] = {
            "path": str(target),
            "revision": contract_revision(target),
            "written": True,
        }
        if gap:
            done["mesh_gap"] = gap
        return {**done, "note": note} if note else done


MODEL_SUFFIXES = (".urdf", ".xacro", ".sdf", ".xml", ".mjcf", ".wbt", ".proto")


def mass_quantity(mass: str, tolerance_pct: float = 5.0):
    """`--mass` and `--tolerance-pct` checked, before anything is written; ValueError in one line."""
    from lockwire.edit import EditRefusal, parse_value
    from pydantic import ValidationError

    from lockwire.schema import Quantity

    try:
        nominal = Quantity.model_validate(parse_value(mass, field_name="nominal"))
    except (ValidationError, EditRefusal) as error:
        raise ValueError(f"--mass must look like '20.6 kg', not {mass!r}") from error
    if nominal.dimension() != "mass" or nominal.value <= 0:
        raise ValueError(f"--mass must be a positive mass like '20.6 kg', not {mass!r}")
    if tolerance_pct < 0:
        raise ValueError("--tolerance-pct must be 0 or more")
    return nominal


def _login_witness() -> str:
    """This computer's user name as the witness `start` signs with when none is given.

    A refused one (an assistant's or a model's name, "you", blank) is refused here with a
    sentence that says the name came from the computer, not from a flag the person typed.
    """
    import getpass

    from lockwire.edit import EditRefusal, _is_writable_witness_name, shown_name

    name = getpass.getuser()
    if not _is_writable_witness_name(name):
        raise EditRefusal(
            f"this computer's user name is {shown_name(name)}, which is not a person's name; "
            "pass --witness with your own name"
        )
    return name


def add_mass_check(
    lock: Path,
    mass: str,
    *,
    source: str | None = None,
    tolerance_pct: float = 5.0,
    witness: str | None = None,
    anonymous: bool = False,
) -> str | None:
    """The datasheet mass as the `mass_total` budget; the limit is derived, not asked for.

    An updated lock that already has the budget gets it set to `mass`; the line saying so is
    returned. `anonymous` (the MCP path): no witness at all, never the config default or the
    login name.
    """
    from lockwire.edit import Change, add_entry, apply_changes, resolve_witness

    nominal = mass_quantity(mass, tolerance_pct)
    fields = {
        "id": "bud.mass",
        "budget_kind": "mass_total",
        "sources": "links",
        "nominal": mass,
        "tolerance_pct": tolerance_pct,
        "limit": f"{nominal.base() * (1 + tolerance_pct / 100):.6g} kg",
        "owner": "you",
    }
    # the repo refuses the bare word "you" as a witness: use the machine's name for the user
    if anonymous:
        witness = None
    else:
        witness = witness or resolve_witness(None) or _login_witness()
    source = source or "typed on the command line"
    if any(b.id == "bud.mass" for b in load_contract(lock).budgets):
        keys = ("nominal", "tolerance_pct", "limit")
        apply_changes(lock, [Change(f"budgets/bud.mass/{k}", str(fields[k]), source, witness) for k in keys])
        return f"set the mass budget to {mass}"
    add_entry(lock, "budget", fields, source=source, witness=witness)
    return None


def set_other_files(lock: Path, names: list[str]) -> None:
    """Write the lock's list of the robot's other model files (empty: no list). One write through
    the lock writer, so its validation, read-only refusal and undo journal all apply."""
    from lockwire.edit import _load_doc_guarded, _write_add

    with _contract_lock(lock):
        old_text, doc, style = _load_doc_guarded(lock)
        if names:
            doc["model"]["other_files"] = list(names)
        else:
            doc["model"].pop("other_files", None)
        _write_add(lock, doc, style, old_text, lock.name, "copies", [], False, "update")


def add_payload(lock: Path, link: str, payload: str, out) -> None:
    """`declare model/links/<link>/payload` on a model's lock; an unknown link: one line, exit 2."""
    import typer

    from lockwire.edit import Change, apply_changes, resolve_witness
    from lockwire.schema import load_contract

    links = [x.name for x in load_contract(lock).model.links]
    if link not in links:
        out.print(f"no link named {link}; the links are: {', '.join(links)}", markup=False)
        raise typer.Exit(2)
    witness = resolve_witness(None) or _login_witness()
    source = "typed on the command line"
    apply_changes(lock, [Change(f"model/links/{link}/payload", payload, source, witness)])


def model_lock(model: Path, folder: Path, *, mass: str | None = None, **options) -> Path:
    """A lock of `model` inside `folder` (a temp dir unless the caller wants it kept)."""
    lock = folder / "lockwire.yaml"
    start_contract(
        model,
        out=lock,
        xacro_args=options.pop("xacro_args", None),
        warnings=options.pop("warnings", None),
    )
    if mass:
        add_mass_check(lock, mass, **options)
    return lock


def robot_by_name(name: str) -> Path:
    """The URDF `robot_descriptions` holds for `go2` / `go2_description` (xacro expanded by it).

    Raises LookupError with the line to print: extra missing, MJCF only, or unknown name
    (with up to three close matches). Importing a description module git-clones it once
    into ~/.cache/robot_descriptions; its "Cloning ..." goes to stderr so `--json -` stays clean.
    """
    import contextlib
    import difflib
    import importlib
    import sys

    if not sys.stderr.isatty():  # clone progress bars: ~20 KB of noise in a pipe
        os.environ.setdefault("TQDM_DISABLE", "1")
    try:
        from robot_descriptions import DESCRIPTIONS
        from robot_descriptions._xacro import get_urdf_path  # expands xacro without ROS
        from tqdm import tqdm  # robot_descriptions' clone progress bar
    except ImportError:
        raise LookupError(
            f"no file named {name}; to fetch a robot by name, install the robots extra: "
            f"pip install 'lockwire[robots]', then run lockwire start {name}"
        ) from None
    key = name.lower().replace("-", "_").removesuffix("_description")
    found = DESCRIPTIONS.get(f"{key}_description")
    if found is None or not found.has_urdf:
        if found is not None or f"{key}_mj_description" in DESCRIPTIONS:
            raise LookupError(f"only an MJCF exists for {name}; try 'lockwire check-sim' on it")
        names = sorted({k.removesuffix("_description").removesuffix("_mj") for k in DESCRIPTIONS})
        close = difflib.get_close_matches(key, names, n=3)
        hint = f"; did you mean {', '.join(close)}?" if close else "."
        raise LookupError(
            f"no file or robot named {name}{hint} Robot names are robot_descriptions ids "
            "with a URDF (for example ur5e, go2, panda); 'lockwire catalog robots' lists "
            "datasheets, not models"
        )
    print(f"fetching {name} from robot_descriptions (first time only)…", file=sys.stderr)
    tqdm.monitor_interval = 0  # its monitor daemon thread segfaulted CPython 3.12 at exit
    try:
        with contextlib.redirect_stdout(sys.stderr):
            module = importlib.import_module(f"robot_descriptions.{key}_description")
            return Path(get_urdf_path(module))
    except Exception as error:  # git, network and xacro failures surface as many types
        raise LookupError(f"could not fetch {name}: {error}") from error


def _cached_mesh(uri: str, model: Path) -> Path | None:
    """The file a fetched model's mesh reference points at, or None when it names no local file."""
    try:
        if uri.startswith("file://"):
            path = Path(uri.removeprefix("file://"))
        elif Path(uri).is_absolute():
            path = Path(uri)
        else:
            path = _resolve_mesh_path(uri, model.parent, model, (model.parent, *model.parents[:3]))
    except SceneRefusal:
        return None
    return path.resolve() if path.is_file() else None


def copy_beside(model: Path, folder: Path, name: str, created: list[Path] | None = None) -> Path:
    """The fetched URDF copied into the user's folder as `<name>.urdf`, so the lockfile
    points at a file they own and edit, not the cache. Its mesh files are copied under
    `meshes/` (keeping their path below the common cache folder, so two robots do not clash)
    and referenced by relative path: no home folder or user name reaches the lockfile.
    Refuses to replace different bytes. Files this call newly made are appended to `created`
    (and removed again if the call itself fails), so a caller whose later step fails can
    take them away: a failed start leaves no stray model copy."""
    copy, text = folder / f"{name}.urdf", model.read_text(encoding="utf-8")
    attr = re.compile(r"""(filename\s*=\s*)(["'])(.*?)\2""")
    files = {u: p for u in {m[3] for m in attr.finditer(text)} if (p := _cached_mesh(u, model))}
    base = Path(os.path.commonpath([model.resolve().parent, *files.values()]))
    rel = {u: (Path("meshes") / p.relative_to(base)).as_posix() for u, p in files.items()}
    data = attr.sub(lambda m: m[1] + m[2] + rel.get(m[3], m[3]) + m[2], text).encode()
    for target, body in [(copy, lambda: data), *((folder / rel[u], files[u].read_bytes) for u in files)]:
        if target.exists() and target.read_bytes() != body():
            raise ValueError(
                f"{target} exists and differs from the fetched {name}; move it or pass a path"
            )

    def place(content: bytes, target: Path) -> None:
        """Written under a temporary name beside the target, then renamed: never half a file."""
        new_dirs = [d for d in reversed(target.parents) if folder in d.parents and not d.exists()]
        target.parent.mkdir(parents=True, exist_ok=True)
        made.extend(new_dirs)  # folders this call made go back too, after the files in them
        fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(content)
            _plain_mode(Path(temporary))
            fresh = not target.exists()
            os.replace(temporary, target)
            if fresh:
                made.append(target)
        finally:
            Path(temporary).unlink(missing_ok=True)

    made: list[Path] = created if created is not None else []
    mark = len(made)
    try:
        for u, path in files.items():
            place(path.read_bytes(), folder / rel[u])
        place(data, copy)
    except BaseException:
        remove_copies(made[mark:])
        raise
    return copy


def remove_copies(paths: list[Path]) -> None:
    """Take away files and folders `copy_beside` newly made (a failed start must not leave them).
    Best effort: a cleanup that fails (a permission error) never replaces the error being reported."""
    for path in reversed(paths):  # a folder was noted before the files in it
        with contextlib.suppress(OSError):  # a folder that now holds something of the person's stays
            path.rmdir() if path.is_dir() else path.unlink(missing_ok=True)


def rerun_command(findings, command: str) -> None:
    """Point a datasheet-mass mismatch at the command that re-checks it."""
    for finding in findings:
        if finding.severity == "violation" and finding.quantity.endswith("/nominal"):
            finding.next_command = finding.next_command or command


def accept_hint(findings, contract: Path) -> None:
    """A datasheet gap in a real lockfile can be accepted on record: name that command."""
    from lockwire.cli_line import cli_line

    for finding in findings:
        if finding.severity != "not_scored" and finding.quantity.startswith("datasheet/"):
            finding.next_command = cli_line(
                "lockwire", "accept", finding.quantity, contract,
                "--reason", "<why the gap is known>", "--witness", "<who checked>",
            )  # fmt: skip


def typed_paths(findings, lock: Path, model: Path, shown: str | None = None) -> None:
    """Hints from a throwaway lock name the model as typed (`shown`: a robot name) and a
    lock beside it, or in the working folder for a name; nothing is locked, so no hint
    says "at lock" or re-locks with --force."""
    from lockwire.cli_line import cli_line

    rel = relative_source(lock, model)
    beside = "lockwire.yaml" if shown else str(model.parent / "lockwire.yaml")
    named = shown is not None  # a robot name: its files sit in a throwaway folder no one typed
    shown = shown or str(model)
    swaps = [  # longest first: the resolved spelling ends with `rel`
        (str(lock.resolve().parent / rel), shown),
        (str(model.resolve()), shown),
        (str(lock), beside),
        (rel, shown),
    ]
    for finding in findings:
        finding.observed = finding.observed.replace(" package folder at lock", " package folder")
        if named and finding.quantity == "model/meshes":  # its hint would name the temp folder
            finding.action = (
                f"nothing to do: the {shown} description as fetched does not hold them, and a check "
                "by name compares the model's numbers, not its mesh files"
            )
            finding.expected = "the mesh files the description names"
        if " --force" in (finding.next_command or ""):
            finding.next_command = None
        for field, quote in (("source", str), ("action", str), ("next_command", shlex.quote)):
            text = getattr(finding, field)
            if not text:
                continue
            for old, new in swaps:
                text = text.replace(quote(old), quote(new))
            setattr(finding, field, text)
        if finding.action and not Path(beside).exists():  # swap needs a lockfile; start makes one
            finding.action = re.sub(
                r"find a stronger servo: lockwire swap .*$",
                f"find a stronger servo: lock the model first with 'lockwire {cli_line('start', shown)}'",
                finding.action,
            )


def drop_same_figure(findings, mass: str | None) -> None:
    """A `run:` line that re-runs the mass comparison just made says nothing new: drop it.

    Without a typed --mass the comparison was the catalog's own figure, which is the one
    every datasheet re-run line carries."""
    import math

    from lockwire.edit import parse_value
    from lockwire.schema import Quantity

    def kg(text: str) -> float:
        return Quantity.model_validate(parse_value(text, field_name="nominal")).base()

    for finding in findings:
        words = shlex.split(finding.next_command or "")
        if "--mass" in words:
            figure = words[words.index("--mass") + 1]
            if mass is None or math.isclose(kg(figure), kg(mass)):
                finding.next_command = None


def zero_if_nothing_compared(findings) -> None:
    """A fresh lock agrees with its own file: that hash match compares nothing."""
    if not set(findings.scored_keys or ()) - {"model/structure_hash"}:
        findings.scored = 0


def warning_findings(warned: list[str]) -> list:
    """The loader's warnings about a model file, as findings (CLI and MCP alike)."""
    from lockwire.report import Finding

    return [
        Finding(
            severity="warning",
            quantity="model/source",
            observed=line,
            expected="a model lockwire can read as written",
            action="fix the model file if this was not meant",
        )
        for line in warned
    ]


def defect_report(error: Exception):
    """A dup/missing link or joint in the model file: one NO-GO violation, not a tool failure."""
    from lockwire.report import Finding, RecordReport

    return RecordReport(
        [
            Finding(
                severity="violation",
                quantity="model/structure",
                observed=str(error),
                expected="every joint names links the model has, and every name is used once",
                action="fix the model file, then run the check again",
            )
        ]
    )


EXAMPLES = Path(__file__).parent / "examples"


# Hidden aliases: the 0.2.1 model names still work but are never listed.
ALIASES = {"x500": "drone", "pi-servos": "servo-bench"}


# A failing demo is never named without saying it fails on purpose.
SERVO_BENCH = "servo-bench (built to fail: a 5 V rail overloaded and a wrist servo too weak, on purpose, so you can see what a catch looks like)"


ARM_POWER = "arm-power (built to fail: a fuse too big, a sagging rail, a boot-pin servo, on purpose, so you can see what a catch looks like)"


def example_label(name: str) -> str:
    """An example's name as shown to people: the two failing demos carry their built-to-fail label."""
    return {"servo-bench": SERVO_BENCH, "arm-power": ARM_POWER}.get(ALIASES.get(name, name), name)


def example_names() -> list[str]:
    """Bundled examples: ``<name>.yaml``, or ``<name>/contract.yaml`` with an optional ``scene.glb``."""
    return sorted(
        {p.stem for p in EXAMPLES.glob("*.yaml")}
        | {p.parent.name for p in EXAMPLES.glob("*/contract.yaml")}
    )


def write_example(name: str, target: Path) -> str | None:
    """Write the example's lockfile to ``target`` and its scene and example plan (if any) beside it as ``<target stem>.glb`` / ``<target stem>.plan.yaml``.

    An existing scene or plan beside ``target`` is kept; the returned note names a kept scene."""
    name = ALIASES.get(name, name)
    folder = EXAMPLES / name
    source = folder / "contract.yaml" if folder.is_dir() else EXAMPLES / f"{name}.yaml"
    # byte-for-byte copy; only the version line moves to the current version and the end line is added
    text = seal_text(source.read_bytes().decode("utf-8"))
    target.write_bytes(text.encode("utf-8"))
    scene, glb, note = folder / "scene.glb", target.with_suffix(".glb"), None
    if scene.is_file() and glb.exists():  # never overwrite a user's scene
        note = f"kept your existing {glb.name}; the example's scene was not copied"
    elif scene.is_file():
        glb.write_bytes(scene.read_bytes())
    # A shipped third-party model sits beside the lock under its own name, with its licence notice,
    # so `check` re-reads it offline. An existing file is kept.
    for model in (*folder.glob("*.urdf"), *folder.glob("*.xacro")) if folder.is_dir() else ():
        beside = target.with_name(model.name)
        if not beside.exists():
            beside.write_bytes(model.read_bytes())
            for part in ("NOTICE", "LICENSE"):
                if (folder / part).is_file():
                    beside.with_name(f"{model.name}.{part}").write_bytes((folder / part).read_bytes())
    plan = folder / "plan.yaml"
    sibling = target.with_name(f"{target.stem}.plan.yaml")
    if plan.is_file() and not sibling.exists():
        sibling.write_bytes(plan.read_bytes())
    return note


def start_example(name: str, out: Path | str) -> dict[str, str | bool]:
    """Copy a bundled example to ``out``; an existing file is kept, never overwritten."""
    name = ALIASES.get(name, name)
    if name not in example_names() or "/" in name or "\\" in name:
        raise ValueError(f"no example named {name!r}")
    target = Path(out).resolve()
    if target.exists():
        return {"path": str(target), "revision": contract_revision(target), "written": False}
    target.parent.mkdir(parents=True, exist_ok=True)
    note = write_example(name, target)
    done = {"path": str(target), "revision": contract_revision(target), "written": True}
    return {**done, "note": note} if note else done


def starters() -> list[dict[str, str]]:
    """The "New robot" starters: every examples folder that has a ``starter.json``."""
    found = []
    for meta in sorted(EXAMPLES.glob("*/starter.json")):
        info = json.loads(meta.read_text(encoding="utf-8"))
        found.append(
            {"name": meta.parent.name, "title": info["title"], "based_on": info["based_on"]}
        )
    # The built-to-fail bench is a single file, not a folder; it starts like the others (start_example).
    found.append(
        {
            "name": "servo-bench",
            "title": "Servo bench (built to fail)",
            "based_on": "Lockwire design example (no maker model)",
        }
    )
    return found


def _plain_mode(path: Path) -> None:
    """A new lockfile gets the folder's usual mode (0644 under the common umask), not mkstemp's 0600."""
    mask = os.umask(0)
    os.umask(mask)
    path.chmod(0o666 & ~mask)


def start_blank(out: Path | str) -> dict[str, str | bool]:
    """Write a contract holding only the robot's name; an existing file is kept, never overwritten."""
    target = Path(out).resolve()
    if target.exists():
        return {"path": str(target), "revision": contract_revision(target), "written": False}
    target.parent.mkdir(parents=True, exist_ok=True)
    save_contract(Contract(robot=RobotInfo(name="New robot")), target)
    _plain_mode(target)
    return {"path": str(target), "revision": contract_revision(target), "written": True}


_PLAN_HEAD = """\
# A plan: the moves you intend, checked against this robot's lockfile before anything runs
# (lockwire plan {lock} {plan}). Each step has a kind; a step the lock cannot score is shown as not scored.
#
#   - kind: joint_target     # command a joint: checked against its limits
#     joint: <joint name>
#     position: 0.5          # optional, rad or m
#     velocity: 0.3          # optional, rad/s or m/s
#     effort: 1.0            # optional, N*m or N
#   - kind: rail_load        # extra draw on a power rail
#     rail: <rail id>
#     draw: {{value: 5, unit: W}}
#   - kind: set_power_mode   # switch a device to a declared power mode
#     device: <device id>
#     mode: <mode name>
#   - kind: publish          # a ROS message you intend to send
#     topic: <topic>
#     msg_type: <type>
#     msg: {{}}
"""


def starter_plan_text(contract: Any, lock: str, plan: str) -> str:
    """The starter plan: what a plan is and its real fields, then one step on the robot's first joint that has a range, at the middle of it."""
    head = _PLAN_HEAD.format(lock=lock, plan=plan)
    joint = next(
        (
            j
            for j in (contract.model.joints if contract.model else [])
            if j.type in ("revolute", "prismatic")
            and j.limits is not None
            and j.limits.lower is not None
            and j.limits.upper is not None
        ),
        None,
    )
    if joint is None:  # nothing to move by default: the page says the plan has no steps yet
        return head + "steps: []\n"
    head = "# The step under steps: below is an EXAMPLE to edit or delete. It is not this robot's plan.\n" + head
    middle = round((joint.limits.lower + joint.limits.upper) / 2, 4)
    middle = min(max(middle, joint.limits.lower), joint.limits.upper)
    return head + f"steps:\n  - kind: joint_target\n    joint: {json.dumps(joint.name)}\n    position: {middle!r}\n"


def start_plan(contract: Path | str) -> dict[str, str | bool]:
    """Write the starter plan beside a lockfile as `<lock stem>.plan.yaml`; an existing file is kept, never overwritten (`written` False)."""
    lock = Path(contract).resolve()
    if not lock.is_file():
        raise FileNotFoundError(2, "No such file or directory", str(contract))
    target = lock.with_name(f"{lock.with_suffix('').name}.plan.yaml")
    if target.exists():
        return {"path": str(target), "written": False}
    text = starter_plan_text(load_contract(lock), lock.name, target.name)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        _plain_mode(Path(temporary))
        try:
            link_new(temporary, target)  # never replaces a plan that appeared meanwhile
        except FileExistsError:
            return {"path": str(target), "written": False}
    finally:
        Path(temporary).unlink(missing_ok=True)
    return {"path": str(target), "written": True}
