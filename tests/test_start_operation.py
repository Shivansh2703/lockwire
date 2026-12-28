"""The desktop's start route shares the CLI writer and refuses stale replacement."""

import hashlib
import shutil
from pathlib import Path

import pytest
from conftest import plain
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from lockwire import api
from lockwire.api_payload import StartPayload
from lockwire.cli import app
from lockwire.scene import SceneRefusal
from lockwire.schema import load_contract
from lockwire.serve import create_app
from lockwire import edit, scene_urdf, schema, start_operation


def test_start_does_not_replace_a_newly_appearing_lockfile(tmp_path: Path, monkeypatch):
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    target = tmp_path / "lockwire.yaml"
    original_link = start_operation.os.link

    def racing_link(temporary, destination):
        target.write_bytes(b"concurrent writer\n")
        original_link(temporary, destination)

    monkeypatch.setattr(start_operation.os, "link", racing_link)
    with pytest.raises(ValueError, match="appeared during"):
        api.start(source)
    assert target.read_bytes() == b"concurrent writer\n"


def test_start_shared_writer_adjacent_existing_and_stale(tmp_path: Path):
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    result = StartPayload.model_validate(api.start(source))
    target = tmp_path / "lockwire.yaml"
    assert result.path == str(target) and result.written
    assert load_contract(target).model.source == "robot.urdf"
    assert not (tmp_path / "lockwire-gui.html").exists()
    original = target.read_bytes()
    reused = api.start(source)
    assert reused == {**result.model_dump(exclude_none=True), "written": False}
    assert target.read_bytes() == original
    target.write_bytes(original + b"\n# another writer\n")
    changed = target.read_bytes()
    with pytest.raises(ValueError, match="changed since"):
        api.start(source, overwrite=True, expected_revision=result.revision)
    assert target.read_bytes() == changed
    with pytest.raises(ValueError, match="changed since"):
        api.start(source, overwrite=True)
    replacement = api.start(
        source, overwrite=True, expected_revision=hashlib.sha256(changed).hexdigest()
    )
    assert replacement["written"] is True
    replaced = target.read_bytes()  # S3: the update keeps the other writer's comment
    cli = CliRunner().invoke(app, ["start", str(source), "--out", str(target)])
    assert cli.exit_code == 0, cli.output
    assert "already exists" in cli.output and target.read_bytes() == replaced


def test_native_start_sidecar_refuses_stale_and_robot_write(tmp_path: Path):
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    headers = {"X-Lockwire-Token": "token"}
    body = {"command": "start", "args": {"urdf": str(source)}}
    with TestClient(create_app("token"), base_url="http://127.0.0.1") as client:
        result = client.post("/v1/run", headers=headers, json=body).json()
        start = StartPayload.model_validate(result["payload"])
        assert start.written and result["refusal"] is None
        assert (
            client.post("/v1/run", headers=headers, json=body).json()["payload"]["written"] is False
        )
        target = Path(start.path)
        target.write_bytes(target.read_bytes() + b"\n# changed\n")
        before = target.read_bytes()
        body["args"].update(overwrite=True, expected_revision=start.revision)
        refusal = client.post("/v1/run", headers=headers, json=body).json()
        assert refusal["exit_code"] == 2 and "changed since" in refusal["refusal"]
        assert target.read_bytes() == before
    with TestClient(create_app("token", robot=True), base_url="http://127.0.0.1") as client:
        refused = client.post("/v1/run", headers=headers, json=body).json()
        assert refused["refusal"] and target.read_bytes() == before


def test_start_pins_the_meshes_so_the_design_page_finds_the_robot(tmp_path: Path):
    fixtures = Path(__file__).parent / "fixtures"
    shutil.copy(fixtures / "anymal_d.urdf", tmp_path / "anymal_d.urdf")
    shutil.copytree(
        fixtures / "real_scenarios/official/anymal-d/meshes",
        tmp_path / "anymal_d_simple_description/meshes",
    )
    result = api.start(tmp_path / "anymal_d.urdf")
    contract = load_contract(Path(result["path"]))
    assert contract.model.external_assets
    scene, source = api.load_scene(result["path"], None)
    assert scene.parts and "anymal_d.urdf" in source


def test_scene_loader_uses_the_nearest_copy_of_a_package_not_one_beside_the_folder(tmp_path: Path):
    stl = lambda n: f"solid m\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex {n} 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid m\n"  # noqa: E731
    other = tmp_path / "aaa_other/pkg/meshes"
    own = tmp_path / "robot/pkg/meshes"
    for d, n in ((other, 2), (own, 1)):
        d.mkdir(parents=True)
        (d / "m.stl").write_text(stl(n))
    urdf = tmp_path / "robot/robot.urdf"
    urdf.write_text(
        '<robot name="r"><link name="a"><visual><geometry>'
        '<mesh filename="package://pkg/meshes/m.stl"/></geometry></visual></link></robot>'
    )
    result = api.start(urdf)
    assert load_contract(Path(result["path"])).model.external_assets
    scene, _ = api.load_scene(result["path"], None)
    assert scene.parts  # the lock pinned the robot's own copy; the other copy would be refused


def test_start_with_a_missing_mesh_says_so_and_still_writes(tmp_path: Path):
    shutil.copy(Path(__file__).parent / "fixtures/anymal_d.urdf", tmp_path / "anymal_d.urdf")
    result = api.start(tmp_path / "anymal_d.urdf")
    assert result["written"] and "mesh files not found" in result["note"]
    assert load_contract(Path(result["path"])).model.external_assets == []
    gap = result["mesh_gap"]
    assert gap["missing"] == gap["total"] > 0 and gap["example"].startswith("package://")


def test_start_into_the_chosen_package_folder_pins_meshes_and_check_finds_them(tmp_path: Path):
    # The app's "Choose folder" fixer: a repo laid out as pkg/urdf + pkg/meshes, no package.xml.
    (tmp_path / "arm_pkg/urdf").mkdir(parents=True)
    (tmp_path / "arm_pkg/meshes").mkdir()
    (tmp_path / "arm_pkg/meshes/m.stl").write_text(_STL)
    urdf = tmp_path / "arm_pkg/urdf/arm.urdf"
    urdf.write_text(
        _ROS_URDF.format(a="package://arm_pkg/meshes/m.stl", b="package://arm_pkg/meshes/m.stl")
    )
    assert api.start(urdf)["mesh_gap"]["missing"] == 1
    body = {
        "command": "start",
        "args": {"urdf": str(urdf), "out": str(tmp_path / "arm_pkg/lockwire.yaml")},
    }
    with TestClient(create_app("token"), base_url="http://127.0.0.1") as client:
        run = lambda b: client.post("/v1/run", headers={"X-Lockwire-Token": "token"}, json=b).json()  # noqa: E731
        start = run(body)["payload"]
        assert start["written"] and "mesh_gap" not in start
        checked = run({"command": "check", "args": {"contract": start["path"]}})
    assert checked["refusal"] is None and checked["payload"]["scene"]["parts"]


_STL = "solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid t\n"
_ROS_URDF = (
    '<robot name="r"><link name="a"><visual><geometry><mesh filename="{a}"/></geometry></visual></link>'
    '<link name="b"><visual><geometry><mesh filename="{b}"/></geometry></visual></link>'
    '<joint name="j" type="fixed"><parent link="a"/><child link="b"/></joint></robot>'
)


def _ros_package(root: Path, a: str, b: str) -> Path:
    (root / "urdf").mkdir(parents=True)
    (root / "meshes").mkdir()
    (root / "package.xml").write_text("<package><name>pkg</name></package>")
    (root / "meshes/a.stl").write_text(_STL)
    (root / "meshes/b.stl").write_text(_STL)
    (root / "urdf/robot.urdf").write_text(_ROS_URDF.format(a=a, b=b))
    return root / "urdf/robot.urdf"


@pytest.mark.parametrize(
    "a,b",
    [
        ("package://pkg/meshes/a.stl", "package://pkg/meshes/b.stl"),
        ("../meshes/a.stl", "../meshes/b.stl"),
    ],
)
def test_start_pins_meshes_in_a_sibling_folder_of_the_package(tmp_path: Path, a: str, b: str):
    urdf = _ros_package(tmp_path / "pkg", a, b)
    result = api.start(urdf)
    assert "note" not in result
    assert sorted(x.path for x in load_contract(Path(result["path"])).model.external_assets) == [
        "meshes/a.stl",
        "meshes/b.stl",
    ]
    scene, _ = api.load_scene(result["path"], None)
    assert scene.parts
    (tmp_path / "pkg/meshes/b.stl").write_text(_STL.replace("vertex 1 0 0", "vertex 2 0 0"))
    scene, note = api.load_scene(result["path"], None)  # a changed mesh is never drawn
    assert scene is None and "changed since the lockfile" in note


def test_start_does_not_pin_a_mesh_outside_the_package(tmp_path: Path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere/b.stl").write_text(_STL)
    urdf = _ros_package(tmp_path / "pkg", "../meshes/a.stl", "../../elsewhere/b.stl")
    result = api.start(urdf)
    assert "not found inside the robot's package" in result["note"]
    assert load_contract(Path(result["path"])).model.external_assets == []


def test_start_takes_robot_name_from_the_urdf(tmp_path: Path):
    source = tmp_path / "file_stem.urdf"
    source.write_text('<robot name="anymal"><link name="base"/></robot>')
    api.start(source)
    assert load_contract(tmp_path / "lockwire.yaml").robot.name == "anymal"  # bites the file stem


def test_starters_list_and_blank_start_checks_not_scored(tmp_path: Path):
    headers = {"X-Lockwire-Token": "token"}
    with TestClient(create_app("token"), base_url="http://127.0.0.1") as client:
        run = lambda body: client.post("/v1/run", headers=headers, json=body).json()  # noqa: E731
        listed = run({"command": "starters", "args": {}})["payload"]["starters"]
        assert {"drone": "Drone", "rover": "Rover", "quadruped": "Quadruped"}.items() <= {
            s["name"]: s["title"] for s in listed
        }.items()
        # The bench is a starter, and wherever it shows it is labelled built to fail.
        titles = {s["name"]: s["title"] for s in listed}
        assert all(s["based_on"] for s in listed) and "built to fail" in titles["servo-bench"]
        out = tmp_path / "blank" / "lockwire.yaml"
        started = run({"command": "start", "args": {"blank": True, "out": str(out)}})["payload"]
        assert started["written"] is True and load_contract(out).robot.name == "New robot"
        assert (
            run({"command": "start", "args": {"blank": True, "out": str(out)}})["payload"][
                "written"
            ]
            is False
        )
        checked = run({"command": "check", "args": {"contract": str(out)}})
        # No model and no parts: nothing to compare, so honestly NOT SCORED (GO needs a model start).
        assert (
            checked["refusal"] is None
            and checked["exit_code"] == 3
            and checked["verdict"] == "NOT_SCORED"
        )


def test_blank_robot_page_says_what_to_do(tmp_path: Path):
    from lockwire.page import build_payload

    out = tmp_path / "lockwire.yaml"
    start_operation.start_blank(out)
    cards = build_payload(load_contract(out), contract_path=out)["cards"]
    assert "Nothing to check yet. Add a part to start checking." in [c["body"] for c in cards]


def test_example_start_copies_its_plan_beside_the_lockfile_and_keeps_an_existing_one(
    tmp_path: Path,
):
    from lockwire.start_operation import start_example

    kept = tmp_path / "mine.plan.yaml"
    kept.write_text("mine", encoding="utf-8")
    start_example("drone", tmp_path / "mine.yaml")
    start_example("drone", tmp_path / "bot.yaml")
    assert kept.read_text() == "mine"
    assert api.plan(tmp_path / "bot.yaml", tmp_path / "bot.plan.yaml")["steps"]


def test_start_example_keeps_a_users_glb_beside_the_output(tmp_path: Path):
    """a 9-byte user .glb became the example's 367,800-byte scene."""
    (tmp_path / "lockwire.glb").write_bytes(b"USER GLB\n")
    result = start_operation.start_example("drone", tmp_path / "lockwire.yaml")
    assert (tmp_path / "lockwire.glb").read_bytes() == b"USER GLB\n"
    assert result["written"] and "lockwire.glb" in result["note"]


def test_start_overwrite_keeps_file_mode(tmp_path: Path):
    """An overwrite keeps the contract's file mode. The lock file beside the contract is kept on
    purpose: it is the shared inode other editors wait on."""
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    result = api.start(source)
    target = tmp_path / "lockwire.yaml"
    target.chmod(0o644)
    api.start(source, overwrite=True, expected_revision=result["revision"])
    assert target.stat().st_mode & 0o777 == 0o644


def _mass_lock(tmp_path: Path, monkeypatch, **options) -> str:
    monkeypatch.setattr("getpass.getuser", lambda: "zz-login")
    model = tmp_path / "robot.urdf"
    model.write_text('<robot name="robot"><link name="base"/></robot>')
    lock = start_operation.model_lock(model, tmp_path, mass="1 kg", **options)
    return lock.read_text()


def test_the_cli_mass_check_still_names_the_login_as_witness(tmp_path: Path, monkeypatch):
    assert "zz-login" in _mass_lock(tmp_path, monkeypatch)


def test_an_anonymous_mass_check_never_asks_for_the_login(tmp_path: Path, monkeypatch):
    assert "zz-login" not in _mass_lock(tmp_path, monkeypatch, anonymous=True)


@pytest.mark.parametrize("how", ["no_link", "eperm"])
def test_start_without_hard_links_still_never_replaces(tmp_path: Path, monkeypatch, how):
    import errno
    import os

    if how == "no_link":
        monkeypatch.delattr(os, "link")
    else:
        monkeypatch.setattr(os, "link", lambda *a: (_ for _ in ()).throw(OSError(errno.EPERM, "")))
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    api.start(source)
    target = tmp_path / "lockwire.yaml"
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        edit.link_new(source, target)
    assert target.read_bytes() == before


def _workspace(root: Path, mesh: str = "package://pkg_b/meshes/m.stl") -> Path:
    for pkg in ("pkg_a", "pkg_b"):
        (root / pkg).mkdir(parents=True)
        (root / pkg / "package.xml").write_text(f"<package><name>{pkg}</name></package>")
    (root / "pkg_b/meshes").mkdir()
    (root / "pkg_b/meshes/m.stl").write_text(_STL)
    (root / "pkg_a/robot.urdf").write_text(_ROS_URDF.format(a=mesh, b=mesh))
    return root / "pkg_a/robot.urdf"


def _check_text(lock: str) -> str:
    return CliRunner().invoke(app, ["check", lock, "--all"]).output


def test_a_sibling_package_mesh_is_recorded_checked_and_drift_is_caught(tmp_path: Path):
    result = api.start(_workspace(tmp_path))
    model = load_contract(Path(result["path"])).model
    assert model.asset_root == "workspace"
    assert [a.path for a in model.external_assets] == ["pkg_b/meshes/m.stl"]
    assert "were not found" not in _check_text(result["path"])
    (tmp_path / "pkg_b/meshes/m.stl").write_text(_STL.replace("vertex 1 0 0", "vertex 2 0 0"))
    assert "pkg_b/meshes/m.stl changed since lock" in _check_text(result["path"])


def test_a_single_package_lock_has_no_asset_root(tmp_path: Path):
    urdf = _ros_package(tmp_path / "pkg", "../meshes/a.stl", "../meshes/b.stl")
    assert "asset_root" not in Path(api.start(urdf)["path"]).read_text()


@pytest.mark.parametrize("mesh", ["package://pkg_b/../../out/m.stl", "package://pkg_b/meshes/link.stl"])
def test_a_mesh_leaving_the_sibling_folder_is_refused(tmp_path: Path, mesh: str):
    (tmp_path / "out").mkdir()
    (tmp_path / "out/m.stl").write_text(_STL)
    urdf = _workspace(tmp_path / "ws", mesh)
    (tmp_path / "ws/pkg_b/meshes/link.stl").symlink_to(tmp_path / "out/m.stl")
    result = api.start(urdf)
    assert "not found inside" in result["note"]
    assert load_contract(Path(result["path"])).model.external_assets == []


def test_a_missing_sibling_package_is_named_in_the_hint(tmp_path: Path):
    urdf = _workspace(tmp_path, "package://pkg_c/m.stl")
    assert "Looked for a folder of package 'pkg_c' in" in api.start(urdf)["note"]


def test_asset_root_round_trips(tmp_path: Path):
    lock = Path(api.start(_workspace(tmp_path))["path"])
    first = lock.read_bytes()
    schema.save_contract(load_contract(lock), lock)
    assert lock.read_bytes() == first


def _pin(lock: str, *paths: str, base: Path | None = None, root: str | None = None) -> None:
    import yaml

    d = yaml.safe_load(Path(lock).read_text())
    d["model"]["asset_root"] = root or d["model"].get("asset_root")
    d["model"]["external_assets"] += [{"path": p, "sha256": hashlib.sha256((base / p).read_bytes()).hexdigest() if base else "0" * 64} for p in paths]
    Path(lock).write_text(yaml.safe_dump(d, sort_keys=False))


def _reads(monkeypatch) -> list[str]:
    seen, real = [], Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: seen.append(self.name) or real(self))
    return seen


@pytest.mark.parametrize("asset", ["secrets.txt", "notpkg/.git/config"])
def test_a_hand_edited_workspace_asset_outside_the_packages_is_refused_unread(tmp_path, monkeypatch, asset):
    lock = api.start(_workspace(tmp_path))["path"]
    (tmp_path / "notpkg/.git").mkdir(parents=True)
    (tmp_path / asset).write_text("TOPSECRET")
    _pin(lock, asset, base=tmp_path)
    seen, out = _reads(monkeypatch), _check_text(lock)
    assert f"mesh {asset} is outside the robot's package folders" in out
    assert Path(asset).name not in seen and "TOPSECRET" not in out


def test_a_link_leaving_the_package_is_refused_but_one_staying_inside_is_compared(tmp_path: Path):
    lock = api.start(_workspace(tmp_path))["path"]
    (tmp_path / "pkg_b/meshes/inside.stl").symlink_to(tmp_path / "pkg_b/meshes/m.stl")
    (tmp_path / "pkg_b/meshes/out.stl").symlink_to(tmp_path / "pkg_a/robot.urdf")
    _pin(lock, "pkg_b/meshes/inside.stl", "pkg_b/meshes/out.stl", base=tmp_path)
    assert "mesh pkg_b/meshes/out.stl is a link that leaves the package folder" in _check_text(lock)
    (tmp_path / "pkg_b/meshes/m.stl").write_text(_STL.replace("vertex 1 0 0", "vertex 2 0 0"))
    assert "inside.stl changed since lock" in _check_text(lock)


def test_a_package_root_link_to_a_file_outside_is_refused(tmp_path: Path):
    lock = api.start(_ros_package(tmp_path / "pkg", "../meshes/a.stl", "../meshes/b.stl"))["path"]
    (tmp_path / "pkg/meshes/evil.stl").symlink_to("/etc/hosts")
    _pin(lock, "meshes/evil.stl", base=tmp_path / "pkg")
    assert "mesh meshes/evil.stl is a link that leaves the package folder" in _check_text(lock)


def test_a_folder_the_model_names_is_not_a_package_without_package_xml_or_model_config(tmp_path, monkeypatch):
    urdf = _workspace(tmp_path)
    (tmp_path / "notpkg").mkdir()
    (tmp_path / "notpkg/data.bin").write_text("TOPSECRET")
    urdf.write_text(_ROS_URDF.format(a="package://pkg_b/meshes/m.stl", b="package://notpkg/data.bin"))
    lock = api.start(urdf)
    assert "That folder needs a package.xml or model.config" in lock["note"]
    _pin(lock["path"], "notpkg/data.bin", base=tmp_path, root="workspace")  # a hand-made lock lists it
    seen = _reads(monkeypatch)
    assert "notpkg/data.bin is outside the robot's package folders" in _check_text(lock["path"])
    assert "data.bin" not in seen


def test_a_model_config_folder_is_a_package_and_a_linked_package_folder_is_accepted(tmp_path: Path):
    (tmp_path / "gz/meshes").mkdir(parents=True)
    (tmp_path / "gz/meshes/m.stl").write_text(_STL)
    (tmp_path / "gz/model.config").write_text("<model/>")
    urdf = _workspace(tmp_path / "ws", "package://gz/meshes/m.stl")
    shutil.copytree(tmp_path / "gz", tmp_path / "ws/gz")
    result = api.start(urdf)
    assert "note" not in result and "were not found" not in _check_text(result["path"])
    shutil.rmtree(tmp_path / "ws/gz")
    (tmp_path / "ws/gz").symlink_to(tmp_path / "gz")  # a link planted in the workspace already controls it
    assert "outside the robot's" not in _check_text(result["path"])


@pytest.mark.parametrize("bad", ["a\0b", "x" * 5000], ids=["nul", "long"])
@pytest.mark.parametrize("ws", [True, False], ids=["ws", "pkg"])
def test_an_unresolvable_asset_path_is_a_clean_refusal_in_check_and_scene(tmp_path, bad, ws):
    lock = api.start(_workspace(tmp_path) if ws else _ros_package(tmp_path / "pkg", "../meshes/a.stl", "../meshes/b.stl"))["path"]
    _pin(lock, ("pkg_b/meshes/" if ws else "meshes/") + bad)
    run = CliRunner().invoke(app, ["check", lock, "--all"])
    assert "cannot be resolved" in run.output and "bug in lockwire" not in run.output and run.exit_code == 1
    scene, note = api.load_scene(lock, None)
    assert scene is None and note.startswith("3D view: ")


def test_a_missing_package_or_model_mesh_prints_the_layout_once_per_name(tmp_path: Path):
    pkg = tmp_path / "ws" / "arm_pkg"
    (pkg / "urdf").mkdir(parents=True)
    (pkg / "package.xml").write_text("<package><name>arm_pkg</name></package>")
    urdf = pkg / "urdf" / "arm.urdf"
    uris = ["package://hand/meshes/a.stl", "package://hand/meshes/b.stl", "model://box/m/c.dae"]
    hint = scene_urdf.sibling_hint(urdf, uris)
    ws = (tmp_path / "ws").resolve()
    assert hint.count("package://hand/meshes/a.stl expects") == 1 and "hand/meshes/b.stl" not in hint
    assert f"{ws}/hand/package.xml and {ws}/hand/meshes/a.stl" in hint
    assert f"{ws}/box/model.config and {ws}/box/m/c.dae" in hint
    (ws / "hand").mkdir()
    (ws / "hand" / "package.xml").write_text("<package/>")
    assert "hand" not in scene_urdf.sibling_hint(urdf, uris)  # resolves now: nothing to teach


def test_the_arm_power_label_is_no_longer_than_the_servo_bench_one():
    from lockwire.start_operation import example_label

    arm, bench = example_label("arm-power"), example_label("servo-bench")
    assert arm.startswith("arm-power (built to fail: ") and len(arm) <= len(bench)


def _xacro_workspace(tmp_path: Path, mesh: str) -> Path:
    (tmp_path / "ws/b/meshes").mkdir(parents=True)
    (tmp_path / "ws/a/urdf").mkdir(parents=True)
    for pkg in "ab":
        (tmp_path / f"ws/{pkg}/package.xml").write_text(f"<package><name>{pkg}</name></package>")
    (tmp_path / f"ws/b/meshes/{mesh}.stl").write_text(_STL)
    xacro = tmp_path / "ws/a/urdf/robot.xacro"
    xacro.write_text(
        '<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="r">'
        '<xacro:arg name="mesh" default="m"/>'
        '<link name="a"><visual><geometry>'
        '<mesh filename="package://b/meshes/$(arg mesh).stl"/></geometry></visual></link></robot>'
    )
    return xacro


def test_xacro_scene_comes_from_the_locks_own_model(tmp_path: Path, monkeypatch):
    result = api.start(_xacro_workspace(tmp_path, "m"))
    assert load_contract(Path(result["path"])).model.external_assets
    monkeypatch.chdir(Path(result["path"]).parent)  # a relative lock path expands the same way
    scene, source = api.load_scene("lockwire.yaml", None)
    assert scene.parts and "robot.xacro" in source


def test_xacro_scene_is_expanded_with_the_recorded_xacro_argument(tmp_path: Path):
    result = start_operation.start_contract(
        _xacro_workspace(tmp_path, "n"), xacro_args={"mesh": "n"}
    )
    scene, _ = api.load_scene(result["path"], None)
    assert scene.parts  # with the default "m" the mesh would be missing


def _no_folder(text: str, tmp_path: Path) -> None:
    flat = text.replace("\n", "")
    assert "robot" in flat and "Jane" not in flat and str(tmp_path) not in flat and str(tmp_path.resolve()) not in flat
    assert str(Path.home()) not in flat and "/private/var" not in flat


def _run(contract: str, command: str):
    with TestClient(create_app("t"), base_url="http://127.0.0.1") as client:
        body = {"command": command, "args": {"contract": contract}}
        return client.post("/v1/run", headers={"X-Lockwire-Token": "t"}, json=body).json()


def test_xacro_scene_that_cannot_expand_falls_back_to_the_lockfile_shapes(tmp_path: Path):
    xacro = _xacro_workspace(tmp_path, "m")
    lock = api.start(xacro)["path"]
    xacro.write_text(
        xacro.read_text().replace("</robot>", '<xacro:include filename="gone.xacro"/></robot>')
    )
    scene, note = api.load_scene(lock, None)
    assert scene is None and note.startswith("3D view: robot.xacro could not be expanded here")
    assert "showing the shapes from the lockfile." in note
    _no_folder(note, tmp_path)
    shown = CliRunner().invoke(app, ["report", lock])
    assert shown.exit_code == 0 and "showing the shapes from the lockfile" in shown.output
    flat = shown.output.replace("\n", "")  # the console wraps; the "wrote <path>" line is not the note
    _no_folder(flat[flat.index("3D view:") : flat.index("to see why.")], tmp_path)
    page = _run(lock, "page")
    assert page["refusal"] is None and not page["payload"].get("scene")


def test_a_scene_named_with_scene_that_cannot_load_is_still_refused(tmp_path: Path):
    xacro = _xacro_workspace(tmp_path, "m")
    lock = api.start(xacro)["path"]
    bad = tmp_path / "bad.urdf"
    bad.write_text("<robot><link name='a'><visual><geometry/></visual></link></robot>")
    with pytest.raises(SceneRefusal):
        api.load_scene(lock, bad)
    assert CliRunner().invoke(app, ["report", lock, "--scene", str(bad)]).exit_code == 2


def test_a_model_edited_under_its_lock_still_gets_its_verdict_with_no_scene(tmp_path: Path):
    urdf = _ros_package(tmp_path / "pkg", "package://pkg/meshes/a.stl", "package://pkg/meshes/b.stl")
    lock = api.start(urdf)["path"]
    assert api.load_scene(lock, None)[0] is not None
    urdf.write_text(
        urdf.read_text().replace(
            '<link name="a">',
            '<link name="a"><inertial><mass value="2"/>'
            '<inertia ixx="1" iyy="1" izz="1" ixy="0" ixz="0" iyz="0"/></inertial>',
        )
    )
    checked = _run(lock, "check")
    assert checked["refusal"] is None and checked["payload"]["headline"]
    assert checked["payload"].get("scene") is None
    assert "changed since the lockfile" in checked["payload"]["scene_note"]
    _no_folder(checked["payload"]["scene_note"], tmp_path)
    assert _run(lock, "page")["refusal"] is None


def test_the_scene_note_is_a_fixed_phrase_and_the_file_name_never_the_refusal_text(
    tmp_path: Path, monkeypatch
):
    from lockwire.scene import SceneChangedRefusal, SceneXacroRefusal

    folder = tmp_path / "Jane Doe"
    xacro = _xacro_workspace(folder, "m")
    lock = api.start(xacro)["path"]
    xacro.write_text(
        xacro.read_text().replace("</robot>", '<xacro:include filename="gone.xacro"/></robot>')
    )
    scene, note = api.load_scene(lock, None)
    assert scene is None and note.startswith("3D view: robot.xacro could not be expanded here")
    flat = CliRunner().invoke(app, ["report", lock]).output.replace("\n", "")
    _no_folder(flat[flat.index("3D view:") : flat.index("to see why.")], tmp_path)

    windows = r"C:\Users\Jane Doe\a.stl"
    sentences = {}
    for kind in (SceneChangedRefusal, SceneXacroRefusal, SceneRefusal):

        def refuse(*_a, _kind=kind, **_k):
            raise _kind(f"{xacro}: mesh {windows} {folder}")

        monkeypatch.setattr(api, "load_scene_any", refuse)
        scene, sentences[kind] = api.load_scene(lock, None)
        assert scene is None
        assert not any(t in sentences[kind] for t in ("Jane", "stl", "C:", str(tmp_path)))
    assert sentences[SceneChangedRefusal] == (
        "3D view: robot.xacro changed since the lockfile was made, so its meshes are not drawn; "
        "showing the shapes from the lockfile."
    )
    assert sentences[SceneXacroRefusal] == (
        "3D view: robot.xacro could not be expanded here, so its meshes are not drawn; "
        "showing the shapes from the lockfile. Run lockwire check lockwire.yaml to see why."
    )
    assert sentences[SceneRefusal] == (
        "3D view: robot.xacro could not be loaded here; showing the shapes from the lockfile. "
        "Run lockwire report lockwire.yaml --scene robot.xacro to see why."
    )


def _printed_command(note: str) -> list[str]:
    """The `lockwire ...` command a note tells the user to run, as argv for the CLI runner."""
    return note.split("Run lockwire ", 1)[1].split(" to see why.")[0].split()


def _broken_geometry_lock(tmp_path: Path) -> tuple[str, Path]:
    urdf = _ros_package(tmp_path / "ws/pkg", "package://pkg/meshes/a.stl", "package://pkg/meshes/b.stl")
    lock = api.start(urdf, out=tmp_path / "lockwire.yaml")["path"]
    assert api.load_scene(lock, None)[0] is not None
    urdf.write_text(urdf.read_text().replace('<geometry><mesh filename="package://pkg/meshes/a.stl"/></geometry>', ""))
    return lock, urdf


def test_the_hints_in_the_scene_note_work_as_printed_from_the_locks_folder(tmp_path, monkeypatch):
    lock, urdf = _broken_geometry_lock(tmp_path)
    scene, note = api.load_scene(lock, None)
    assert scene is None and "report lockwire.yaml --scene ws/pkg/urdf/robot.urdf to see why" in note
    monkeypatch.chdir(tmp_path)
    run = CliRunner().invoke(app, _printed_command(note))
    assert run.exit_code == 2 and "geometry" in run.output and "does not exist" not in run.output
    # a recorded source that is absolute is never printed
    Path(lock).write_text(Path(lock).read_text().replace("source: ws/pkg", f"source: {tmp_path}/ws/pkg"))
    _, absolute = api.load_scene(lock, None)
    assert absolute.endswith("Run lockwire report lockwire.yaml with --scene and the model file to see why.")
    assert str(tmp_path) not in absolute and "ws/pkg" not in absolute


def test_the_xacro_hint_runs_lockwire_check_on_the_lock_and_names_the_xacro_problem(tmp_path, monkeypatch):
    xacro = _xacro_workspace(tmp_path, "m")
    lock = api.start(xacro)["path"]
    xacro.write_text(xacro.read_text().replace("</robot>", '<xacro:include filename="gone.xacro"/></robot>'))
    _, note = api.load_scene(lock, None)
    assert "Run lockwire check lockwire.yaml to see why." in note
    monkeypatch.chdir(Path(lock).parent)
    run = CliRunner().invoke(app, _printed_command(note))
    assert "unresolved xacro" in run.output


def test_a_doctype_added_to_a_locked_xacro_falls_back_and_reads_no_entity(tmp_path: Path):
    xacro = _xacro_workspace(tmp_path, "m")
    lock = api.start(xacro)["path"]
    xacro.write_text('<!DOCTYPE robot [<!ENTITY secret "LEAKED">]>\n' + xacro.read_text())
    scene, note = api.load_scene(lock, None)
    assert scene is None and note.startswith("3D view: robot.xacro could not be loaded here")
    shown = CliRunner().invoke(app, ["report", lock])
    assert shown.exit_code == 0 and "showing the shapes from the lockfile" in shown.output
    assert "LEAKED" not in shown.output
    with pytest.raises(SceneRefusal):  # an explicit --scene stays fatal
        api.load_scene(lock, xacro)
    assert CliRunner().invoke(app, ["report", lock, "--scene", str(xacro)]).exit_code == 2
    served = _run(lock, "check")
    assert served["refusal"] is None and served["payload"]["scene_note"]  # a verdict, not a crash


# ---- S3: updating a lock from a changed model keeps what the person declared

_INERTIA = '<inertia ixx="1" ixy="0" ixz="0" iyy="1" iyz="0" izz="1"/>'


def _arm_urdf(path: Path, *, mass: float = 1.0, name: str = "arm", arm: bool = True) -> Path:
    """base, and (with `arm`) a link `arm` on a revolute joint `j` with all four limits."""
    body = f'<link name="base"><inertial><mass value="{mass}"/>{_INERTIA}</inertial></link>'
    if arm:
        body += (
            f'<link name="arm"><inertial><mass value="2"/>{_INERTIA}</inertial></link>'
            '<joint name="j" type="revolute"><parent link="base"/><child link="arm"/>'
            '<limit lower="-1" upper="1" effort="3" velocity="2"/></joint>'
        )
    path.write_text(f'<robot name="{name}">{body}</robot>')
    return path


def _update(source: Path, lock: Path) -> dict:
    return api.start(source, out=lock, overwrite=True, expected_revision=edit.contract_revision(lock))


def _declare(lock: Path, *facts: tuple[str, object]) -> None:
    edit.apply_changes(lock, [edit.Change(p, v, "test sheet", "sam") for p, v in facts])


def declared_turtlebot(tmp_path: Path) -> tuple[Path, Path]:
    """A turtlebot lock with a battery, rail, device, wire, budget and accepted finding, each
    declared through the command line; then a mass in the model file changes."""
    model = tmp_path / "turtlebot3_waffle_pi.urdf"
    shutil.copy(Path(__file__).parent / "fixtures/turtlebot3/turtlebot3_waffle_pi.urdf", model)
    lock, kw = str(tmp_path / "lockwire.yaml"), ["--source", "s", "--witness", "sam"]
    for args in (
        ["start", str(model), "--out", lock, "--no-check"],
        ["accept", "datasheet/turtlebot3-waffle-pi/mass_total", lock, "--reason", "r", "--witness", "sam"],
        ["add", "battery", lock, "--capacity", "74 Wh", *kw],
        ["add", "rail", lock, "--id", "rail.5v", "--voltage", "5 V", "--capacity", "10 W", *kw],
        ["add", "device", lock, "--part", "rpi.pi5", "--rail", "rail.5v", *kw],
        ["add", "wire", lock, "--id", "w.main", "--owner", "sam", "--rail", "rail.5v",
         "--awg", "22", "--installation", "free_air", *kw],
        ["add", "budget", lock, "--id", "bud.run", "--kind", "endurance", "--limit", "1 h",
         "--owner", "sam", *kw],
    ):  # fmt: skip
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
    model.write_text(model.read_text().replace('<mass value="1.3729096e+00"/>', '<mass value="1.5"/>', 1))
    return model, Path(lock)


def assert_declared_kept(lock: Path) -> None:
    contract = load_contract(lock)
    assert contract.topology.battery.capacity.value == 74
    assert contract.rail("rail.5v") and contract.wire("w.main")
    assert [d.power.rail for d in contract.devices] == ["rail.5v"]
    assert {b.id for b in contract.budgets} == {"bud.run"}
    assert [a.id for a in contract.accepted] == ["datasheet/turtlebot3-waffle-pi/mass_total"]
    assert 1.5 in [link.mass.value for link in contract.model.links if link.mass]  # the file's mass


def test_update_keeps_every_declared_section(tmp_path: Path):
    model, lock = declared_turtlebot(tmp_path)
    assert _update(model, lock)["written"] is True
    assert_declared_kept(lock)


def test_update_carries_link_facts_by_name_and_the_model_part_is_the_files(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    pla = {"name": "PLA", "density_kg_m3": 1240, "source": "sheet"}
    lock.write_text(lock.read_text().replace("robot:\n  name: arm\n", "robot:\n  name: my bot\n"))
    _declare(
        lock,
        ("model/links/arm/payload", "0.5 kg"),
        ("model/links/arm/mass_kind", "measured"),
        ("model/links/arm/mass_override", "2.1 kg"),
        ("model/links/arm/mass_tolerance", "0.05 kg"),
        ("model/links/arm/material", pla),
        ("model/joints/j/limits/acceleration", "4"),
        ("model/joints/j/limits/effort_enforced_by", "driver"),
    )
    _arm_urdf(model, mass=1.25, name="filebot")
    result = _update(model, lock)
    contract = load_contract(lock)
    arm = next(x for x in contract.model.links if x.name == "arm")
    assert (arm.payload.value, arm.mass_kind, arm.mass_override.value) == (0.5, "measured", 2.1)
    assert arm.mass_tolerance.abs.value == 0.05 and arm.material.name == "PLA"
    limits = contract.model.joints[0].limits
    assert (limits.acceleration, limits.effort_enforced_by) == (4, "driver")
    assert contract.model.links[0].mass.value == 1.25  # the file's mass, not the old one
    assert contract.robot.name == "my bot"
    assert "the model file names it 'filebot'" in result["note"]


def test_update_xacro_args_come_from_the_lock_unless_given(tmp_path: Path):
    xacro = tmp_path / "robot.urdf.xacro"
    shutil.copy(Path(__file__).parent / "fixtures/xacro_args.urdf.xacro", xacro)
    lock = tmp_path / "lockwire.yaml"
    args = ["start", str(xacro), "--out", str(lock), "--no-check"]
    named = ["--xacro-arg", "name=ur", "--xacro-arg", "arm_type=ur10e"]
    assert CliRunner().invoke(app, [*args, *named]).exit_code == 0
    _update(xacro, lock)  # the app's door names no arguments
    model = load_contract(lock).model
    assert model.xacro_args == {"name": "ur", "arm_type": "ur10e"}
    assert {x.name for x in model.links} == {"base", "ur10e_arm"}
    relock = CliRunner().invoke(app, [*args, "--force"])
    assert relock.exit_code == 0, relock.output
    assert load_contract(lock).model.xacro_args == {"name": "ur", "arm_type": "ur10e"}
    given = CliRunner().invoke(app, [*args, "--force", *named[:2], "--xacro-arg", "arm_type=ur3"])
    assert given.exit_code == 0, given.output
    assert load_contract(lock).model.xacro_args == {"name": "ur", "arm_type": "ur3"}


def test_update_dangling_link_joint_and_group_leave_with_a_line(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    edit.add_entry(lock, "group", {"name": "g", "members": ["arm"]}, source="s", witness="sam")
    _declare(lock, ("model/links/arm/payload", "0.5 kg"), ("model/joints/j/limits/acceleration", "4"))
    _arm_urdf(model, arm=False)
    note = _update(model, lock)["note"]
    contract = load_contract(lock)
    assert [x.name for x in contract.model.links] == ["base"] and not contract.groups
    assert "removed arm from group g" in note
    assert "link arm is no longer in the model; its declared payload went with it" in note
    assert "joint j is no longer in the model; its declared acceleration went with it" in note


def test_update_dangling_actuator_case_and_structural_inputs_are_removed(tmp_path: Path):
    import json

    fixture = Path(__file__).parent / "fixtures/actuator_review_e2e"
    model = tmp_path / "robot.urdf"
    shutil.copy(fixture / "robot.urdf", model)
    lock = tmp_path / "lockwire.yaml"
    document = json.loads((fixture / "contract.yaml").read_text())
    old = load_contract(fixture / "contract.yaml").model
    stamp = {"witness": "sam", "source": "s", "locked_at": "2026-11-20"}
    document["structural"] = {
        "model": {"source_sha256": old.source_sha256, "structure_hash": old.structure_hash,
                  "source_frame": "base", "provenance": stamp},
        "materials": [{"id": "steel", "kind": "linear_isotropic", "provenance": stamp,
                       "youngs_modulus": {"value": 200, "unit": "GPa"},
                       "poisson_ratio": {"value": 0.3, "unit": "1"}}],
        "sections": [{"id": "s", "kind": "solid", "material_id": "steel", "provenance": stamp}],
        "assignments": [{"id": "a", "region": {"kind": "mesh_region", "name": "A"},
                         "section_id": "s", "provenance": stamp}],
        "procedures": [{"id": "p", "kind": "linear_static", "assignment_ids": ["a"],
                        "provenance": stamp}],
        "runtime": {"id": "ccx", "package_profile": "ccx-2.23",
                    "max_wall_time": {"value": 30, "unit": "s"}, "provenance": stamp},
        "provenance": stamp,
    }  # fmt: skip
    lock.write_text(json.dumps(document))
    assert load_contract(lock).structural and load_contract(lock).actuator_cases
    model.write_text(model.read_text().replace("revolute", "fixed"))
    note = _update(model, lock)["note"]
    contract = load_contract(lock)
    assert contract.actuator_cases == [] and contract.structural is None
    assert [d.id for d in contract.devices] == ["motor.elbow"]  # the device itself stays
    assert "removed actuator case elbow.nominal: joint elbow is no longer rotary" in note
    assert "removed the structural inputs: they belong to the old model; run them again" in note


def test_update_failed_leaves_lock_and_the_next_one_keeps_the_battery(tmp_path: Path, monkeypatch):
    import os

    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    edit.add_entry(lock, "battery", {"capacity": "74 Wh"}, source="s", witness="sam")
    before, journal = lock.read_bytes(), edit._journal_load(lock)
    _arm_urdf(model, mass=1.5)
    real = os.replace

    def full(*args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", full)
    with pytest.raises(OSError):
        _update(model, lock)
    monkeypatch.setattr(os, "replace", real)
    assert lock.read_bytes() == before and edit._journal_load(lock) == journal
    _update(model, lock)
    assert load_contract(lock).topology.battery.capacity.value == 74


def test_update_undo_restores_the_old_lock_and_earlier_steps_still_undo(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    fresh = lock.read_bytes()
    edit.add_entry(lock, "battery", {"capacity": "74 Wh"}, source="s", witness="sam")
    declared = lock.read_bytes()
    _arm_urdf(model, mass=1.5)
    _update(model, lock)
    assert lock.read_bytes() != declared
    edit.undo_edit(lock)
    assert lock.read_bytes() == declared
    edit.undo_edit(lock)
    assert lock.read_bytes() == fresh
    edit.redo_edit(lock)
    _update(model, lock)
    reply = _run(str(lock), "undo-edit")  # the app's door
    assert reply["refusal"] is None and lock.read_bytes() == declared


def test_update_comments_outside_the_model_block_survive(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    edit.add_entry(lock, "battery", {"capacity": "74 Wh"}, source="s", witness="sam")
    text = "# my robot, my notes\n" + lock.read_text()
    text = text.replace("\nedges:", "\n# right after the model\nedges:", 1)
    lock.write_text(text.replace("\ntopology:", "\n# the pack we bought\ntopology:", 1))
    _arm_urdf(model, mass=1.5)
    _update(model, lock)
    text = lock.read_text()
    for line in ("# my robot, my notes", "# right after the model", "# the pack we bought"):
        assert line in text


def test_update_dangling_device_and_edge_are_kept_and_check_reports_them(tmp_path: Path):
    from lockwire.checks import run_record_checks

    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    dev = {"id": "dev.cam", "model": "m.cam", "family": "f.cam", "owner": "sam"}
    edit.add_entry(lock, "device", dev, source="s", witness="sam")
    _declare(lock, ("devices/dev.cam/drives_joint", "j"), ("devices/dev.cam/physical/mount_frame", "arm"))
    edge = "edges:\n  - quantity: model/joints/j/limits/effort\n    tolerance: {rel_pct: 5}\n    code: [arm.py]\n    owner: sam\n"
    lock.write_text(lock.read_text().replace("edges: []\n", edge))
    _arm_urdf(model, arm=False)
    note = _update(model, lock).get("note", "")
    contract = load_contract(lock)
    assert contract.device("dev.cam").drives_joint == "j" and len(contract.edges) == 1
    assert "dev.cam" not in note and "edge" not in note  # check already says it
    said = {f.quantity for f in run_record_checks(contract, contract_path=lock) if f.severity == "violation"}
    assert {"devices/dev.cam/physical/mount_frame", "devices/dev.cam/drives_joint"} <= said
    assert "model/joints/j/limits/effort" in said


def test_update_dangling_entries_check_does_not_cross_check_are_kept_with_a_line(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    extra = (
        "controllers:\n  - joint: j\n    kp: 1.0\n"
        "contacts:\n  - link: arm\n    xyz: [0, 0, 0]\n"
        "collision_pairs:\n  - link1: base\n    link2: arm\n    reason: they touch\n"
        "patterns:\n  - id: p.arm\n    kind: linear\n    of: arm\n    count: 2\n    axis: [1, 0, 0]\n    pitch_m: 0.1\n"
        "printed:\n  arm: {material: PLA, infill_pct: 20, walls: 2, layers: along, diameter_mm: 10}\n"
        "servo:\n  'j*': feetech.sts3215\n"
    )
    gearbox = "gearboxes:\n  - id: g.1\n    ratio: 2.0\n    input_joint: j\n    output_joint: j\n"
    lock.write_text(lock.read_text().replace("gearboxes: []\n", gearbox).replace("lockfile_end: complete\n", extra + "lockfile_end: complete\n"))
    assert load_contract(lock).controllers
    _arm_urdf(model, arm=False)
    note = _update(model, lock)["note"]
    contract = load_contract(lock)
    assert contract.controllers and contract.contacts and contract.patterns and contract.printed
    for line in (
        "kept controller j, but joint j is no longer in the model",
        "kept gearbox g.1, but joint j is no longer in the model",
        "kept contact arm, but link arm is no longer in the model",
        "kept collision pair base-arm, but link arm is no longer in the model",
        "kept pattern p.arm, but link arm is no longer in the model",
        "kept printed part arm, but link arm is no longer in the model",
        "kept servo pattern j*, but joint j is no longer in the model",
    ):
        assert line in note.splitlines(), note


def test_update_xacro_args_names_each_recorded_one_not_given(tmp_path: Path):
    xacro = tmp_path / "robot.urdf.xacro"
    xacro.write_text(
        '<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="r"><xacro:arg name="a" default="x"/>'
        '<xacro:arg name="b" default="y"/><link name="$(arg a)_$(arg b)"/></robot>'
    )
    lock = tmp_path / "lockwire.yaml"
    args = ["start", str(xacro), "--out", str(lock), "--no-check"]
    assert CliRunner().invoke(app, [*args, "--xacro-arg", "a=1", "--xacro-arg", "b=2"]).exit_code == 0
    given = CliRunner().invoke(app, [*args, "--force", "--xacro-arg", "a=1"])
    assert given.exit_code == 0, given.output
    assert "the lock recorded b=2; it was not given this time, so the model file's default is used" in plain(
        given.output
    )
    model = load_contract(lock).model
    assert model.xacro_args == {"a": "1"} and [x.name for x in model.links] == ["1_y"]


def test_update_refuses_an_unreadable_or_invalid_lock_unless_fresh(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = tmp_path / "lockwire.yaml"
    lock.write_text("a: [\n")
    with pytest.raises(ValueError, match="lockwire.yaml is not a lockfile Lockwire can read; pass --force --fresh"):
        _update(model, lock)
    assert lock.read_text() == "a: [\n"
    api.start(model, out=tmp_path / "good.yaml")
    lock.write_text((tmp_path / "good.yaml").read_text().replace("lockfile_end: complete\n", "not_a_section: 1\nlockfile_end: complete\n"))
    broken = lock.read_bytes()
    with pytest.raises(ValueError, match=r"not_a_section.*pass --force --fresh to start over from the model"):
        _update(model, lock)
    assert lock.read_bytes() == broken
    fresh = CliRunner().invoke(app, ["start", str(model), "--out", str(lock), "--force", "--fresh", "--no-check"])
    assert fresh.exit_code == 0 and lock.read_bytes() == (tmp_path / "good.yaml").read_bytes()


@pytest.mark.parametrize(
    "bad",
    [
        lambda good: "robot: {name: [\n",  # not YAML
        lambda good: good.replace("robot:\n  name: arm", "robot: &r\n  name: arm") + "base: *r\n",  # anchor
        lambda good: good + "not_a_section: 1\n",  # unknown top-level key
    ],
    ids=["invalid_yaml", "anchor", "unknown_key"],
)
def test_update_refuses_a_bad_lock_and_fresh_overwrites_it(tmp_path: Path, bad):
    model = _arm_urdf(tmp_path / "robot.urdf")
    good = tmp_path / "good.yaml"
    api.start(model, out=good)
    lock = tmp_path / "lockwire.yaml"
    lock.write_text(bad(good.read_text()))
    broken = lock.read_bytes()
    with pytest.raises(ValueError, match="pass --force --fresh to start over from the model") as refused:
        _update(model, lock)
    assert "Error" not in str(refused.value) and lock.read_bytes() == broken
    relock = ["start", str(model), "--out", str(lock), "--no-check", "--force"]
    said = CliRunner().invoke(app, relock)
    assert said.exit_code == 1 and "pass --force --fresh" in plain(said.output)
    assert CliRunner().invoke(app, [*relock, "--fresh"]).exit_code == 0
    assert lock.read_bytes() == good.read_bytes()


def test_update_refuses_a_robot_designed_in_lockwire_and_names_another_model_file(tmp_path: Path):
    lock = tmp_path / "lockwire.yaml"
    start_operation.start_blank(lock)
    link = ["add", "link", str(lock), "--name", "base", "--shape", "box 0.1 0.1 0.05",
            "--material", "Aluminium 6061-T6", "--source", "s", "--witness", "sam"]  # fmt: skip
    assert CliRunner().invoke(app, link).exit_code == 0
    model = _arm_urdf(tmp_path / "robot.urdf")
    designed = lock.read_bytes()
    with pytest.raises(ValueError, match="designed in Lockwire, not read from a model file; pass --force --fresh"):
        _update(model, lock)
    assert lock.read_bytes() == designed
    other = tmp_path / "lockwire2.yaml"
    api.start(model, out=other)
    note = _update(_arm_urdf(tmp_path / "robot_v2.urdf"), other)["note"]
    assert "the lock was made from robot.urdf; it now reads robot_v2.urdf" in note


def test_update_carries_the_declare_stamps_with_the_facts(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    _declare(
        lock,
        ("model/links/arm/payload", "0.5 kg"),
        ("model/links/arm/mass_kind", "measured"),
        ("model/joints/j/limits/acceleration", "4"),
    )
    for mass in (1.5, 1.75):  # twice: a stamp is carried, never doubled
        _arm_urdf(model, mass=mass)
        _update(model, lock)
    text = lock.read_text()
    for stamp in ("payload declared, witness sam, source test sheet", "mass_kind declared, witness sam, source test sheet"):
        assert text.count(stamp) == 1, text
    provenance = load_contract(lock).model.provenance
    assert "acceleration from test sheet" in provenance.source
    assert "acceleration declared, witness sam" in provenance.note


def test_update_says_which_declared_values_the_model_file_replaced(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    _declare(
        lock,
        ("model/joints/j/limits/effort", 4.0),  # the file says 3
        ("model/joints/j/limits/velocity", 2.0),  # the file agrees
        ("model/links/arm/mass", "2.5 kg"),  # the file says 2
        ("model/links/arm/payload", "0.5 kg"),  # carried: the file holds no payload
    )
    text = model.read_text().replace('upper="1"', 'upper="1.5"').replace('<mass value="1.0"/>', '<mass value="1.25"/>')
    model.write_text(text)  # an undeclared limit and an undeclared mass change too
    note = _update(model, lock)["note"]
    assert "a joint's effort limit was declared in this lock" in note and "j 4.0 to 3.0" in note
    assert "you declared 4.0" not in note
    assert "model/links/arm/mass: you declared 2.5 kg, the model file says 2.0 kg; the file's value was taken" in note
    assert "velocity" not in note and "upper" not in note and "base" not in note and "payload" not in note
    contract = load_contract(lock)
    arm = next(x for x in contract.model.links if x.name == "arm")
    assert (contract.model.joints[0].limits.effort, arm.mass.value, arm.payload.value) == (3, 2, 0.5)
    after = lock.read_text()  # nothing still says a person declared what is now the file's
    assert "mass declared" not in after and "effort declared" not in after and "effort from" not in after
    assert "payload declared, witness sam" in after


_HEDGE = "a joint's effort limit was declared in this lock, and the lock does not record on which joint; "


def _two_joints(model: Path, hip: str, knee: str) -> Path:
    joint = '<joint name="{0}" type="revolute"><parent link="base"/><child link="{0}l"/><limit lower="-1" upper="1" effort="{1}" velocity="2"/></joint>'
    link = f'<link name="{{0}}l"><inertial><mass value="1"/>{_INERTIA}</inertial></link>'
    body = f'<link name="base"><inertial><mass value="1"/>{_INERTIA}</inertial></link>'
    body += link.format("hip") + joint.format("hip", hip) + link.format("knee") + joint.format("knee", knee)
    model.write_text(f'<robot name="r">{body}</robot>')
    return model


def _hedged(tmp_path: Path, declare: float, hip: str, knee: str, after: tuple[str, str]) -> list[str]:
    tmp_path.mkdir()
    model = _two_joints(tmp_path / "robot.urdf", hip, knee)
    lock = Path(api.start(model)["path"])
    _declare(lock, ("model/joints/hip/limits/effort", declare))
    _two_joints(model, *after)
    note = _update(model, lock).get("note", "")
    assert "you declared" not in note
    return [x for x in note.splitlines() if "effort" in x]


def test_update_never_names_a_joint_as_the_declared_one(tmp_path: Path):
    taken = f"{_HEDGE}the model file's values were taken: knee 5.0 to 6.0"
    # hip declared 3.0 and the file now says 3.0 too; only knee changed: the old code named knee
    assert _hedged(tmp_path / "a", 3.0, "8", "5", ("3", "6")) == [taken]
    # hip declared to the value the file already has; only knee changed
    assert _hedged(tmp_path / "b", 3.0, "3", "5", ("3", "6")) == [taken]


def test_update_says_the_same_line_for_one_joint_or_several(tmp_path: Path):
    taken = f"{_HEDGE}the model file's values were taken: "
    assert _hedged(tmp_path / "a", 3.0, "5", "3", ("8", "3")) == [taken + "hip 3.0 to 8.0"]
    assert _hedged(tmp_path / "b", 4.0, "3", "3", ("5", "6")) == [taken + "hip 4.0 to 5.0, knee 3.0 to 6.0"]


def test_update_says_nothing_about_a_declared_limit_no_joint_changed(tmp_path: Path):
    assert _hedged(tmp_path / "a", 3.0, "3", "3", ("3", "3")) == []


def _dropped(tmp_path: Path, declare: bool, after, kind: str = "effort") -> list[str]:
    tmp_path.mkdir()
    model = _two_joints(tmp_path / "robot.urdf", "5", "5")
    lock = Path(api.start(model)["path"])
    if declare:
        _declare(lock, (f"model/joints/hip/limits/{kind}", 3.0))
    model.write_text(after(model.read_text()))
    note = _update(model, lock).get("note", "")
    assert "you declared" not in note
    return [x for x in note.splitlines() if "no longer in the model file" in x]


def _without_hip(text: str) -> str:
    hip = '<joint name="hip" type="revolute"><parent link="base"/><child link="hipl"/>'
    start = text.index(hip)
    return text[:start] + text[text.index("</joint>", start) + 8 :]


def test_update_says_a_declared_limit_may_have_gone_with_a_dropped_joint(tmp_path: Path):
    line = (
        "a joint's effort limit was declared in this lock, and the lock does not record on which joint; "
        "hip is no longer in the model file, so if it was declared on that joint it went with the joint"
    )
    assert _dropped(tmp_path / "a", True, _without_hip) == [line]
    assert _dropped(tmp_path / "b", True, lambda t: t.replace('"hip"', '"hip2"')) == [line]
    both = _dropped(tmp_path / "c", True, lambda t: _without_hip(t).replace('"knee" type', '"knee2" type'))
    assert len(both) == 1 and "hip, knee are no longer in the model file" in both[0] and "one of them" in both[0]
    vel = _dropped(tmp_path / "d", True, _without_hip, "velocity")
    assert len(vel) == 1 and vel[0].startswith("a joint's velocity limit was declared")


def test_update_says_nothing_of_a_dropped_joint_when_no_limit_was_declared(tmp_path: Path):
    assert _dropped(tmp_path / "a", False, _without_hip) == []


def test_update_says_nothing_when_a_limit_was_declared_and_no_joint_is_gone(tmp_path: Path):
    assert _dropped(tmp_path / "a", True, lambda t: t) == []
    assert _dropped(tmp_path / "b", True, lambda t: t.replace('effort="5"', 'effort="6"', 1)) == []  # values only


def test_update_says_it_once_and_the_changed_values_line_stays(tmp_path: Path):
    model = _two_joints(tmp_path / "robot.urdf", "5", "5")
    lock = Path(api.start(model)["path"])
    _declare(lock, ("model/joints/hip/limits/effort", 3.0))
    model.write_text(_without_hip(model.read_text()).replace('effort="5"', 'effort="6"'))
    note = _update(model, lock)["note"]
    assert note.count("a joint's effort limit was declared") == 2  # one for values taken, one for the drop
    assert "knee 5.0 to 6.0" in note and "hip is no longer in the model file" in note
    assert "a joint's effort limit" not in _update(model, lock).get("note", "")  # the second update


def test_update_cli_prints_the_replaced_declared_value(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check"]
    assert CliRunner().invoke(app, start).exit_code == 0
    _declare(lock, ("model/joints/j/limits/effort", 4.0))
    result = CliRunner().invoke(app, [*start, "--force"])
    assert result.exit_code == 0, result.output
    assert _HEDGE in plain(result.output) and "j 4.0 to 3.0" in plain(result.output)
    assert "you declared 4.0" not in plain(result.output)


def test_update_drops_a_mass_kind_and_band_that_described_a_mass_the_file_changed(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    _declare(
        lock,
        ("model/links/arm/mass_tolerance", "2 %"),
        ("model/links/arm/mass_kind", "measured"),
        ("model/links/arm/mass_override", "2.1 kg"),
        ("model/links/arm/payload", "0.5 kg"),
    )
    model.write_text(model.read_text().replace('<mass value="2"/>', '<mass value="2.4"/>'))
    note = _update(model, lock)["note"]
    assert "dropped the mass kind and mass tolerance on link arm: they describe the old mass (2.0 kg)" in note
    assert "the model file now says 2.4 kg" in note
    arm = next(x for x in load_contract(lock).model.links if x.name == "arm")
    assert (arm.mass.value, arm.mass_kind, arm.mass_tolerance) == (2.4, None, None)
    assert (arm.mass_override.value, arm.payload.value) == (2.1, 0.5)  # an override is not about the file's mass
    assert "mass_kind declared" not in lock.read_text() and "mass_tolerance declared" not in lock.read_text()


def test_update_keeps_a_mass_kind_and_band_while_the_files_mass_is_unchanged(tmp_path: Path):
    model = _arm_urdf(tmp_path / "robot.urdf")
    lock = Path(api.start(model)["path"])
    _declare(lock, ("model/links/arm/mass_tolerance", "2 %"), ("model/links/arm/mass_kind", "measured"))
    _arm_urdf(model, mass=1.25)  # another link's mass changes
    note = _update(model, lock).get("note", "")
    assert "dropped" not in note and "mass kind" not in note
    arm = next(x for x in load_contract(lock).model.links if x.name == "arm")
    assert (arm.mass_kind, arm.mass_tolerance.rel_pct) == ("measured", 2)
    assert "mass_kind declared, witness sam" in lock.read_text()


def _cached_model(root: Path) -> Path:
    (root / "geo").mkdir(parents=True)
    (root / "geo" / "a.stl").write_bytes(b"MESH")
    model = root / "robot.urdf"
    model.write_text(
        '<robot name="r"><link name="b"><visual><geometry>'
        f'<mesh filename="{root / "geo" / "a.stl"}"/></geometry></visual></link></robot>'
    )
    return model


def test_copy_beside_copies_the_model_and_its_meshes_and_refuses_different_bytes(tmp_path: Path):
    model = _cached_model(tmp_path / "cache" / "r")
    folder = tmp_path / "mine"
    folder.mkdir()
    copy = start_operation.copy_beside(model, folder, "r")
    assert copy == folder / "r.urdf" and (folder / "meshes" / "geo" / "a.stl").read_bytes() == b"MESH"
    assert list(folder.glob(".*")) == []  # no temporary name left behind
    start_operation.copy_beside(model, folder, "r")  # same bytes: fine
    copy.write_text("mine")
    with pytest.raises(ValueError, match="exists and differs"):
        start_operation.copy_beside(model, folder, "r")


def test_copy_beside_interrupted_leaves_nothing_under_the_final_name(tmp_path: Path, monkeypatch):
    model = _cached_model(tmp_path / "cache" / "r")
    folder = tmp_path / "mine"
    folder.mkdir()

    def interrupted(_source, _target):
        raise KeyboardInterrupt

    monkeypatch.setattr(start_operation.os, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        start_operation.copy_beside(model, folder, "r")
    assert [p for p in folder.rglob("*") if p.is_file()] == []


def test_a_failed_start_by_name_leaves_no_model_copy_and_a_failed_copy_no_partial_file(
    tmp_path: Path, monkeypatch
):
    model = _cached_model(tmp_path / "cache" / "r")
    monkeypatch.setattr(start_operation, "robot_by_name", lambda _name: model)
    (tmp_path / "mine").mkdir()

    def broken(*_a, **_k):
        raise ValueError("lock write failed")

    monkeypatch.setattr(start_operation, "start_contract", broken)
    run = CliRunner().invoke(app, ["start", "r", "--out", str(tmp_path / "mine" / "lock.yaml")])
    assert run.exit_code == 1 and "start failed" in run.output, run.output
    assert [p for p in (tmp_path / "mine").rglob("*") if p.is_file()] == []

    folder = tmp_path / "other"
    folder.mkdir()
    real = start_operation.os.replace
    calls = []

    def second_fails(source, target):
        calls.append(target)
        if len(calls) == 2:  # the mesh went in; the model copy fails
            raise OSError("disk full")
        real(source, target)

    monkeypatch.setattr(start_operation.os, "replace", second_fails)
    with pytest.raises(OSError):
        start_operation.copy_beside(model, folder, "r")
    assert [p for p in folder.rglob("*") if p.is_file()] == []


def test_a_start_whose_lock_reload_fails_removes_the_lock_and_the_copies(tmp_path: Path, monkeypatch):
    model = _cached_model(tmp_path / "cache" / "r")
    monkeypatch.setattr(start_operation, "robot_by_name", lambda _name: model)
    mine = tmp_path / "mine"
    mine.mkdir()

    def unreadable(*_a, **_k):
        raise ValueError("reload failed")

    monkeypatch.setattr("lockwire.cli.load_contract", unreadable)
    run = CliRunner().invoke(app, ["start", "r", "--out", str(mine / "lock.yaml")])
    assert run.exit_code == 1 and "start failed: reload failed" in " ".join(run.output.split()), run.output
    assert [p for p in mine.rglob("*") if p.is_file()] == []  # the lock too, as before this change


def test_a_failed_start_keeps_the_files_the_person_already_had(tmp_path: Path, monkeypatch):
    model = _cached_model(tmp_path / "cache" / "r")
    monkeypatch.setattr(start_operation, "robot_by_name", lambda _name: model)
    mine = tmp_path / "mine"
    mine.mkdir()
    start_operation.copy_beside(model, mine, "r")  # an earlier start
    (mine / "r.urdf").unlink()
    (mine / "notes.txt").write_text("mine")
    mesh = mine / "meshes" / "geo" / "a.stl"

    def broken(*_a, **_k):
        raise ValueError("lock write failed")

    monkeypatch.setattr(start_operation, "start_contract", broken)
    run = CliRunner().invoke(app, ["start", "r", "--out", str(mine / "lock.yaml")])
    assert run.exit_code == 1, run.output
    assert mesh.read_bytes() == b"MESH" and (mine / "notes.txt").read_text() == "mine"
    assert not (mine / "r.urdf").exists()  # only what this run made is gone


def test_a_failed_start_by_name_leaves_no_new_folder_and_no_copy_when_a_folder_sits_at_the_lock(
    tmp_path: Path, monkeypatch
):
    model = _cached_model(tmp_path / "cache" / "r")
    monkeypatch.setattr(start_operation, "robot_by_name", lambda _name: model)
    kept = tmp_path / "kept"  # a folder that was there before the run stays
    (kept / "meshes").mkdir(parents=True)
    (kept / "lockwire.yaml").mkdir()
    for folder, lock in ((tmp_path / "ro", "lk.yaml"), (kept, "lockwire.yaml")):
        folder.mkdir(exist_ok=True)
        if folder != kept:
            (folder / lock).write_text("x")
            (folder / lock).chmod(0o444)
        try:
            CliRunner().invoke(app, ["start", "r", "--force", "--out", str(folder / lock)])
        except OSError:
            pass
        assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")) == (
            ["lockwire.yaml", "meshes"] if folder == kept else [lock]
        )


def test_a_failed_check_by_name_with_a_lock_leaves_no_model_copy_and_keeps_what_was_there(
    tmp_path: Path, monkeypatch
):
    model = _cached_model(tmp_path / "cache" / "r")
    monkeypatch.setattr(start_operation, "robot_by_name", lambda _name: model)
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "notes.txt").write_text("mine")

    def broken(*_a, **_k):
        raise ValueError("lock write failed")

    monkeypatch.setattr(start_operation, "model_lock", broken)
    run = CliRunner().invoke(app, ["check", "r", "--lock", str(mine / "k.yaml")])
    assert run.exit_code == 2 and "lock write failed" in " ".join(run.output.split()), run.output
    assert sorted(p.name for p in mine.rglob("*")) == ["notes.txt"]


def test_a_failed_check_by_name_with_a_lock_leaves_no_throwaway_lock_and_keeps_an_old_one(
    tmp_path: Path, monkeypatch
):
    model = _cached_model(tmp_path / "cache" / "r")
    monkeypatch.setattr(start_operation, "robot_by_name", lambda _name: model)
    clean, old = tmp_path / "clean", tmp_path / "old"
    clean.mkdir()
    old.mkdir()
    (old / "lockwire.yaml").write_bytes(b"mine: 1\n")
    for folder in (clean, old):
        run = CliRunner().invoke(app, ["check", "r", "--lock", str(folder / "k.yaml"), "--mass", "2kgzz"])
        assert run.exit_code == 2 and "--mass must look like" in " ".join(run.output.split()), run.output
    assert list(clean.iterdir()) == []  # no throwaway lock, no model copy
    assert [p.name for p in old.iterdir()] == ["lockwire.yaml"]
    assert (old / "lockwire.yaml").read_bytes() == b"mine: 1\n"


def test_a_cleanup_that_fails_does_not_hide_the_original_error(tmp_path: Path, monkeypatch):
    model = _cached_model(tmp_path / "cache" / "r")
    monkeypatch.setattr(start_operation, "robot_by_name", lambda _name: model)

    def broken(*_a, **_k):
        raise ValueError("lock write failed")

    real_unlink = Path.unlink

    def no_unlink(self, *a, **k):  # the copies cannot be removed (temporary files still can)
        if not self.name.startswith("."):
            raise PermissionError("cannot remove")
        real_unlink(self, *a, **k)

    monkeypatch.setattr(start_operation, "start_contract", broken)
    monkeypatch.setattr(start_operation, "model_lock", broken)
    monkeypatch.setattr(Path, "unlink", no_unlink)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    for argv, code in (
        (["start", "r", "--out", str(tmp_path / "a" / "k.yaml")], 1),
        (["check", "r", "--lock", str(tmp_path / "b" / "k.yaml")], 2),
    ):
        run = CliRunner().invoke(app, argv)
        assert run.exit_code == code and "lock write failed" in " ".join(run.output.split()), run.output


# ---- S10: `start` writes lock format 0.9 (the end line last); a re-lock moves an older lock up.


def test_lockfile_end_a_new_start_writes_08_with_the_line_last(tmp_path: Path):
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    api.start(source)
    text = (tmp_path / "lockwire.yaml").read_text()
    assert text.startswith("schema_version: '0.9'\n") and text.endswith("lockfile_end: complete\n")
    assert load_contract(tmp_path / "lockwire.yaml").schema_version == "0.9"


def test_lockfile_end_start_force_over_a_0_7_lock_writes_08_with_the_line_last(tmp_path: Path):
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    result = api.start(source)
    target = tmp_path / "lockwire.yaml"
    target.write_text(target.read_text().replace("'0.9'", "'0.7'").removesuffix("lockfile_end: complete\n"))
    revision = hashlib.sha256(target.read_bytes()).hexdigest()
    api.start(source, overwrite=True, expected_revision=revision)
    text = target.read_text()
    assert text.startswith("schema_version: '0.9'\n") and text.endswith("lockfile_end: complete\n")
    assert result["revision"] != revision


@pytest.mark.parametrize("name", ["arm", "arm-power", "servo-bench", "rover"])
def test_lockfile_end_start_example_writes_08_with_the_line_last_and_nothing_else_changed(
    tmp_path: Path, name: str
):
    """The bundled examples are stored as older locks (0.2 to 0.5, or no version line): copying
    one is a write, so it lands as 0.9. Only the version line and the end line differ."""
    folder = start_operation.EXAMPLES / name
    source = folder / "contract.yaml" if folder.is_dir() else start_operation.EXAMPLES / f"{name}.yaml"
    out = tmp_path / "lock.yaml"
    start_operation.write_example(name, out)
    text = out.read_text()
    assert text.endswith("lockfile_end: complete\n") and load_contract(out).schema_version == "0.9"
    kept = [ln for ln in source.read_text().splitlines() if not ln.startswith("schema_version:")]
    wrote = [ln for ln in text.splitlines() if not ln.startswith("schema_version:")]
    assert wrote == [*kept, "lockfile_end: complete"]


def test_lockfile_end_start_force_does_not_repair_a_cut_short_0_8_lock(tmp_path: Path):
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    api.start(source)
    target = tmp_path / "lockwire.yaml"
    target.write_text(target.read_text().removesuffix("lockfile_end: complete\n"))
    before = target.read_bytes()
    with pytest.raises(Exception, match="looks cut short|--fresh"):
        api.start(source, overwrite=True, expected_revision=hashlib.sha256(before).hexdigest())
    assert target.read_bytes() == before


def test_lockfile_end_a_plan_file_is_not_a_lock_and_gets_no_end_line(tmp_path: Path):
    """`plan-start` writes `<stem>.plan.yaml`: the seal touches locks only."""
    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    lock = Path(api.start(source)["path"])
    plan = Path(start_operation.start_plan(lock)["path"])
    assert plan.name.endswith(".plan.yaml") and "lockfile_end" not in plan.read_text()
    assert lock.read_text().endswith("lockfile_end: complete\n")


def _urdf_of(links: int, path: Path) -> Path:
    body = "".join(
        f'<link name="l{i}"><inertial><mass value="1.0"/>'
        '<inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.01"/></inertial></link>'
        f'<joint name="j{i}" type="fixed"><parent link="l0"/><child link="l{i}"/></joint>\n'
        for i in range(1, links)
    )
    path.write_text(f'<robot name="big"><link name="l0"/>\n{body}</robot>')
    return path


def test_a_robot_file_of_850_kb_is_started_and_checked(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    model = _urdf_of(1000, tmp_path / "big.urdf")  # the lock is just over 512 KiB; a comment pads the file
    model.write_text(model.read_text().replace("</robot>", f"<!--{'x' * 640_000}--></robot>"))
    assert 800_000 < model.stat().st_size < 900_000
    started = CliRunner().invoke(app, ["start", str(model)])
    assert started.exit_code == 0, started.output
    lock = tmp_path / "lockwire.yaml"
    assert lock.stat().st_size > 512 * 1024  # the lock outgrows the old cap, and still loads
    checked = CliRunner().invoke(app, ["check", str(lock)])
    assert checked.exit_code == 0, checked.output
    assert "size limit" not in plain(checked.output)


def test_a_robot_file_over_1_mb_is_refused_as_a_model_file(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    model = tmp_path / "robot.urdf"
    model.write_text('<robot name="r"><link name="a"/></robot>')
    assert CliRunner().invoke(app, ["start", str(model)]).exit_code == 0
    model.write_text('<robot name="r"><link name="a"/>' + " " * (1024 * 1024) + "</robot>")
    limit = "1048576 bytes"
    lock = str(tmp_path / "lockwire.yaml")
    for args in (["start", str(model), "--force"], ["check", lock], ["check", str(model)]):
        result = CliRunner().invoke(app, args)
        out = " ".join(plain(result.output).split())
        assert result.exit_code in (1, 2), result.output
        assert "the model file" in out and "is too large" in out, out
        assert f"{model.stat().st_size} bytes; the limit is {limit}" in out, out
        assert "lockfile" not in out, out
    assert CliRunner().invoke(app, ["check", str(model)]).exit_code == 2


def test_a_lockfile_over_its_limit_is_still_refused_as_a_lockfile(tmp_path: Path):
    lock = tmp_path / "lockwire.yaml"
    lock.write_bytes(b"#" * (schema.MAX_CONTRACT_BYTES + 1))
    with pytest.raises(ValueError, match=r"lockfile exceeds size limit \(4194305 bytes > 4194304\)"):
        load_contract(lock)
