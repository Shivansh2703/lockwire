"""A lock made from a URDF, a MuJoCo file or an SDF is compared with a copy in any of the
three, torque limits included. Fixtures in fixtures/model_copies_pairings/: one small arm written
three times that agree (joint j1, torque limit 10 N*m); a torque difference is made by editing the text.
"""

import re

import pytest
from conftest import FIXTURES
from typer.testing import CliRunner

from lockwire.cli import app

SRC = FIXTURES / "model_copies_pairings"
FORMATS = {"urdf": "arm.urdf", "mujoco": "arm.xml", "sdf": "arm.sdf"}
TORQUE = {  # how each format writes the 10 N*m limit
    "arm.urdf": 'effort="10"',
    "arm.xml": 'forcerange="-10 10"',
    "arm.sdf": "<effort>10</effort>",
}


def _with_torque(text, name, value):
    return text.replace(TORQUE[name], TORQUE[name].replace("10", str(value)))


def _lock_listing(tmp_path, lock_src, copy_name):
    lock = tmp_path / "lockwire.yaml"
    start = CliRunner().invoke(app, ["start", str(tmp_path / lock_src), "--out", str(lock)])
    assert start.exit_code == 0, start.output
    # `start` now lists a copy it finds beside the model itself: the test sets the list by hand
    bare = re.sub(r"^  other_files:\n(?:\s*- .*\n)*", "", lock.read_text(), flags=re.M)
    listed = re.sub(r"^model:\n", f"model:\n  other_files:\n  - {copy_name}\n", bare, count=1, flags=re.M)
    lock.write_text(listed)
    result = CliRunner().invoke(app, ["check", str(lock)])
    return result.exit_code, result.output


def _run(tmp_path, lock_fmt, copy_fmt, torque=None):
    lock_src, copy_src = FORMATS[lock_fmt], FORMATS[copy_fmt]
    (tmp_path / lock_src).write_text((SRC / lock_src).read_text())
    text = (SRC / copy_src).read_text()
    (tmp_path / ("copy_" + copy_src)).write_text(
        text if torque is None else _with_torque(text, copy_src, torque)
    )
    return _lock_listing(tmp_path, lock_src, "copy_" + copy_src)


PAIRS = [(a, b) for a in FORMATS for b in FORMATS]


@pytest.mark.parametrize(("lock_fmt", "copy_fmt"), PAIRS)
def test_every_pairing_agrees_on_the_agreeing_files(tmp_path, lock_fmt, copy_fmt):
    code, out = _run(tmp_path, lock_fmt, copy_fmt)
    assert code == 0, out
    assert out.count("agrees with the lock") == 1
    assert "not compared yet" not in out and "VIOLATION" not in out


@pytest.mark.parametrize(("lock_fmt", "copy_fmt"), PAIRS)
def test_every_pairing_catches_one_torque_difference(tmp_path, lock_fmt, copy_fmt):
    code, out = _run(tmp_path, lock_fmt, copy_fmt, torque=50)
    assert code == 1 and "NO-GO" in out, out
    assert out.count("/j1/effort") == 1
    assert " says 50 N*m" in out and "the lock says 10 N*m" in out and "sim file" not in out
    assert "agrees with the lock" not in out


def test_spec_case_a_mujoco_lock_with_a_urdf_copy_compares_torque(tmp_path):
    code, out = _run(tmp_path, "mujoco", "urdf", torque=50)
    assert code == 1 and "copy_arm.urdf says 50 N*m" in out


def test_spec_case_a_mujoco_lock_with_a_mujoco_copy_at_50_against_5(tmp_path):
    xml = (SRC / "arm.xml").read_text()
    (tmp_path / "arm.xml").write_text(xml.replace("-10 10", "-5 5"))
    (tmp_path / "copy.xml").write_text(xml.replace("-10 10", "-50 50"))
    code, out = _lock_listing(tmp_path, "arm.xml", "copy.xml")
    assert code == 1
    assert "copy.xml says 50 N*m" in out and "the lock says 5 N*m" in out


def test_a_limit_on_one_side_only_is_one_not_scored_line_never_a_violation(tmp_path):
    xml = re.sub(r"<actuator>.*</actuator>", "", (SRC / "arm.xml").read_text())
    (tmp_path / "arm.xml").write_text(xml)
    (tmp_path / "copy.urdf").write_text((SRC / "arm.urdf").read_text())
    code, out = _lock_listing(tmp_path, "arm.xml", "copy.urdf")
    assert code == 0 and "VIOLATION" not in out
    assert out.count("the lock has no torque limit for j1; the file says 10") == 1


def test_a_copy_is_held_to_the_torque_the_lock_recorded_not_the_model_file_as_it_is_now(tmp_path):
    xml = (SRC / "arm.xml").read_text()
    (tmp_path / "arm.xml").write_text(xml)
    (tmp_path / "copy.xml").write_text(xml.replace("-10 10", "-50 50"))
    lock = tmp_path / "lockwire.yaml"
    assert CliRunner().invoke(app, ["start", str(tmp_path / "arm.xml"), "--out", str(lock)]).exit_code == 0
    bare = re.sub(r"^  other_files:\n(?:\s*- .*\n)*", "", lock.read_text(), flags=re.M)  # start listed it already
    lock.write_text(re.sub(r"^model:\n", "model:\n  other_files:\n  - copy.xml\n", bare, count=1, flags=re.M))
    (tmp_path / "arm.xml").write_text(xml.replace("-10 10", "-50 50"))  # edited after the lock
    out = CliRunner().invoke(app, ["check", str(lock)]).output
    assert "copies/copy.xml/model/joints/j1/effort" in out and "lock says 10 N*m" in out


def _urdf_lock_and_copy(tmp_path, lock_text, copy_text):
    (tmp_path / "lock.urdf").write_text(lock_text)
    (tmp_path / "copy.urdf").write_text(copy_text)
    return _lock_listing(tmp_path, "lock.urdf", "copy.urdf")


ARM = (SRC / "arm.urdf").read_text()


@pytest.mark.parametrize(
    "broken",
    [ARM[:150], ARM.replace('<child link="arm"/>', '<child link="nowhere"/>')],
    ids=["cut_short", "joint_child_missing"],
)
def test_a_urdf_copy_that_cannot_be_read_is_one_line_naming_the_file_never_a_crash(tmp_path, broken):
    code, out = _urdf_lock_and_copy(tmp_path, ARM, broken)
    assert code == 0, out
    assert "Traceback" not in out and "CheckCrashed" not in out
    assert out.count("copy.urdf") >= 1 and "agrees with the lock" not in out


def test_a_urdf_copy_with_effort_zero_gives_no_effort_and_is_not_compared(tmp_path):
    code, out = _urdf_lock_and_copy(tmp_path, ARM, ARM.replace('effort="10"', 'effort="0"'))
    assert code == 0 and "VIOLATION" not in out
    assert out.count("the URDF gives no effort") == 1


SLIDER = (
    '<robot name="s"><link name="base"><inertial><mass value="2"/><origin xyz="0 0 0"/>'
    '<inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial></link>'
    '<link name="car"><inertial><mass value="1"/><origin xyz="0 0 0"/>'
    '<inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial></link>'
    '<joint name="rail" type="prismatic"><parent link="base"/><child link="car"/><axis xyz="1 0 0"/>'
    '<limit lower="0" upper="1" effort="10" velocity="1"/></joint></robot>'
)


def test_a_force_difference_on_a_sliding_joint_is_worded_in_n_not_n_m(tmp_path):
    code, out = _urdf_lock_and_copy(tmp_path, SLIDER, SLIDER.replace('effort="10"', 'effort="50"'))
    assert code == 1 and out.count("/rail/effort") == 1
    assert "copy.urdf says 50 N," in out and "the lock says 10 N" in out
    assert "N*m" not in out


def _link(name, mass):
    return (
        f'<link name="{name}"><inertial><mass value="{mass}"/><origin xyz="0 0 0"/>'
        '<inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial></link>'
    )


GRIPPER = (
    '<robot name="g">' + _link("b", 2) + _link("f1", 0.1) + _link("f2", 0.1)
    + '<joint name="lead" type="prismatic"><parent link="b"/><child link="f1"/><axis xyz="1 0 0"/>'
    '<limit lower="0" upper="0.04" effort="20" velocity="1"/></joint>'
    '<joint name="follow" type="prismatic"><parent link="b"/><child link="f2"/><axis xyz="1 0 0"/>'
    '<limit lower="0" upper="0.04" effort="20" velocity="1"/><mimic joint="lead" multiplier="1"/></joint></robot>'
)


def test_a_mimic_joint_in_a_urdf_copy_is_compared_like_any_other_joint(tmp_path):
    (tmp_path / "same").mkdir()
    (tmp_path / "other").mkdir()
    code, out = _urdf_lock_and_copy(tmp_path / "same", GRIPPER, GRIPPER)
    assert code == 0 and out.count("copy.urdf agrees with the lock") == 1
    code, out = _urdf_lock_and_copy(tmp_path / "other", GRIPPER, GRIPPER.replace('effort="20" velocity="1"/><mimic', 'effort="35" velocity="1"/><mimic'))
    assert code == 1 and out.count("/follow/effort") == 1
    assert "copy.urdf says 35 N," in out and "the lock says 20 N" in out and "/lead/" not in out


def test_a_xacro_copy_says_what_it_is_and_what_to_do(tmp_path):
    (tmp_path / "lock.urdf").write_text(ARM)
    (tmp_path / "copy.xacro").write_text(ARM)
    code, out = _lock_listing(tmp_path, "lock.urdf", "copy.xacro")
    assert code == 0 and "agrees with the lock" not in out
    assert out.count("copy.xacro is a xacro file, and Lockwire compares a copy only when it is a URDF, MuJoCo or SDF file") == 1
    assert "expand it to a URDF and list that file instead" in out


@pytest.mark.parametrize("copy_name", ["arm.urdf", "arm.xml", "arm.sdf"])
def test_a_copys_finding_never_says_sim_file_and_its_run_line_runs(tmp_path, monkeypatch, copy_name):
    import json
    import shlex

    from lockwire import api

    monkeypatch.chdir(tmp_path)
    (tmp_path / "lock").mkdir()
    (tmp_path / "old").mkdir()
    (tmp_path / "lock/arm.urdf").write_text((SRC / "arm.urdf").read_text())
    (tmp_path / f"old/{copy_name}").write_text(_with_torque((SRC / copy_name).read_text(), copy_name, 50))
    run = lambda *a: CliRunner().invoke(app, list(a))  # noqa: E731
    assert run("start", "lock/arm.urdf", "--out", "lock/lockwire.yaml", "--add-copy", f"old/{copy_name}").exit_code == 0
    text = run("check", "lock/lockwire.yaml")
    run("check", "lock/lockwire.yaml", "--json", "doc.json")
    forms = {
        "text": text.output,
        "json": (tmp_path / "doc.json").read_text(),
        "csv": run("check", "lock/lockwire.yaml", "--format", "csv").output,
        "annotation": run("check", "lock/lockwire.yaml", "--format", "github").output,
        "page": json.dumps(api.page(tmp_path / "lock/lockwire.yaml")),
    }
    assert text.exit_code == 1 and f"old/{copy_name} says 50" in text.output
    for form, said in forms.items():
        assert "sim file" not in said.lower(), form
    line = next(x for x in text.output.splitlines() if x.startswith("  run: "))[len("  run: ") :]
    args = shlex.split(line)
    again = run(*args[args.index("check") :])  # exactly as printed, from where the report was printed
    assert again.exit_code == 1 and f"copies/../old/{copy_name}/" in again.output
