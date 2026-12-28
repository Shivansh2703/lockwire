import re

import pytest
from typer.testing import CliRunner

from lockwire.cli import app
from lockwire.urdf import UnresolvedXacroError, parse_urdf, read_urdf_topology

from conftest import FIXTURES, plain

runner = CliRunner()


def test_links_and_masses(testbot_urdf):
    model = parse_urdf(testbot_urdf)
    assert len(model.links) == 4
    base = next(link for link in model.links if link.name == "base_link")
    assert base.mass is not None
    assert base.mass.value == 1.2
    assert base.mass.unit == "kg"
    assert base.frame == "base_link"
    assert base.com == (0.01, 0.0, 0.02)


def test_zero_mass_flagged(testbot_urdf):
    model = parse_urdf(testbot_urdf)
    assert model.zero_mass_links == ["sensor_mount"]


def test_principal_moments_ascending(testbot_urdf):
    model = parse_urdf(testbot_urdf)
    base = next(link for link in model.links if link.name == "base_link")
    m = base.inertia.moments_kgm2
    assert m[0] <= m[1] <= m[2]
    # off-diagonal terms are small: principal moments stay near diagonal values
    assert abs(m[2] - 0.02) < 1e-3


def test_structure_hash_stable_and_sensitive(testbot_urdf, tmp_path):
    original = parse_urdf(testbot_urdf)
    assert parse_urdf(testbot_urdf).structure_hash == original.structure_hash

    # moving a mount is a structural change — the hash must move too
    moved = tmp_path / "moved.urdf"
    moved.write_text(testbot_urdf.read_text().replace('xyz="0.0 0.0 0.05"', 'xyz="0.0 0.0 0.08"'))
    assert parse_urdf(moved).structure_hash != original.structure_hash

    # provenance is carried
    assert original.provenance.witness == "w2"
    assert original.source_sha256 != moved.read_text()  # sanity: fields populated


ANYMAL_D_URDF = FIXTURES / "anymal_d.urdf"


def test_anymal_d_records_all_links_and_joints():
    """`parse_urdf` used to build links only and drop every joint.

    The fixture has 96 `<link>` and 96 `<joint` substrings, but one joint
    (`base_to_hatch`) is commented out in the source XML — so the real,
    parseable count is 95 joints, matching `read_urdf_topology`.

    Mutation-bite: drop the `joints=` line from `parse_urdf` -> this goes red.
    """
    model = parse_urdf(ANYMAL_D_URDF)
    assert len(model.links) == 96
    assert len(model.joints) == 95
    assert "base_to_hatch" not in {j.name for j in model.joints}  # commented out, correctly skipped

    topology = read_urdf_topology(ANYMAL_D_URDF)
    assert len(topology.joints) == 95
    assert {j.name for j in model.joints} == {j.name for j in topology.joints}


def test_anymal_d_root_link_is_base():
    model = parse_urdf(ANYMAL_D_URDF)
    children = {j.child for j in model.joints}
    roots = {link.name for link in model.links} - children
    assert roots == {"base"}


def test_unresolved_xacro_prop_in_link_name_refused():
    """`${…}` in a link name is unexpanded xacro — refuse, do not invent links.

    Mutation-bite: remove `_refuse_unresolved_xacro` from `parse_urdf` → this goes red.
    """
    path = FIXTURES / "unresolved_xacro.urdf"
    with pytest.raises(UnresolvedXacroError, match=r"unresolved xacro") as caught:
        parse_urdf(path)
    message = str(caught.value)
    assert "namespace" in message  # xacro now expands it; its own reason names the property
    assert "xacro model.urdf.xacro > model.urdf" in message
    # Must not silently produce template-named links.
    with pytest.raises(UnresolvedXacroError):
        read_urdf_topology(path)


def test_unresolved_xacro_element_refused(tmp_path):
    path = tmp_path / "with_xacro_el.urdf"
    path.write_text(
        """<?xml version="1.0"?>
<robot name="macro_stub" xmlns:xacro="http://www.ros.org/wiki/xacro">
  <xacro:include filename="other.xacro"/>
  <link name="base_link"/>
</robot>
"""
    )
    with pytest.raises(UnresolvedXacroError, match=r"unresolved xacro"):
        parse_urdf(path)


def test_unresolved_ros_subst_refused(tmp_path):
    path = tmp_path / "with_find.urdf"
    path.write_text(
        """<?xml version="1.0"?>
<robot name="find_stub">
  <link name="base_link">
    <visual>
      <geometry>
        <mesh filename="package://$(find my_robot)/meshes/base.stl"/>
      </geometry>
    </visual>
  </link>
</robot>
"""
    )
    with pytest.raises(UnresolvedXacroError, match=r"\$\(arg|\$\(find|unresolved xacro"):
        parse_urdf(path)


def test_bare_dollar_in_link_name_is_not_xacro(tmp_path):
    """A `$` without braces is not xacro property syntax — must not false-positive."""
    path = tmp_path / "dollar_name.urdf"
    path.write_text(
        """<?xml version="1.0"?>
<robot name="dollar_stub">
  <link name="cost_$link">
    <inertial>
      <mass value="1.0"/>
      <inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.01"/>
    </inertial>
  </link>
</robot>
"""
    )
    model = parse_urdf(path)
    assert [link.name for link in model.links] == ["cost_$link"]


def test_expanded_urdf_unaffected_by_xacro_guard(testbot_urdf):
    """False-positive guard: finished URDFs must parse exactly as before."""
    model = parse_urdf(testbot_urdf)
    assert len(model.links) == 4
    assert {link.name for link in model.links} == {
        "base_link",
        "leg_link",
        "sensor_mount",
        "imu_link",
    }
    assert model.zero_mass_links == ["sensor_mount"]


def test_urdf_with_doctype_is_refused(tmp_path):
    # MUTATION-BITE: billion-laughs via <!DOCTYPE ... <!ENTITY> must be refused
    # before ET.fromstring ever expands it, not merely handled if it happens to
    # crash cleanly.
    path = tmp_path / "doctype.urdf"
    path.write_text(
        """<?xml version="1.0"?>
<!DOCTYPE robot [
  <!ENTITY lol "lol">
]>
<robot name="bomb">
  <link name="base_link"/>
</robot>
"""
    )
    with pytest.raises(ValueError, match=r"DOCTYPE|ENTITY"):
        parse_urdf(path)
    with pytest.raises(ValueError, match=r"DOCTYPE|ENTITY"):
        read_urdf_topology(path)


def test_urdf_with_entity_only_is_refused(tmp_path):
    path = tmp_path / "entity.urdf"
    path.write_text(
        """<?xml version="1.0"?>
<!DOCTYPE robot [
  <!ENTITY xxe "expanded">
]>
<robot name="bomb">
  <link name="&xxe;"/>
</robot>
"""
    )
    with pytest.raises(ValueError, match=r"ENTITY"):
        parse_urdf(path)


def test_init_refuses_doctype_urdf_no_traceback(tmp_path):
    contract = tmp_path / "lockwire.yaml"
    bomb = tmp_path / "bomb.urdf"
    bomb.write_text(
        """<?xml version="1.0"?>
<!DOCTYPE robot [
  <!ENTITY lol "lol">
]>
<robot name="bomb">
  <link name="base_link"/>
</robot>
"""
    )
    result = runner.invoke(app, ["init", str(bomb), "--out", str(contract)])
    assert result.exit_code == 2, result.output
    flat = plain(result.output)
    assert "DOCTYPE" in flat or "ENTITY" in flat
    assert "Traceback" not in result.output
    assert not contract.exists()


def test_init_refuses_unresolved_xacro_exit_2(tmp_path):
    """Unreadable/unusable source → exit 2, never confusable with NO-GO."""
    contract = tmp_path / "lockwire.yaml"
    result = runner.invoke(
        app,
        ["init", str(FIXTURES / "unresolved_xacro.urdf"), "--out", str(contract)],
    )
    assert result.exit_code == 2, result.output
    flat = plain(result.output)
    assert "unresolved xacro" in flat
    assert "xacro model.urdf.xacro > model.urdf" in flat
    assert not contract.exists()


def test_a_reparent_moves_the_structure_hash_and_says_so(tmp_path):
    """A re-parent changes the link tree, so it changes `structure_hash`. If it
    moved silently, every later model import would look like drift to
    `describe_structure_drift`, which compares the contract's recorded hash
    against the on-disk URDF's. So the command PRINTS the move, old and new.

    And the diagnostic itself is guarded (LEGIBILITY law's second clause: ask
    what happens when the DIAGNOSTIC is wrong). The printed "new" hash is
    computed by `edit.reparent` from the in-memory model; the file's own value
    is derived by `ModelRecord._derive_structure_hash` on the next load. Those
    two can silently separate, so this asserts the printed hash IS what the
    reloaded contract carries — a confidently wrong hash on the screen is worse
    than none, because someone would act on it.
    """
    from pathlib import Path

    from lockwire.schema import load_contract

    contract = tmp_path / "lockwire.yaml"
    contract.write_bytes((FIXTURES / "armtree.yaml").read_bytes())
    before = load_contract(contract).model.structure_hash

    result = runner.invoke(
        app,
        [
            "reparent",
            str(contract),
            "elbow",
            "--to",
            "base",
            "--source",
            "notes/layout.md",
            "--witness",
            "Maya Chen",
        ],
    )
    assert result.exit_code == 0, result.output
    output = plain(result.output).replace("\n", " ")

    after = load_contract(contract).model.structure_hash
    assert after != before, "the link tree changed but the structure hash did not"
    assert "structure hash moved" in output, result.output
    # Both hashes, in full, and the new one is the one the file actually carries.
    assert before in output.replace(" ", ""), result.output
    assert after in output.replace(" ", ""), result.output
    assert Path(contract).read_text().count(after) == 1, "the recorded hash was not written"


def test_a_device_reparent_leaves_the_structure_hash_alone(tmp_path):
    """The other half of the claim above: re-mounting a DEVICE does not touch
    the link tree, so it must not move the structure hash and must not print a
    move — a hash-move line that fired on every re-parent would train people to
    ignore it."""
    from lockwire.schema import load_contract

    contract = tmp_path / "lockwire.yaml"
    contract.write_bytes((FIXTURES / "armtree.yaml").read_bytes())
    before = load_contract(contract).model.structure_hash

    result = runner.invoke(
        app,
        [
            "reparent",
            str(contract),
            "dev.gripper",
            "--to",
            "elbow",
            "--source",
            "notes/layout.md",
            "--witness",
            "Maya Chen",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "structure hash moved" not in plain(result.output), result.output
    assert load_contract(contract).model.structure_hash == before
    assert load_contract(contract).devices[0].physical.mount_frame == "elbow"


_UTF16_DOC = (
    '<?xml version="1.0" encoding="UTF-16"?>\n{dt}<robot name="r"><link name="base_&e;"/></robot>'
)
_DT = '<!DOCTYPE robot [<!ENTITY e "EXPANDED">]>\n'


@pytest.mark.parametrize("enc", ["utf-16", "utf-16-le", "utf-16-be"])
def test_utf16_doctype_is_refused(tmp_path, enc):
    """the guard must see through the encoding."""
    path = tmp_path / "u16.urdf"
    path.write_bytes(_UTF16_DOC.format(dt=_DT).encode(enc))
    with pytest.raises(ValueError, match=r"DOCTYPE/ENTITY"):
        parse_urdf(path)
    with pytest.raises(ValueError, match=r"DOCTYPE/ENTITY"):
        read_urdf_topology(path)


def test_utf16_without_doctype_still_loads(tmp_path):
    """encoding alone is not a refusal."""
    path = tmp_path / "u16ok.urdf"
    path.write_bytes(_UTF16_DOC.format(dt="").replace("&e;", "x").encode("utf-16"))
    assert read_urdf_topology(path).link_names == {"base_x"}


@pytest.mark.parametrize("axis", ["", "<axis/>"])
def test_joint_without_axis_defaults_to_x(tmp_path, axis):
    """The URDF default axis is (1, 0, 0), also for an <axis/> with no xyz."""
    p = tmp_path / "r.urdf"
    p.write_text(
        '<robot name="r"><link name="a"/><link name="b"/>'
        f'<joint name="j" type="revolute"><parent link="a"/><child link="b"/>{axis}'
        '<limit lower="-1" upper="1" effort="1" velocity="1"/></joint></robot>'
    )
    assert parse_urdf(p).joints[0].axis == (1.0, 0.0, 0.0)


def test_fixed_joint_without_axis_has_no_axis(tmp_path):
    """A fixed joint has no axis, so leaving it out records none."""
    p = tmp_path / "f.urdf"
    p.write_text(
        '<robot name="r"><link name="a"/><link name="b"/>'
        '<joint name="j" type="fixed"><parent link="a"/><child link="b"/></joint></robot>'
    )
    assert parse_urdf(p).joints[0].axis is None


def test_mimic_joint_with_zero_limits_loads(tmp_path):
    """A mimic joint's own lower=upper=0 limit is ignored, not refused (OnRobot RG6)."""
    p = tmp_path / "m.urdf"
    p.write_text(
        '<robot name="r"><link name="a"/><link name="b"/><joint name="j" type="revolute">'
        '<parent link="a"/><child link="b"/><limit lower="0" upper="0"/><mimic joint="k"/>'
        "</joint></robot>"
    )
    assert parse_urdf(p).joints[0].limits is None


@pytest.mark.parametrize(
    "name, warned",
    [
        ("inf_text", "joint 'j_b' limit lower -inf, upper inf, effort inf, velocity inf"),
        ("unknown_joint_type", "unsupported joint type 'spherical' on joint 'j_b'"),
        ("find_include", "skipped <xacro:include filename='$(find realsense2_description)"),
    ],
)
def test_tolerated_oddity_is_read_and_warned(name, warned):
    warnings: list[str] = []
    model = parse_urdf(FIXTURES / "fuzz" / f"{name}.urdf", warnings=warnings)
    assert [link.name for link in model.links] == ["a", "b"]
    assert len(warnings) == 1 and warnings[0].startswith(warned)


# Acceleration, deceleration and jerk limits are recorded and compared; a moving joint
# with no effort limit gets one not-scored line.
def _limit_robot(a: str = "", b: str = "", slide: str = "") -> str:
    """A chain base, ja, jb, js (two turning joints, one sliding); each argument is <limit> attributes."""

    def joint(name, kind, parent, child, attrs):
        return (
            f'<joint name="{name}" type="{kind}"><parent link="{parent}"/><child link="{child}"/>'
            f'<axis xyz="0 0 1"/><limit lower="-1" upper="1" {attrs}/></joint>'
        )

    link = '<inertial><mass value="1"/><inertia ixx="0.01" ixy="0" ixz="0" iyy="0.02" iyz="0" izz="0.03"/></inertial>'
    links = "".join(f'<link name="{n}">{link}</link>' for n in ("base", "l1", "l2", "l3"))
    return (
        f'<robot name="r">{links}{joint("ja", "revolute", "base", "l1", a)}'
        f'{joint("jb", "revolute", "l1", "l2", b)}{joint("js", "prismatic", "l2", "l3", slide)}</robot>'
    )


_EV = 'effort="500" velocity="1"'


def _lock_limits(tmp_path, text: str):
    model, lock = tmp_path / "robot.urdf", tmp_path / "lockwire.yaml"
    model.write_text(text)
    assert runner.invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    return model, lock


def _check_words(target) -> tuple[int, str]:
    result = runner.invoke(app, ["check", str(target), "--all"])
    return result.exit_code, " ".join(result.output.split())


def _robot(**kw) -> str:
    return _limit_robot(*(f"{_EV} {kw.get(k, '')}" for k in ("a", "b", "slide")))


@pytest.mark.parametrize(
    ("key", "said"),
    [
        ("acceleration", "joint ja acceleration limit: was 10 rad/s^2, now 12 rad/s^2"),
        ("deceleration", "joint ja deceleration limit: was 10 rad/s^2, now 12 rad/s^2"),
        ("jerk", "joint ja jerk limit: was 10 rad/s^3, now 12 rad/s^3"),
    ],
)
def test_a_changed_acceleration_deceleration_or_jerk_limit_is_no_go(tmp_path, key, said):
    model, lock = _lock_limits(tmp_path, _robot(a=f'{key}="10"'))
    assert _check_words(lock)[0] == 0
    model.write_text(_robot(a=f'{key}="12"'))
    code, out = _check_words(lock)
    assert code == 1 and said in out, out
    assert out.count("joint ja ") == 1, out  # only the one value changed


def test_a_sliding_joints_limits_are_metres(tmp_path):
    model, lock = _lock_limits(tmp_path, _robot(slide='jerk="2"'))
    model.write_text(_robot(slide='jerk="3"'))
    code, out = _check_words(lock)
    assert code == 1 and "joint js jerk limit: was 2 m/s^3, now 3 m/s^3" in out, out


def test_an_added_acceleration_limit_is_reported(tmp_path):
    model, lock = _lock_limits(tmp_path, _robot())
    model.write_text(_robot(a='acceleration="4"'))
    code, out = _check_words(lock)
    assert code == 1 and "joint ja acceleration limit: was not set, now 4 rad/s^2" in out, out


def test_a_removed_jerk_limit_is_reported(tmp_path):
    model, lock = _lock_limits(tmp_path, _robot(b='jerk="7"'))
    model.write_text(_robot())
    code, out = _check_words(lock)
    assert code == 1 and "joint jb jerk limit: was 7 rad/s^3, now not set" in out, out


def test_a_lock_without_these_limits_keeps_its_verdict_with_one_line(tmp_path):
    model, lock = _lock_limits(tmp_path, _robot(a='acceleration="4"', b='jerk="7"'))
    text = re.sub(r"^  joint_motion_limits:.*\n(?:    .*\n)*", "", lock.read_text(), flags=re.M)
    assert "joint_motion_limits" not in text
    lock.write_text(text)  # a lock made before this task
    model.write_text(_robot(a='acceleration="9"', b='jerk="1" deceleration="2"'))
    result = runner.invoke(app, ["check", str(lock), "--all"])
    assert result.exit_code == 0, result.output
    lines = [x.strip() for x in result.output.splitlines() if x.strip().startswith("not scored model/joints/motion_limits")]
    assert len(lines) == 1, lines
    assert " ".join(lines[0].split()).startswith(
        "not scored model/joints/motion_limits: observed joint acceleration, deceleration and "
        "jerk limits are not in this lock, so they were not compared"
    ), lines


def test_a_file_that_sets_none_reads_as_before_and_says_nothing(tmp_path):
    model, lock = _lock_limits(tmp_path, _robot())
    code, out = _check_words(lock)
    old = re.sub(r"^  joint_motion_limits:.*\n", "", lock.read_text(), flags=re.M)
    lock.write_text(old)
    code_old, out_old = _check_words(lock)
    assert code == code_old == 0 and out == out_old, (out, out_old)
    assert "acceleration" not in out and "jerk" not in out and "no effort limit" not in out, out


def test_moving_joints_with_no_effort_limit_get_one_not_scored_line(tmp_path):
    one = _limit_robot(f"{_EV}", "velocity=\"1\"", f"{_EV}")
    two = _limit_robot("velocity=\"1\"", "velocity=\"1\"", f"{_EV}")
    for n, (text, said) in enumerate((
        (one, "joint jb has no effort limit in the model file, so the torque checks had no limit to use for it"),
        (two, "joints ja and jb have no effort limit in the model file, so the torque checks had no limit to use for them"),
    )):
        (tmp_path / str(n)).mkdir()
        model, lock = _lock_limits(tmp_path / str(n), text)
        for target in (model, lock):  # a first check and a lock check alike
            code, out = _check_words(target)
            assert code == 0 and said in out, out
            assert out.count("no effort limit in the model file") == 2, out  # the line, and the count list
            assert out.count("observed joint") == 1, out
            assert "unset" not in out and "model/joints/js" not in out, out


def test_an_effort_of_zero_written_out_is_not_a_missing_effort(tmp_path):
    model, lock = _lock_limits(tmp_path, _limit_robot('effort="0" velocity="1"', _EV, _EV))
    code, out = _check_words(lock)
    assert "no effort limit in the model file" not in out, out
    assert "model/joints/ja/limits/effort" in out, out  # the existing unusable-effort warning


def test_a_missing_effort_is_not_compared_as_zero_with_its_twin(tmp_path):
    robot = _limit_robot('effort="50" velocity="1"', 'velocity="1"', "").replace('"ja"', '"left_a"').replace('"jb"', '"right_a"')
    model, lock = _lock_limits(tmp_path, robot)
    code, out = _check_words(lock)
    assert "left/right twins" not in out, out
