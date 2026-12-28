"""`lockwire check` reads MJCF: Tier A model from <mujoco>, bounded includes, DOCTYPE refused."""

import re

import pytest
from typer.testing import CliRunner

from lockwire.cli import app
from lockwire.mjcf import parse_mjcf

from conftest import FIXTURES

TWO_LINK = FIXTURES / "unitree_like" / "two_link.xml"
runner = CliRunner()


def test_two_link_model():
    notes: list[str] = []
    model = parse_mjcf(TWO_LINK, notes)
    assert {k.name: k.mass.base() for k in model.links if k.mass} == {"base": 1.5, "arm": 0.5}
    _, joint = model.joints  # the free base floats on the world
    assert (joint.name, joint.type, joint.parent, joint.axis) == (
        "shoulder",
        "revolute",
        "base",
        (0.0, 1.0, 0.0),
    )
    assert (joint.limits.lower, joint.limits.upper) == (-1.0, 1.0)
    assert notes == []  # an actuator block alone is no warning; the not-scored line names it


@pytest.mark.parametrize(
    ("extra", "code", "last"),
    [
        ([], 0, "GO: records agree"),
        (["--strict"], 3, "NOT SCORED: under --strict"),
        (["--strict", "--max-not-scored", "1"], 0, "GO: records agree"),
    ],
)
def test_actuator_block_alone_reads_plain_go_and_stays_under_not_scored(extra, code, last):
    args = ["check", str(TWO_LINK), "--mass", "2 kg", "--source", "test", *extra]
    result = runner.invoke(app, args)
    assert result.exit_code == code, result.output
    assert last in result.output and "GO with notes" not in result.output
    out = " ".join(result.output.split())
    assert (  # DW9: sensors and equality constraints named, nothing now compared
        "does not compare tendons; sensors; equality constraints; actuators that drive a tendon, "
        "a site or anything but a joint" in out
    )
    assert "stiffness" not in out and "reference position" not in out
    assert "gains and bias" not in out  # recorded now, so no longer on the not-compared line
    assert "damping" not in out and "actuators (gear" not in out


def test_other_unread_features_keep_their_warning_without_the_actuator_words(tmp_path):
    notes: list[str] = []
    parse_mjcf(FIXTURES / "so101" / "so101_drift.xml", notes)
    assert notes == []  # damping, armature, gear and ranges are compared now
    root = (
        "<mujoco><worldbody><body name='b'><inertial pos='0 0 0' mass='1' diaginertia='1 1 1'/>"
        "</body></worldbody><tendon/></mujoco>"
    )
    (tmp_path / "t.xml").write_text(root)
    parse_mjcf(tmp_path / "t.xml", notes)
    assert notes == ["MJCF file: not compared: tendons."]


def _keyed(key: str) -> str:
    return (
        "<mujoco><worldbody><body name='b'><inertial pos='0 0 0' mass='1' diaginertia='1 1 1'/>"
        f"<joint name='j' range='-1 1'/></body></worldbody><keyframe>{key}</keyframe></mujoco>"
    )


@pytest.mark.parametrize(
    ("key", "said"),
    [
        ("qpos='0.1' qvel='0.2'", "saved-pose velocities"),
        ("qpos='0.1' act='0.2'", "saved-pose actuator activations"),
        ("mpos='0 0 0'", "saved-pose mocap positions"),
        ("mquat='1 0 0 0'", "saved-pose mocap orientations"),
        ("time='1'", "saved-pose times"),
        ("qvel='0.2' time='1'", "saved-pose velocities, saved-pose times"),
    ],
)
def test_the_not_compared_line_names_the_saved_pose_values_a_pose_sets(tmp_path, key, said):
    notes: list[str] = []
    (tmp_path / "t.xml").write_text(_keyed(f"<key name='k' {key}/>"))
    parse_mjcf(tmp_path / "t.xml", notes)
    assert notes == [f"MJCF file: not compared: {said}."]


def test_a_pose_that_sets_only_positions_and_targets_adds_nothing_to_the_line(tmp_path):
    notes: list[str] = []
    (tmp_path / "t.xml").write_text(_keyed("<key name='k' qpos='0.1'/>"))
    parse_mjcf(tmp_path / "t.xml", notes)
    assert notes == []


@pytest.mark.parametrize(("mass", "code"), [("2 kg", 0), ("1 kg", 1)])
def test_check_mjcf_goes_or_not(mass, code):
    result = runner.invoke(app, ["check", str(TWO_LINK), "--mass", mass, "--source", "test"])
    assert result.exit_code == code, result.output


def test_include_stays_inside_the_model_folder(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "outside.xml").write_text(TWO_LINK.read_text())
    (tmp_path / "sub" / "robot.xml").write_text(TWO_LINK.read_text())
    inside = tmp_path / "sub" / "scene.xml"
    inside.write_text('<mujoco><include file="robot.xml"/></mujoco>')
    assert {k.name for k in parse_mjcf(inside).links} == {"world", "base", "arm"}
    inside.write_text('<mujoco><include file="../outside.xml"/></mujoco>')
    with pytest.raises(ValueError, match="not a file inside"):
        parse_mjcf(inside)


def test_doctype_refused_and_other_files_named(tmp_path):
    bad = tmp_path / "bad.xml"
    bad.write_text('<!DOCTYPE x [<!ENTITY a "b">]><mujoco/>')
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_mjcf(bad)
    other = tmp_path / "notes.txt"
    other.write_text("hi")
    result = runner.invoke(app, ["check", str(other), "--mass", "1 kg"])
    assert result.exit_code == 2 and "not a model lockwire reads" in result.output


def test_locked_mjcf_catches_an_added_body(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(TWO_LINK.read_text())
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    model.write_text(model.read_text().replace("</worldbody>", '<body name="tail"/></worldbody>'))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1 and "model/structure_hash" in result.output, result.output
    assert "tail" in result.output


@pytest.mark.parametrize(
    ("old", "new", "link", "values"),
    [
        ('pos="0 0 0" mass="1.5"', 'pos="0 0 0" mass="9.5"', "links/base/mass", ("9.5", "1.5")),
        ('pos="0 0 0.05" mass', 'pos="0 0 0.07" mass', "links/arm/com", ("0.07", "0.05")),
        ('diaginertia="0.01 ', 'diaginertia="0.09 ', "links/base/inertia", ("0.09", "0.01")),
        ('0" mass="1.5"', '0" quat="0.707 0.707 0 0" mass="1.5"', "links/base/inertia", ("0.03",)),
        ('0" mass="1.5"', '0" euler="0 0 90" mass="1.5"', "links/base/inertia", ("0.03",)),
        (
            '"arm" pos="0.1 0 0"',
            '"arm" pos="0.1 0 0" quat="0 0 0 1"',
            "structure_hash",
            ("shoulder",),
        ),
    ],
)
def test_locked_mjcf_catches_a_value_edit(tmp_path, old, new, link, values):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(TWO_LINK.read_text())
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    model.write_text(model.read_text().replace(old, new))
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 1 and f"model/{link}" in result.output, result.output
    assert all(v in result.output for v in values), result.output


TABLE = '<body name="table"><inertial pos="0 0 0" mass="5" diaginertia="0.5 0.6 0.7"/></body>'
MOVER = '<inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/></body>'


@pytest.mark.parametrize("joint", ['<joint type="free"/>', '<joint axis="0 0 1" range="-1 1"/>'])
def test_unchanged_mjcf_lock_goes_and_names_what_it_skips(tmp_path, joint):
    model, lock = tmp_path / "scene.xml", tmp_path / "lockwire.yaml"
    model.write_text(
        f'<mujoco><worldbody>{TABLE}<body name="b">{joint}{MOVER}</worldbody></mujoco>'
    )
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0 and "model/mjcf: an MJCF lock does not" in result.output, (
        result.output
    )


FRAMED = (
    '<mujoco><worldbody><frame pos="0 0 0.5" {frame}><body name="b" pos="0.1 0 0">'
    '<joint axis="0 0 1" range="-1 1"/>' + MOVER + "</frame></worldbody></mujoco>"
)


def test_frame_wrapper_is_read_and_a_frame_edit_is_caught(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(FRAMED.format(frame=""))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["check", str(lock), "--all"]).exit_code == 0
    joint = next(j for j in parse_mjcf(model).joints if j.child == "b")
    assert joint.origin.xyz == pytest.approx((0.1, 0, 0.5))
    model.write_text(FRAMED.format(frame='euler="0 0 90"'))
    assert runner.invoke(app, ["check", str(lock), "--all"]).exit_code == 1
    rotated = next(j for j in parse_mjcf(model).joints if j.child == "b")
    assert (
        rotated.origin.xyz == pytest.approx((0, 0.1, 0.5), abs=1e-9) and rotated.origin.rpy[2] > 1.5
    )


def test_hinge_arm_on_a_table_has_no_world_mass_warning(tmp_path):
    model, lock = tmp_path / "scene.xml", tmp_path / "lockwire.yaml"
    model.write_text(
        f'<mujoco><worldbody>{TABLE}<body name="b"><joint axis="0 0 1" range="-1 1"/>'
        f"{MOVER}</worldbody></mujoco>"
    )
    runner.invoke(app, ["start", str(model), "--out", str(lock)])
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0 and "links/world/mass" not in result.output, result.output


IN_FRAME = (
    '<mujoco><worldbody><body name="base" pos="0 0 1"><inertial pos="0 0 0" mass="2" '
    'diaginertia="1 1 1"/><frame pos="0.1 0.2 0.3" euler="10 20 30"><inertial pos="0.01 0 0" '
    'mass="3" diaginertia="1 2 3"/><joint name="j" axis="0 0 1" range="-1 1"/></frame></body>'
    "</worldbody></mujoco>"
)


@pytest.mark.parametrize(("old", "new"), [('mass="3"', 'mass="9"'), ('"-1 1"', '"-1 2"')])
def test_inertial_and_joint_inside_a_frame_are_locked(tmp_path, old, new):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(IN_FRAME)
    parsed = parse_mjcf(model)
    assert [k.mass.base() for k in parsed.links if k.mass] == [3.0], parsed.links
    assert [j.name for j in parsed.joints] == ["j"]
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    model.write_text(IN_FRAME.replace(old, new))
    assert runner.invoke(app, ["check", str(lock), "--all"]).exit_code == 1


@pytest.mark.parametrize("case", ["c", "d"])
def test_frame_float_noise_is_not_a_change(tmp_path, case):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_bytes((FIXTURES / f"mjcf_frame_{case}_framed.xml").read_bytes())
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    model.write_bytes((FIXTURES / f"mjcf_frame_{case}_flat.xml").read_bytes())
    assert runner.invoke(app, ["check", str(lock), "--all"]).exit_code == 0


def _three_joint_model(force: str = "-20 20", rng: str = "-1 1") -> str:
    joints = "".join(
        f'<body name="l{n}"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
        f'<joint name="j{n}" axis="0 0 1" range="{rng if n == 2 else "-1 1"}"/></body>'
        for n in (1, 2, 3)
    )
    motors = "".join(
        f'<motor name="m{n}" joint="j{n}" forcerange="{force if n == 2 else "-20 20"}"/>'
        for n in (1, 2, 3)
    )
    return f"<mujoco><worldbody>{joints}</worldbody><actuator>{motors}</actuator></mujoco>"


def _lock_three(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_three_joint_model())
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    return model, lock


def test_a_changed_actuator_force_limit_is_no_go_naming_joint_and_values(tmp_path):  # DW1
    model, lock = _lock_three(tmp_path)
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    model.write_text(_three_joint_model(force="-30 30"))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    assert "joint j2 torque limit: was 20 N*m, now 30 N*m" in result.output, result.output
    assert "j1" not in result.output and "j3" not in result.output, result.output


def test_a_changed_joint_range_names_only_that_joint(tmp_path):  # DW2
    model, lock = _lock_three(tmp_path)
    model.write_text(_three_joint_model(rng="-1 2"))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1 and "j2" in result.output, result.output
    assert "j1" not in result.output and "j3" not in result.output, result.output


def test_a_lock_without_torque_limits_keeps_its_verdict_and_says_so(tmp_path):  # DW4
    model, lock = _lock_three(tmp_path)
    text = lock.read_text()
    old = re.sub(r"^  joint_dynamics:.*\n(?:    .*\n)*", "", text, flags=re.M)
    assert old != text and "joint_dynamics" not in old
    lock.write_text(old)
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 0, result.output
    assert "are not in this lock, so they were not compared" in result.output, result.output
    model.write_text(_three_joint_model(force="-30 30"))
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0  # not compared, never a NO-GO


# DW3: each value a MuJoCo lock records, changed on disk, is a NO-GO naming joint, value, old and new.
_DYN = dict(damping="0.5", armature="0.01", frictionloss="0.2", gear="10", ctrlrange="-2 2")


def _dyn_model(**over: str | None) -> str:
    v = {**_DYN, **over}
    joint = " ".join(f'{k}="{v[k]}"' for k in ("damping", "armature", "frictionloss") if v[k])
    act = " ".join(f'{k}="{v[k]}"' for k in ("gear", "ctrlrange") if v[k])
    return (
        "<mujoco><worldbody>"
        + "".join(
            f'<body name="l{n}"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
            f'<joint name="j{n}" axis="0 0 1" range="-1 1" {joint if n == 2 else ""}/></body>'
            for n in (1, 2, 3)
        )
        + "</worldbody><actuator>"
        + "".join(
            f'<motor name="m{n}" joint="j{n}" forcerange="-3 3" {act if n == 2 else ""}/>'
            for n in (1, 2, 3)
        )
        + "</actuator></mujoco>"
    )


def _lock_dyn(tmp_path, text: str | None = None):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(text or _dyn_model())
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    return model, lock


@pytest.mark.parametrize(
    ("field", "new", "said"),
    [
        ("damping", "0.9", "joint j2 damping: was 0.5, now 0.9"),
        ("armature", "0.02", "joint j2 armature: was 0.01, now 0.02"),
        ("frictionloss", "0.4", "joint j2 friction loss: was 0.2, now 0.4"),
        ("gear", "12", "joint j2 gear: was 10, now 12"),
        ("ctrlrange", "-2 3", "joint j2 control range: was -2 to 2, now -2 to 3"),
    ],
)
def test_a_changed_joint_value_is_no_go_naming_joint_value_old_and_new(tmp_path, field, new, said):
    model, lock = _lock_dyn(tmp_path)
    model.write_text(_dyn_model(**{field: new}))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    assert said in result.output, result.output
    assert "j1" not in result.output and "j3" not in result.output, result.output


def test_upgrade_keeps_the_recorded_joint_values(tmp_path):  # carried in (a)
    import hashlib

    model, lock = _lock_dyn(tmp_path)
    old = tmp_path / "old.yaml"
    text = lock.read_text().replace("schema_version: '0.9'", "schema_version: '0.7'")
    old.write_text(text.replace("lockfile_end: complete\n", ""))
    assert "schema_version: '0.7'" in old.read_text()
    out = tmp_path / "new.yaml"
    sha = hashlib.sha256(old.read_bytes()).hexdigest()
    args = ["upgrade", str(old), "--out", str(out), "--expected-revision", sha]
    done = runner.invoke(app, args)
    assert done.exit_code == 0, done.output
    assert "joint_dynamics:" in out.read_text()
    model.write_text(_dyn_model(damping="0.9"))
    assert "joint j2 damping: was 0.5, now 0.9" in runner.invoke(app, ["check", str(out)]).output


def test_saving_a_lock_again_keeps_the_recorded_joint_values(tmp_path):  # carried in (a)
    from lockwire.schema import load_contract, save_contract

    _, lock = _lock_dyn(tmp_path)
    save_contract(load_contract(lock), lock)
    assert "joint_dynamics:" in lock.read_text() and "ctrl_range" in lock.read_text()


def test_a_joint_renamed_on_disk_gets_the_structure_finding_only(tmp_path):  # carried in (b)
    model, lock = _lock_dyn(tmp_path)
    model.write_text(_dyn_model().replace('"j2"', '"j2x"'))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    assert "damping" not in result.output and "torque limit" not in result.output, result.output


def test_absent_on_both_sides_is_no_change_and_absent_on_one_side_is(tmp_path):  # carried in (c)
    model, lock = _lock_dyn(tmp_path, _dyn_model(damping=None))
    model.write_text(_dyn_model(damping="0.5"))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1 and "joint j2 damping: was not set, now 0.5" in result.output
    model.write_text(_dyn_model())  # the lock has damping, the file does not
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 1


def test_float_noise_is_not_a_change_for_any_value(tmp_path):  # carried in (d)
    base = _dyn_model().replace('forcerange="-3 3"', 'forcerange="-24.91 24.91"')
    model, lock = _lock_dyn(tmp_path, base)
    noisy = _dyn_model(
        damping="0.5000000001",
        armature="0.0100000000001",
        frictionloss="0.2000000001",
        gear="10.000000001",
        ctrlrange="-2 2.000000001",
    ).replace('forcerange="-3 3"', 'forcerange="-24.910000001 24.910000001"')
    model.write_text(noisy)
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0


SHAPED = (
    '<mujoco><worldbody><body name="base"><geom size="0.1" mass="1"/>'
    '<body name="l1" pos="0 0 1"><geom size="0.1" mass="2"/><joint name="j1" range="-1 1"/>'
    '<body name="l2" pos="0 0 1"><inertial pos="0 0 0" mass="0.5" diaginertia="0.1 0.2 0.3"/>'
    '<joint name="j2" range="-1 1"/></body></body></body></worldbody></mujoco>'
)


def test_old_lock_keeps_its_verdict_when_shape_mass_is_read(tmp_path):
    """A lock made before shape masses were read holds no mass for base and l1 (0.5.4 wrote
    just the name): an unchanged model stays GO, with one not-scored line for the lot."""
    import yaml

    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(SHAPED)
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    doc = yaml.safe_load(lock.read_text())
    doc["model"]["links"] = [
        {"name": k["name"]} if k["name"] in ("base", "l1") else k for k in doc["model"]["links"]
    ]
    end = doc.pop("lockfile_end", None)
    lock.write_text(
        yaml.safe_dump(doc, sort_keys=False) + (f"lockfile_end: {end}\n" if end else "")
    )
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    assert "NO-GO" not in result.output and "VIOLATION" not in result.output
    lines = [
        x for x in result.output.splitlines() if x.strip().startswith("model/links/shape_mass:")
    ]
    assert len(lines) == 1, result.output
    assert "made before Lockwire read mass written on shapes" in result.output
    model.write_text(SHAPED.replace('mass="2"', 'mass="2.5"'))
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0  # the ceiling: not scored


def test_new_lock_catches_a_shape_mass_change_on_that_link_only(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(SHAPED)
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    model.write_text(SHAPED.replace('mass="2"', 'mass="2.5"'))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    assert "model/links/l1/mass" in result.output
    assert "links/base/mass" not in result.output and "links/l2/mass" not in result.output


def _frc_model(joint: str = "25", actuator: str = "25") -> str:
    return (
        '<mujoco><worldbody><body name="l1"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
        f'<joint name="j1" range="-1 1" actuatorfrcrange="-{joint} {joint}"/></body>'
        '<body name="l2"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
        '<joint name="j2" range="-1 1"/></body></worldbody>'
        f'<actuator><motor joint="j1" forcerange="-{actuator} {actuator}"/>'
        '<motor joint="j2" forcerange="-20 20"/></actuator></mujoco>'
    )


@pytest.mark.parametrize("joint", ["20", "30"])
def test_the_joints_own_force_limit_counts_when_it_changes_the_limit_in_force(tmp_path, joint):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_frc_model())
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    model.write_text(_frc_model(joint=joint))
    result = runner.invoke(app, ["check", str(lock)])
    if joint == "20":  # 25 -> 20: the limit in force fell
        assert result.exit_code == 1, result.output
        assert "joint j1 torque limit: was 25 N*m, now 20 N*m" in result.output, result.output
        assert "j2" not in result.output, result.output
    else:  # 25 -> 30: the actuator's 25 still rules, nothing in force changed
        assert result.exit_code == 0, result.output
        assert "torque limit" not in result.output, result.output


def test_a_lock_made_with_the_joints_smaller_limit_records_that_limit(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_frc_model(joint="20"))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    model.write_text(_frc_model(joint="20", actuator="40"))  # the limit in force stays 20
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    model.write_text(_frc_model(joint="20", actuator="10"))  # now the actuator's 10 rules
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    assert "joint j1 torque limit: was 20 N*m, now 10 N*m" in result.output, result.output


def test_old_lock_gets_one_extra_not_scored_line_not_two(tmp_path):
    """Neither the per-joint values nor the shape masses are in the lock: one line names both.
    0.5.4 gave one not-scored line here (model/mjcf); now it is exactly one more."""
    import yaml

    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(SHAPED.replace('<joint name="j1"', '<joint name="j1" damping="0.5"'))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    doc = yaml.safe_load(lock.read_text())
    doc["model"].pop("joint_dynamics")
    doc["model"]["links"] = [
        {"name": k["name"]} if k["name"] in ("base", "l1") else k for k in doc["model"]["links"]
    ]
    end = doc.pop("lockfile_end", None)
    lock.write_text(yaml.safe_dump(doc, sort_keys=False) + (f"lockfile_end: {end}\n" if end else ""))
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    assert "model/links/shape_mass" not in result.output, result.output
    lines = [x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")]
    assert len(lines) == 1, result.output
    assert "nor was the mass written on the shapes of base, l1" in lines[0], lines
    for limit, code in ((1, 3), (2, 0)):  # model/mjcf + this one line = 2
        gated = runner.invoke(app, ["check", str(lock), "--max-not-scored", str(limit)])
        assert gated.exit_code == code, (limit, gated.output)


# Actuator order and gains. Radians, so no unit scaling.
def _act_model(order=(1, 2, 3), kp="50") -> str:
    return (
        '<mujoco><compiler angle="radian"/><worldbody>'
        + "".join(
            f'<body name="l{n}"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
            f'<joint name="j{n}" axis="0 0 1" range="-1 1"/></body>'
            for n in (1, 2, 3)
        )
        + "</worldbody><actuator>"
        + "".join(
            f'<position name="a{n}" joint="j{n}" kp="{kp if n == 2 else 5}" ctrlrange="-1 1"/>'
            for n in order
        )
        + "</actuator></mujoco>"
    )


_ACT_ONLY = "model/joints/dynamics: actuator order and gains are not in this lock, so they were not compared"
_ACT_BOTH = (
    "model/joints/dynamics: joint torque limit, damping, armature, friction loss, gear and "
    "control range, and actuator order and gains are not in this lock, so they were not compared"
)


def _lock_acts(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_act_model())
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    return model, lock


def test_swapped_actuators_are_no_go_naming_only_the_two_that_moved(tmp_path):  # DW1
    model, lock = _lock_acts(tmp_path)
    model.write_text(_act_model(order=(2, 1, 3)))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    out = " ".join(result.output.split())
    assert "a2 (was place 2, now place 1)" in out and "a1 (was place 1, now place 2)" in out, out
    assert "a3" not in out, out


def test_a_raised_actuator_gain_is_no_go_naming_actuator_value_old_and_new(tmp_path):  # DW3
    model, lock = _lock_acts(tmp_path)
    model.write_text(_act_model(kp="500"))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    assert "actuator a2 kp: was 50, now 500" in result.output, result.output
    assert "a1" not in result.output and "a3" not in result.output, result.output


def test_a_lock_without_actuators_keeps_its_verdict_with_one_not_scored_line(tmp_path):  # DW8
    model, lock = _lock_acts(tmp_path)
    old = re.sub(r"^  actuators:.*\n(?:    .*\n|  - .*\n)*", "", lock.read_text(), flags=re.M)
    assert "actuators:" not in old and "joint_dynamics:" in old
    lock.write_text(old)
    model.write_text(_act_model(order=(2, 1, 3), kp="500"))
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")]
    assert len(lines) == 1, lines
    assert lines[0].strip().startswith(_ACT_ONLY), lines
    both = re.sub(r"^  joint_dynamics:.*\n(?:    .*\n)*", "", old, flags=re.M)  # a 0.5.4 lock
    lock.write_text(both)
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")]
    assert len(lines) == 1, lines
    assert lines[0].strip().startswith(_ACT_BOTH), lines


def _act_model_of(*acts: str) -> str:  # acts: "name:joint" in file order; three joints
    return _act_model().split("<actuator>")[0] + "<actuator>" + "".join(
        f'<position name="{a.split(":")[0]}" joint="{a.split(":")[1]}" kp="5"/>'
        for a in acts
    ) + "</actuator></mujoco>"


@pytest.mark.parametrize(
    ("after", "said"),
    [
        (("a1:j1", "a2:j2"), "actuator a3 removed"),  # remove the last: nothing after it moves
        (("a2:j2", "a3:j3"), "actuator a1 removed; actuators changed place: a2 (was place 2, now place 1), a3 (was place 3, now place 2)"),
        (("a1:j1", "a4:j2", "a2:j2", "a3:j3"), "actuator a4 added; actuators changed place: a2 (was place 2, now place 3), a3 (was place 3, now place 4)"),
    ],
)
def test_an_added_or_removed_actuator_is_no_go_naming_it_and_what_shifted(tmp_path, after, said):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_act_model_of("a1:j1", "a2:j2", "a3:j3"))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    model.write_text(_act_model_of(*after))
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    assert said in " ".join(result.output.split()), result.output
    assert result.output.count("model/actuators/order") == 1, result.output


def test_an_old_lock_never_gets_a_no_go_for_an_added_actuator(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_act_model_of("a1:j1", "a2:j2", "a3:j3"))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    old = re.sub(r"^  actuators:.*\n(?:    .*\n|  - .*\n)*", "", lock.read_text(), flags=re.M)
    assert "actuators:" not in old
    lock.write_text(old)
    model.write_text(_act_model_of("a1:j1", "a4:j2", "a2:j2", "a3:j3"))
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0


def test_an_old_lock_with_actuators_but_no_joint_values_still_gets_the_one_line(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    bare = _act_model().replace(' ctrlrange="-1 1"', "")  # no gear, ctrlrange or force: no joint values
    model.write_text(bare)
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    text = re.sub(r"^  actuators:.*\n(?:    .*\n|  - .*\n)*", "", lock.read_text(), flags=re.M)
    text = re.sub(r"^  joint_dynamics:.*\n(?:    .*\n)*", "", text, flags=re.M)
    assert "actuators:" not in text and "joint_dynamics" not in text
    lock.write_text(text)
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")]
    assert len(lines) == 1 and lines[0].strip().startswith(_ACT_ONLY), (lines, result.output)


def test_two_unnamed_actuators_of_one_type_on_one_joint_get_distinct_names():
    from lockwire.schema import ActuatorRecord  # noqa: F401  (the record parse_mjcf fills)

    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "m.xml"
        f.write_text(
            _act_model().replace(
                '<position name="a1" joint="j1"', '<position joint="j1"'
            ).replace("</actuator>", '<position joint="j1" kp="9"/></actuator>')
        )
        got: list = []
        parse_mjcf(f, actuators=got)
    assert [a.name for a in got] == ["position:j1", "a2", "a3", "position:j1 #2"]


def _one_joint_acts(acts: str) -> str:
    return (
        '<mujoco><compiler angle="radian"/><worldbody><body name="l1">'
        '<inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
        '<joint name="j1" axis="0 0 1" range="-1 1"/></body></worldbody>'
        f"<actuator>{acts}</actuator></mujoco>"
    )


_U = '<position joint="j1" kp="5"/>'
_X = '<position name="position:j1 #2" joint="j1" kp="7"/>'


@pytest.mark.parametrize(
    ("acts", "names"),
    [
        (_X + _U + _U, ["position:j1 #2", "position:j1", "position:j1 #3"]),
        (_U + _U + _X, ["position:j1", "position:j1 #3", "position:j1 #2"]),
        (_X + _X, ["position:j1 #2", "position:j1 #2 #2"]),  # a repeated explicit name: MuJoCo
        # refuses it, but our reader does not, so the second one is renamed rather than lost
    ],
)
def test_recorded_actuator_names_are_distinct_and_an_unchanged_file_is_go(tmp_path, acts, names):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_one_joint_acts(acts))
    got: list = []
    parse_mjcf(model, actuators=got)
    assert [a.name for a in got] == names
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0


def test_an_old_lock_of_a_file_with_no_actuators_keeps_its_old_words_and_ends_with_the_re_lock_command(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_one_joint_acts("").replace('range="-1 1"', 'range="-1 1" damping="0.5"'))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    text = re.sub(r"^  actuators:.*\n(?:    .*\n|  - .*\n)*", "", lock.read_text(), flags=re.M)
    text = re.sub(r"^  joint_dynamics:.*\n(?:    .*\n)*", "", text, flags=re.M)
    lock.write_text(text)
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")]
    assert len(lines) == 1, lines
    assert lines[0].strip().startswith(
        "model/joints/dynamics: joint torque limit, damping, armature, friction loss, gear and "
        "control range are not in this lock, so they were not compared; re-lock once to record them: "
        "lockwire start "
    ), lines
    assert "->" not in lines[0]  # the command is on the line once, not twice


# Saved poses. Radians, so no unit scaling. Three joints j1..j3 with actuators a1..a3.
def _pose_model(keys: str, joints: str | None = None, acts: str | None = None) -> str:
    joints = joints or "".join(
        f'<body name="l{n}"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
        f'<joint name="j{n}" axis="0 0 1" range="-1 1"/></body>'
        for n in (1, 2, 3)
    )
    acts = acts or "".join(
        f'<position name="a{n}" joint="j{n}" kp="5" ctrlrange="-1 1"/>' for n in (1, 2, 3)
    )
    return (
        f'<mujoco><compiler angle="radian"/><worldbody>{joints}</worldbody>'
        f"<actuator>{acts}</actuator><keyframe>{keys}</keyframe></mujoco>"
    )


_HOME = '<key name="home" qpos="0.1 0.2 0.3" ctrl="0.4 0.5 0.6"/>'
_REACH = '<key name="reach" qpos="0 0 0" ctrl="0 0 0"/>'


def _lock_poses(tmp_path, keys: str = _HOME + _REACH):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_pose_model(keys))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    return model, lock


def _check_poses(model, lock, keys: str):
    model.write_text(_pose_model(keys))
    result = runner.invoke(app, ["check", str(lock)])
    return result, " ".join(result.output.split())


def test_a_changed_saved_pose_is_no_go_naming_pose_joint_and_actuator_old_and_new(tmp_path):  # DW2
    model, lock = _lock_poses(tmp_path)
    result, out = _check_poses(
        model, lock, _HOME.replace("0.2", "0.9").replace("0.5", "0.7") + _REACH
    )
    assert result.exit_code == 1, result.output
    assert "saved pose home, joint j2 position: was 0.2, now 0.9" in out, out
    assert "saved pose home, actuator a2 target: was 0.5, now 0.7" in out, out
    assert "reach" not in out and "j1" not in out and "a3" not in out, out


def test_an_added_saved_pose_is_no_go_naming_it(tmp_path):  # DW2
    model, lock = _lock_poses(tmp_path)
    result, out = _check_poses(model, lock, _HOME + _REACH + '<key name="wave" qpos="0 0 0"/>')
    assert result.exit_code == 1, result.output
    assert "saved pose wave added" in out, out
    assert "home" not in out and "reach" not in out, out


def test_a_removed_saved_pose_is_no_go_naming_it(tmp_path):  # DW2
    model, lock = _lock_poses(tmp_path)
    result, out = _check_poses(model, lock, _HOME)
    assert result.exit_code == 1, result.output
    assert "saved pose reach removed" in out, out
    assert "home" not in out, out


def test_a_renamed_saved_pose_is_one_removed_and_one_added(tmp_path):  # DW2
    model, lock = _lock_poses(tmp_path)
    result, out = _check_poses(model, lock, _HOME + _REACH.replace("reach", "stretch"))
    assert result.exit_code == 1, result.output
    assert "saved pose reach removed" in out and "saved pose stretch added" in out, out


def test_unnamed_saved_poses_get_distinct_names_that_never_meet_an_explicit_one(tmp_path):
    from lockwire.mjcf import PoseReading

    keys = '<key qpos="0 0 0"/><key name="saved pose 1" qpos="0 0 0"/><key qpos="0 0 1"/>'
    model = tmp_path / "robot.xml"
    model.write_text(_pose_model(keys))
    read = PoseReading()
    parse_mjcf(model, poses=read)
    names = [p.name for p in read.poses]
    assert len(set(names)) == 3 and names[1] == "saved pose 1", names
    assert names[0] != "saved pose 1" and names[2] == "saved pose 3", names
    lock = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 0, result.output  # an unchanged file stays GO
    model.write_text(_pose_model(keys.replace('qpos="0 0 1"', 'qpos="0 0 0.5"')))
    result = runner.invoke(app, ["check", str(lock)])
    out = " ".join(result.output.split())
    assert result.exit_code == 1 and "saved pose 3, joint j3 position: was 1, now 0.5" in out, out


_POSE_LINE = "model/joints/dynamics: saved poses are not in this lock, so they were not compared"


def test_a_lock_without_saved_poses_keeps_its_verdict_with_one_not_scored_line(tmp_path):  # DW8
    model, lock = _lock_poses(tmp_path)
    text = re.sub(r"^  poses:.*\n(?:    .*\n|  - .*\n)*", "", lock.read_text(), flags=re.M)
    assert "poses:" not in text and "actuators:" in text  # a lock made before saved poses were recorded
    lock.write_text(text)
    model.write_text(_pose_model(_HOME.replace("0.2", "0.9")))  # a changed and a removed pose
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")]
    assert len(lines) == 1 and lines[0].strip().startswith(_POSE_LINE), lines
    s10 = re.sub(r"^  actuators:.*\n(?:    .*\n|  - .*\n)*", "", text, flags=re.M)
    lock.write_text(s10)  # a lock made by the S10 code: still one line, now naming both
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")]
    assert len(lines) == 1, lines
    assert "actuator order and gains, and saved poses are not in this lock" in lines[0], lines
    old = re.sub(r"^  joint_dynamics:.*\n(?:    .*\n)*", "", s10, flags=re.M)  # a 0.5.4 lock
    lock.write_text(old)
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")]
    assert len(lines) == 1, lines
    assert "gear and control range, actuator order and gains, and saved poses are not" in lines[0]


def test_a_file_with_no_saved_poses_never_mentions_them(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_pose_model(""))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    text = re.sub(r"^  poses:.*\n(?:    .*\n|  - .*\n)*", "", lock.read_text(), flags=re.M)
    lock.write_text(text)  # an older lock: no entry
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    # the static model/mjcf line names what a saved pose leaves out ; nothing else may
    assert "saved pose" not in result.output.replace("the velocities, actuator activations, mocap values and time in a saved pose", ""), result.output


def test_a_free_and_a_ball_joint_take_seven_and_four_numbers(tmp_path):
    from lockwire.mjcf import PoseReading

    joints = (
        '<body name="base"><freejoint name="root"/><geom size="0.1" mass="1"/>'
        '<body name="arm"><joint name="ball" type="ball"/><geom size="0.1" mass="1"/>'
        '<body name="fore"><joint name="elbow" axis="0 0 1" range="-1 1"/>'
        '<geom size="0.1" mass="1"/></body></body></body>'
    )
    keys = '<key name="k" qpos="0 0 1 1 0 0 0  1 0 0 0  0.25"/>'
    model = tmp_path / "robot.xml"
    model.write_text(_pose_model(keys, joints=joints, acts='<motor joint="elbow"/>'))
    read = PoseReading()
    parse_mjcf(model, poses=read)
    [pose] = read.poses
    assert pose.positions["root"] == [0, 0, 1, 1, 0, 0, 0], pose
    assert pose.positions["ball"] == [1, 0, 0, 0] and pose.positions["elbow"] == [0.25], pose


def test_a_saved_pose_with_the_wrong_count_does_not_crash_and_is_said_plainly(tmp_path):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(_pose_model('<key name="short" qpos="0 0" ctrl="0 0"/>' + _REACH))
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert "saved pose short gives 2 joint position numbers but the model has 3" in out, out
    assert "saved pose short gives 2 actuator targets but the model has 3 actuators" in out, out


# A saved pose is reset to by its number, so its place is held.
def _k(n: str) -> str:
    return f'<key name="{n}" qpos="0 0 0"/>'


_ABC = _k("a") + _k("b") + _k("c")


@pytest.mark.parametrize(
    ("after", "said", "absent"),
    [
        (_k("c") + _k("b") + _k("a"),  # a swap of two: b stays
         "saved poses changed place: a (was place 1, now place 3), c (was place 3, now place 1)", "b"),
        (_k("w") + _ABC,  # an add at the front shifts all three
         "saved pose w added; saved poses changed place: a (was place 1, now place 2), "
         "b (was place 2, now place 3), c (was place 3, now place 4)", None),
        (_k("a") + _k("c"),  # a remove from the middle shifts c
         "saved pose b removed; saved poses changed place: c (was place 3, now place 2)", "a"),
    ],
)
def test_a_reordered_added_or_removed_saved_pose_is_one_finding_naming_what_moved(
    tmp_path, after, said, absent
):
    model, lock = _lock_poses(tmp_path, _ABC)
    result, out = _check_poses(model, lock, after)
    assert result.exit_code == 1, result.output
    assert said in out, out
    assert out.count("model/poses/order") == 1, out
    if absent:  # the pose that did not move is not named in the finding
        assert f"{absent} (was place" not in out, out


def test_the_wrong_count_wording_is_singular_for_one(tmp_path):
    from lockwire.mjcf import PoseReading

    model = tmp_path / "robot.xml"
    model.write_text(_pose_model('<key name="one" qpos="0" ctrl="0"/>'))  # 3 joints, 3 actuators
    read = PoseReading()
    parse_mjcf(model, poses=read)
    assert "gives 1 joint position number but the model has 3" in read.notes[0], read.notes
    assert "gives 1 actuator target but the model has 3 actuators" in read.notes[1], read.notes
    model.write_text(_pose_model('<key name="two" ctrl="0 0"/>', acts='<motor joint="j1"/>'))
    read = PoseReading()
    parse_mjcf(model, poses=read)
    assert "gives 2 actuator targets but the model has 1 actuator, so" in read.notes[0], read.notes


def test_only_missing_poses_say_what_the_lock_should_record_in_plain_words(tmp_path):
    model, lock = _lock_poses(tmp_path)
    text = re.sub(r"^  poses:.*\n(?:    .*\n|  - .*\n)*", "", lock.read_text(), flags=re.M)
    lock.write_text(text)
    out = " ".join(runner.invoke(app, ["check", str(lock), "--all"]).output.split())
    assert "expected the lock to record the saved poses" in out, out
    assert "for each joint" not in out, out


# Joint stiffness, spring reference and reference position are recorded and compared.
def _spring_model(hinge: str = "", slide: str = "", angle: str = "radian") -> str:
    return (
        f'<mujoco><compiler angle="{angle}"/><worldbody>'
        '<body name="l1"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
        f'<joint name="j1" axis="0 0 1" {hinge}/>'
        '<body name="l2"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
        f'<joint name="j2" type="slide" axis="1 0 0" {slide}/></body></body>'
        "</worldbody></mujoco>"
    )


_SPRUNG = 'stiffness="3" springref="0.5" ref="0.25"'


def _lock_spring(tmp_path, text: str):
    model, lock = tmp_path / "robot.xml", tmp_path / "lockwire.yaml"
    model.write_text(text)
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    return model, lock


def _check_text(lock) -> tuple[int, str]:
    result = runner.invoke(app, ["check", str(lock), "--all"])
    return result.exit_code, " ".join(result.output.split())


@pytest.mark.parametrize(
    ("new", "said"),
    [
        ('stiffness="4" springref="0.5" ref="0.25"', "joint j1 stiffness: was 3, now 4"),
        (
            'stiffness="3" springref="0.75" ref="0.25"',
            "joint j1 spring reference (springref): was 0.5 rad, now 0.75 rad",
        ),
        (
            'stiffness="3" springref="0.5" ref="0.3"',
            "joint j1 reference position (ref): was 0.25 rad, now 0.3 rad",
        ),
    ],
)
def test_a_changed_stiffness_spring_reference_or_reference_position_is_no_go(tmp_path, new, said):
    model, lock = _lock_spring(tmp_path, _spring_model(_SPRUNG))
    assert _check_text(lock)[0] == 0
    model.write_text(_spring_model(new))
    code, out = _check_text(lock)
    assert code == 1 and said in out, out
    assert out.count("joint j1 ") == 1, out  # only the one value changed


def test_a_slide_joints_values_are_lengths_without_an_angle_unit(tmp_path):
    model, lock = _lock_spring(tmp_path, _spring_model(slide='springref="0.5"'))
    model.write_text(_spring_model(slide='springref="0.75"'))
    code, out = _check_text(lock)
    assert code == 1 and "joint j2 spring reference (springref): was 0.5, now 0.75" in out, out


def test_an_added_or_removed_stiffness_is_reported(tmp_path):
    model, lock = _lock_spring(tmp_path, _spring_model())
    model.write_text(_spring_model('stiffness="3"'))
    code, out = _check_text(lock)
    assert code == 1 and "joint j1 stiffness: was not set, now 3" in out, out
    (tmp_path / "again").mkdir()
    model, lock = _lock_spring(tmp_path / "again", _spring_model('stiffness="3"'))
    model.write_text(_spring_model())
    code, out = _check_text(lock)
    assert code == 1 and "joint j1 stiffness: was 3, now not set" in out, out


def test_a_lock_without_these_values_keeps_its_verdict_with_one_line(tmp_path):
    model, lock = _lock_spring(tmp_path, _spring_model(_SPRUNG))
    text = re.sub(r"^  joint_springs:.*\n(?:    .*\n)*", "", lock.read_text(), flags=re.M)
    assert "joint_springs" not in text and "joint_dynamics" in text  # a lock made before springs were recorded
    lock.write_text(text)
    model.write_text(_spring_model('stiffness="9" springref="1" ref="1"'))
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [
        x.strip()
        for x in result.output.splitlines()
        if x.strip().startswith("model/joints/dynamics:")
    ]
    assert len(lines) == 1, lines
    assert lines[0].startswith(
        "model/joints/dynamics: joint stiffness, spring reference and reference position "
        "are not in this lock, so they were not compared"
    ), lines
    old = re.sub(r"^  joint_dynamics:.*\n(?:    .*\n)*", "", text, flags=re.M)  # a 0.5.4 lock
    lock.write_text(old)
    model.write_text(_spring_model(_SPRUNG, 'damping="0.5"'))  # S10 values too: still one line
    result = runner.invoke(app, ["check", str(lock), "--all"])
    lines = [
        x for x in result.output.splitlines() if x.strip().startswith("model/joints/dynamics:")
    ]
    assert result.exit_code == 0 and len(lines) == 1, (result.output, lines)
    assert "reference position are not in this lock" in " ".join(lines[0].split()), lines


def test_a_file_that_sets_none_never_mentions_them_and_reads_as_before(tmp_path):
    model, lock = _lock_spring(tmp_path, _spring_model("", ""))
    code, out = _check_text(lock)
    old = re.sub(r"^  joint_springs:.*\n", "", lock.read_text(), flags=re.M)
    lock.write_text(old)  # the same file, locked before springs were recorded: no entry at all
    code_old, out_old = _check_text(lock)
    assert code == code_old == 0 and out == out_old, (out, out_old)
    assert "stiffness" not in out and "reference position" not in out and "spring" not in out, out


def test_a_degree_file_and_its_radian_twin_agree_on_a_hinges_positions(tmp_path):
    deg = _spring_model('springref="30" ref="10"', angle="degree")
    model, lock = _lock_spring(tmp_path, deg)
    rad = _spring_model('springref="0.5235987755982988" ref="0.17453292519943295"')
    model.write_text(rad)
    assert _check_text(lock)[0] == 0  # the same angles in the other unit: no finding
    model.write_text(_spring_model('springref="45" ref="10"', angle="degree"))
    code, out = _check_text(lock)
    assert code == 1, out
    assert "joint j1 spring reference (springref): was 0.523599 rad, now 0.785398 rad" in out, out
    assert "reference position" not in out, out


def test_the_not_compared_line_of_an_earlier_lock_reads_in_todays_words():
    from lockwire.checks import canonical_observed

    before = "an MJCF lock does not compare tendons; actuators that drive a tendon, a site or anything but a joint; x"
    now = canonical_observed(before)
    assert now.startswith(
        "an MJCF lock does not compare tendons; sensors; equality constraints; actuators that drive"
    )
    assert canonical_observed(now) == now
    t5 = (  # the earlier wording, with and without the bare-link tail
        "an MJCF lock does not compare tendons; sensors; equality constraints; actuators that drive "
        "a tendon, a site or anything but a joint; joint anchor positions (pos); geoms, sites, "
        "cameras, lights, contacts and meshes; rotations written as axisangle, xyaxes or zaxis"
    )
    for tail in ("", "; MuJoCo computes the mass of b from geoms"):
        assert canonical_observed(t5 + tail) == (
            t5 + "; the velocities, actuator activations, mocap values and time in a saved pose" + tail
        )


def test_a_baseline_saved_with_the_s14_t5_wording_still_gives_go_with_nothing_new(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", str(TWO_LINK), "--out", "lockwire.yaml"]).exit_code == 0
    assert runner.invoke(app, ["check", "--write-baseline", "base.json"]).exit_code == 0
    base = tmp_path / "base.json"
    clause = "; the velocities, actuator activations, mocap values and time in a saved pose"
    assert clause in base.read_text()
    base.write_text(base.read_text().replace(clause, ""))  # as the earlier wording had it
    result = runner.invoke(app, ["check", "--baseline", "base.json"])
    assert result.exit_code == 0, result.output
    assert "no new findings since base.json" in " ".join(result.output.split())
