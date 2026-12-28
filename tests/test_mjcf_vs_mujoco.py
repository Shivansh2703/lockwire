"""Lockwire's MJCF reading checked against MuJoCo's own compiled model (dev-only dependency)."""

import math

import pytest

from lockwire.mjcf import parse_mjcf

mujoco = pytest.importorskip("mujoco", reason="MuJoCo is a dev-only dependency; not installed")

MASS = """<mujoco>
  <default>
    <default class="heavy"><geom mass="2"/></default>
    <geom size="0.05" mass="0.5"/>
  </default>
  <worldbody>
    <body name="a" pos="0 0 1">
      <geom type="sphere" size="0.1" mass="1"/><geom type="sphere" size="0.1" pos="0.3 0 0" mass="0.25"/>
      <body name="b" childclass="heavy" pos="0 0 1">
        <joint name="jb" type="hinge"/><geom type="box" size="0.1 0.1 0.1"/>
        <body name="c" pos="0 0 1"><joint name="jc"/><geom type="capsule" size="0.05 0.1" class="heavy"/></body>
      </body>
      <body name="d" pos="1 0 0"><joint name="jd"/>
        <inertial pos="0 0 0" mass="3" diaginertia="1 1 1"/><geom type="sphere" size="0.1" mass="99"/>
      </body>
      <body name="e" pos="2 0 0"><joint name="je"/><geom type="sphere" size="0.1"/></body>
    </body>
  </worldbody>
</mujoco>"""

DYN = """<mujoco>
  <default>
    <default class="arm"><joint damping="0.3" armature="0.01" frictionloss="0.02" range="-30 30"/>
      <motor gear="5" ctrlrange="-2 2" forcerange="-4 4"/></default>
  </default>
  <worldbody><body name="base"><geom size="0.1" mass="1"/>
    <body name="l1" childclass="arm" pos="0 0 1"><geom size="0.1" mass="1"/>
      <joint name="j1" axis="0 1 0"/>
      <body name="l2" pos="0 0 1"><geom size="0.1" mass="1"/>
        <joint name="j2" type="slide" range="-0.1 0.2" damping="1.5"/></body></body></body></worldbody>
  <actuator><motor name="m1" joint="j1" class="arm"/>
    <motor name="m2" joint="j2" gear="-3" ctrlrange="-1 1"/></actuator>
</mujoco>"""

OFF = """<mujoco><compiler autolimits="{auto}"/>
  <worldbody><body name="base"><geom size="0.1" mass="1"/>
    <body name="l1" pos="0 0 1"><geom size="0.1" mass="1"/><joint name="j1" range="-1 1" {jl}/></body>
  </body></worldbody>
  <actuator><motor joint="j1" gear="2" ctrlrange="-3 3" forcerange="-5 5" {al}/></actuator>
</mujoco>"""


def load(tmp_path, xml):
    path = tmp_path / "m.xml"
    path.write_text(xml)
    dyn: dict = {}
    return parse_mjcf(path, dynamics=dyn), dyn, mujoco.MjModel.from_xml_path(str(path))


def check_joints(model, dyn, m):
    """Each joint's range and the six recorded values equal what MuJoCo compiled."""
    for j in model.joints:
        jid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, j.name)
        if jid < 0:
            continue
        if m.jnt_limited[jid]:
            assert (j.limits.lower, j.limits.upper) == pytest.approx(tuple(m.jnt_range[jid]))
        else:
            assert j.limits is None
        d, dof = dyn.get(j.name), m.jnt_dofadr[jid]
        for got, want in (
            (d and d.damping, m.dof_damping[dof]),
            (d and d.armature, m.dof_armature[dof]),
            (d and d.friction_loss, m.dof_frictionloss[dof]),
        ):
            assert (got or 0.0) == pytest.approx(want)
        acts = [a for a in range(m.nu) if m.actuator_trnid[a, 0] == jid]
        if not acts:
            assert d is None or (d.effort, d.gear, d.ctrl_range) == (None, None, None)
            continue
        a = acts[0]
        gear = m.actuator_gear[a, 0]
        assert d.gear == pytest.approx(gear)
        if m.actuator_ctrllimited[a]:
            assert d.ctrl_range == pytest.approx(tuple(m.actuator_ctrlrange[a]))
        else:
            assert d.ctrl_range is None
        want = []  # MuJoCo applies both limits: the smaller is the one in force
        if m.actuator_forcelimited[a]:
            want.append(max(abs(m.actuator_forcerange[a])) * abs(gear))
        elif m.actuator_ctrllimited[a]:  # a motor's control is its force: the torque limit
            want.append(max(abs(m.actuator_ctrlrange[a])) * abs(gear))
        if m.jnt_actfrclimited[jid]:
            want.append(max(abs(m.jnt_actfrcrange[jid])))
        if want:
            assert d.effort == pytest.approx(min(want))
        else:
            assert d is None or d.effort is None


def test_mujoco_version_is_real():
    print("MuJoCo", mujoco.__version__)
    assert mujoco.__version__


def test_mass_from_geoms_matches_mujoco_total(tmp_path):
    xml = MASS.replace(
        '<body name="e" pos="2 0 0"><joint name="je"/><geom type="sphere" size="0.1"/></body>', ""
    )
    model, _, m = load(tmp_path, xml)
    lock = sum(k.mass.base() for k in model.links if k.mass)
    assert lock == pytest.approx(float(m.body_mass.sum()), rel=0.01)
    assert lock == pytest.approx(
        1 + 0.25 + 2 + 2 + 3
    )  # a, b (childclass), c (class), d (inertial wins)
    assert model.zero_mass_links == ["world"]


def test_density_only_and_mixed_bodies_stay_unscored(tmp_path):
    xml = MASS.replace(
        '<geom type="sphere" size="0.1" mass="1"/><geom type="sphere" size="0.1" pos="0.3 0 0" mass="0.25"/>',
        '<geom type="sphere" size="0.1" mass="1"/><geom type="sphere" size="0.1" pos="0.3 0 0"/>',
        1,
    ).replace('<geom size="0.05" mass="0.5"/>', '<geom size="0.05"/>')
    model, _, _ = load(tmp_path, xml)
    masses = {k.name: k.mass and k.mass.base() for k in model.links}
    assert (
        masses["a"] is None and masses["e"] is None
    )  # mixed, and density-only (default has no mass)
    assert masses["b"] == 2 and masses["d"] == 3
    notes: list[str] = []
    parse_mjcf(tmp_path / "m.xml", notes)
    assert "masses MuJoCo computes from geoms" in notes[0]


def test_joint_range_and_six_values_match_mujoco(tmp_path):
    model, dyn, m = load(tmp_path, DYN)
    check_joints(model, dyn, m)
    assert dyn["j1"].gear == 5 and dyn["j2"].gear == -3  # not vacuous
    assert dyn["j1"].damping == 0.3 and (
        model.joints[1].limits.upper == pytest.approx(math.radians(30))
    )
    assert sum(k.mass.base() for k in model.links if k.mass) == pytest.approx(
        float(m.body_mass.sum())
    )


@pytest.mark.parametrize(
    ("auto", "jl", "al"),
    [
        ("true", "", ""),
        ("true", 'limited="false"', 'ctrllimited="false"'),
        ("true", "", 'ctrllimited="false" forcelimited="false"'),
        ("true", "", 'forcelimited="false"'),
        ("false", 'limited="false"', 'ctrllimited="true" forcelimited="false"'),
        ("false", 'limited="true"', 'ctrllimited="true" forcelimited="true"'),
        ("false", 'limited="true"', 'ctrllimited="false" forcelimited="true"'),
    ],
)
def test_ranges_switched_off_are_not_recorded(tmp_path, auto, jl, al):
    model, dyn, m = load(tmp_path, OFF.format(auto=auto, jl=jl, al=al))
    check_joints(model, dyn, m)


def test_geom_inside_a_frame_keeps_the_body_unscored(tmp_path):
    xml = (
        '<mujoco><worldbody><body name="a"><geom size="0.1" mass="1"/>'
        '<frame pos="0 0 1"><geom size="0.1" mass="2"/></frame></body></worldbody></mujoco>'
    )
    model, _, m = load(tmp_path, xml)
    assert float(m.body_mass.sum()) == 3.0  # MuJoCo counts both; Lockwire will not guess
    assert next(k for k in model.links if k.name == "a").mass is None


@pytest.mark.parametrize("compiler", ['settotalmass="10"', 'boundmass="2"'])
def test_total_mass_rewritten_by_the_compiler_is_never_a_wrong_number(tmp_path, compiler):
    xml = (
        f'<mujoco><compiler {compiler}/><worldbody><body name="a"><geom size="0.1" mass="1"/>'
        '<body name="b" pos="0 0 1"><joint name="j"/><geom size="0.1" mass="0.5"/></body>'
        "</body></worldbody></mujoco>"
    )
    model, _, m = load(tmp_path, xml)
    lock = sum(k.mass.base() for k in model.links if k.mass)
    assert float(m.body_mass.sum()) != 1.5  # MuJoCo does rewrite the masses
    assert lock == 0 or lock == pytest.approx(float(m.body_mass.sum()), rel=0.01)
    assert all(k.mass is None for k in model.links)  # and Lockwire leaves them unscored


FRC = """<mujoco>{pre}<worldbody><body name="b"><geom size="0.1" mass="1"/>
  <body name="l" pos="0 0 1" {cc}><geom size="0.1" mass="1"/><joint name="j" range="-1 1" {jl}/></body>
</body></worldbody><actuator><motor joint="j" gear="2" {al}/></actuator></mujoco>"""


@pytest.mark.parametrize(
    ("pre", "cc", "jl", "al", "torque"),
    [
        ("", "", 'actuatorfrcrange="-3 3"', 'forcerange="-5 5"', 3.0),  # both written
        (
            "",
            "",
            'actuatorfrcrange="-30 30"',
            'forcerange="-5 5"',
            10.0,
        ),  # joint's above the actuator's
        ("", "", 'actuatorfrcrange="-3 3"', "", 3.0),  # only the joint's
        ("", "", "", 'forcerange="-5 5"', 10.0),  # only the actuator's
        ("", "", 'actuatorfrcrange="-3 3" actuatorfrclimited="false"', 'forcerange="-5 5"', 10.0),
        (
            '<default><default class="c"><joint actuatorfrcrange="-3 3"/></default></default>',
            "",
            'class="c"',
            'forcerange="-5 5"',
            3.0,
        ),  # the joint's from a default class
        (
            '<default><default class="c"><joint actuatorfrcrange="-3 3"/></default></default>',
            'childclass="c"',
            "",
            'forcerange="-5 5"',
            3.0,
        ),  # ... from a childclass
    ],
)
def test_joint_force_limit_in_force_is_the_smaller_as_mujoco_has_it(
    tmp_path, pre, cc, jl, al, torque
):
    model, dyn, m = load(tmp_path, FRC.format(pre=pre, cc=cc, jl=jl, al=al))
    check_joints(model, dyn, m)
    assert dyn["j"].effort == pytest.approx(torque)  # not vacuous
