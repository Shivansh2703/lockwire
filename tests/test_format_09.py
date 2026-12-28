"""Lock format 0.9: a lock made now says 0.9; a real 0.8 lock keeps its verdict and its one
older-lock line; "recorded, none set" (a 0.9 lock's empty entries) stays a NO-GO when a limit is
added; `upgrade` takes 0.8 to 0.9 and invents nothing."""

import hashlib
import re
import shutil
from pathlib import Path

import yaml
from typer.testing import CliRunner

from lockwire.cli import app
from lockwire.schema import SCHEMA_VERSION

from conftest import FIXTURES

runner = CliRunner()
DIR = FIXTURES / "lock_generations"
OLD_LINE = r"are not in this lock, so they were not compared"
PLAIN = DIR / "arm.urdf"


def _lock(tmp_path, text):
    model = tmp_path / "plain.urdf"
    model.write_text(text)
    result = runner.invoke(app, ["start", str(model), "--out", str(tmp_path / "plain.yaml")])
    assert result.exit_code == 0, result.output
    return model, tmp_path / "plain.yaml"


def _plain_urdf():
    return PLAIN.read_text().replace(' acceleration="10"', "")


def test_a_lock_made_now_carries_0_9(tmp_path):
    _, lock = _lock(tmp_path, _plain_urdf())
    data = yaml.safe_load(lock.read_text())
    assert SCHEMA_VERSION == "0.9" and data["schema_version"] == "0.9"
    assert data["lockfile_end"] == "complete"


def test_a_real_0_8_lock_keeps_its_verdict_and_one_older_line(tmp_path):
    for name in ("arm.urdf", "u054.yaml", "arm.xml", "m054.yaml"):
        shutil.copy(DIR / name, tmp_path / name)
    for lock in ("u054", "m054"):
        assert yaml.safe_load((tmp_path / f"{lock}.yaml").read_text())["schema_version"] == "0.8"
        result = runner.invoke(app, ["check", str(tmp_path / f"{lock}.yaml")])
        assert result.exit_code == 0
        assert len(re.findall(OLD_LINE, result.output)) == 1


def test_a_limit_added_after_a_0_9_lock_is_still_a_no_go(tmp_path):
    model, lock = _lock(tmp_path, _plain_urdf())
    assert yaml.safe_load(lock.read_text())["model"]["joint_motion_limits"] == {}
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    model.write_text(PLAIN.read_text())  # the same file, now with acceleration="10"
    result = runner.invoke(app, ["check", str(lock)])
    assert result.exit_code == 1, result.output
    assert re.search(OLD_LINE, result.output) is None


def test_upgrade_takes_a_0_8_lock_to_0_9_and_the_verdict_stays(tmp_path):
    for name in ("arm.urdf", "u054.yaml"):
        shutil.copy(DIR / name, tmp_path / name)
    old = tmp_path / "u054.yaml"
    before = runner.invoke(app, ["check", str(old)])
    import hashlib

    sha = hashlib.sha256(old.read_bytes()).hexdigest()
    new = tmp_path / "u090.yaml"
    result = runner.invoke(app, ["upgrade", str(old), "--out", str(new), "--expected-revision", sha])
    assert result.exit_code == 0, result.output
    got, was = yaml.safe_load(new.read_text()), yaml.safe_load(old.read_text())
    assert got["schema_version"] == "0.9" and was["schema_version"] == "0.8"
    for key in ("joint_motion_limits", "joint_dynamics", "joint_springs", "actuators", "poses"):
        assert key not in was["model"] and key not in got["model"]  # nothing invented
    after = runner.invoke(app, ["check", str(new)])
    assert after.exit_code == before.exit_code == 0
    assert len(re.findall(OLD_LINE, after.output)) == len(re.findall(OLD_LINE, before.output)) == 1


# ---- the one notice a save prints when it moves a lock up (printed after the write, no prompt)

REFUSE = "Lockwire 0.5.4 and older will refuse this file; everyone who checks it needs 0.5.5 or later"
FROM_08 = "format moved to 0.9: " + REFUSE
FROM_07 = "format moved to 0.9: this file now ends with lockfile_end: complete. " + REFUSE


def _lock_at(tmp_path, version):
    _, lock = _lock(tmp_path, _plain_urdf())
    text = lock.read_text().replace("'0.9'", f"'{version}'", 1)
    if version == "0.7":
        text = text.removesuffix("lockfile_end: complete\n")
    lock.write_text(text)
    return lock


def _edit(lock):
    from lockwire.edit import add_entry

    return add_entry(lock, "param", {"name": "p", "value": 1.0}, source="s", witness="Pat")


def _notices(lines):
    return [ln for ln in lines if ln.startswith("format moved to ")]


def test_an_edit_on_a_0_8_lock_prints_the_refuse_notice_once(tmp_path):
    lock = _lock_at(tmp_path, "0.8")
    assert _notices(_edit(lock).lines) == [FROM_08]
    assert yaml.safe_load(lock.read_text())["schema_version"] == "0.9"


def test_an_edit_on_a_0_7_lock_says_the_end_line_was_added_then_the_same_second_half(tmp_path):
    assert _notices(_edit(_lock_at(tmp_path, "0.7")).lines) == [FROM_07]


def test_any_save_of_a_0_9_lock_prints_no_notice(tmp_path):
    assert _notices(_edit(_lock_at(tmp_path, "0.9")).lines) == []


def test_a_part_swap_on_a_0_8_lock_prints_the_notice_once_and_saves_0_9(tmp_path, monkeypatch):
    from lockwire.edit import _dump, _load_doc_guarded
    from lockwire.swap import apply_swap

    monkeypatch.setenv("HOME", str(tmp_path))  # no private parts file
    arm = Path(__file__).parents[1] / "src/lockwire/examples/arm/contract.yaml"
    _, doc, style = _load_doc_guarded(arm)
    text = _dump(doc, style).removesuffix("lockfile_end: complete\n")
    text = re.sub(r"^schema_version:.*$", 'schema_version: "0.8"', text, count=1, flags=re.M)
    lock = tmp_path / "lockwire.yaml"
    lock.write_text(text + "servo: feetech.sts3215\nlockfile_end: complete\n")
    _, result = apply_swap(lock, "wrist_flex", "feetech.sts3250")
    assert _notices(result.lines) == [FROM_08]
    assert yaml.safe_load(lock.read_text())["schema_version"] == "0.9"
    _, again = apply_swap(lock, "wrist_flex", "dynamixel.xm430-w350")
    assert _notices(again.lines) == []


def _start_over_a_0_8_lock(tmp_path, **kw):
    from lockwire.start_operation import start_contract

    model = tmp_path / "plain.urdf"
    model.write_text(_plain_urdf())
    start_contract(model)
    lock = tmp_path / "lockwire.yaml"
    lock.write_text(lock.read_text().replace("'0.9'", "'0.8'", 1))
    sha = hashlib.sha256(lock.read_bytes()).hexdigest()
    done = start_contract(model, overwrite=True, expected_revision=sha, **kw)
    assert yaml.safe_load(lock.read_text())["schema_version"] == "0.9"
    return _notices(done.get("note", "").splitlines())


def test_start_force_on_a_0_8_lock_prints_the_notice_once(tmp_path):
    assert _start_over_a_0_8_lock(tmp_path) == [FROM_08]


def test_start_force_fresh_on_a_0_8_lock_prints_the_notice_once(tmp_path):
    assert _start_over_a_0_8_lock(tmp_path, fresh=True) == [FROM_08]
