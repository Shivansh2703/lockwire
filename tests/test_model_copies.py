"""A lock's `model.other_files` are compared with the lock by every `lockwire check`.

Fixtures in fixtures/model_copies/: `lockwire.yaml` (made from arm.urdf, no copies listed),
`arm.xml` (MuJoCo, agrees), `arm_heavy.xml` (arm mass 1.8 kg against 1.5), `floating.xml`
(a MuJoCo robot with a floating base), `golden_check_no_copies.txt` (what `check` printed on
the lock before copies existed).
"""

import re
import shutil

from conftest import FIXTURES
from typer.testing import CliRunner

from lockwire.cli import app

SRC = FIXTURES / "model_copies"


def _check(tmp_path, *copies, lock=None):
    for f in SRC.iterdir():
        shutil.copy(f, tmp_path / f.name)
    path = tmp_path / "lockwire.yaml"
    if lock is not None:
        path = lock
    if copies:
        listed = "".join(f"  - {c}\n" for c in copies)
        # `start` now lists a copy it finds beside the model itself: the test sets the list by hand
        text = re.sub(r"^  other_files:\n(?:\s*- .*\n)*", "", path.read_text(), flags=re.M)
        path.write_text(text.replace("model:\n", f"model:\n  other_files:\n{listed}", 1))
    result = CliRunner().invoke(app, ["check", str(path)])
    return result.exit_code, result.output


def test_a_copy_with_a_different_mass_is_no_go_naming_file_link_and_both_numbers(tmp_path):
    code, out = _check(tmp_path, "arm_heavy.xml")
    assert code == 1 and "NO-GO" in out
    assert "copies/arm_heavy.xml/model/links/arm/mass" in out
    assert "1.8 kg" in out and "lock says 1.5 kg" in out
    assert "agrees with the lock" not in out


def test_an_identical_copy_agrees_in_one_line_with_no_added_part_not_scored(tmp_path):
    code, out = _check(tmp_path, "arm.xml")
    assert code == 0 and out.count("arm.xml agrees with the lock") == 1
    # a lock made from a MuJoCo file holds a world link and a floating joint of its own
    start = CliRunner().invoke(app, ["start", str(SRC / "floating.xml"), "--out", str(tmp_path / "m.yaml")])
    assert start.exit_code == 0
    code, out = _check(tmp_path, "floating.xml", lock=tmp_path / "m.yaml")
    assert code == 0 and out.count("floating.xml agrees with the lock") == 1
    assert "has no match" not in out and "world" not in out


def test_with_two_copies_only_the_differing_one_is_named(tmp_path):
    code, out = _check(tmp_path, "arm.xml", "arm_heavy.xml")
    assert code == 1
    assert "copies/arm_heavy.xml/" in out and "copies/arm.xml/" not in out
    assert "arm.xml agrees with the lock" in out and "arm_heavy.xml agrees" not in out


def test_no_list_or_an_empty_list_prints_what_check_printed_before(tmp_path):
    golden = (SRC / "golden_check_no_copies.txt").read_text()
    assert _check(tmp_path) == (0, golden)
    path = tmp_path / "lockwire.yaml"
    path.write_text(path.read_text().replace("model:\n", "model:\n  other_files: []\n", 1))
    result = CliRunner().invoke(app, ["check", str(path)])
    assert (result.exit_code, result.output) == (0, golden)


def test_a_urdf_copy_is_compared_now(tmp_path):  # was a "not compared yet" line
    code, out = _check(tmp_path, "arm.urdf")
    assert code == 0 and out.count("arm.urdf agrees with the lock") == 1
    assert "not compared yet" not in out


def _lock_of(tmp_path, model):
    """A lock made from one of the fixtures, in its own file."""
    out = tmp_path / "made.yaml"
    assert CliRunner().invoke(app, ["start", str(SRC / model), "--out", str(out)]).exit_code == 0
    return out


def test_a_copy_with_an_extra_body_is_not_scored_and_never_agrees(tmp_path):
    code, out = _check(tmp_path, "extra.xml")
    assert code == 0
    assert out.count("not compared: extra.xml has body camera that the lock does not have") == 1
    assert "extra.xml: 13 values compared and equal; 1 extra in the file (below)" in out
    result = CliRunner().invoke(app, ["check", str(tmp_path / "lockwire.yaml"), "--strict"])
    assert result.exit_code == 3


def test_a_link_the_copy_names_otherwise_is_not_found_and_never_agrees(tmp_path):
    code, out = _check(tmp_path, "renamed.xml")
    assert code == 0
    assert out.count("not compared: renamed.xml does not have link arm") == 1
    assert "renamed.xml: 8 values compared and equal; 1 link not found, 1 extra in the file (below)" in out


def test_fixed_joints_and_a_massless_frame_missing_from_the_copy_are_not_reported(tmp_path):
    code, out = _check(tmp_path, "frame.xml", lock=_lock_of(tmp_path, "frame.urdf"))
    assert code == 0 and out.count("frame.xml agrees with the lock (13 values compared)") == 1
    assert "tool0" not in out and "t_mount" not in out and "not compared" not in out


def test_a_massive_fixed_link_merged_into_its_parent_compares_as_the_sum(tmp_path):
    code, out = _check(tmp_path, "merge_ok.xml", lock=_lock_of(tmp_path, "merge.urdf"))
    assert code == 0 and "VIOLATION" not in out
    assert "merge_ok.xml: 9 values compared and equal; 1 merged body: centre of mass and inertia not compared (below)" in out
    assert out.count("not compared: body 'base' holds imu, sensor as well") == 1


def test_a_merged_body_with_the_wrong_summed_mass_is_one_violation_naming_the_sum(tmp_path):
    code, out = _check(tmp_path, "merge_bad.xml", lock=_lock_of(tmp_path, "merge.urdf"))
    assert code == 1 and out.count("merge_bad.xml says 2.3 kg, expected the lock's base, imu and sensor together say 2.5 kg") == 1


def test_a_copy_missing_a_moving_joint_is_no_go_naming_file_and_joint(tmp_path):
    code, out = _check(tmp_path, "missing_joint.xml")
    assert code == 1 and "NO-GO" in out
    assert out.count("missing_joint.xml has no joint j1") == 1
    assert "missing_joint.xml: 5 values compared and equal; 1 joint missing (below)" in out


def test_a_free_joint_on_the_copys_root_is_not_reported(tmp_path):
    code, out = _check(tmp_path, "arm_free.xml")
    assert code == 0 and out.count("arm_free.xml agrees with the lock (13 values compared)") == 1
    assert "not compared" not in out and "extra in the file" not in out


# Where a listed copy lives, and a copy that is missing or cannot be read

_OUTSIDE = "Note: this lock reads its model from outside its folder ("


def _locked_in(tmp_path):
    """A lock in tmp_path/lock with the fixtures beside it and the copies also one folder up."""
    (tmp_path / "lock").mkdir()
    for f in SRC.iterdir():
        shutil.copy(f, tmp_path / "lock" / f.name)
        shutil.copy(f, tmp_path / f.name)
    return tmp_path / "lock" / "lockwire.yaml"


def test_a_copy_outside_the_lock_folder_is_read_with_one_line_naming_it(tmp_path):
    lock = _locked_in(tmp_path)
    code, out = _check(tmp_path, "../arm_heavy.xml", lock=lock)
    assert code == 1 and out.count(_OUTSIDE + "../arm_heavy.xml)") == 1
    assert "1.8 kg" in out  # still read and compared


def test_an_absolute_copy_is_read_as_the_locks_own_absolute_model_is(tmp_path):
    lock = _locked_in(tmp_path)
    code, out = _check(tmp_path, str(tmp_path / "arm.xml"), lock=lock)
    assert code == 0 and out.count(_OUTSIDE + str(tmp_path / "arm.xml") + ")") == 1
    assert "arm.xml agrees with the lock" in out


def test_a_missing_copy_is_one_not_scored_line_and_the_rest_still_runs(tmp_path):
    line = "not compared: nope.xml was not found"
    code, out = _check(tmp_path, "nope.xml", "arm_heavy.xml")
    assert code == 1 and out.count(line) == 1 and "1.8 kg" in out  # the other copy still ran
    code, out = _check(tmp_path, "nope.xml", "arm.xml")
    assert code == 0 and out.count(line) == 1 and "arm.xml agrees with the lock" in out
    result = CliRunner().invoke(app, ["check", str(tmp_path / "lockwire.yaml"), "--strict"])
    assert result.exit_code == 3 and line in result.output


def test_a_copy_that_is_not_xml_is_one_not_scored_line_never_a_traceback(tmp_path):
    for name, data in (("empty.xml", b""), ("binary.xml", bytes(range(256))),
                       ("half.xml", b"<mujoco><worldbody><body name=")):  # fmt: skip
        (tmp_path / name).write_bytes(data)
        code, out = _check(tmp_path, name)
        assert code == 0 and "Traceback" not in out, name
        assert out.count(f"not compared: {name} is not a readable XML model file") == 1, name


def test_a_copy_over_the_size_limit_is_one_not_scored_line(tmp_path):
    from lockwire.schema import MAX_MODEL_BYTES

    big = SRC.joinpath("arm.xml").read_bytes() + b" " * MAX_MODEL_BYTES
    (tmp_path / "big.xml").write_bytes(big)
    code, out = _check(tmp_path, "big.xml")
    assert code == 0 and out.count("not compared: big.xml is over the 1 MB model size limit") == 1


def test_a_copy_of_another_robot_is_one_line_not_a_wall_of_joint_lines(tmp_path):
    code, out = _check(tmp_path, "other_robot.xml")
    assert code == 0
    assert out.count("not compared: other_robot.xml has none of the lock's joints by name") == 1
    assert "has no joint" not in out and "q9" not in out


def _github(tmp_path, *copies, monkeypatch):
    for f in SRC.iterdir():
        shutil.copy(f, tmp_path / f.name)
    path = tmp_path / "lockwire.yaml"
    listed = "".join(f"  - {c}\n" for c in copies)
    path.write_text(path.read_text().replace("model:\n", f"model:\n  other_files:\n{listed}", 1))
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["check", str(path), "--format", "github"])
    return result.exit_code, [line for line in result.output.splitlines() if line.startswith("::")]


def test_github_output_names_a_differing_copy_file(tmp_path, monkeypatch):
    code, lines = _github(tmp_path, "arm_heavy.xml", monkeypatch=monkeypatch)
    errors = [x for x in lines if x.startswith("::error")]
    assert code == 1 and len(errors) == 1
    assert "file=arm_heavy.xml" in errors[0]  # the annotation lands on the copy
    assert "copies/arm_heavy.xml/model/links/arm/mass" in errors[0]


def test_github_output_for_a_missing_copy_is_no_error(tmp_path, monkeypatch):
    code, lines = _github(tmp_path, "gone.xml", monkeypatch=monkeypatch)
    assert code == 0 and not [x for x in lines if x.startswith("::error")]
    assert any("not scored" in x for x in lines)


def test_github_output_for_an_agreeing_copy_is_no_error(tmp_path, monkeypatch):
    code, lines = _github(tmp_path, "arm.xml", monkeypatch=monkeypatch)
    assert code == 0 and not [x for x in lines if x.startswith("::error")]


def test_github_annotation_lands_on_the_copy_from_another_folder(tmp_path, monkeypatch):
    sub = tmp_path / "sub"
    sub.mkdir()
    for f in SRC.iterdir():
        shutil.copy(f, sub / f.name)
    lock = sub / "lockwire.yaml"
    lock.write_text(lock.read_text().replace("model:\n", "model:\n  other_files:\n  - arm_heavy.xml\n", 1))
    monkeypatch.chdir(tmp_path)  # the repository root, not the lock's folder
    result = CliRunner().invoke(app, ["check", "sub/lockwire.yaml", "--format", "github"])
    errors = [x for x in result.output.splitlines() if x.startswith("::error")]
    assert len(errors) == 1 and "file=sub/arm_heavy.xml" in errors[0]


def test_two_copies_with_the_same_difference_each_get_their_own_line(tmp_path):
    for f in SRC.iterdir():
        shutil.copy(f, tmp_path / f.name)
    shutil.copy(SRC / "arm_heavy.xml", tmp_path / "arm_heavy2.xml")
    lock = tmp_path / "lockwire.yaml"
    listed = "  other_files:\n  - arm_heavy.xml\n  - arm_heavy2.xml\n"
    lock.write_text(lock.read_text().replace("model:\n", "model:\n" + listed, 1))
    out = CliRunner().invoke(app, ["check", str(lock)]).output
    assert out.count("copies/arm_heavy.xml/model/links/arm/mass") == 1
    assert out.count("copies/arm_heavy2.xml/model/links/arm/mass") == 1
    assert "2 findings (first" not in out
    rows = CliRunner().invoke(app, ["check", str(lock), "--format", "csv"]).output
    assert "arm_heavy.xml" in rows and "arm_heavy2.xml" in rows


def test_equal_findings_that_are_not_about_a_copy_still_print_once_with_a_count():
    from io import StringIO

    from rich.console import Console

    from lockwire.report import Finding, _render_finding_groups

    fs = [
        (Finding(severity="warning", quantity=f"model/joints/j{i}/velocity", observed="velocity 1000 rad/s", expected="at most 10 rad/s", action="lower it"),)
        for i in range(3)
    ]
    buf = StringIO()
    _render_finding_groups(fs, Console(file=buf, width=200))
    assert buf.getvalue().count("3 findings (first: model/joints/j0/velocity)") == 1


def test_two_copies_with_one_base_name_in_different_folders_each_get_their_own_line(tmp_path):
    for f in SRC.iterdir():
        shutil.copy(f, tmp_path / f.name)
    names = []
    for d in ("d1", "d2"):
        (tmp_path / d).mkdir()
        shutil.copy(SRC / "arm_heavy.xml", tmp_path / d / "same.xml")
        names.append(str(tmp_path / d / "same.xml"))
    lock = tmp_path / "lockwire.yaml"
    listed = "".join(f"  - {n}\n" for n in names)
    lock.write_text(lock.read_text().replace("model:\n", "model:\n  other_files:\n" + listed, 1))
    out = CliRunner().invoke(app, ["check", str(lock)]).output
    assert "2 findings (first" not in out
    assert out.count("/model/links/arm/mass") == 2
