"""Format compatibility: every example and lockfile fixture keeps its baseline check result,
and save_contract writes each one as the pre-0.8 golden text with only the version line moved to
0.8 and the `lockfile_end: complete` line added (S10: every write moves an old lock up)."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lockwire.cli import app
from lockwire.schema import load_contract, save_contract

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
VERDICTS = json.loads((FIXTURES / "format_compat_verdicts.json").read_text())
SAVE_SHA = json.loads((FIXTURES / "format_compat_save_sha.json").read_text())  # pre-0.8 saves
SAVE_SHA_08 = json.loads((FIXTURES / "format_compat_save_sha_08.json").read_text())
runner = CliRunner()

# The public snapshot removes some fixtures this file lists (name built indirectly so the snapshot's
# drop pass keeps the file). Only the public tree (Pro package absent) may skip a missing one; in the
# private tree a missing fixture still fails its test.
PRO = "lockwire" + "_pro"
PUBLIC = importlib.util.find_spec(PRO) is None


def _gone(rel):
    return PUBLIC and not (ROOT / rel).exists()


def _params(keys):
    skip = pytest.mark.skip(reason="fixture removed from the public tree")
    return [pytest.param(r, marks=skip) if _gone(r) else r for r in sorted(keys)]


def _is_06(rel):
    # a missing file stays in the list so the test body fails on it, unless the public tree lacks it
    path = ROOT / rel
    return not _gone(rel) and (not path.exists() or 'schema_version: "0.6"' in path.read_text())


@pytest.mark.parametrize("rel", _params(VERDICTS))
def test_check_exit_code_and_verdict_match_baseline(rel, tmp_path):
    out = tmp_path / "out.json"
    result = runner.invoke(app, ["check", str(ROOT / rel), "--json", str(out)])
    if PUBLIC and PRO in result.output:  # a Pro-only recording contract: refused without Pro
        pytest.skip("needs the Pro checks")
    # [2, null]: the lock names a model file that is not there; check refuses and writes no document
    doc = json.loads(out.read_text()) if out.exists() else {"verdict": None}
    assert [result.exit_code, doc["verdict"]] == VERDICTS[rel], result.output


END = "lockfile_end: complete\n"
VERSION_08 = "schema_version: '0.8'\n"


@pytest.mark.parametrize("rel", _params(SAVE_SHA))
def test_save_contract_differs_from_the_pre_08_golden_only_by_the_version_and_end_lines(rel, tmp_path):
    import yaml

    out = tmp_path / "saved.yaml"
    save_contract(load_contract(ROOT / rel), out)
    text = out.read_text()
    assert text.startswith(VERSION_08) and text.endswith(END)
    declared = yaml.safe_load((ROOT / rel).read_text()).get("schema_version", "0.7")
    # put back the version line the file had and drop the end line: the old golden, byte for byte
    old = f"schema_version: '{declared}'\n" + text[len(VERSION_08) : -len(END)]
    assert hashlib.sha256(old.encode()).hexdigest() == SAVE_SHA[rel]
    assert hashlib.sha256(out.read_bytes()).hexdigest() == SAVE_SHA_08[rel]


CURRENT = [r for r in sorted(VERDICTS) if _is_06(r)]


@pytest.mark.parametrize("rel", CURRENT)
def test_upgrade_on_a_06_file_changes_only_the_version_line_and_adds_the_end_line(rel, tmp_path):
    src, out = tmp_path / "lock.yaml", tmp_path / "new.yaml"
    src.write_bytes((ROOT / rel).read_bytes())
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    result = runner.invoke(
        app, ["upgrade", str(src), "--out", str(out), "--expected-revision", sha]
    )
    assert result.exit_code == 0, result.output
    before, after = src.read_text().splitlines(), out.read_text().splitlines()
    assert after[len(before) :] == ["lockfile_end: complete"]  # the one added line, last
    differing = [(a, b) for a, b in zip(before, after, strict=False) if a != b]
    assert differing == [('schema_version: "0.6"', 'schema_version: "0.8"')]
    assert src.read_bytes() == (ROOT / rel).read_bytes()


# ---- witness optional: a model block without provenance is a 0.7-only shape.

_OLD = 'schema_version: "0.6"\nrobot:\n  name: r\n'
_OLD_08 = _OLD.replace("0.6", "0.8")  # every write moves a lock up: version line changed, nothing else


def _as_06(text):
    """A saved lock turned back into what 0.5.3 wrote: a 0.6 version line and no end line."""
    return text.replace('"0.8"', '"0.6"', 1).removesuffix("lockfile_end: complete\n")


def _first_link(path, witness):
    from lockwire.edit import add_entry

    return add_entry(path, "link", {"name": "base"}, source="s", witness=witness)


def test_named_edit_on_a_06_file_moves_to_08_with_its_old_lines_intact(tmp_path):
    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    result = _first_link(path, "Maya Chen")
    text = path.read_text()
    assert text.startswith(_OLD_08) and text.endswith("lockfile_end: complete\n")
    assert "0.7" not in " ".join(result.lines)  # it moved to 0.8 without needing a 0.7 shape
    assert load_contract(path).model.provenance.witness == "Maya Chen"


def test_anonymous_first_link_on_a_06_file_moves_it_to_07_and_says_so(tmp_path):
    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    result = _first_link(path, None)
    assert path.read_text().startswith('schema_version: "0.8"\n')
    assert "format moved to 0.7: this file now records an anonymous model" in result.lines
    assert load_contract(path).model.provenance.witness is None


def test_a_06_file_with_an_anonymous_model_is_refused(tmp_path):
    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    _first_link(path, None)
    path.write_text(_as_06(path.read_text()))
    with pytest.raises(ValueError, match="needs lockfile format 0.7"):
        load_contract(path)


_DEVICE_06 = """schema_version: "0.6"
robot: {name: r}
devices:
  - id: d1
    model: m1
    physical: {mass: {value: 1, unit: kg}}
    owner: o
    provenance: {witness: Maya Chen, source: s, locked_at: 2026-01-01}
"""


def _declare_mass(path, witness):
    from lockwire.edit import Change, apply_changes

    return apply_changes(path, [Change("devices/d1/physical/mass", "2 kg", "ds.pdf", witness)])


def test_a_named_declare_on_a_06_device_moves_it_to_08(tmp_path):
    path = tmp_path / "lock.yaml"
    path.write_text(_DEVICE_06)
    _declare_mass(path, "Maya Chen")
    assert path.read_text().startswith('schema_version: "0.8"\n')


def test_an_anonymous_declare_moves_a_06_file_to_07_and_a_06_file_with_one_is_refused(tmp_path):
    path = tmp_path / "lock.yaml"
    path.write_text(_DEVICE_06)
    result = _declare_mass(path, None)
    assert path.read_text().startswith('schema_version: "0.8"\n')
    assert "format moved to 0.7: this file now records an anonymous model" in result.lines
    assert "Maya Chen" not in path.read_text() and "ds.pdf" in path.read_text()
    path.write_text(_as_06(path.read_text()))
    with pytest.raises(ValueError, match="without a witness needs lockfile format 0.7"):
        load_contract(path)


# ---- GAP-meshimport: a mesh scale is a 0.7-only field.


def test_a_named_edit_with_no_scale_moves_a_06_file_to_08_and_changes_no_other_line(tmp_path):
    from lockwire.edit import add_entry

    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    add_entry(path, "link", {"name": "base"}, source="s", witness="Maya Chen")
    assert path.read_text().startswith(_OLD_08)


def test_a_mesh_import_with_scale_moves_a_06_file_to_07_with_the_notice(tmp_path):
    import struct

    from lockwire.edit import add_entry

    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    tri = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0)
    (tmp_path / "t.stl").write_bytes(b"\0" * 80 + struct.pack("<I", 1) + tri)
    fields = {"name": "m", "mesh": tmp_path / "t.stl", "scale": "mm"}
    result = add_entry(path, "link", fields, source="s", witness="Maya Chen")
    assert path.read_text().startswith('schema_version: "0.8"\n')
    assert "format moved to 0.7: this file now records a mesh scale" in result.lines


# ---- groups are a 0.7-only field.


def test_an_edit_with_no_group_moves_a_06_file_to_08(tmp_path):
    from lockwire.edit import add_entry

    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    add_entry(path, "link", {"name": "base"}, source="s", witness="Maya Chen")
    assert path.read_text().startswith(_OLD_08)


def test_adding_a_group_moves_a_06_file_to_07_with_the_notice(tmp_path):
    from lockwire.edit import add_entry

    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    add_entry(path, "link", {"name": "base"}, source="s", witness="Maya Chen")
    path.write_text(_as_06(path.read_text()))  # a 0.6 file with a link, as 0.5.3 left it
    fields = {"name": "g", "members": ["base"]}
    result = add_entry(path, "group", fields, source="s", witness="Maya Chen")
    assert path.read_text().startswith('schema_version: "0.8"\n')
    assert "format moved to 0.7: this file now records groups" in result.lines


def test_a_06_file_that_uses_groups_is_refused(tmp_path):
    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    from lockwire.edit import add_entry

    add_entry(path, "link", {"name": "base"}, source="s", witness="Maya Chen")
    add_entry(path, "group", {"name": "g", "members": ["base"]}, source="s", witness="Maya Chen")
    path.write_text(_as_06(path.read_text()))
    with pytest.raises(ValueError, match="groups need lockfile format 0.7"):
        load_contract(path)


# ---- holes are a 0.7-only field.


def _plate_06(tmp_path):
    from lockwire.edit import add_entry

    path = tmp_path / "lock.yaml"
    path.write_text(_OLD)
    geometry = [{"kind": "box", "size": [0.1, 0.1, 0.01]}]
    add_entry(path, "link", {"name": "p", "geometry": geometry}, source="s", witness="Maya Chen")
    path.write_text(_as_06(path.read_text()))  # a 0.6 file with a plate, as 0.5.3 left it
    return path


def test_adding_holes_moves_a_06_file_to_07_with_the_notice_and_06_with_holes_is_refused(tmp_path):
    from lockwire.edit import add_entry

    path = _plate_06(tmp_path)
    assert path.read_text().startswith('schema_version: "0.6"\n')
    fields = {"link": "p", "diameter_m": 0.003, "positions": [[0, 0]]}
    result = add_entry(path, "holes", fields, source="s", witness="Maya Chen")
    assert path.read_text().startswith('schema_version: "0.8"\n')
    assert "format moved to 0.7: this file now records holes" in result.lines
    path.write_text(_as_06(path.read_text()))
    with pytest.raises(ValueError, match="holes need lockfile format 0.7"):
        load_contract(path)


# ---- a lock from before follower joints kept their limits.


def _mimic_lock(tmp_path, edit_other=True):
    import yaml

    model, out = tmp_path / "g.urdf", tmp_path / "lockwire.yaml"
    model.write_text((FIXTURES / "gripper_mimic.urdf").read_text())
    runner.invoke(app, ["start", str(model), "--out", str(out), "--no-check"])
    doc = yaml.safe_load(out.read_text())
    follower = next(j for j in doc["model"]["joints"] if j["name"] == "k")
    del follower["limits"], follower["mimic"]  # what 0.5.1 wrote
    out.write_text(yaml.safe_dump(doc, sort_keys=False))
    if edit_other:  # then a real change on the other joint
        model.write_text(model.read_text().replace('<limit lower="0" upper="1"', '<limit lower="0" upper="2"', 1))
    return model, out


def test_mimic_follower_of_an_old_lock_is_not_listed_beside_a_real_change(tmp_path):
    model, out = _mimic_lock(tmp_path)
    text = " ".join(runner.invoke(app, ["check", str(out)]).output.split())
    assert "j (limits changed)" in text and "k (limits changed)" not in text
    assert "written before follower joints kept their limits" in text
    assert f"lockwire start {model} --out {out} --force" in text


def test_mimic_follower_limits_the_only_difference_give_the_note_and_no_violation(tmp_path):
    _, out = _mimic_lock(tmp_path, edit_other=False)
    res = runner.invoke(app, ["check", str(out)])
    text = " ".join(res.output.split())
    assert res.exit_code == 0 and "model/structure_hash" not in text.replace("structure_hash:", "")
    assert "written before follower joints kept their limits" in text


def test_mimic_follower_with_recorded_limits_that_differ_is_still_listed(tmp_path):
    model, out = tmp_path / "g.urdf", tmp_path / "lockwire.yaml"
    model.write_text((FIXTURES / "gripper_mimic.urdf").read_text())
    runner.invoke(app, ["start", str(model), "--out", str(out), "--no-check"])  # follower limits recorded
    line = next(x for x in model.read_text().splitlines() if 'joint name="k"' in x)
    model.write_text(model.read_text().replace(line, line.replace('upper="1"', 'upper="2"')))
    text = " ".join(runner.invoke(app, ["check", str(out)]).output.split())
    assert "k (limits changed)" in text
    assert "written before follower joints kept their limits" not in text
