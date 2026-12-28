"""The Gazebo-file reader accepts what PX4's and ArduPilot's public models use (spec S11, DW1 to DW5).

Fixtures in `fixtures/sdf_public_models/` are tiny hand-written files, none copied from a public project.
"""

import pytest

from lockwire.sdf import parse_sdf

from conftest import FIXTURES

D = FIXTURES / "sdf_public_models"


def test_zero_limit_revolute_is_read_as_fixed_with_one_note():  # DW1
    notes: list[str] = []
    model = parse_sdf(D / "zero_limit_lock" / "model.sdf", notes)
    assert [j.type for j in model.joints] == ["fixed"]
    assert len(notes) == 1 and "imu_joint" in notes[0] and "fixed" in notes[0] and "zero" in notes[0]


def test_reversed_range_is_still_refused(tmp_path):  # DW1: the general rule stays
    text = (D / "zero_limit_lock" / "model.sdf").read_text()
    path = tmp_path / "model.sdf"
    path.write_text(text.replace("<lower>0</lower><upper>0</upper>", "<lower>1</lower><upper>1</upper>"))
    with pytest.raises(ValueError, match="lower 1.0 >= upper 1.0"):
        parse_sdf(path)


def test_velocity_minus_one_means_no_limit():  # DW2
    joint = parse_sdf(D / "velocity_no_limit" / "model.sdf").joints[0]
    assert joint.limits.velocity is None and joint.limits.upper == 1.0


def _names(case, monkeypatch, path=""):
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", path)
    model = parse_sdf(D / case / "model.sdf")
    return [link.name for link in model.links]


def test_bare_include_found_beside_the_file(monkeypatch):  # DW3
    assert _names("bare_include", monkeypatch) == ["base_link"]


def test_bare_include_found_on_resource_path(tmp_path, monkeypatch):  # DW3
    (tmp_path / "res" / "base").mkdir(parents=True)
    (tmp_path / "res" / "base" / "model.sdf").write_text((D / "base" / "model.sdf").read_text())
    (tmp_path / "work" / "inc").mkdir(parents=True)  # no `base` folder beside it
    path = tmp_path / "work" / "inc" / "model.sdf"
    path.write_text((D / "bare_include" / "model.sdf").read_text())
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", str(tmp_path / "res"))
    assert [link.name for link in parse_sdf(path).links] == ["base_link"]


def test_unknown_bare_include_is_refused(tmp_path, monkeypatch):  # DW3: still an error when nothing is found
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", "")
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "model.sdf").write_text((D / "bare_include" / "model.sdf").read_text())
    with pytest.raises(ValueError, match="could not find base"):
        parse_sdf(tmp_path / "m" / "model.sdf")


def test_merged_include_joins_parent_under_own_names(monkeypatch):  # DW4
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", "")
    model = parse_sdf(D / "merged_include_link" / "model.sdf")
    assert [link.name for link in model.links] == ["base_link", "pitot_link"]
    assert model.joints[0].child == "pitot_link"


def test_include_without_merge_keeps_prefix(tmp_path, monkeypatch):  # DW4
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", "")
    (tmp_path / "pitot").mkdir()
    (tmp_path / "pitot" / "model.sdf").write_text((D / "pitot" / "model.sdf").read_text())
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "model.sdf").write_text(
        (D / "bare_include" / "model.sdf").read_text().replace("<uri>base", "<uri>model://pitot").replace(' merge="true"', "")
    )
    assert [link.name for link in parse_sdf(tmp_path / "m" / "model.sdf").links] == ["pitot::pitot_link"]


def test_joint_pose_relative_to_another_joint():  # DW5
    j2 = parse_sdf(D / "joint_relative" / "model.sdf").joints[1]
    assert j2.origin.xyz == pytest.approx((1.0, 1.0, 0.0))  # j1 at x=1, then 1 along y


def test_included_joint_relative_to_its_own_link(monkeypatch):  # DW5
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", "")
    model = parse_sdf(D / "included_relative" / "model.sdf")
    assert [j.name for j in model.joints] == ["inner::j"]
    assert model.joints[0].origin.xyz == pytest.approx((0.0, 0.0, 0.5))  # 0.5 above inner::base_link


def test_missing_frame_is_named_for_what_the_file_wrote(tmp_path):  # DW5
    path = D / "missing_frame" / "model.sdf"
    with pytest.raises(ValueError, match="relative_to='nope'.*names no link or joint"):
        parse_sdf(path)
    ghost = tmp_path / "model.sdf"  # no relative_to written: the message must not say there was one
    ghost.write_text(path.read_text().replace(' relative_to="nope"', "").replace("<child>a<", "<child>ghost<"))
    with pytest.raises(ValueError, match="child link 'ghost' is not in the model") as err:
        parse_sdf(ghost)
    assert "relative_to" not in str(err.value)


@pytest.mark.parametrize("uri", ["../outside", "ABSOLUTE", "..", "sub/outside"])
def test_a_bare_include_is_a_folder_name_never_a_path(tmp_path, monkeypatch, uri):  # DW3
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", "")
    model = (D / "base" / "model.sdf").read_text()
    for where in ("outside", "models/sub/outside", "."):
        (tmp_path / where).mkdir(parents=True, exist_ok=True)
        (tmp_path / where / "model.sdf").write_text(model)
    path = tmp_path / "models" / "m" / "model.sdf"
    path.parent.mkdir()
    uri = str(tmp_path / "outside") if uri == "ABSOLUTE" else uri
    path.write_text((D / "bare_include" / "model.sdf").read_text().replace("<uri>base", f"<uri>{uri}"))
    with pytest.raises(ValueError, match="could not find"):
        parse_sdf(path)


def test_a_broken_included_file_is_the_one_named(tmp_path, monkeypatch):  # PX4 x500_flow includes optical_flow
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", "")
    for name, text in (("m", (D / "bare_include" / "model.sdf").read_text()), ("base", "<sdf><gz:x/></sdf>")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "model.sdf").write_text(text)
    with pytest.raises(ValueError, match=r"included file .*base/model\.sdf is not XML"):
        parse_sdf(tmp_path / "m" / "model.sdf")


def test_a_renamed_link_never_says_fix_the_mesh_file(tmp_path):
    from lockwire.checks import check_mesh_drift
    from lockwire.schema import load_contract
    from lockwire.start_operation import model_lock

    def urdf(link, mesh):
        return (
            f'<robot name="r"><link name="{link}"><inertial><mass value="1"/><inertia ixx="0.1" iyy="0.1" izz="0.1" '
            f'ixy="0" ixz="0" iyz="0"/></inertial><visual><geometry><mesh filename="{mesh}"/></geometry></visual></link></robot>'
        )

    path = tmp_path / "r.urdf"
    path.write_text(urdf("base::a", "a.stl"))
    lock = model_lock(path, tmp_path)
    path.write_text(urdf("a", "a.stl"))  # what reading merge="true" does to an older lock
    said = [f.action for f in check_mesh_drift(load_contract(lock), contract_path=lock)]
    assert len(said) == 2 and all("renamed" in a and "fix the mesh file" not in a for a in said)
    path.write_text(urdf("base::a", "b.stl"))
    (only,) = check_mesh_drift(load_contract(lock), contract_path=lock)
    assert "fix the mesh file" in only.action
