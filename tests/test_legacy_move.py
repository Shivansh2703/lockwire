"""A write moves an older lock to 0.8, EXCEPT a 0.2 to
0.4 lock whose model would then be read differently (a joint with an empty `<axis/>`, which 0.4
read as 0 0 1 and 0.5 and later read as 1 0 0). That write is refused with the upgrade command,
nothing written. Reading and `lockwire upgrade` are unchanged."""

import asyncio
import hashlib
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from lockwire import edit
from lockwire.cli import app
from lockwire.edit import Change, EditRefusal
from lockwire.schema import Contract, RobotInfo, _model_structure_hash, load_contract, save_contract
from lockwire.serve import create_app
from lockwire.urdf import parse_urdf

runner = CliRunner()
FIXTURES = Path(__file__).parent / "fixtures"
END = "lockfile_end: complete\n"
BARE = '<axis/>'
XYZ = '<axis xyz="0 0 1"/>'


def _old_lock(tmp_path: Path, version: str = "0.4", axis: str = BARE, model_file: bool = True) -> Path:
    """A lock as 0.5.3 wrote it for a one-joint robot: the joint locked as 0 0 1."""
    urdf = tmp_path / "robot.urdf"
    urdf.write_text(
        '<robot name="r"><link name="a"/><link name="b"/><joint name="j" type="revolute">'
        f'<parent link="a"/><child link="b"/>{axis}</joint></robot>'
    )
    model = parse_urdf(urdf)
    model.joints[0].axis = (0.0, 0.0, 1.0)
    model.structure_hash = _model_structure_hash(model.links, model.joints)
    path = tmp_path / "lockwire.yaml"
    save_contract(Contract(robot=RobotInfo(name="r"), model=model), path)
    text = path.read_text().replace("schema_version: '0.8'", f"schema_version: '{version}'")
    path.write_text(text.removesuffix(END))
    if not model_file:
        urdf.unlink()
    return path


def _check(path: Path):
    out = path.with_name("out.json")
    out.unlink(missing_ok=True)
    result = runner.invoke(app, ["check", str(path), "--json", str(out)])
    doc = json.loads(out.read_text()) if out.exists() else {}
    findings = sorted((f["quantity"], f["severity"], f["observed"]) for f in doc.get("findings", []))
    return result.exit_code, doc.get("verdict"), findings


def _words(text: str) -> str:
    return " ".join(text.split())


def test_legacy_move_reviewers_repro_the_write_is_refused_and_the_check_does_not_change(tmp_path, monkeypatch):
    path = _old_lock(tmp_path)
    monkeypatch.chdir(tmp_path)
    before_bytes, before = path.read_bytes(), _check(path)
    assert before[0] == 0 and before[1] == "GO_WITH_NOTES"  # reads as a warning only
    result = runner.invoke(
        app, ["add", "param", str(path), "--name", "p", "--value", "1", "--source", "s", "--witness", "Pat"]
    )
    said = _words(result.output)
    assert result.exit_code == 2, result.output
    assert "lockwire.yaml is in an older format (0.4) and its model has a joint with an empty axis (j)" in said
    assert "which newer Lockwire reads differently, so saving it in the new format would change this robot's check" in said
    sha = hashlib.sha256(before_bytes).hexdigest()
    assert f"lockwire upgrade lockwire.yaml --out lockwire.0.8.yaml --expected-revision {sha}" in said
    assert path.read_bytes() == before_bytes  # nothing written
    assert _check(path) == before  # and the check says what it said


def test_legacy_move_upgrade_still_moves_the_same_lock_and_says_what_changes(tmp_path):
    path = _old_lock(tmp_path)
    original, out = path.read_bytes(), tmp_path / "new.yaml"
    result = runner.invoke(
        app,
        ["upgrade", str(path), "--out", str(out), "--expected-revision", hashlib.sha256(original).hexdigest()],
    )
    assert result.exit_code == 0, result.output
    assert "reads 1 0 0" in _words(result.output) and path.read_bytes() == original
    assert load_contract(out).schema_version == "0.8" and out.read_text().endswith(END)


def test_legacy_move_a_0_4_lock_without_such_a_joint_moves_up_and_its_check_is_unchanged(tmp_path):
    path = _old_lock(tmp_path, axis=XYZ)
    before = _check(path)
    result = runner.invoke(
        app, ["add", "param", str(path), "--name", "p", "--value", "1", "--source", "s", "--witness", "Pat"]
    )
    assert result.exit_code == 0, result.output
    text = path.read_text()
    assert "schema_version: '0.8'" in text and text.endswith(END)
    assert _check(path) == before


@pytest.mark.parametrize("version", ["0.2", "0.3", "0.4"])
def test_legacy_move_a_bare_axis_is_refused_for_every_old_version(tmp_path, version):
    path = _old_lock(tmp_path, version=version)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match=rf"older format \({re.escape(version)}\) and its model has a joint with an empty axis"):
        edit.add_entry(path, "param", {"name": "p", "value": 1.0}, source="s", witness="Pat")
    assert path.read_bytes() == before


@pytest.mark.parametrize("model", ["missing", "unparseable"])
def test_legacy_move_a_model_file_that_is_not_read_takes_the_write_and_the_check_is_unchanged(tmp_path, model):
    path = _old_lock(tmp_path, model_file=False)
    if model == "unparseable":
        (tmp_path / "robot.urdf").write_bytes(b"\x00\xffnot xml")
    before = _check(path)
    result = runner.invoke(
        app, ["add", "param", str(path), "--name", "p", "--value", "1", "--source", "s", "--witness", "Pat"]
    )
    assert result.exit_code == 0, result.output
    text = path.read_text()
    assert "schema_version: '0.8'" in text and text.endswith(END)
    assert _check(path) == before
    if model == "missing":
        assert before[0] == 2 and before[1] is None  # check gives no verdict, before and after


def test_legacy_move_0_5_and_later_are_not_held_back(tmp_path):
    path = _old_lock(tmp_path, version="0.5")
    edit.add_entry(path, "param", {"name": "p", "value": 1.0}, source="s", witness="Pat")
    assert path.read_text().endswith(END)


def _served(path: Path):
    client = TestClient(create_app("t"), base_url="http://127.0.0.1")
    args = {
        "contract": str(path), "kind": "param", "fields": {"name": "p", "value": 1.0}, "source": "s", "witness": "Pat",
        "expected_revision": edit.contract_revision(path),
    }
    return client.post("/v1/run", headers={"X-Lockwire-Token": "t"}, json={"command": "add", "args": args}).json()


def _mcp(path: Path):
    from lockwire.mcp_server import build_server

    async def run():
        from mcp.client import Client

        async with Client(build_server()) as client:
            args = {"contract": str(path), "name": "p", "value": 1.0, "source": "s", "witness": "Pat", "apply": True}
            dry = await client.call_tool("add_param", {**args, "apply": False})
            if dry.is_error:  # the preview already says why
                return dry
            return await client.call_tool("add_param", {**args, "expected_revision": dry.structured_content["revision"]})

    return asyncio.run(run())


def _door_declare(path):
    edit.apply_changes(path, [Change("model/joints/j/limits/effort", "3", "s", "Pat")])


def _door_add(path):
    edit.add_entry(path, "param", {"name": "p", "value": 1.0}, source="s", witness="Pat")


def _door_review(path):
    edit.apply_review(path, "model", "approved", witness="Pat")


def _door_batch(path):
    edit.apply_batch(path, [("add", lambda p: edit.add_entry(p, "param", {"name": "p", "value": 1.0}, source="s", witness="Pat"))])


@pytest.mark.parametrize("door", [_door_declare, _door_add, _door_review, _door_batch], ids=lambda d: d.__name__)
def test_legacy_move_every_library_door_refuses_and_writes_nothing(tmp_path, door):
    path = _old_lock(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match=r"older format \(0\.4\) and its model has a joint with an empty axis"):
        door(path)
    assert path.read_bytes() == before


def test_legacy_move_the_served_twin_and_the_mcp_tool_refuse_too(tmp_path):
    path = _old_lock(tmp_path)
    before = path.read_bytes()
    reply = _served(path)
    assert "older format (0.4) and its model has a joint with an empty axis (j)" in _words(reply["refusal"] or "")
    assert path.read_bytes() == before
    result = _mcp(path)
    assert result.is_error and "older format (0.4) and its model has a joint with an empty axis (j)" in _words(result.content[0].text)
    assert path.read_bytes() == before


def test_legacy_move_followers_do_not_change_a_finding_on_move_up(tmp_path, monkeypatch):
    """The pre-0.5.2 follower reading (`legacy_follower_hash`, `unrecorded_followers`) does not depend
    on the lock's version, so a write to such a lock moves it up and the check is unchanged."""
    import yaml

    model, out = tmp_path / "g.urdf", tmp_path / "lockwire.yaml"
    model.write_text((FIXTURES / "gripper_mimic.urdf").read_text())
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["start", str(model), "--out", str(out), "--no-check"])
    doc = yaml.safe_load(out.read_text())
    follower = next(j for j in doc["model"]["joints"] if j["name"] == "k")
    del follower["limits"], follower["mimic"]  # what 0.5.1 wrote
    doc["schema_version"] = "0.4"
    doc.pop("lockfile_end")
    out.write_text(yaml.safe_dump(doc, sort_keys=False))
    before = _check(out)
    assert any("follower joints kept their limits" in f[2] or f[0] == "model/structure_hash" for f in before[2]) or before[0] == 0
    edit.add_entry(out, "param", {"name": "p", "value": 1.0}, source="s", witness="Pat")
    assert out.read_text().endswith(END)
    after = _check(out)
    assert after == before


def test_legacy_move_the_end_line_is_the_only_text_change_when_it_is_allowed(tmp_path):
    path = _old_lock(tmp_path, axis=XYZ)
    before = path.read_text()
    edit.add_entry(path, "param", {"name": "p", "value": 1.0}, source="s", witness="Pat")
    changed = [x for x in path.read_text().splitlines() if x not in before.splitlines()]
    assert "schema_version: '0.8'" in changed and "lockfile_end: complete" in changed and re.search("name: p", " ".join(changed))


def _serve_upgrade(path: Path, out: Path, revision: str | None = None) -> dict:
    client = TestClient(create_app("t"), base_url="http://127.0.0.1")
    revision = revision or hashlib.sha256(path.read_bytes()).hexdigest()
    body = {"command": "upgrade", "args": {"contract": str(path), "out": str(out), "expected_revision": revision}}
    return client.post("/v1/run", headers={"X-Lockwire-Token": "t"}, json=body).json()


def test_served_upgrade_writes_a_0_8_copy_beside_and_leaves_the_original_bytes(tmp_path):
    path = _old_lock(tmp_path)
    original, out = path.read_bytes(), tmp_path / "lockwire.0.8.yaml"
    reply = _serve_upgrade(path, out)
    assert reply["refusal"] is None and reply["payload"]["written"] is True
    assert reply["payload"]["path"] == str(out.resolve())
    assert any("reads 1 0 0" in n for n in reply["payload"]["notes"])  # the engine's own what-changes line
    assert path.read_bytes() == original
    assert load_contract(out).schema_version == "0.8" and out.read_text().endswith(END)


def test_served_upgrade_refuses_a_stale_revision_an_existing_file_and_a_far_target(tmp_path):
    path = _old_lock(tmp_path)
    original = path.read_bytes()
    stale = _serve_upgrade(path, tmp_path / "a.yaml", "0" * 64)
    assert "changed since its revision was selected" in stale["refusal"] and not (tmp_path / "a.yaml").exists()
    taken = tmp_path / "taken.yaml"
    taken.write_text("mine")
    assert "already there" in _serve_upgrade(path, taken)["refusal"] and taken.read_text() == "mine"
    other = tmp_path / "sub"
    other.mkdir()
    assert "beside the lockfile" in _serve_upgrade(path, other / "x.yaml")["refusal"] and not (other / "x.yaml").exists()
    assert path.read_bytes() == original


def test_served_upgrade_a_lock_that_is_a_dangling_link_is_refused_as_not_found_and_writes_nothing(tmp_path):
    (tmp_path / "gone").mkdir()
    (tmp_path / "gone" / "lock.yaml").write_text("x")
    link = tmp_path / "lockwire.yaml"
    link.symlink_to(tmp_path / "gone" / "lock.yaml")
    (tmp_path / "gone" / "lock.yaml").unlink()
    reply = _serve_upgrade(link, tmp_path / "new.yaml", "a" * 64)
    assert "lockwire.yaml was not found" in reply["refusal"] and "beside" not in reply["refusal"]
    assert not (tmp_path / "new.yaml").exists()


def test_refusal_sentence_is_the_committed_fixture_the_app_reads(tmp_path):
    """The app recognises this exact sentence (app/src/renderer/RefusalNotice.test.tsx reads the same file).
    If the wording changes, this fails: regenerate the file, then the app test says whether the notice still matches."""
    path = _old_lock(tmp_path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(EditRefusal) as refused:
        edit.add_entry(path, "param", {"name": "p", "value": 1.0}, source="s", witness="Pat")
    fixture = (FIXTURES / "legacy_move_refusal.txt").read_text().strip()
    assert str(refused.value).replace(sha, "SHA") == fixture
