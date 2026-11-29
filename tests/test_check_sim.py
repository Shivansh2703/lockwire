"""`lockwire check-sim`: a sim file (MJCF/SDF) read beside the lock, value by value.

Fixtures in fixtures/so101/: `lockwire.yaml` (three links cut from so101.urdf plus a
battery), `so101_drift.xml` (MJCF, shoulder mass +15 %, shoulder_pan range narrowed),
`so101.sdf` (agrees with the lock), `so101_density.xml` (mass from geom density).
"""

import json

import pytest
from conftest import FIXTURES
from typer.testing import CliRunner

from lockwire.cli import app
from lockwire.mcp_server import _with_cli_line
from test_mcp_server import _call

SO101 = FIXTURES / "so101"
LOCK = str(SO101 / "lockwire.yaml")


def _run(sim: str) -> tuple[int, dict]:
    result = CliRunner().invoke(app, ["check-sim", str(SO101 / sim), "--lock", LOCK, "--json", "-"])
    return result.exit_code, json.loads(result.stdout)


def test_mass_drift_is_a_violation_naming_the_body_and_both_values():
    code, doc = _run("so101_drift.xml")
    assert code == 1 and doc["verdict"] == "NO-GO"
    by = {f["quantity"]: f for f in doc["findings"] if f["severity"] == "violation"}
    mass = by["model/links/shoulder_link/mass"]  # sim "shoulder" matched by suffix
    assert "<body name='shoulder'>" in mass["observed"] and "0.115007 kg" in mass["observed"]
    assert mass["expected"] == "lock says 0.100006 kg"
    assert (mass["next_command"], mass["next_tool"]) == (
        f"lockwire check-sim {SO101 / 'so101_drift.xml'} --lock {LOCK}",
        "check_sim_config",
    )
    # range is in degrees by MJCF default: -90 deg read as -1.5708 rad, not -90 rad
    assert "-1.5708" in by["model/joints/shoulder_pan/lower"]["observed"]
    assert len(by) == 3  # mass, lower, upper; matching inertia/COM/effort stay quiet


def test_a_link_mass_tolerance_is_the_band_for_the_sim_mass(tmp_path):
    text = (SO101 / "lockwire.yaml").read_text()
    at = "      value: 0.100006\n      unit: kg\n"
    for tol, drift in (("rel_pct: 20", False), ("abs: {value: 1, unit: g}", True)):
        lock = tmp_path / "l.yaml"
        lock.write_text(text.replace(at, f"{at}    mass_tolerance:\n      {tol}\n", 1))
        args = ["check-sim", str(SO101 / "so101_drift.xml"), "--lock", str(lock), "--json", "-"]
        by = {f["quantity"]: f for f in json.loads(CliRunner().invoke(app, args).stdout)["findings"]}
        mass = by.get("model/links/shoulder_link/mass")
        assert bool(mass) is drift and (not drift or "0.100006 kg \u00b1 0.001 kg" in mass["expected"])


def test_matching_sim_is_go_and_lists_what_the_format_cannot_express():
    code, doc = _run("so101.sdf")
    assert code == 0 and doc["verdict"] == "GO" and doc["scored"] > 0
    assert [r["quantity"] for r in doc["cannot_express"]] == ["topology/battery"]


def test_density_mass_is_not_scored_and_unmatched_names_are_listed():
    _code, doc = _run("so101_density.xml")
    rows = {r["quantity"]: r["reason"] for r in doc["not_compared"]}
    assert rows["model/links/base_link/mass"] == "not compared: mass from density"
    assert "sim/unmatched/sim_body/camera_mount" in rows
    assert "sim/unmatched/locked_link/upper_arm_link" in rows


def test_mcp_tool_returns_the_cli_document():
    sim = str(SO101 / "so101_drift.xml")
    sc = _call("check_sim_config", {"path": sim, "lock": LOCK}).structured_content
    _code, doc = _run("so101_drift.xml")
    assert sc.pop("cli_line") == f"lockwire check-sim {sim} --lock {LOCK}"
    assert sc == {k: v for k, v in _with_cli_line(doc, "").items() if k != "cli_line"}


def _joint_doc(tmp_path, defaults="", angle="", body="", joint="", actuator=""):
    xml = (
        f'<mujoco>{angle}{defaults}<worldbody><body name="shoulder"{body}>'
        f'<joint name="shoulder_pan" {joint}/></body></worldbody>'
        f"<actuator>{actuator}</actuator></mujoco>"
    )
    (tmp_path / "s.xml").write_text(xml)
    return _run(str(tmp_path / "s.xml"))[1]


def _violations(doc):
    return {f["quantity"] for f in doc["findings"] if f["severity"] == "violation"}


def test_forcerange_is_multiplied_by_gear_to_joint_effort(tmp_path):
    # MuJoCo XML reference (actuator/general: gear, forcerange), read 2026-11-05
    act = '<motor joint="shoulder_pan" gear="2 0 0 0 0 0" forcerange="-5 5"/>'
    assert "model/joints/shoulder_pan/effort" not in _violations(_joint_doc(tmp_path, actuator=act))


def test_joint_range_from_a_default_class_is_compared(tmp_path):
    # MuJoCo XML reference (default; body/childclass), read 2026-11-05: 110 deg is the lock's
    d = '<default><default class="arm"><joint range="-90 90"/></default></default>'
    doc = _joint_doc(tmp_path, defaults=d, body=' childclass="arm"')
    assert "model/joints/shoulder_pan/lower" in _violations(doc)
    doc = _joint_doc(tmp_path, defaults=d, joint='class="arm"')
    assert "model/joints/shoulder_pan/lower" in _violations(doc)


def test_radian_compiler_reads_ranges_unchanged(tmp_path):
    # MuJoCo XML reference (compiler/angle), read 2026-11-05
    doc = _joint_doc(tmp_path, angle='<compiler angle="radian"/>', joint='range="-1.91986 1.91986"')
    assert "model/joints/shoulder_pan/lower" not in _violations(doc)
    doc = _joint_doc(tmp_path, angle='<compiler angle="radian"/>', joint='range="-1.5 1.5"')
    assert (
        "sim file says -1.5"
        in next(f for f in doc["findings"] if f["quantity"].endswith("/lower"))["observed"]
    )


def test_autolimits_false_counts_a_range_only_when_limited_is_true(tmp_path):
    # MuJoCo XML reference (compiler/autolimits; joint/limited), read 2026-11-22
    off, r = '<compiler autolimits="false"/>', 'range="-90 90"'
    doc = _joint_doc(tmp_path, angle=off, joint=r)
    assert "model/joints/shoulder_pan/lower" not in _violations(doc)
    doc = _joint_doc(tmp_path, angle=off, joint=f'{r} limited="true"')
    assert "model/joints/shoulder_pan/lower" in _violations(doc)
    assert "model/joints/shoulder_pan/lower" in _violations(_joint_doc(tmp_path, joint=r))  # default
    doc = _joint_doc(tmp_path, angle='<compiler autolimits="true"/>', joint=r)
    assert "model/joints/shoulder_pan/lower" in _violations(doc)


def test_agreeing_sim_prints_one_line_and_the_lock_is_found_beside_it(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no lockwire.yaml here: the one beside the sim file is used
    result = CliRunner().invoke(app, ["check-sim", str(SO101 / "so101.sdf")])
    assert result.exit_code == 0
    assert result.output.splitlines() == [
        "lockwire: so101.sdf agrees with lockwire.yaml (23 values compared)"
    ]


def test_drifted_sim_still_names_each_mismatch():
    result = CliRunner().invoke(app, ["check-sim", str(SO101 / "so101_drift.xml"), "--lock", LOCK])
    assert result.exit_code == 1 and "agrees with" not in result.output
    assert "VIOLATION model/links/shoulder_link/mass" in result.output


def test_damping_hint_does_not_name_a_command_the_tool_lacks(tmp_path):
    doc = _joint_doc(tmp_path, joint='damping="0.4"')
    row = next(f for f in doc["findings"] if f["quantity"].endswith("shoulder_pan/damping"))
    text = json.dumps(row)
    assert "lock a" not in text and "yet" not in text  # bites a hint with no real command or a promise
    assert "not compared (the lockfile does not record it); nothing to do" in text


def test_a_row_the_files_cannot_score_offers_no_rerun_of_the_same_command():
    _code, doc = _run("so101_density.xml")
    unscored = [f for f in doc["findings"] if f["severity"] == "not_scored"]
    assert unscored and not any(f.get("next_command") for f in unscored)


_ARM = (
    '<mujoco><worldbody><body name="shoulder">'
    '<inertial mass="0.100006" pos="-0.03076 -0.0000167 -0.02527"/>'
    '<joint name="shoulder_pan" range="-90 90"/></body></worldbody></mujoco>'
)


def _rows(doc):
    return [(f["severity"], f["quantity"], f["observed"], f["expected"]) for f in doc["findings"]]


def _scene(tmp_path, scene, **files):
    (tmp_path / "s.xml").write_text(scene)
    for name, text in files.items():
        (tmp_path / f"{name}.xml").write_text(text)
    return _run(str(tmp_path / "s.xml"))


def test_a_scene_that_includes_the_arm_compares_the_arms_values(tmp_path):
    (tmp_path / "arm.xml").write_text(_ARM)
    alone = _run(str(tmp_path / "arm.xml"))
    code, doc = _scene(tmp_path, '<mujoco><include file="arm.xml"/></mujoco>')
    assert (code, doc["verdict"]) == (1, "NO-GO") and (code, doc["verdict"]) == (alone[0], alone[1]["verdict"])
    assert _rows(doc) == _rows(alone[1]) and "model/joints/shoulder_pan/lower" in _violations(doc)


def test_autolimits_false_set_in_an_included_file_is_honoured(tmp_path):
    top = _ARM.replace("<worldbody>", '<include file="comp.xml"/><worldbody>')
    _code, doc = _scene(tmp_path, top, comp='<mujoco><compiler autolimits="false"/></mujoco>')
    assert "model/joints/shoulder_pan/lower" not in _violations(doc)
    assert ("warning", "model/joints/shoulder_pan/limits") in {(s, q) for s, q, *_ in _rows(doc)}


def test_an_included_compilers_angle_joins_the_top_levels_and_a_clash_is_refused(tmp_path):
    top = _ARM.replace("<worldbody>", '<compiler autolimits="false"/><include file="c.xml"/><worldbody>')
    top = top.replace('range="-90 90"', 'range="-1.91986 1.91986" limited="true"')
    _code, doc = _scene(tmp_path, top, c='<mujoco><compiler angle="radian"/></mujoco>')
    assert not _violations(doc)  # both compiler elements are read: radians from one, limits-when-limited from the other
    clash = top.replace('autolimits="false"', 'angle="degree"')
    result = CliRunner().invoke(app, ["check-sim", str(tmp_path / "s.xml"), "--lock", LOCK])
    assert result.exit_code == 0
    (tmp_path / "s.xml").write_text(clash)
    result = CliRunner().invoke(app, ["check-sim", str(tmp_path / "s.xml"), "--lock", LOCK])
    assert result.exit_code == 2 and "<compiler angle> is 'degree' in one file and 'radian' in another" in result.output


def test_an_include_that_cannot_be_read_is_refused_not_ignored(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "arm.xml").write_text(_ARM)
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "mid.xml").write_text('<mujoco><include file="arm.xml"/></mujoco>')
    (tmp_path / "in" / "arm.xml").write_text(_ARM)
    body = '<mujoco><worldbody><body name="shoulder"><include file="arm.xml"/></body></worldbody></mujoco>'
    for text, said in (
        ('<mujoco><include file="../out/arm.xml"/></mujoco>', "is not a file inside"),
        ('<mujoco><include file="gone.xml"/></mujoco>', "is not a file inside"),
        ('<mujoco><include file="mid.xml"/></mujoco>', "inside an included file or a body is not read"),
        (body, "inside an included file or a body is not read"),
    ):
        sim = tmp_path / "in" / "s.xml"
        sim.write_text(text)
        result = CliRunner().invoke(app, ["check-sim", str(sim), "--lock", LOCK, "--json", "-"])
        assert result.exit_code == 2 and said in result.output and "check-sim failed" in result.output, text


_LIMITS = "-1.91986..1.91986 rad"
_FREE = {
    "no_range": dict(),
    "limited_false": dict(joint='range="-90 90" limited="false"'),
    "class_turns_limits_off": dict(
        defaults='<default><joint limited="false"/></default>', joint='range="-90 90"'
    ),
    "zero_range": dict(joint='range="0 0"'),
    "autolimits_false": dict(angle='<compiler autolimits="false"/>', joint='range="-90 90"'),
}


def _free_doc(tmp_path, defaults="", angle="", joint=""):
    # a scored mass beside the joint, so the verdict is GO and not NOT SCORED
    xml = (
        f'<mujoco>{angle}{defaults}<worldbody><body name="shoulder">'
        '<inertial mass="0.100006" pos="-0.03076 -0.0000167 -0.02527"/>'
        f'<joint name="shoulder_pan" {joint}/></body></worldbody></mujoco>'
    )
    (tmp_path / "s.xml").write_text(xml)
    return _run(str(tmp_path / "s.xml"))[1]


def _free_joint_rows(doc):
    return [f for f in doc["findings"] if f["quantity"] == "model/joints/shoulder_pan/limits"]


def _check_free(sim):
    result = CliRunner().invoke(app, ["check-sim", str(sim), "--lock", LOCK])
    text = " ".join(result.output.split())
    assert result.exit_code == 0 and "GO with notes: 1 warning(s)" in text and "agrees with" not in text
    assert f"the sim file leaves joint 'shoulder_pan' free, expected the lockfile limits it to {_LIMITS}" in text


@pytest.mark.parametrize("form", _FREE)
def test_a_limited_joint_left_free_in_mjcf_is_a_warning(tmp_path, form):
    doc = _free_doc(tmp_path, **_FREE[form])
    (row,) = _free_joint_rows(doc)
    assert row["severity"] == "warning" and row["expected"] == f"the lockfile limits it to {_LIMITS}"
    assert (doc["verdict"], doc["exit_code"], doc["counts"]["warning"]) == ("GO_WITH_NOTES", 0, 1)
    assert not any(f["quantity"].endswith(("/lower", "/upper")) for f in doc["findings"])
    _check_free(tmp_path / "s.xml")


def test_a_limited_joint_left_free_in_sdf_is_a_warning(tmp_path):
    text = (SO101 / "so101.sdf").read_text()
    cut = "<limit><lower>-1.91986</lower><upper>1.91986</upper>\n        <effort>10</effort><velocity>10</velocity></limit>"
    assert cut in text
    (tmp_path / "s.sdf").write_text(text.replace(cut, ""))
    _check_free(tmp_path / "s.sdf")


def test_a_joint_the_lock_does_not_limit_gets_no_warning(tmp_path):
    lock = tmp_path / "l.yaml"
    lock.write_text((SO101 / "lockwire.yaml").read_text().replace("      lower: -1.91986\n      upper: 1.91986\n", ""))
    _free_doc(tmp_path)
    args = ["check-sim", str(tmp_path / "s.xml"), "--lock", str(lock), "--json", "-"]
    out = json.loads(CliRunner().invoke(app, args).stdout)
    assert not _free_joint_rows(out) and out["counts"]["warning"] == 0


def test_a_limited_joint_in_the_sim_that_differs_is_still_a_violation(tmp_path):
    doc = _joint_doc(tmp_path, joint='range="-90 90"')
    assert doc["verdict"] == "NO-GO" and "model/joints/shoulder_pan/lower" in _violations(doc)
    assert not _free_joint_rows(doc)


@pytest.mark.parametrize(
    ("kind", "limits"), [("fixed", ("0.0", "0.0")), ("continuous", ("-1.91986", "1.91986"))]
)
def test_a_fixed_or_continuous_lock_joint_with_limits_gets_no_warning(tmp_path, kind, limits):
    text = (SO101 / "lockwire.yaml").read_text()
    text = text.replace("  - name: shoulder_pan\n    type: revolute", f"  - name: shoulder_pan\n    type: {kind}")
    text = text.replace("lower: -1.91986\n      upper: 1.91986", f"lower: {limits[0]}\n      upper: {limits[1]}")
    lock = tmp_path / "l.yaml"
    lock.write_text(text)
    _free_doc(tmp_path)
    args = ["check-sim", str(tmp_path / "s.xml"), "--lock", str(lock), "--json", "-"]
    doc = json.loads(CliRunner().invoke(app, args).stdout)
    assert not _free_joint_rows(doc) and doc["counts"]["warning"] == 0
    assert (doc["verdict"], doc["exit_code"]) == ("GO", 0)  # as on the base: two not-scored rows
    nots = {f["quantity"] for f in doc["findings"] if f["severity"] == "not_scored"}
    assert {"model/joints/shoulder_pan/lower", "model/joints/shoulder_pan/upper"} <= nots


def test_one_joint_free_and_another_differing_is_no_go_with_both_rows(tmp_path):
    (tmp_path / "s.xml").write_text(
        '<mujoco><worldbody><body name="shoulder">'
        '<inertial mass="0.100006" pos="-0.03076 -0.0000167 -0.02527"/>'
        '<joint name="shoulder_pan"/><joint name="shoulder_lift" range="-90 90"/>'
        "</body></worldbody></mujoco>"
    )
    code, doc = _run(str(tmp_path / "s.xml"))
    assert (code, doc["verdict"]) == (1, "NO-GO")
    assert len(_free_joint_rows(doc)) == 1 and "model/joints/shoulder_lift/lower" in _violations(doc)
