"""`lockwire check-sim <run folder>`: a training run's settings read as plain data and compared
with the lock by joint name. Fixtures in fixtures/policy_run/ are hand-written."""

import builtins
import json
import os
import re
import shlex
import shutil
import time
from pathlib import Path  # noqa: F401

import pytest
from conftest import FIXTURES
from typer.testing import CliRunner

from lockwire.cli import app
from lockwire.policy_handoff import not_compared_line, read_settings

RUN = FIXTURES / "policy_run"
ENV = (RUN / "params" / "env.yaml").read_text()


@pytest.fixture(scope="module")
def lock(tmp_path_factory):
    out = tmp_path_factory.mktemp("lock") / "lockwire.yaml"
    result = CliRunner().invoke(app, ["start", str(RUN / "tiny_biped.urdf"), "--out", str(out)])
    assert result.exit_code == 0, result.output
    return out


def _folder(tmp_path, env=ENV):
    (tmp_path / "run" / "params").mkdir(parents=True)
    (tmp_path / "run" / "params" / "env.yaml").write_text(env)
    return tmp_path / "run"


def _check(folder, lock):
    result = CliRunner().invoke(app, ["check-sim", str(folder), "--lock", str(lock)])
    return result.exit_code, result.output


def _doc(folder, lock):
    result = CliRunner().invoke(app, ["check-sim", str(folder), "--lock", str(lock), "--json", "-"])
    return result.exit_code, json.loads(result.stdout)


def test_a_matching_run_is_go_and_ends_with_what_was_not_compared(tmp_path, lock):
    code, out = _check(_folder(tmp_path), lock)
    assert code == 0
    assert out.rstrip().splitlines()[-1] == not_compared_line()
    assert "motor order" in out and "observation order" in out and "the deploy file" in out


def test_the_last_line_also_ends_a_failing_run(tmp_path, lock):
    code, out = _check(_folder(tmp_path, ENV.replace(".*_hip_.*", "r_hip_.*")), lock)
    assert code == 1 and out.rstrip().splitlines()[-1] == not_compared_line()


def test_a_pattern_that_matches_no_joint_is_a_violation_naming_pattern_and_group(tmp_path, lock):
    code, doc = _doc(_folder(tmp_path, ENV.replace(".*_hip_.*", "r_hip_.*")), lock)
    assert code == 1 and doc["verdict"] == "NO-GO"
    (bad,) = [f for f in doc["findings"] if f["severity"] == "violation"]
    assert "'r_hip_.*'" in bad["observed"] and "'hips'" in bad["observed"]
    assert "matches no joint in the lock" in bad["observed"]


def test_a_moving_joint_no_group_covers_is_named_in_one_note_never_a_fixed_joint(tmp_path, lock):
    code, doc = _doc(_folder(tmp_path, ENV.replace("[l_knee_pitch, l_ankle_pitch]", "[l_knee_pitch]")), lock)
    assert code == 0 and doc["verdict"] == "GO"
    (note,) = [f for f in doc["findings"] if f["quantity"] == "policy/env/uncovered_joints"]
    assert note["severity"] == "not_scored"
    assert "l_ankle_pitch" in note["observed"] and "tag_mount" not in note["observed"]


def test_a_tuple_tag_is_read_as_a_plain_list_and_raises_no_note(tmp_path, lock):
    data, unbuilt = read_settings(_folder(tmp_path) / "params" / "env.yaml")
    assert data["scene"]["robot"]["init_state"]["pos"] == [0.0, 0.0, 0.5]
    assert unbuilt == []
    _, doc = _doc(_folder(tmp_path / "again"), lock)
    assert not [f for f in doc["findings"] if "tag" in f["observed"]]


def test_a_tag_that_would_run_a_command_runs_nothing_and_its_key_is_named(tmp_path, lock):
    marker = tmp_path / "ran"
    evil = ENV.replace(
        "armature: null",
        f"armature: !!python/object/apply:os.system [\"touch {marker}\"]",
        1,
    )
    code, doc = _doc(_folder(tmp_path, evil), lock)
    assert not marker.exists()
    (note,) = [f for f in doc["findings"] if f["severity"] == "not_scored" and "tag" in f["observed"]]
    assert "scene.robot.actuators.hips.armature" in note["observed"]
    assert code == 0  # the rest was still compared


def test_the_slow_pattern_is_not_matched_and_is_named(tmp_path, lock):
    start = time.monotonic()
    code, doc = _doc(_folder(tmp_path, ENV.replace(".*_hip_.*", "(a+)+$")), lock)
    assert time.monotonic() - start < 10
    (note,) = [f for f in doc["findings"] if "not a plain joint-name pattern" in f["observed"]]
    assert "(a+)+$" in note["observed"]
    assert not [f for f in doc["findings"] if f["severity"] == "violation"]


def test_a_file_over_the_size_limit_is_refused_by_name(tmp_path, lock):
    folder = _folder(tmp_path, ENV + "# pad\n" * 200_000)
    code, out = _check(folder, lock)
    assert code == 2 and "is too large" in out and "env.yaml" in out and "the limit is" in out


def test_a_file_that_is_not_yaml_is_one_plain_line(tmp_path, lock):
    code, out = _check(_folder(tmp_path, "a: [1, 2\nb: {"), lock)
    assert code == 2 and "is not valid YAML" in out and "Traceback" not in out


def test_a_pkl_beside_the_settings_is_never_opened(tmp_path, lock, monkeypatch):
    folder = _folder(tmp_path)
    pkl = folder / "params" / "env.pkl"
    pkl.write_bytes(b"cos\nsystem\n(S'touch never'\ntR.")
    seen = []
    real_open, real_stat = builtins.open, os.stat

    def spy_open(file, *a, **k):
        seen.append(str(file))
        return real_open(file, *a, **k)

    def spy_stat(path, *a, **k):
        seen.append(str(path))
        return real_stat(path, *a, **k)

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(os, "stat", spy_stat)
    code, _ = _check(folder, lock)
    monkeypatch.undo()
    assert code == 0 and not [p for p in seen if p.endswith(".pkl")]


def test_a_folder_without_settings_says_which_file_it_looked_for(tmp_path, lock):
    (tmp_path / "empty").mkdir()
    code, out = _check(tmp_path / "empty", lock)
    assert code == 2 and "no training settings file" in out
    assert os.path.join("empty", "params", "env.yaml") in out.replace("\n", "")


def test_pointing_at_the_params_folder_itself_works(tmp_path, lock):
    folder = _folder(tmp_path)
    code, out = _check(folder / "params", lock)
    assert code == 0 and out.rstrip().splitlines()[-1] == not_compared_line()


def test_a_model_file_path_still_goes_the_old_way(tmp_path, lock):
    shutil.copy(RUN / "tiny_biped.urdf", tmp_path / "m.urdf")
    _, out = _check(tmp_path / "m.urdf", lock)
    assert not_compared_line() not in out


# ---- torque limits and the start pose against the lock ----------------------------------
# The lock (tiny_biped.urdf): l_hip_pitch +-1.0 rad 20 N*m; l_knee_pitch 0..2.0 rad 20 N*m;
# l_ankle_pitch +-0.5 rad 10 N*m. The fixture's own numbers sit at or inside all of them.


def _violations(doc):
    return [f for f in doc["findings"] if f["severity"] == "violation"]


def _notes(doc, word):
    return [f for f in doc["findings"] if f["severity"] == "not_scored" and word in f["observed"]]


def _with(tmp_path, lock, old, new):
    assert old in ENV, old
    return _doc(_folder(tmp_path, ENV.replace(old, new, 1)), lock)


def test_a_group_limit_above_the_locks_is_no_go_naming_joint_and_both_numbers(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "effort_limit: 20.0", "effort_limit: 25.0")
    assert code == 1 and doc["verdict"] == "NO-GO"
    (bad,) = _violations(doc)
    assert "l_hip_pitch" in bad["observed"] and "25" in bad["observed"] and "N*m" in bad["observed"]
    assert "effort_limit_sim" not in bad["observed"]
    assert "20" in bad["expected"] and "N*m" in bad["expected"]


def test_a_limit_given_per_pattern_is_applied_to_the_right_joints_only(tmp_path, lock):
    code, doc = _with(
        tmp_path, lock, "effort_limit: 10.0", "effort_limit: {l_knee_pitch: 15.0, l_ankle_pitch: 12.0}"
    )
    (bad,) = _violations(doc)  # the knee's 15 is under its 20; the ankle's 12 is over its 10
    assert "l_ankle_pitch" in bad["observed"] and "l_knee_pitch" not in bad["observed"]
    assert code == 1


def test_effort_limit_sim_above_the_locks_is_named_as_that_setting(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "effort_limit: 20.0\n", "effort_limit: 20.0\n        effort_limit_sim: 30.0\n")
    (bad,) = _violations(doc)
    assert "effort_limit_sim" in bad["observed"] and "l_hip_pitch" in bad["observed"]


def test_an_equal_limit_prints_nothing(tmp_path, lock):
    code, doc = _doc(_folder(tmp_path), lock)
    assert code == 0 and doc["findings"] == []  # hips 20 = lock 20; legs 10 = ankle's 10, under knee's 20
    code, out = _check(_folder(tmp_path / "again"), lock)
    assert "N*m" not in out


def test_blank_limits_give_one_line_naming_the_joints(tmp_path, lock):
    env = ENV.replace("effort_limit: 20.0", "effort_limit: null", 1).replace(
        "effort_limit: 10.0", "effort_limit:", 1
    )
    code, doc = _doc(_folder(tmp_path, env), lock)
    assert code == 0
    (note,) = _notes(doc, "picked")
    for joint in ("l_hip_pitch", "l_knee_pitch", "l_ankle_pitch"):
        assert joint in note["observed"]
    assert "training tool" in note["observed"]


def test_a_blank_limit_beside_a_set_sim_limit_is_not_blank(tmp_path, lock):
    env = ENV.replace("effort_limit: 20.0", "effort_limit: null\n        effort_limit_sim: 20.0", 1)
    _, doc = _doc(_folder(tmp_path, env), lock)
    assert not _notes(doc, "picked") and not _violations(doc)


def test_a_lock_joint_with_no_torque_limit_gives_one_line_never_a_violation(tmp_path):
    urdf = (RUN / "tiny_biped.urdf").read_text().replace('effort="10"', 'effort="0"')
    (tmp_path / "m.urdf").write_text(urdf)
    out = tmp_path / "lw.yaml"
    assert CliRunner().invoke(app, ["start", str(tmp_path / "m.urdf"), "--out", str(out)]).exit_code == 0
    code, doc = _doc(_folder(tmp_path / "r", ENV.replace("effort_limit: 10.0", "effort_limit: {l_knee_pitch: 20.0, l_ankle_pitch: 99.0}")), out)
    assert code == 0 and not _violations(doc)
    (note,) = _notes(doc, "no torque limit")
    assert "l_ankle_pitch" in note["observed"] and "l_knee_pitch" not in note["observed"]


def test_a_start_value_outside_the_range_is_no_go_naming_joint_value_and_range(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "l_knee_pitch: 0.4", "l_knee_pitch: 2.5")
    assert code == 1
    (bad,) = _violations(doc)
    assert "l_knee_pitch" in bad["observed"] and "2.5" in bad["observed"]
    assert "0" in bad["expected"] and "2" in bad["expected"] and "rad" in bad["expected"]


def test_a_start_value_inside_the_range_prints_nothing(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "l_knee_pitch: 0.4", "l_knee_pitch: 1.99")
    assert code == 0 and doc["findings"] == []


def test_a_pattern_key_covers_several_joints(tmp_path, lock):
    code, doc = _with(
        tmp_path, lock, "{l_hip_pitch: 0.1, l_knee_pitch: 0.4, l_ankle_pitch: -0.1}", "{.*_pitch: 1.5}"
    )
    bad = _violations(doc)  # 1.5 is over the hip's 1.0 and the ankle's 0.5; inside the knee's 0..2
    joints = sorted(j for f in bad for j in ("l_hip_pitch", "l_knee_pitch", "l_ankle_pitch") if j in f["observed"])
    assert joints == ["l_ankle_pitch", "l_hip_pitch"] and len(bad) == 2


def test_a_start_key_that_covers_no_joint_is_reported_like_a_pattern_that_matches_none(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "l_ankle_pitch: -0.1", "r_ankle_pitch: -0.1")
    (bad,) = _violations(doc)
    assert code == 1 and "'r_ankle_pitch'" in bad["observed"] and "matches no joint in the lock" in bad["observed"]


def test_two_start_keys_that_disagree_on_one_joint_are_not_compared(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "l_knee_pitch: 0.4", "l_knee_pitch: 0.4, .*_knee_.*: 5.0")
    assert code == 0 and not _violations(doc)  # 5.0 is out of range but is not compared
    (note,) = _notes(doc, "different start values")
    assert "l_knee_pitch" in note["observed"]


def test_a_start_value_that_is_not_a_number_is_one_line_naming_the_key(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "l_knee_pitch: 0.4", "l_knee_pitch: high")
    assert code == 0 and not _violations(doc)
    (note,) = _notes(doc, "not a plain number")
    assert "init_state.joint_pos.l_knee_pitch" in note["observed"]


def test_a_limit_that_is_a_list_is_one_line_naming_the_key(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "effort_limit: 20.0", "effort_limit: [20.0, 30.0]")
    assert code == 0 and not _violations(doc)
    (note,) = _notes(doc, "not a plain number")
    assert "actuators.hips.effort_limit" in note["observed"]


def test_a_start_key_outside_the_pattern_form_is_not_matched_and_is_named(tmp_path, lock):
    code, doc = _with(tmp_path, lock, "l_ankle_pitch: -0.1", "'(a+)+$': 9.0")
    (note,) = _notes(doc, "not a plain joint-name pattern")
    assert "(a+)+$" in note["observed"] and not _violations(doc)


def test_the_last_line_names_speed_limits_and_no_longer_torque_limits_or_the_start_pose():
    line = not_compared_line()
    assert "speed limits" in line and "torque limits" not in line and "the start pose" not in line


# ---- patterns, caps and refusals ------------------------------------------------------------


def _pattern_note(doc, pat):
    return [f for f in doc["findings"] if "not a plain joint-name pattern" in f["observed"] and pat in f["observed"]]


@pytest.mark.parametrize(
    "pat", [".?" * 40 + "b", ".*.*.*" + "(a|aa)" * 15 + "b"], ids=["forty optional dots", "fifteen alternations"]
)
def test_a_pattern_with_too_many_repeats_or_alternations_is_one_line_and_not_matched(tmp_path, lock, pat):
    start = time.monotonic()
    code, doc = _doc(_folder(tmp_path, ENV.replace(".*_hip_.*", pat)), lock)
    assert time.monotonic() - start < 5
    (note,) = _pattern_note(doc, pat[:20])
    assert note["severity"] == "not_scored" and not _violations(doc)


def test_the_nastiest_pattern_the_guard_allows_matches_a_long_name_fast():
    import re as _re

    from lockwire import policy_handoff as ph

    nasty = ".*" * ph._MAX_REPEATS + "(aa|ab|ba|bb)" * ph._MAX_GROUPS + "b"
    assert ph.plain_pattern(nasty)
    name = "a" * ph._MAX_NAME
    start = time.perf_counter()
    assert _re.compile(nasty).fullmatch(name) is None
    assert time.perf_counter() - start < 0.5  # measured about 0.05 s; the bound is generous for a busy machine
    assert not ph.plain_pattern(nasty + ".*") and not ph.plain_pattern(nasty + "(a|b)")
    for real in (".*_hip_.*", ".*_ankle_(pitch|roll)_joint", "(left|right)_.*_[xy]", "l_knee_pitch"):
        assert ph.plain_pattern(real)


def test_a_file_with_very_many_values_is_refused_before_it_is_built(tmp_path, lock, monkeypatch):
    from ruamel.yaml import YAML

    def never(*a, **k):
        raise AssertionError("the whole file was composed")

    monkeypatch.setattr(YAML, "compose", never)
    code, out = _check(_folder(tmp_path, "a:\n" + "- 1\n" * 60_000), lock)
    assert code == 2 and "too many values" in out and "env.yaml" in out


def test_the_size_limit_is_that_of_a_settings_file_not_a_model(tmp_path, lock):
    code, out = _check(_folder(tmp_path, ENV + "# pad\n" * 60_000), lock)  # about 360 KB
    assert code == 2 and "is too large" in out


def test_a_pkl_is_never_read_by_any_path(tmp_path, lock, monkeypatch):
    import io

    folder = _folder(tmp_path)
    pkl = folder / "params" / "env.pkl"
    pkl.write_bytes(b"\xff\xfe\x00not any format")
    pkl.chmod(0)
    seen = []
    real_io_open, real_os_open, real_stat = io.open, os.open, os.stat
    real_scandir, real_listdir = os.scandir, os.listdir

    def spy(real):
        def inner(target, *a, **k):
            seen.append(str(target))
            return real(target, *a, **k)

        return inner

    for owner, name, real in (
        (io, "open", real_io_open),
        (os, "open", real_os_open),
        (os, "stat", real_stat),
        (os, "scandir", real_scandir),
        (os, "listdir", real_listdir),
    ):
        monkeypatch.setattr(owner, name, spy(real))
    try:
        code, _ = _check(folder, lock)
    finally:
        monkeypatch.undo()
        pkl.chmod(0o600)
    assert code == 0 and not [p for p in seen if p.endswith(".pkl")]


def test_a_settings_file_that_is_a_link_is_refused_in_one_line(tmp_path, lock):
    folder = _folder(tmp_path)
    (folder / "params" / "env.yaml").unlink()
    (tmp_path / "other.pkl").write_bytes(b"not text")
    (folder / "params" / "env.yaml").symlink_to(tmp_path / "other.pkl")
    code, out = _check(folder, lock)
    assert code == 2 and "is a link" in out and "Traceback" not in out and len(out.strip().splitlines()) <= 3


def test_a_pattern_that_only_matches_the_start_of_a_name_does_not_cover_it(tmp_path, lock):
    code, doc = _with(tmp_path, lock, ".*_hip_.*", "l_hip")  # a whole-name match is needed
    (bad,) = _violations(doc)
    assert "'l_hip'" in bad["observed"] and "matches no joint in the lock" in bad["observed"]


def test_a_tagged_key_is_one_line_naming_it(tmp_path, lock):
    _, doc = _with(tmp_path, lock, "      pos:", "      !!python/object:os.system sneaky: 1\n      pos:")
    (note,) = _notes(doc, "sneaky")
    assert "key" in note["observed"] and "tag" in note["observed"]


def test_a_merge_key_is_one_line_and_not_followed(tmp_path, lock):
    _, doc = _with(tmp_path, lock, "      hips:", "      base: &b {effort_limit: 99.0}\n      hips:\n        <<: *b")
    (note,) = _notes(doc, "merge key")
    assert "actuators" in note["observed"]


def test_a_duplicate_key_is_one_line_naming_it(tmp_path, lock):
    _, doc = _with(tmp_path, lock, "        stiffness: 40.0", "        stiffness: 40.0\n        stiffness: 41.0")
    (note,) = _notes(doc, "appears twice")
    assert "stiffness" in note["observed"]


@pytest.mark.parametrize("raw", ["utf-16", "nul"])
def test_a_utf16_file_or_a_nul_byte_says_it_is_not_plain_text_yaml(tmp_path, lock, raw):
    folder = _folder(tmp_path)
    path = folder / "params" / "env.yaml"
    path.write_bytes(ENV.encode("utf-16") if raw == "utf-16" else ENV.encode() + b"\x00")
    code, out = _check(folder, lock)
    assert code == 2 and "not plain text YAML" in out and "UTF-8" in out


def test_the_mcp_tool_says_it_also_takes_a_training_run_folder():
    import inspect

    import lockwire.mcp_server as m

    source = inspect.getsource(m)
    start = source.index("def check_sim_config")
    assert "training run folder" in source[start : start + 1200]


# ---- the deploy file against the training settings ---------------------------------------

DEPLOY = (RUN / "params" / "deploy.yaml").read_text()
HAND = RUN / "params" / "handwritten" / "deploy.yaml"
NO_NAMES = ENV.replace("    joint_sdk_names: [l_hip_pitch, l_knee_pitch, l_ankle_pitch]\n", "")


def _both(tmp_path, deploy=DEPLOY, env=ENV):
    folder = _folder(tmp_path, env)
    if deploy is not None:
        (folder / "params" / "deploy.yaml").write_text(deploy)
    return folder


def _go(args):
    result = CliRunner().invoke(app, ["check-sim", *map(str, args), "--json", "-"])
    try:
        doc = json.loads(result.stdout)
    except ValueError:
        doc = None
    return result.exit_code, doc, result.output


def _hand(tmp_path, lock, text=None, env=ENV):
    deploy = tmp_path / "hand.yaml"
    deploy.write_text(HAND.read_text() if text is None else text)
    return _go([_folder(tmp_path, env), "--lock", lock, "--deploy", deploy])


def _hv(doc):
    return [f for f in _violations(doc) if f["quantity"].startswith("policy/deploy")]


def test_a_matching_run_folder_with_a_deploy_file_is_go_and_the_last_line_drops_the_deploy_file(tmp_path, lock):
    code, doc, _ = _go([_both(tmp_path), "--lock", lock])
    assert code == 0 and doc["verdict"] == "GO" and not _violations(doc)
    assert doc["not_compared_line"] == not_compared_line(deploy_read=True)
    assert "the deploy file" not in doc["not_compared_line"]
    assert "motor order" in doc["not_compared_line"] and "observation order" in doc["not_compared_line"]


def test_one_gain_changed_in_the_deploy_file_names_that_joint_and_both_numbers(tmp_path, lock):
    deploy = DEPLOY.replace("stiffness: [40.0, 30.0, 30.0]", "stiffness: [40.0, 30.0, 45.0]")
    code, doc, _ = _go([_both(tmp_path, deploy), "--lock", lock])
    assert code == 1 and doc["verdict"] == "NO-GO"
    (bad,) = _hv(doc)
    assert "l_ankle_pitch" in bad["observed"] and "stiffness" in bad["observed"] and "45" in bad["observed"]
    assert "30" in bad["expected"] and "l_hip_pitch" not in bad["observed"]


def test_a_damping_that_differs_names_the_joint(tmp_path, lock):
    deploy = DEPLOY.replace("damping: [2.0, 1.5, 1.5]", "damping: [3.0, 1.5, 1.5]")
    _, doc, _ = _go([_both(tmp_path, deploy), "--lock", lock])
    (bad,) = _hv(doc)
    assert "l_hip_pitch" in bad["observed"] and "damping" in bad["observed"] and "3" in bad["observed"]


def test_a_default_pose_that_differs_is_tied_to_its_joint_through_the_map(tmp_path, lock):
    # the pose list is in the simulator's order; joint_ids_map [1, 2, 0] gives each simulator joint its motor
    # index, so simulator joint 2 is motor 0, the hip
    deploy = DEPLOY.replace("default_joint_pos: [0.4, -0.1, 0.1]", "default_joint_pos: [0.4, -0.1, 0.3]")
    _, doc, _ = _go([_both(tmp_path, deploy), "--lock", lock])
    (bad,) = _hv(doc)
    assert "l_hip_pitch" in bad["observed"] and "default pose" in bad["observed"] and "0.3" in bad["observed"]
    assert "0.1" in bad["expected"]


def test_an_action_scale_that_differs_names_the_joint(tmp_path, lock):
    deploy = DEPLOY.replace("scale: [0.5, 0.5, 0.5]", "scale: [0.9, 0.5, 0.5]")
    _, doc, _ = _go([_both(tmp_path, deploy), "--lock", lock])
    (bad,) = _hv(doc)
    assert "l_knee_pitch" in bad["observed"] and "action scale" in bad["observed"] and "0.9" in bad["observed"]


def test_a_gain_given_per_pattern_in_training_is_matched_through_the_safe_matcher(tmp_path, lock):
    env = ENV.replace("stiffness: 30.0", "stiffness: {l_knee_pitch: 30.0, l_ankle_pitch: 25.0}")
    _, doc, _ = _go([_both(tmp_path, env=env), "--lock", lock])
    (bad,) = _hv(doc)
    assert "l_ankle_pitch" in bad["observed"] and "25" in bad["expected"]


def test_a_difference_within_the_one_percent_the_check_allows_is_not_named(tmp_path, lock):
    _, doc, _ = _go([_both(tmp_path, DEPLOY.replace("[40.0, 30.0, 30.0]", "[40.0, 30.1, 30.0]")), "--lock", lock])
    assert not _hv(doc)


def test_no_name_list_falls_back_to_sets_with_one_line_and_identical_files_are_go(tmp_path, lock):
    code, doc, _ = _go([_both(tmp_path, env=NO_NAMES), "--lock", lock])
    assert code == 0 and not _violations(doc)
    (line,) = _notes(doc, "could not compare joint by joint")
    assert "joint_sdk_names" in line["observed"]


def test_without_a_name_list_a_changed_gain_is_no_go_with_the_counts_on_each_side(tmp_path, lock):
    deploy = DEPLOY.replace("[40.0, 30.0, 30.0]", "[40.0, 40.0, 30.0]")
    code, doc, _ = _go([_both(tmp_path, deploy, NO_NAMES), "--lock", lock])
    assert code == 1
    (bad,) = _hv(doc)
    assert "stiffness" in bad["quantity"]
    assert "2 at 40" in bad["observed"] and "1 at 30" in bad["observed"]
    assert "1 at 40" in bad["expected"] and "2 at 30" in bad["expected"]
    assert _notes(doc, "could not compare joint by joint")


def test_a_hand_written_deploy_file_as_a_second_path_is_compared_as_sets_and_is_go(tmp_path, lock):
    code, doc, _ = _hand(tmp_path, lock)
    assert code == 0 and not _violations(doc)
    (line,) = _notes(doc, "could not compare joint by joint")
    assert "no joint names" in line["observed"]
    assert doc["not_compared_line"] == not_compared_line(deploy_read=True)


def test_a_hand_written_file_with_a_count_difference_is_no_go_naming_kind_and_counts(tmp_path, lock):
    text = HAND.read_text().replace("kps: [40.0, 30.0]", "kps: [40.0, 40.0]")
    code, doc, _ = _hand(tmp_path, lock, text)
    assert code == 1
    (bad,) = _hv(doc)
    assert "stiffness" in bad["quantity"] and "2 at 40" in bad["observed"] and "1 at 30" in bad["observed"]
    assert "1 at 40" in bad["expected"] and "2 at 30" in bad["expected"]


def test_a_list_of_the_wrong_length_names_the_list_and_both_lengths_and_no_value_lines(tmp_path, lock):
    _, doc, _ = _go([_both(tmp_path, DEPLOY.replace("[40.0, 30.0, 30.0]", "[40.0, 99.0]")), "--lock", lock])
    (bad,) = _hv(doc)
    assert "stiffness" in bad["observed"] and "2 entries" in bad["observed"] and "3" in bad["expected"]
    assert "99" not in bad["observed"] + bad["expected"]


def test_a_hand_written_list_of_the_wrong_length_names_the_list(tmp_path, lock):
    text = HAND.read_text().replace("kds: [2.0, 1.5]", "kds: [2.0]")
    _, doc, _ = _hand(tmp_path, lock, text)
    (bad,) = _hv(doc)
    assert "kds" in bad["observed"] and "1 entries" in bad["observed"] and "2" in bad["expected"]


def test_a_motor_index_list_that_repeats_an_index_names_list_and_index(tmp_path, lock):
    text = HAND.read_text().replace("leg_joint2motor_idx: [0, 1]", "leg_joint2motor_idx: [0, 0]")
    _, doc, _ = _hand(tmp_path, lock, text)
    (bad,) = [f for f in _hv(doc) if "leg_joint2motor_idx" in f["observed"]]
    assert "index 0" in bad["observed"]


def test_a_motor_index_list_that_skips_an_index_names_the_index(tmp_path, lock):
    text = HAND.read_text().replace("arm_waist_joint2motor_idx: [2]", "arm_waist_joint2motor_idx: [3]")
    _, doc, _ = _hand(tmp_path, lock, text)
    (bad,) = _hv(doc)
    assert "index 2" in bad["observed"] and "joint2motor_idx" in bad["observed"]


def test_the_joint_ids_map_repeating_or_skipping_an_index_is_no_go_naming_it(tmp_path, lock):
    for n, (ids, word) in enumerate((("[1, 1, 0]", "index 1"), ("[1, 3, 0]", "index 2"))):
        _, doc, _ = _go([_both(tmp_path / str(n), DEPLOY.replace("[1, 2, 0]", ids)), "--lock", lock])
        (bad,) = [f for f in _hv(doc) if "joint_ids_map" in f["observed"]]
        assert word in bad["observed"]


def test_a_tag_in_the_deploy_file_runs_nothing_and_its_key_is_named(tmp_path, lock):
    marker = tmp_path / "ran"
    deploy = DEPLOY.replace("damping: [2.0, 1.5, 1.5]", f'damping: !!python/object/apply:os.system ["touch {marker}"]')
    code, doc, _ = _go([_both(tmp_path, deploy), "--lock", lock])
    assert not marker.exists()
    (note,) = [f for f in _notes(doc, "tag") if f["quantity"].startswith("policy/deploy")]
    assert "damping" in note["observed"]
    assert "damping" in doc["not_compared_line"]


def test_a_value_that_is_not_a_number_is_one_line_naming_the_key(tmp_path, lock):
    _, doc, _ = _go([_both(tmp_path, DEPLOY.replace("[40.0, 30.0, 30.0]", "[40.0, abc, 30.0]")), "--lock", lock])
    (note,) = _notes(doc, "stiffness")
    assert "plain list of numbers" in note["observed"] and not _hv(doc)


def test_a_missing_key_is_one_line_naming_it_and_the_last_line_names_the_kind(tmp_path, lock):
    _, doc, _ = _go([_both(tmp_path, DEPLOY.replace("damping: [2.0, 1.5, 1.5]\n", "")), "--lock", lock])
    (note,) = _notes(doc, "damping")
    assert "missing" in note["observed"] and not _hv(doc)
    assert "damping" in doc["not_compared_line"]


def test_an_empty_deploy_file_is_one_line_and_never_a_crash(tmp_path, lock):
    code, doc, out = _go([_both(tmp_path, "# nothing\n"), "--lock", lock])
    assert code == 2 and "no settings" in doc["refused"] and "Traceback" not in out


def test_a_deploy_file_in_the_run_folder_that_is_a_named_pipe_is_refused_without_opening_it(tmp_path, lock):
    folder = _both(tmp_path, None)
    os.mkfifo(folder / "params" / "deploy.yaml")
    start = time.monotonic()
    code, _, out = _go([folder, "--lock", lock])
    assert time.monotonic() - start < 10 and code == 2 and "deploy file" in out and "Traceback" not in out


def test_a_second_path_that_is_a_named_pipe_or_a_link_is_refused_in_one_line(tmp_path, lock):
    fifo = tmp_path / "pipe.yaml"
    os.mkfifo(fifo)
    code, _, out = _go([_folder(tmp_path), "--lock", lock, "--deploy", fifo])
    assert code == 2 and "pipe" in out
    link = tmp_path / "link.yaml"
    link.symlink_to(HAND)
    code, _, out = _go([tmp_path / "run", "--lock", lock, "--deploy", link])
    assert code == 2 and "link" in out and "deploy file" in out


def test_an_oversize_deploy_file_is_refused_by_name_as_a_deploy_file(tmp_path, lock):
    code, _, out = _go([_both(tmp_path, DEPLOY + "# pad\n" * 100_000), "--lock", lock])
    assert code == 2 and "deploy file" in out and "too large" in out and "settings file" not in out


def test_a_second_path_with_a_model_file_instead_of_a_folder_is_refused(tmp_path, lock):
    code, _, out = _go([RUN / "tiny_biped.urdf", "--lock", lock, "--deploy", HAND])
    assert code == 2 and "training run folder" in out


def test_the_second_path_wins_over_the_deploy_file_in_the_run_folder(tmp_path, lock):
    folder = _both(tmp_path, DEPLOY.replace("[40.0, 30.0, 30.0]", "[1.0, 1.0, 1.0]"))
    code, doc, _ = _go([folder, "--lock", lock, "--deploy", HAND])
    assert code == 0 and not _violations(doc)


# ---- S16 fix round: the guards, the long names, the missing tests, the words ----------------------

import subprocess  # noqa: E402
import sys  # noqa: E402

URDF = (RUN / "tiny_biped.urdf").read_text()


def _lock_from(tmp_path, urdf_text, name="alt"):
    src = tmp_path / f"{name}.urdf"
    src.write_text(urdf_text)
    out = tmp_path / f"{name}.lock.yaml"
    result = CliRunner().invoke(app, ["start", str(src), "--out", str(out)])
    assert result.exit_code == 0, result.output
    return out


def _read_in_subprocess(tmp_path, text, limit=20):
    """read_settings on `text` in a child process with a hard time limit: (what it printed, seconds)."""
    path = tmp_path / "env.yaml"
    path.write_text(text)
    code = (
        "import sys\nfrom pathlib import Path\nfrom lockwire.policy_handoff import read_settings\n"
        "try:\n    read_settings(Path(sys.argv[1]))\n    print('READ')\nexcept ValueError as e:\n    print('REFUSED', e)\n"
    )
    start = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, timeout=limit)
    return done.stdout.strip(), time.monotonic() - start


@pytest.mark.parametrize(
    "text",
    [
        "a: " + "[" * 20_000 + "]" * 20_000 + "\n",
        "a:\n  " + "- " * 20_000 + "x\n",
        "".join(" " * i + "k:\n" for i in range(600)) + " " * 600 + "v: 1\n",
        "a: " + "{b: " * 20_000 + "1" + "}" * 20_000 + "\n",
    ],
    ids=["flow lists", "block lists on one line", "block mappings by indentation", "flow mappings"],
)
def test_a_deeply_nested_file_is_refused_at_once_with_one_plain_line(tmp_path, text):
    said, seconds = _read_in_subprocess(tmp_path, text)
    assert seconds < 3 and said.startswith("REFUSED") and "nests too deeply" in said and "\n" not in said


def test_a_file_nested_ninety_levels_still_reads(tmp_path):
    said, _ = _read_in_subprocess(tmp_path, "a: " + "[" * 90 + "1" + "]" * 90 + "\n")
    assert said == "READ"


REAL_PATTERNS = [
    ".*", ".*_joint", ".*_hip_yaw_joint", "left_.*", ".*_ankle_(pitch|roll)_joint", ".*_(hip|knee)_.*",
    ".*_hip_(yaw|roll|pitch)_.*", "(left|right)_shoulder_.*", "joint[1-7]", ".*wheel.*", "torso_joint",
]  # fmt: skip


def test_the_real_world_patterns_stay_allowed():
    from lockwire.policy_handoff import plain_pattern

    assert all(plain_pattern(p) for p in REAL_PATTERNS)


def test_alternatives_that_start_with_one_another_are_not_plain():
    from lockwire.policy_handoff import plain_pattern

    old = ".*.*.*(a|aa|aaa|aaaa)(a|aa|aaa|aaaa)(a|aa|aaa|aaaa)b"
    assert not plain_pattern(old) and not plain_pattern("(a|aa)") and not plain_pattern("(a|a)")
    assert plain_pattern("(aa|ab|ba|bb)")


def test_the_nastiest_pattern_the_guard_allows_matches_a_cap_length_name_inside_a_second(tmp_path):
    from lockwire import policy_handoff as ph

    nasty = ".*" * ph._MAX_REPEATS + "(aa|ab|ba|bb)" * ph._MAX_GROUPS + "b"
    assert ph.plain_pattern(nasty)
    code = (
        "import re,sys,time\nfrom lockwire import policy_handoff as ph\n"
        "n='a'*ph._MAX_NAME\nrx=re.compile(sys.argv[1])\ns=time.perf_counter()\nrx.fullmatch(n)\nprint(time.perf_counter()-s)\n"
    )
    done = subprocess.run([sys.executable, "-c", code, nasty], capture_output=True, text=True, timeout=20)
    assert float(done.stdout) < 1.0  # the measured time is in the hand-back; the bound is generous for a busy machine


def test_too_many_patterns_or_keys_in_one_place_are_one_line_and_none_is_matched(tmp_path, lock):
    many = ", ".join(f"p{i}" for i in range(201))
    _, doc = _with(tmp_path, lock, "[.*_hip_.*]", f"[{many}]")
    (note,) = _notes(doc, "too many")
    assert "joint-name patterns" in note["observed"] and not _violations(doc)
    keys = ", ".join(f"k{i}: 1.0" for i in range(201))
    _, doc = _with(tmp_path / "b", lock, "effort_limit: 20.0", "effort_limit: {" + keys + "}")
    (note,) = _notes(doc, "too many")
    assert "effort_limit" in note["observed"] and not _violations(doc)








def test_a_start_pose_for_a_joint_with_no_range_is_one_line_with_the_names(tmp_path):
    urdf = URDF.replace(
        '<joint name="l_hip_pitch" type="revolute">', '<joint name="l_hip_pitch" type="continuous">'
    ).replace('lower="-1.0" upper="1.0" ', "", 1)
    code, doc = _doc(_folder(tmp_path), _lock_from(tmp_path, urdf))
    (note,) = _notes(doc, "no range")
    assert code == 0 and "l_hip_pitch" in note["observed"] and "1 joint" in note["observed"]


# D: tests for behaviour that is right today


@pytest.mark.parametrize(("limit", "bad"), [("20.1", False), ("20.2", False), ("20.3", True)])
def test_the_one_percent_tolerance_on_a_torque_limit_holds_on_both_sides(tmp_path, lock, limit, bad):
    _, doc = _with(tmp_path, lock, "effort_limit: 20.0", f"effort_limit: {limit}")
    assert bool(_violations(doc)) is bad


def test_fixed_joints_and_mimic_followers_are_not_compared(tmp_path):
    mimic = URDF.replace(
        '<joint name="l_ankle_pitch" type="revolute">', '<joint name="l_ankle_pitch" type="revolute"><mimic joint="l_knee_pitch"/>'
    )
    lock_path = _lock_from(tmp_path, mimic)
    env = ENV.replace("[.*_hip_.*]", "[.*]").replace("effort_limit: 20.0", "effort_limit: 1000.0")
    _, doc = _doc(_folder(tmp_path, env), lock_path)
    named = " ".join(f["observed"] for f in _violations(doc))
    assert "l_hip_pitch" in named and "l_knee_pitch" in named
    assert "tag_mount" not in named and "l_ankle_pitch" not in named


@pytest.mark.parametrize("value", [".nan", ".inf", "true"])
def test_nan_infinity_and_a_boolean_are_not_plain_numbers(tmp_path, lock, value):
    _, doc = _with(tmp_path, lock, "effort_limit: 20.0", f"effort_limit: {value}")
    (note,) = _notes(doc, "not a plain number")
    assert "hips.effort_limit" in note["observed"] and not _violations(doc)


def test_a_sliding_joints_limit_is_in_newtons_and_a_turning_joints_in_newton_metres(tmp_path):
    urdf = URDF.replace(
        '<joint name="l_knee_pitch" type="revolute">', '<joint name="l_knee_pitch" type="prismatic">'
    )
    env = ENV.replace("effort_limit: 10.0", "effort_limit: 30.0")
    _, doc = _doc(_folder(tmp_path, env), _lock_from(tmp_path, urdf))
    by = {f["quantity"].rsplit("/", 1)[-1]: f for f in _violations(doc)}
    assert " 30 N in" in by["l_knee_pitch"]["observed"] and by["l_knee_pitch"]["expected"].endswith(" 20 N")
    assert " 30 N*m in" in by["l_ankle_pitch"]["observed"] and by["l_ankle_pitch"]["expected"].endswith(" 10 N*m")


def test_a_limit_key_that_matches_no_joint_is_a_not_scored_line_not_a_violation(tmp_path, lock):
    _, doc = _with(tmp_path, lock, "effort_limit: 20.0", "effort_limit: {no_such_joint: 5.0}")
    (note,) = _notes(doc, "matches no joint")
    assert "no_such_joint" in note["observed"] and not _violations(doc)


@pytest.mark.parametrize(
    ("joint", "value", "bad"),
    [
        ("l_hip_pitch", "-1.5", True), ("l_hip_pitch", "-1.0", False), ("l_hip_pitch", "1.0", False),
        ("l_hip_pitch", "1.001", True), ("l_knee_pitch", "0.0", False), ("l_knee_pitch", "-0.001", True),
        ("l_knee_pitch", "2.0", False), ("l_knee_pitch", "2.001", True),
    ],
)  # fmt: skip
def test_the_start_pose_is_checked_at_both_ends_and_a_value_on_a_limit_passes(tmp_path, lock, joint, value, bad):
    old = {"l_hip_pitch": "l_hip_pitch: 0.1", "l_knee_pitch": "l_knee_pitch: 0.4"}[joint]
    _, doc = _with(tmp_path, lock, old, f"{joint}: {value}")
    assert [f["quantity"].rsplit("/", 1)[-1] for f in _violations(doc)] == ([joint] if bad else [])


@pytest.mark.parametrize(
    "pat",
    ["(a|b|c|d|e)", "a" * 121],
    ids=["five alternatives", "a pattern over the length cap"],
)
def test_a_pattern_over_the_alternation_or_length_cap_is_refused(tmp_path, lock, pat):
    _, doc = _with(tmp_path, lock, ".*_hip_.*", pat)
    (note,) = _pattern_note(doc, pat[:10])
    assert note["severity"] == "not_scored" and not _violations(doc)


def test_an_alias_bomb_is_stopped_by_the_walks_value_cap(tmp_path):
    bomb = "a: &a0 [x, x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"b{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]\n" for i in range(1, 9)
    )
    said, seconds = _read_in_subprocess(tmp_path, bomb)
    assert seconds < 5 and said.startswith("REFUSED") and "too many values or nests too deeply" in said


def test_the_walks_own_depth_cap_stops_a_value_that_holds_itself(tmp_path):
    said, seconds = _read_in_subprocess(tmp_path, "a: &x [*x]\n")
    assert seconds < 5 and said.startswith("REFUSED")


# F: the words


@pytest.mark.parametrize(
    ("value", "kind"), [("!!binary aGk=", "binary"), ("!!set {a, b}", "set"), ("!!timestamp 2001-12-14", "timestamp")]
)
def test_a_value_type_the_check_does_not_read_is_not_called_a_tag(tmp_path, lock, value, kind):
    _, doc = _with(tmp_path, lock, "armature: null", f"armature: {value}")
    (note,) = _notes(doc, "armature")
    assert "does not read" in note["observed"] and kind in note["observed"] and "carries the tag" not in note["observed"]
    assert "write" in note["action"]


# ---- the writer's rule for the map, built by hand in the test -----------------

SDK = ["l_hip_pitch", "l_knee_pitch", "l_ankle_pitch"]
IDS = [1, 2, 0]  # joint_ids_map[m] is the MOTOR index of simulator joint m (a 3-cycle, not its own inverse)
TRAIN_POSE = {"l_hip_pitch": 0.1, "l_knee_pitch": 0.4, "l_ankle_pitch": -0.1}
TRAIN_STIFF = {"l_hip_pitch": 40.0, "l_knee_pitch": 30.0, "l_ankle_pitch": 30.0}


def _written(pose_by_sim=None, stiff_at_motor=None, scale=None, ids=IDS, joint_ids="null"):
    """A deploy.yaml built the way the public writer builds it: simulator joint m is the joint named
    SDK[IDS[m]]; `stiffness[ids] = simulator-order values` puts joint m's gain at its motor index;
    `default_joint_pos` stays in simulator order."""
    sim_names = [SDK[i] for i in ids]
    pose = [TRAIN_POSE[n] for n in sim_names]
    sim_stiff = [TRAIN_STIFF[n] for n in sim_names]
    motor_stiff = [0.0] * len(SDK)
    for m, p in enumerate(ids):
        motor_stiff[p] = sim_stiff[m]
    for m, v in (pose_by_sim or {}).items():
        pose[m] = v
    for p, v in (stiff_at_motor or {}).items():
        motor_stiff[p] = v
    return (
        f"joint_ids_map: {ids}\nstiffness: {motor_stiff}\ndamping: [2.0, 1.5, 1.5]\ndefault_joint_pos: {pose}\n"
        f"actions:\n  JointPositionAction:\n    scale: {scale or [0.5, 0.5, 0.5]}\n    joint_ids: {joint_ids}\n"
    )


def test_a_deploy_file_written_by_the_writers_rule_is_go(tmp_path, lock):
    code, doc, _ = _go([_both(tmp_path, _written()), "--lock", lock])
    assert code == 0 and not _violations(doc)


def test_the_fixture_deploy_file_is_what_the_writers_rule_gives():
    assert yaml_lines(DEPLOY, "default_joint_pos") == yaml_lines(_written(), "default_joint_pos")
    assert yaml_lines(DEPLOY, "stiffness") == yaml_lines(_written(), "stiffness")


def yaml_lines(text, key):
    from ruamel.yaml import YAML

    return YAML(typ="safe").load(text)[key]


def test_a_pose_value_changed_for_simulator_joint_m_names_the_joint_at_its_motor_index(tmp_path, lock):
    for m in range(3):
        _, doc, _ = _go([_both(tmp_path / str(m), _written(pose_by_sim={m: 0.9})), "--lock", lock])
        (bad,) = _hv(doc)
        assert bad["observed"].startswith(f"{SDK[IDS[m]]}: default pose")


def test_a_gain_changed_at_motor_position_p_names_that_motor_joint(tmp_path, lock):
    for p in range(3):
        _, doc, _ = _go([_both(tmp_path / str(p), _written(stiff_at_motor={p: 99.0})), "--lock", lock])
        (bad,) = _hv(doc)
        assert bad["observed"].startswith(f"{SDK[p]}: stiffness")


def test_an_action_scale_value_k_belongs_to_simulator_joint_k_when_joint_ids_is_null(tmp_path, lock):
    for k in range(3):
        scale = [0.5, 0.5, 0.5]
        scale[k] = 0.9
        _, doc, _ = _go([_both(tmp_path / str(k), _written(scale=scale)), "--lock", lock])
        (bad,) = _hv(doc)
        assert bad["observed"].startswith(f"{SDK[IDS[k]]}: action scale")


def test_action_scale_with_joint_ids_ties_value_k_to_simulator_joint_joint_ids_k(tmp_path, lock):
    # the term drives simulator joints 2 and 0 only, in that order: value 0 is joint 2, value 1 is joint 0
    _, doc, _ = _go([_both(tmp_path, _written(scale=[0.9, 0.5], joint_ids="[2, 0]")), "--lock", lock])
    (bad,) = _hv(doc)
    assert bad["observed"].startswith(f"{SDK[IDS[2]]}: action scale")


@pytest.mark.parametrize("bad_ids", ["abc", "[0, 'x']", "[0, 7]", "{a: 1}"])
def test_a_joint_ids_that_is_not_a_plain_list_into_the_joints_is_one_line_and_scale_is_skipped(tmp_path, lock, bad_ids):
    code, doc, _ = _go([_both(tmp_path, _written(scale=[0.9, 0.5], joint_ids=bad_ids)), "--lock", lock])
    (note,) = _notes(doc, "joint_ids")
    assert not _hv(doc) and "action scale" in doc["not_compared_line"] and note["severity"] == "not_scored"


@pytest.mark.parametrize("ids", [[1, 1, 0], [1, 3, 0], [1, 2]])
def test_a_broken_map_skips_the_pose_and_the_scale_and_says_so_once(tmp_path, lock, ids):
    code, doc, _ = _go([_both(tmp_path, _written(pose_by_sim={0: 0.9}, ids=IDS).replace(str(IDS), str(ids), 1)), "--lock", lock])
    assert [f["quantity"] for f in _hv(doc)] == ["policy/deploy/joint_ids_map"]
    assert "default pose" in doc["not_compared_line"] and "action scale" in doc["not_compared_line"]


# ---- S16 fix 2, group A ----
def _lock_with_fixed_long(tmp_path):
    long = "cam_" + "x" * 66
    urdf = URDF.replace(
        "</robot>",
        f'  <link name="cam"/>\n  <joint name="{long}" type="fixed"><parent link="trunk"/><child link="cam"/></joint>\n</robot>',
    )
    return _lock_from(tmp_path, urdf), long


def test_a_fixed_joint_with_a_long_name_never_hides_a_pattern_that_matches_nothing(tmp_path):
    lock_path, _ = _lock_with_fixed_long(tmp_path)
    code, doc = _doc(_folder(tmp_path, ENV.replace(".*_hip_.*", "r_hip_nothing")), lock_path)
    assert code == 1 and doc["verdict"] == "NO-GO"
    (bad,) = _violations(doc)
    assert "'r_hip_nothing'" in bad["observed"] and "set aside" not in bad["observed"]


def test_a_fixed_joint_with_a_long_name_never_hides_a_start_pose_key_that_matches_nothing(tmp_path):
    lock_path, _ = _lock_with_fixed_long(tmp_path)
    code, doc = _doc(_folder(tmp_path, ENV.replace("l_hip_pitch: 0.1", "r_hip_nothing: 0.1")), lock_path)
    assert code == 1
    (bad,) = _violations(doc)
    assert "r_hip_nothing" in bad["observed"]






# ---- S16 fix 2, group B ----
def test_the_hand_written_deploy_fixture_sits_in_the_hand_off_folder_not_the_fixtures_top_level():
    assert HAND.parent == RUN / "params" / "handwritten" and HAND.is_file()
    assert not (FIXTURES / "policy_deploy_handwritten.yaml").exists()


# ---- S16 fix 2, group C ----
TAGGED = (
    "events:\n"
    "  base_com:\n    func: !!python/name:some.module.func ''\n    slc: !!python/object/apply:builtins.slice [null, 3, null]\n"
    "curriculum:\n  command_vel:\n    func: !!python/name:other.func ''\n"
    "sensors:\n  cam: !!python/object/apply:builtins.slice [1, 2, null]\n  other: !!python/name:x.y ''\n"
)


def test_tagged_values_the_check_never_reads_fold_into_one_line_with_a_count_and_three_places(tmp_path, lock):
    _, doc = _doc(_folder(tmp_path, ENV + TAGGED), lock)
    (fold,) = _notes(doc, "values carry tags")
    assert fold["severity"] == "not_scored"
    assert fold["observed"].startswith("not compared: 5 values carry tags and were not read (first: ")
    assert "events.base_com.func, events.base_com.slc, curriculum.command_vel.func)" in fold["observed"]
    assert "none is a value this check compares" in fold["observed"]
    assert not [f for f in doc["findings"] if "carries the tag" in f["observed"]]


def test_a_tagged_value_the_check_does_read_keeps_its_own_line_beside_the_fold(tmp_path, lock):
    env = ENV.replace("armature: null", "armature: !!python/object/apply:builtins.slice [1]") + TAGGED
    _, doc = _doc(_folder(tmp_path, env), lock)
    (own,) = [f for f in doc["findings"] if "carries the tag" in f["observed"]]
    assert "scene.robot.actuators.hips.armature" in own["observed"]
    assert _notes(doc, "values carry tags")


# ---- S16 fix 2, group D ----
ARTICULATION = (
    "scene:\n  entities:\n    robot:\n      articulation:\n        actuators:\n"
    "          - target_names_expr: [.*]\n            effort_limit: 10.0\n"
)


def test_a_layout_with_actuators_elsewhere_says_the_layout_is_not_read_yet_and_where_they_are(tmp_path, lock):
    _, doc = _doc(_folder(tmp_path, ARTICULATION), lock)
    (note,) = _notes(doc, "layout")
    assert "not one Lockwire reads yet" in note["observed"] and "scene.entities.robot.articulation.actuators" in note["observed"]
    assert "check that this folder is a training run of this robot" not in note["observed"] + note["action"]


def test_a_file_with_no_actuators_anywhere_keeps_the_old_words(tmp_path, lock):
    _, doc = _doc(_folder(tmp_path, "scene:\n  robot:\n    init_state: {}\n"), lock)
    (note,) = _notes(doc, "no actuator groups")
    assert "check that this folder is a training run of this robot" in note["action"]


# ---- S16 fix 2, group E ----
BIG = "\n# pad" * 55_000


def _go_text(args):
    result = CliRunner().invoke(app, ["check-sim", *map(str, args)])
    return result.exit_code, None, result.output


def _three_violations(tmp_path):
    env = ENV.replace("effort_limit: 20.0", "effort_limit: 99.0").replace("effort_limit: 10.0", "effort_limit: 99.0")
    return _folder(tmp_path, env)


def test_a_refused_deploy_file_still_shows_the_settings_violations_and_exits_2(tmp_path, lock):
    big = tmp_path / "big.yaml"
    big.write_text(DEPLOY + BIG)
    code, _, out = _go_text([_three_violations(tmp_path), "--lock", lock, "--deploy", big])
    assert code == 2
    for joint in ("l_hip_pitch", "l_knee_pitch", "l_ankle_pitch"):
        assert joint in out
    assert "too large" in out and "deploy file" in out and re.search(r"(?<!NO-)GO:", out) is None
    assert out.rstrip().splitlines()[-1] == not_compared_line()


def test_a_refused_deploy_file_found_in_the_run_folder_does_the_same(tmp_path, lock):
    folder = _three_violations(tmp_path)
    (folder / "params" / "deploy.yaml").write_text(DEPLOY + BIG)
    code, _, out = _go_text([folder, "--lock", lock])
    assert code == 2 and "l_ankle_pitch" in out and "too large" in out


def test_a_refused_deploy_file_is_never_a_go_line(tmp_path, lock):
    big = tmp_path / "big.yaml"
    big.write_text(DEPLOY + BIG)
    code, _, out = _go_text([_folder(tmp_path), "--lock", lock, "--deploy", big])
    assert code == 2 and "agrees" not in out and re.search(r"(?<!NO-)GO", out) is None and "too large" in out
    assert out.rstrip().splitlines()[-1] == not_compared_line()


def test_a_deploy_pipe_is_told_to_be_a_regular_deploy_file(tmp_path, lock):
    fifo = tmp_path / "pipe.yaml"
    os.mkfifo(fifo)
    code, _, out = _go_text([_folder(tmp_path), "--lock", lock, "--deploy", fifo])
    assert code == 2 and "regular deploy file" in out and "robot model file" not in out


# ---- S16 fix 2, group F ----
def test_a_go_run_compared_as_sets_says_so_without_verbose(tmp_path, lock):
    code, out = _check(_both(tmp_path, env=NO_NAMES), lock)
    assert code == 0 and "agrees" in out
    assert "could not compare joint by joint" in out


# ---- S16 fix 2, group G ----
def test_a_string_or_comment_full_of_brackets_or_dashes_is_read(tmp_path):
    for n, text in enumerate(["a: '" + "[" * 150 + "'\n", "a: 1  # " + "{" * 150 + "\n", "a: '" + "- " * 100 + "'\n"]):
        (tmp_path / str(n)).mkdir()
        assert _read_in_subprocess(tmp_path / str(n), text)[0] == "READ", text[:20]


def test_the_parse_event_depth_limit_alone_decides_where_a_file_is_too_deep(tmp_path):
    from lockwire import policy_handoff as ph

    assert not hasattr(ph, "_too_deep")
    inside = "a: " + "[" * (ph._MAX_DEPTH - 1) + "1" + "]" * (ph._MAX_DEPTH - 1) + "\n"
    past = "a: " + "[" * ph._MAX_DEPTH + "1" + "]" * ph._MAX_DEPTH + "\n"
    (tmp_path / "in").mkdir()
    (tmp_path / "out").mkdir()
    assert _read_in_subprocess(tmp_path / "in", inside)[0] == "READ"
    said, seconds = _read_in_subprocess(tmp_path / "out", past)
    assert said.startswith("REFUSED") and "nests too deeply" in said and seconds < 3


@pytest.mark.parametrize(
    "text",
    [
        "a: " + "[" * 5_000 + "]" * 5_000 + "\n",
        "a: " + "[{" * 2_500 + "}]" * 2_500 + "\n",
        "a:\n  " + "- " * 5_000 + "x\n",
        "a: " + "{a: " * 5_000 + "1" + "}" * 5_000 + "\n",
        "".join(" " * i + "k:\n" for i in range(600)) + " " * 600 + "v: 1\n",
    ],
    ids=["flow lists", "mixed brackets", "dash run", "compact keys", "deep block"],
)
def test_deep_files_are_refused_fast_by_the_parse_events_alone(tmp_path, text):
    said, seconds = _read_in_subprocess(tmp_path, text)
    assert said.startswith("REFUSED") and "nests too deeply" in said and seconds < 3


# ---- S16 fix 2, group H ----
def _summary_counts(out):
    m = re.search(r"scored (\d+): (\d+) add up, (\d+) do not", out)
    return tuple(int(x) for x in m.groups())


def test_the_scored_count_is_the_sum_of_add_up_and_do_not_with_two_patterns_in_one_group(tmp_path, lock):
    env = ENV.replace("[.*_hip_.*]", "[.*_hip_.*, l_hip_pitch]")
    for n, text in enumerate((env, env.replace("effort_limit: 20.0", "effort_limit: 99.0"), env.replace("[l_knee_pitch, l_ankle_pitch]", "[l_knee_pitch, zz_none]"))):
        folder = _folder(tmp_path / str(n), text)
        _, _, out = _go_text([folder, "--lock", lock, "--verbose"])
        total, adds, bad = _summary_counts(out)
        assert total == adds + bad, out


def test_the_scored_count_adds_up_when_several_patterns_in_one_group_all_miss(tmp_path, lock):
    env = ENV.replace("[.*_hip_.*]", "[zz_a, zz_b, zz_c, .*_hip_.*]")
    _, _, out = _go_text([_folder(tmp_path, env), "--lock", lock, "--verbose"])
    total, adds, bad = _summary_counts(out)
    assert bad >= 3 and total == adds + bad, out


def test_the_scored_count_adds_up_on_a_deploy_run_with_shape_violations(tmp_path, lock):
    deploy = DEPLOY.replace("[40.0, 30.0, 30.0]", "[40.0, 99.0]").replace("[1, 2, 0]", "[1, 2, 5]")
    _, _, out = _go_text([_both(tmp_path, deploy), "--lock", lock, "--verbose"])
    total, adds, bad = _summary_counts(out)
    assert total == adds + bad, out


# ---- S16 fix 2, group I ----
def test_a_leading_caret_and_trailing_dollar_are_read_as_the_whole_name_match(tmp_path, lock):
    from lockwire.policy_handoff import plain_pattern

    assert plain_pattern("^(FL|FR)_hip$") and plain_pattern("^.*_hip_.*$") and plain_pattern("^a") and plain_pattern("a$")
    code, doc = _with(tmp_path, lock, ".*_hip_.*", "^.*_hip_.*$")
    assert code == 0 and not _violations(doc) and not _notes(doc, "not a plain")


@pytest.mark.parametrize("pat", [r"l_\d", "(?:l_hip|l_knee)_pitch", "l_hip_pitch{1}", "l_hip_pitch|l_knee_pitch"])
def test_a_pattern_form_that_is_not_read_is_one_line_naming_it_with_a_way_to_write_it(tmp_path, lock, pat):
    _, doc = _with(tmp_path, lock, ".*_hip_.*", f"'{pat}'")
    (note,) = _notes(doc, "not a plain joint-name pattern")
    assert repr(pat) in note["observed"] and note["severity"] == "not_scored" and "(left|right)" in note["action"]
    assert not _violations(doc)


# ---- S16 fix 2, group J ----
def test_an_alias_bomb_refusal_names_the_file_and_what_to_do_next(tmp_path):
    bomb = "a: &a0 [x, x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"b{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]\n" for i in range(1, 9)
    )
    said, _ = _read_in_subprocess(tmp_path, bomb)
    assert "env.yaml" in said and "aliases" in said and "write the values out" in said


def test_a_repeated_index_in_joint_ids_is_said_in_the_line(tmp_path, lock):
    _, doc, _ = _go([_both(tmp_path, _written(scale=[0.9, 0.5], joint_ids="[2, 2]")), "--lock", lock])
    (note,) = _notes(doc, "joint_ids")
    assert "twice" in note["observed"] or "more than once" in note["observed"]


def test_a_tagged_top_level_key_is_written_plainly_in_the_fold(tmp_path, lock):
    _, doc = _doc(_folder(tmp_path, "!!python/object:os.system sneaky: 1\n" + ENV), lock)
    (fold,) = _notes(doc, "was not read")
    assert "(top)" not in fold["observed"] and "(not text)" not in fold["observed"]
    assert "sneaky at the top level" in fold["observed"]


# ---- S16 fix 3, group A ----
def _moving_urdf(names, fixed=()):
    links = '<link name="trunk"/>' + "".join(f'<link name="L{i}"/>' for i in range(len(names) + len(fixed)))
    joints = "".join(
        f'<joint name="{n}" type="revolute"><parent link="trunk"/><child link="L{i}"/><axis xyz="0 1 0"/>'
        '<limit lower="-1" upper="1" effort="20" velocity="10"/></joint>'
        for i, n in enumerate(names)
    ) + "".join(
        f'<joint name="{n}" type="fixed"><parent link="trunk"/><child link="L{len(names) + i}"/></joint>'
        for i, n in enumerate(fixed)
    )
    return f'<?xml version="1.0"?><robot name="r">{links}{joints}</robot>'


def _env_with(patterns, effort=20.0):
    pats = ", ".join(json.dumps(p) for p in patterns)
    return f"scene:\n  robot:\n    actuators:\n      g:\n        joint_names_expr: [{pats}]\n        effort_limit: {effort}\n"


def test_a_moving_joint_with_a_long_name_is_tried_against_every_pattern(tmp_path):
    name = "m" * 70
    lock_path = _lock_from(tmp_path, _moving_urdf([name, "j2"]))
    for pat in (".*nothing", "q.*"):
        code, doc = _doc(_folder(tmp_path / pat.replace("*", "s"), _env_with([pat, "j2"])), lock_path)
        assert code == 1 and any("matches no joint" in v["observed"] for v in _violations(doc)), pat
    code, doc = _doc(_folder(tmp_path / "hit", _env_with(["m.*", "j2"])), lock_path)
    assert code == 0 and not _violations(doc)
    assert not [f for f in doc["findings"] if "too long" in f["observed"]]


def test_a_moving_joint_name_over_the_cap_refuses_the_run_with_one_plain_line(tmp_path):
    from lockwire import policy_handoff as ph

    name = "m" * (ph._MAX_NAME + 2)
    lock_path = _lock_from(tmp_path, _moving_urdf([name, "j2"]))
    code, doc = _doc(_folder(tmp_path, _env_with([".*"])), lock_path)
    assert code == 2 and doc["exit_code"] == 2 and doc["verdict"] != "GO"
    said = doc["refused"]
    assert "m" * 40 + "..." in said and str(len(name)) in said and name not in said
    assert "shorten the name in the model and the lock" in said and "by hand" in said


def test_a_fixed_joint_with_a_name_over_the_cap_is_still_ignored(tmp_path):
    from lockwire import policy_handoff as ph

    lock_path = _lock_from(tmp_path, _moving_urdf(["j1"], fixed=["f" * (ph._MAX_NAME + 5)]))
    code, doc = _doc(_folder(tmp_path, _env_with(["j1"])), lock_path)
    assert code == 0 and not _violations(doc) and "refused" not in doc
    code, doc = _doc(_folder(tmp_path / "b", _env_with(["j1", "nothing"])), lock_path)
    assert code == 1


def test_no_function_turns_a_missed_pattern_into_a_note_because_of_a_name_length():
    from lockwire import policy_handoff as ph

    assert not hasattr(ph, "_length_range")
    src = open(ph.__file__).read()
    assert "aside_for" not in src and "could not be tried" not in src and "long_joint_names" not in src


def test_the_worst_allowed_pattern_against_forty_cap_length_joints_and_forty_patterns_is_fast(tmp_path):
    from lockwire import policy_handoff as ph

    nasty = ".*" * ph._MAX_REPEATS + "(aa|ab|ba|bb)" * ph._MAX_GROUPS + "b"
    assert ph.plain_pattern(nasty)
    names = [("a" * (ph._MAX_NAME - 3)) + f"{i:03d}" for i in range(40)]
    lock_path = _lock_from(tmp_path, _moving_urdf(names))
    env = _env_with([nasty + str(i) for i in range(40)])
    start = time.monotonic()
    code, doc = _doc(_folder(tmp_path, env), lock_path)
    seconds = time.monotonic() - start
    print("WORST-CASE SECONDS", seconds)
    assert seconds < 5, seconds


def test_the_oracle_no_unmatched_pattern_or_over_limit_joint_ever_ends_in_exit_0(tmp_path, lock):
    import random
    import re as _re

    from lockwire import policy_handoff as ph
    from lockwire.schema import load_contract

    seed, cases = 20261216, 600
    rng = random.Random(seed)
    base = load_contract(lock)
    template = next(j for j in base.model.joints if j.name == "l_hip_pitch")
    fixed_t = next(j for j in base.model.joints if j.type == "fixed")
    folder = _folder(tmp_path)
    alphabet = "ab_c"

    def name(lo, hi):
        return "".join(rng.choice(alphabet) for _ in range(rng.randint(lo, hi)))

    def mutate(n):
        out, i = "", 0
        while i < len(n):
            r = rng.random()
            span = rng.randint(1, 4)
            if r < 0.15:
                out += rng.choice([".*", ".+", ".?"])
                i += span
            elif r < 0.25:
                out += "[" + "".join(sorted({n[i], rng.choice(alphabet)})) + "]"
                i += 1
            elif r < 0.33 and i + 2 <= len(n):
                a, b = n[i], rng.choice(alphabet)
                out += f"({a}|{b})" if a != b else a
                i += 1
            else:
                out += n[i]
                i += 1
        pat = ("^" if rng.random() < 0.15 else "") + out + ("$" if rng.random() < 0.15 else "")
        return pat if ph.plain_pattern(pat) else (n if ph.plain_pattern(n) else "a")

    counts = {"refused": 0, "pattern": 0, "limit": 0, "clean": 0}
    for case in range(cases):
        moving = [name(2, 14) for _ in range(rng.randint(1, 5))]
        fixed = [name(2, 14) for _ in range(rng.randint(0, 2))]
        if case % 3 == 0:
            moving[0] = name(65, 128) if case % 9 else name(129, 160)
        moving, fixed = list(dict.fromkeys(moving)), [f for f in dict.fromkeys(fixed) if f not in moving]
        pats = []
        for _ in range(rng.randint(1, 4)):
            src = rng.choice(moving + fixed)
            pats.append(mutate(src) if rng.random() < 0.7 else mutate(name(2, 14)))
        effort = rng.choice([20.0, 20.0, 99.0])
        (folder / "params" / "env.yaml").write_text(_env_with(pats, effort))
        joints = [template.model_copy(update={"name": n, "parent": "trunk"}) for n in moving] + [
            fixed_t.model_copy(update={"name": n}) for n in fixed
        ]
        c = base.model_copy(update={"model": base.model.model_copy(update={"joints": joints})})
        _, document = ph.policy_document(folder, c, lock)
        every = moving + fixed
        unmatched = any(not any(_re.fullmatch(p, n) for n in every) for p in pats)
        hit_moving = any(_re.fullmatch(p, n) for p in pats for n in moving)
        over = effort > 20.0 * 1.01 and hit_moving
        too_long = any(len(n) > ph._MAX_NAME for n in moving)
        wrong = unmatched or over or too_long
        counts["refused"] += too_long
        counts["pattern"] += unmatched
        counts["limit"] += over
        counts["clean"] += not wrong
        if wrong:
            assert document["exit_code"] != 0 and document["verdict"] != "GO", (case, [(len(p), ph.plain_pattern(p)) for p in pats], [len(m) for m in moving], fixed, effort, unmatched, over, too_long, [f["observed"][:90] for f in document["findings"]])
        else:
            assert document["exit_code"] in (0, 3), (case, pats, moving, fixed, document["findings"])
    print("ORACLE", seed, cases, counts)
    assert min(counts.values()) > 20, counts


# ---- S16 fix 3, group B ----
def _bad_files(tmp_path):
    from lockwire import policy_handoff as ph

    def alias_bomb():
        return "a: &a0 [x, x, x, x, x, x, x, x, x, x]\n" + "".join(
            f"b{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]\n" for i in range(1, 9)
        )

    def fifo(p):
        os.mkfifo(p)

    def locked(p, text):
        p.write_text(text)
        p.chmod(0)

    return {
        "too large": (lambda p: p.write_text("# pad\n" * 55_000), "too large"),
        "a directory": (lambda p: p.mkdir(), "not a regular file"),
        "a pipe": (fifo, "pipe or a device"),
        "unreadable": (lambda p: locked(p, "a: 1\n"), "cannot read"),
        "not YAML": (lambda p: p.write_text("a: [unclosed\n"), "not valid YAML"),
        "not a mapping": (lambda p: p.write_text("- a\n- b\n"), "no settings"),
        "empty": (lambda p: p.write_text(""), "no settings"),
        "alias bomb": (lambda p: p.write_text(alias_bomb()), "aliases"),
        "too deep": (lambda p: p.write_text("a: " + "[" * 150 + "]" * 150 + "\n"), "nests too deeply"),
        "too many values": (lambda p: p.write_text("a: [" + ", ".join(["1"] * (ph._MAX_VALUES + 5)) + "]\n"), "too many values"),
    }


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
@pytest.mark.parametrize("which", ["settings", "deploy"])
@pytest.mark.parametrize(
    "reason",
    ["too large", "a directory", "a pipe", "unreadable", "not YAML", "not a mapping", "empty", "alias bomb", "too deep", "too many values"],
)
def test_every_refusal_gives_the_same_exit_and_verdict_in_text_json_and_the_document_the_tool_returns(
    tmp_path, lock, reason, which
):
    from lockwire.check_sim import sim_document
    from lockwire.schema import load_contract

    make, word = _bad_files(tmp_path)[reason]
    folder = _folder(tmp_path)
    if which == "settings":
        (folder / "params" / "env.yaml").unlink()
        target, args = folder / "params" / "env.yaml", []
    else:
        target = tmp_path / "bad_deploy.yaml"
        args = ["--deploy", str(target)]
    make(target)
    try:
        code, text = _go_text([folder, "--lock", lock, *args])[::2]
        jcode, doc, _ = _go([folder, "--lock", lock, *args])
        _, tool = sim_document(folder, load_contract(lock), lock, Path(args[1]) if args else None)
    finally:
        if target.exists() and not target.is_dir() and not target.is_symlink():
            target.chmod(0o600)
    assert code == 2 and jcode == 2, (code, jcode, text)
    for d in (doc, tool):
        assert d["exit_code"] == 2 and d["verdict"] == "REFUSED", d["verdict"]
        assert word in d["refused"] and "Traceback" not in d["refused"]
    assert "REFUSED" in text and word in text and "cannot write" not in text


# ---- S16 fix 3, group C ----
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_deploy_file_says_read_and_the_settings_violations_still_print_first(tmp_path, lock):
    folder = _folder(tmp_path, ENV.replace("effort_limit: 20.0", "effort_limit: 99.0"))
    bad = folder / "params" / "deploy.yaml"
    bad.write_text(DEPLOY)
    bad.chmod(0)
    try:
        code, _, out = _go_text([folder, "--lock", lock])
    finally:
        bad.chmod(0o600)
    assert code == 2 and "VIOLATION" in out and "l_hip_pitch" in out
    assert out.index("VIOLATION") < out.index("deploy.yaml")
    assert "cannot read" in out and "deploy.yaml" in out and "cannot write" not in out


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_settings_file_says_read_names_the_file_and_the_next_step(tmp_path, lock):
    folder = _folder(tmp_path)
    env = folder / "params" / "env.yaml"
    env.chmod(0)
    try:
        code, _, out = _go_text([folder, "--lock", lock])
    finally:
        env.chmod(0o600)
    assert code == 2 and "cannot read" in out and "env.yaml" in out and "cannot write" not in out
    assert "readable by you" in out


# ---- S16 fix 3, group D ----
@pytest.mark.parametrize("text", ["", "- a\n- b\n", "just text\n"], ids=["empty", "list", "scalar"])
def test_a_deploy_file_that_is_empty_or_not_a_mapping_is_refused(tmp_path, lock, text):
    code, doc, out = _go([_both(tmp_path, text), "--lock", lock])
    assert code == 2 and doc["verdict"] == "REFUSED" and "no settings" in doc["refused"]


def test_a_deploy_file_with_only_tagged_values_says_nothing_was_compared_on_the_default_output(tmp_path, lock):
    tagged = "stiffness: !!python/object:os.system x\ndamping: !!python/object:os.system y\n"
    code, _, out = _go_text([_both(tmp_path, tagged), "--lock", lock])
    assert code == 0 and "agrees" in out
    assert "note: the deploy file was read but nothing in it was compared" in out


def test_a_deploy_file_with_none_of_the_keys_this_check_reads_says_so_on_the_default_output(tmp_path, lock):
    code, _, out = _go_text([_both(tmp_path, "unrelated: 1\n"), "--lock", lock])
    assert code == 0 and "note: the deploy file was read but nothing in it was compared" in out


def test_empty_joint_ids_and_scale_say_no_action_scale_was_compared_on_the_default_output(tmp_path, lock):
    code, _, out = _go_text([_both(tmp_path, _written(scale=[], joint_ids="[]")), "--lock", lock])
    assert code == 0 and "agrees" in out
    assert "note: actions.JointPositionAction.joint_ids is empty" in out and "so no action scale was compared" in out


# ---- S16 fix 3, group E ----
def test_square_brackets_in_patterns_file_names_and_joint_names_print_literally(tmp_path):
    lock_path = _lock_from(tmp_path, _moving_urdf(["[red]j", "j2"]))
    folder = _folder(tmp_path, _env_with(["[abc]_hip", "j2"]))
    code, _, out = _go_text([folder, "--lock", lock_path])
    assert code == 1
    assert "[abc]_hip" in out and "[red]j" in out
    code, _, out = _go_text([_folder(tmp_path / "n", _env_with([r"l_\d[abc]", "j2"])), "--lock", lock_path, "--verbose"])
    assert "[abc]" in out and out.count("[abc]") >= 2  # the refusal and its action line
    odd = tmp_path / "[bold]x.yaml"
    odd.write_text("# pad\n" * 55_000)
    code, _, out = _go_text([_folder(tmp_path / "o", _env_with(["j2"])), "--lock", lock_path, "--deploy", odd])
    assert code == 2 and "[bold]x.yaml" in out


# ---- S16 fix 3, group F ----
def test_the_layout_line_finds_actuators_under_a_top_level_env_key(tmp_path, lock):
    env = "env:\n  actuators:\n    g:\n      joint_names_expr: [.*]\n      effort_limit: 10.0\n"
    _, doc = _doc(_folder(tmp_path, env), lock)
    (note,) = _notes(doc, "layout")
    assert "env.actuators" in note["observed"] and "not one Lockwire reads yet" in note["observed"]


# ---- S16 fix 3, group G ----
def _summary(out):
    m = re.search(r"scored (\d+): (\d+) add up, (\d+) do not", out)
    return tuple(int(x) for x in m.groups())


def test_the_summary_line_matches_the_kept_records_and_violations_counted_from_the_json(tmp_path, lock):
    cases = {
        "fixture run": _both(tmp_path / "a"),
        "env only": _folder(tmp_path / "b"),
        "violations": _both(tmp_path / "c", env=ENV.replace("effort_limit: 20.0", "effort_limit: 99.0")),
        "many misses": _folder(tmp_path / "d", ENV.replace("[.*_hip_.*]", "[zz_a, zz_b, .*_hip_.*]")),
    }
    for label, folder in cases.items():
        _, doc, _ = _go([folder, "--lock", lock])
        _, _, text = _go_text([folder, "--lock", lock, "--verbose"])
        total, adds, bad = _summary(text)
        assert adds == doc["records_kept"], label
        assert bad == doc["counts"]["violation"], label
        assert total == doc["scored"] == adds + bad, label


# ---- declined patterns, the group named, the count cap ----
def test_the_printed_run_line_runs_as_pasted_when_the_folder_name_holds_a_bracket(tmp_path):
    lock_path = _lock_from(tmp_path, _moving_urdf(["[red]j", "j2"]))
    folder = _folder(tmp_path / "run [x]", _env_with(["j2"], effort=99.0))
    code, _, out = _go_text([folder, "--lock", lock_path])
    (line,) = {x.strip() for x in out.splitlines() if x.strip().startswith("run: ")}
    pasted = shlex.split(line.removeprefix("run: "))
    assert code == 1 and pasted[pasted.index("check-sim") + 1] == str(folder)
    assert "covers moving joint(s) [red]j" in out and "\\" not in out
    code, _, out = _go_text([_folder(tmp_path / "f", _env_with(["[abc]_hip", "j2"])), "--lock", lock_path])
    assert code == 1 and "observed pattern '[abc]_hip'" in out and "covers moving joint(s) [red]j" in out and "\\" not in out


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
@pytest.mark.parametrize("which", ["params", "deploy"])
def test_a_folder_that_cannot_be_opened_says_read_in_every_output(tmp_path, lock, which):
    from lockwire.check_sim import sim_document
    from lockwire.schema import load_contract

    run = _folder(tmp_path, ENV.replace("effort_limit: 20.0", "effort_limit: 99.0"))
    shut, deploy = run / "params", None
    if which == "deploy":
        shut = tmp_path / "shut"
        shut.mkdir()
        deploy = shut / "deploy.yaml"
        deploy.write_text(DEPLOY)
    args = [run, "--lock", lock, *(["--deploy", deploy] if deploy else [])]
    shut.chmod(0)
    try:
        code, _, out = _go_text(args)
        jcode, doc, _ = _go(args)
        _, tool = sim_document(run, load_contract(lock), lock, deploy)
    finally:
        shut.chmod(0o700)
    assert (code, jcode) == (2, 2) and "cannot read" in out and "cannot write" not in out
    for d in (doc, tool):
        assert d["verdict"] == "REFUSED" and d["exit_code"] == 2 and "cannot read" in d["refused"]
    assert not deploy or out.index("effort_limit is 99") < out.index("REFUSED")  # the settings findings come first


@pytest.mark.parametrize("pat", [".*_hip.*_pi.*", r"l_hip_pitch\d?", "l_hip_pitch{1}", "l_hip_pitch|l_hip_roll", "a" * 121])
@pytest.mark.parametrize("effort", ["20.0", "99.0"])
def test_a_group_whose_pattern_is_not_read_is_named_on_the_default_output_and_in_the_document(tmp_path, lock, pat, effort):
    from lockwire.check_sim import sim_document
    from lockwire.schema import load_contract

    env = ENV.replace("[.*_hip_.*]", "[" + json.dumps(pat) + "]").replace("effort_limit: 20.0", f"effort_limit: {effort}")
    folder = _folder(tmp_path, env)
    code, _, out = _go_text([folder, "--lock", lock])
    lines = [x for x in out.splitlines() if x.startswith("note: the torque limit of actuator group 'hips' was not compared: ")]
    assert code == 0 and len(lines) == 1 and repr(pat[:60]) in lines[0] and "'legs'" not in out
    _, doc, _ = _go([folder, "--lock", lock])
    _, tool = sim_document(folder, load_contract(lock), lock)
    assert doc["group_notes"] == tool["group_notes"] == lines


def test_one_note_for_a_group_with_several_unread_patterns_also_on_a_no_go_run(tmp_path, lock):
    env = ENV.replace("[.*_hip_.*]", r"['a\d', 'b\d', .*_hip_.*]").replace("effort_limit: 10.0", "effort_limit: {'.*_\\d': 1.0}")
    code, doc, _ = _go([_folder(tmp_path, env.replace("20.0", "99.0")), "--lock", lock])
    assert code == 1 and len(doc["group_notes"]) == 2
    assert "group 'hips' was not compared for some of its joints: " in doc["group_notes"][0]
    assert "group 'legs' was not compared: " in doc["group_notes"][1] and "in its effort_limit" in doc["group_notes"][1]
    code, _, out = _go_text([tmp_path / "run", "--lock", lock])
    assert code == 1 and all(n in out.splitlines() for n in doc["group_notes"])


def test_a_run_whose_patterns_are_all_read_has_no_group_note(tmp_path, lock):
    _, doc, out = _go([_folder(tmp_path), "--lock", lock])
    assert doc["group_notes"] == [] and "torque limit of actuator group" not in out


def _groups(pattern_lists):
    return "scene:\n  robot:\n    actuators:\n" + "".join(
        f"      g{i}:\n        joint_names_expr: {json.dumps(p)}\n        effort_limit: 10.0\n" for i, p in enumerate(pattern_lists)
    )


@pytest.mark.parametrize("shape", ["6800 cheap", "400 slow", "60 slow with a deploy file"])
def test_the_matching_work_is_bounded_for_the_whole_file_and_said(tmp_path, monkeypatch, shape):
    from lockwire import policy_handoff as ph

    slow = ".*" * ph._MAX_REPEATS + "(aa|ab|ba|bb)" * ph._MAX_GROUPS + "b"
    count = int(shape.split()[0])
    pats = [f".*_hip{i}" if "cheap" in shape else f"{slow}{i}" for i in range(count)]
    lock_path = _lock_from(tmp_path, _moving_urdf(["a" * (ph._MAX_NAME - 3) + f"{i:03d}" for i in range(40)]))
    folder = _folder(tmp_path, _groups([pats[i : i + 100] for i in range(0, count, 100)]))
    if "deploy" in shape:
        (folder / "params" / "deploy.yaml").write_text(DEPLOY)
    assert os.path.getsize(folder / "params" / "env.yaml") < ph._MAX_SETTINGS_BYTES
    tried = []
    real = ph.re.compile
    monkeypatch.setattr(ph.re, "compile", lambda p, *a: (tried.append(p) if p in pats else None, real(p, *a))[1])
    code, doc, _ = _go([folder, "--lock", lock_path])
    tcode, _, out = _go_text([folder, "--lock", lock_path])
    assert tried == []  # refused before any pattern was matched
    assert (code, tcode, doc["verdict"], doc["exit_code"]) == (2, 2, "REFUSED", 2)
    assert f"holds {count} joint-name patterns" in doc["refused"] and "env.yaml" in doc["refused"]
    assert "REFUSED" in out and "nothing was compared" in out and "agrees" not in out


def test_a_real_sized_run_is_far_under_the_bound_and_every_pattern_is_read(tmp_path):
    from lockwire import policy_handoff as ph

    names = [f"{s}_{j}_joint" for s in ("left", "right") for j in ("hip_yaw", "hip_roll", "hip_pitch", "knee", "ankle_pitch",
             "ankle_roll", "shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow", "wrist_roll", "wrist_pitch", "wrist_yaw")]  # fmt: skip
    kinds = sorted({n.split("_", 1)[1] for n in names})
    pats = [f".*_{k}" for k in kinds] + [f".*{k[:-6]}.*" for k in kinds] + names[:17]
    assert len(pats) == 43
    assert ph._match_steps(pats, names * 3) * 10 < ph._MAX_STEPS
    lock_path = _lock_from(tmp_path, _moving_urdf(names))
    code, doc, _ = _go([_folder(tmp_path, _groups([pats[:20], pats[20:]])), "--lock", lock_path])
    assert code == 0 and doc["not_compared"] == [] and doc["records_kept"] == 2 + 26 + len({n for n in names if any(re.fullmatch(p, n) for p in pats[20:])})
