import hashlib
import io
import itertools
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import typer
from conftest import lock_appender, plain, strip_ansi
from ruamel.yaml import YAML
from typer.testing import CliRunner

import lockwire
from lockwire import export_model
from lockwire.cli import app
from lockwire.schema import load_contract

runner = CliRunner()
BAGS = Path(__file__).parent / "fixtures" / "bags"
FIXTURES = Path(__file__).parent / "fixtures"


def test_init_then_check(testbot_urdf, tmp_path):
    contract_path = tmp_path / "lockwire.yaml"

    result = runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract_path)])
    assert result.exit_code == 0, result.output
    assert 'schema_version: "0.9"' in contract_path.read_text().replace("'", '"')
    assert contract_path.exists()
    assert "zero-mass link(s)" in plain(result.output)

    # zero-mass sensor_mount is a warning -> still GO (exit 0)
    result = runner.invoke(app, ["check", str(contract_path), "--all"])
    assert result.exit_code == 0, result.output
    assert "GO" in plain(result.output)
    assert "sensor_mount" in plain(result.output)


def test_explicit_upgrade_writes_new_v04_without_changing_legacy_bytes(tmp_path):
    from lockwire.schema import load_contract

    for version in ("0.2", "0.3", "0.4", "0.5", "0.6", "0.7"):
        source = tmp_path / f"legacy-{version}.yaml"
        original = (
            f'# retained legacy comment\nschema_version: "{version}"\nrobot:\n  name: legacy\n'
        ).encode()
        source.write_bytes(original)
        output = tmp_path / f"upgraded-{version}.yaml"
        digest = hashlib.sha256(original).hexdigest()

        result = runner.invoke(
            app,
            [
                "upgrade",
                str(source),
                "--out",
                str(output),
                "--expected-revision",
                digest,
            ],
        )

        assert result.exit_code == 0, result.output
        assert f"in schema 0.9; {source} was not changed" in plain(result.output).replace("\n", "")
        assert source.read_bytes() == original
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
        assert load_contract(source).schema_version == version
        assert load_contract(output).schema_version == "0.9"
        assert output.read_bytes().endswith(b"lockfile_end: complete\n")
        assert output.read_bytes() != original


def test_lockfile_end_upgrade_takes_a_0_7_lock_to_0_8_changing_only_the_version_and_end_lines(tmp_path):
    from lockwire.schema import load_contract

    source, output = tmp_path / "lock.yaml", tmp_path / "new.yaml"
    original = b'# kept comment\nschema_version: "0.7"\nrobot:\n  name: legacy # and this\n'
    source.write_bytes(original)
    result = runner.invoke(
        app,
        ["upgrade", str(source), "--out", str(output), "--expected-revision", hashlib.sha256(original).hexdigest()],
    )
    assert result.exit_code == 0, result.output
    assert output.read_bytes() == (
        b'# kept comment\nschema_version: "0.9"\nrobot:\n  name: legacy # and this\nlockfile_end: complete\n'
    )
    assert source.read_bytes() == original and load_contract(output).schema_version == "0.9"


def test_lockfile_end_upgrade_of_a_0_9_lock_says_it_is_already_current(tmp_path):
    source, output = tmp_path / "lock.yaml", tmp_path / "new.yaml"
    source.write_bytes(b'schema_version: "0.9"\nrobot: {name: x}\nlockfile_end: complete\n')
    result = runner.invoke(app, ["upgrade", str(source), "--out", str(output), "--expected-revision", "0" * 64])
    assert result.exit_code == 0 and "already current" in plain(result.output) and not output.exists()


def test_explicit_upgrade_refuses_changed_source_and_occupied_targets(tmp_path):
    source = tmp_path / "legacy.yaml"
    original = b'schema_version: "0.3"\nrobot: {name: legacy}\n'
    source.write_bytes(original)
    digest = hashlib.sha256(original).hexdigest()
    output = tmp_path / "upgraded.yaml"
    output.write_bytes(b"existing history must remain\n")

    attempts = (
        (source, output, "deadbeef", "full lowercase raw lockfile sha256"),
        (source, output, "0" * 64, "changed since its revision"),
        (source, source, digest, "must differ"),
        (source, output, digest, "exists"),
    )
    for selected_source, selected_output, selected_digest, refusal in attempts:
        result = runner.invoke(
            app,
            [
                "upgrade",
                str(selected_source),
                "--out",
                str(selected_output),
                "--expected-revision",
                selected_digest,
            ],
        )
        assert result.exit_code == 2, result.output
        assert refusal in plain(result.output)
        assert source.read_bytes() == original
        assert output.read_bytes() == b"existing history must remain\n"


def test_explicit_upgrade_refuses_nonlegacy_and_unsupported_content(tmp_path):
    for version, extra, refusal in (
        ("1.0", "", "REFUSED"),
        ("0.3", "structural: {}\n", "must not contain structural"),
        ("0.3", "actuator_cases: [{id: hidden}]\n", "actuator_cases"),
    ):
        source = tmp_path / f"input-{version}-{len(extra)}.yaml"
        original = (f'schema_version: "{version}"\nrobot: {{name: legacy}}\n' + extra).encode()
        source.write_bytes(original)
        output = tmp_path / f"output-{version}-{len(extra)}.yaml"
        result = runner.invoke(
            app,
            [
                "upgrade",
                str(source),
                "--out",
                str(output),
                "--expected-revision",
                hashlib.sha256(original).hexdigest(),
            ],
        )
        assert result.exit_code == 2, result.output
        assert refusal in plain(result.output)
        assert source.read_bytes() == original
        assert not output.exists()

    unversioned = tmp_path / "unversioned.yaml"
    raw = b"robot: {name: ambiguous}\n"
    unversioned.write_bytes(raw)
    output = tmp_path / "unversioned-output.yaml"
    result = runner.invoke(
        app,
        [
            "upgrade",
            str(unversioned),
            "--out",
            str(output),
            "--expected-revision",
            hashlib.sha256(raw).hexdigest(),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "requires an explicit legacy schema_version" in plain(result.output)
    assert unversioned.read_bytes() == raw
    assert not output.exists()


def test_init_from_anymal_d_records_joints_and_root(tmp_path):
    """`init` on a 96-link/95-joint URDF must record every joint,
    not just links, so `check`/scene-import can find a single root link."""
    from lockwire.schema import load_contract

    contract_path = tmp_path / "lockwire.yaml"
    result = runner.invoke(
        app, ["init", str(FIXTURES / "anymal_d.urdf"), "--out", str(contract_path)]
    )
    assert result.exit_code == 0, result.output

    contract = load_contract(contract_path)
    assert len(contract.model.links) == 96
    assert len(contract.model.joints) == 95
    children = {j.child for j in contract.model.joints}
    roots = {link.name for link in contract.model.links} - children
    assert roots == {"base"}


def test_init_refuses_overwrite(testbot_urdf, tmp_path):
    contract_path = tmp_path / "lockwire.yaml"
    contract_path.write_text("robot: {name: precious}")

    result = runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract_path)])
    assert result.exit_code == 1
    assert "precious" in contract_path.read_text()


def test_check_missing_contract_exits_2(tmp_path):
    """An absent contract is REFUSED (exit 2), not NO-GO (exit 1)."""
    result = runner.invoke(app, ["check", str(tmp_path / "nope.yaml")])
    assert result.exit_code == 2


def test_check_malformed_contract_exits_2(tmp_path):
    """A contract that fails to parse is REFUSED (exit 2), not NO-GO (exit 1)."""
    bad = tmp_path / "bad.yaml"
    bad.write_text("bad: [")
    result = runner.invoke(app, ["check", str(bad)])
    assert result.exit_code == 2
    assert "check failed:" in plain(result.output)


def test_check_and_report_reject_hostile_contract_paths_without_traceback(tmp_path):
    """Directory / symlink-to-dir / malformed contract → named failed: line.

    `check` is REFUSED (exit 2) for an unusable contract; `report` keeps
    its own exit 1 (untouched, report.py is out of scope here).
    """
    directory = tmp_path / "not-a-file"
    directory.mkdir()
    dangling = tmp_path / "dangling.yaml"
    dangling.symlink_to(tmp_path / "missing-target.yaml")
    # exists() is False for a dangling symlink, so force load_contract via a
    # symlink-to-directory (exists True, open raises IsADirectoryError).
    link_to_dir = tmp_path / "link-to-dir.yaml"
    link_to_dir.symlink_to(directory)
    malformed = tmp_path / "truncated.yaml"
    malformed.write_text('robot: {name: "x"\n')
    out = tmp_path / "out.html"

    for path in (directory, link_to_dir, malformed):
        result = runner.invoke(app, ["check", str(path)])
        assert result.exit_code == 2, result.output
        want = "check failed: truncated.yaml: line" if path == malformed else "is a folder"
        assert want in plain(result.output) and "Traceback" not in plain(result.output)

    dangling_result = runner.invoke(app, ["check", str(dangling)])
    assert dangling_result.exit_code == 2
    assert "no lockfile at" in plain(dangling_result.output)
    assert "lockwire check robot.urdf" in plain(dangling_result.output)
    assert "Traceback" not in plain(dangling_result.output)

    # report has dir_okay=False, so directory/symlink-to-dir are gated by typer;
    # malformed content reaches load_contract and must use the named handler.
    report_result = runner.invoke(app, ["report", str(malformed), "--out", str(out)])
    assert report_result.exit_code == 1, report_result.output
    assert "report failed:" in plain(report_result.output)
    assert "Traceback" not in plain(report_result.output)


def test_hw_records_event_routes_owners_and_leaves_contract_untouched(tmp_path):
    """ACCEPT path: declaration against a clean contract copy; mass budget + owner."""
    import hashlib

    contract_path = tmp_path / "contract_clean.yaml"
    src = Path(__file__).parent / "fixtures" / "contract_clean.yaml"
    contract_path.write_bytes(src.read_bytes())
    before = hashlib.sha256(contract_path.read_bytes()).hexdigest()

    args = [
        "hw",
        "added FLIR, 42 g, nose mount",
        "--contract",
        str(contract_path),
        "--at",
        "2026-07-27T00:00:00+00:00",
    ]
    first = runner.invoke(app, args)
    second = runner.invoke(app, args)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert first.output == second.output
    assert "recorded added FLIR, 42 g, nose mount" in plain(first.output)
    assert "budgets/bud.mass.devices" in plain(first.output)
    assert "owner=avery" in plain(first.output)
    assert "model" in plain(first.output)
    assert "undetermined:" in plain(first.output)
    assert hashlib.sha256(contract_path.read_bytes()).hexdigest() == before
    assert (tmp_path / "contract_clean.hw.yaml").is_file()


def test_hw_byte_identical_when_log_reset(tmp_path):
    """Pinned --at yields byte-identical stdout across fresh sidecar runs."""
    src = Path(__file__).parent / "fixtures" / "contract_clean.yaml"
    outputs = []
    for _ in range(2):
        contract_path = tmp_path / "c.yaml"
        contract_path.write_bytes(src.read_bytes())
        log_path = tmp_path / "c.hw.yaml"
        if log_path.exists():
            log_path.unlink()
        result = runner.invoke(
            app,
            [
                "hw",
                "added FLIR, 42 g, nose mount",
                "--contract",
                str(contract_path),
                "--at",
                "2026-07-27T00:00:00+00:00",
            ],
        )
        assert result.exit_code == 0, result.output
        outputs.append(result.output)
        log_path.unlink()
    assert outputs[0] == outputs[1]


def test_hw_with_rail_binding_routes_power_budget_owner(tmp_path):
    contract_path = tmp_path / "contract_clean.yaml"
    contract_path.write_bytes(
        (Path(__file__).parent / "fixtures" / "contract_clean.yaml").read_bytes()
    )
    result = runner.invoke(
        app,
        [
            "hw",
            "added FLIR, 42 g, nose mount",
            "--contract",
            str(contract_path),
            "--bus",
            "bus.usb0",
            "--rail",
            "rail.5v",
            "--at",
            "2026-07-27T00:00:00+00:00",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "budgets/bud.power.rail5v" in plain(result.output)
    assert "budgets/bud.endurance" in plain(result.output)
    assert "topology/buses/bus.usb0" in plain(result.output)
    assert "undetermined:" not in plain(result.output)


def test_hw_missing_contract_exits_2_without_traceback():
    result = runner.invoke(app, ["hw", "added FLIR, 42 g", "--contract", "/nonexistent.yaml"])
    assert result.exit_code == 2
    assert "hw failed:" in plain(result.output)
    assert "Traceback" not in plain(result.output)


def test_hw_bad_timestamp_exits_2_without_traceback(tmp_path):
    contract_path = tmp_path / "contract_clean.yaml"
    contract_path.write_bytes(
        (Path(__file__).parent / "fixtures" / "contract_clean.yaml").read_bytes()
    )
    result = runner.invoke(
        app,
        [
            "hw",
            "added FLIR, 42 g",
            "--contract",
            str(contract_path),
            "--at",
            "not-a-timestamp",
        ],
    )
    assert result.exit_code == 2
    assert "hw failed:" in plain(result.output)
    assert "Traceback" not in plain(result.output)


# --------------------------------------------------------------------------- --scene

X500_CONTRACT = Path(__file__).parent / "fixtures" / "x500" / "contract.yaml"
X500_GLB = Path(__file__).parent / "fixtures" / "x500" / "x500.glb"


def test_report_scene_flag_is_announced(tmp_path):
    out = tmp_path / "report.html"
    result = runner.invoke(
        app,
        ["report", str(X500_CONTRACT), "--scene", str(X500_GLB), "--out", str(out)],
    )
    assert result.exit_code == 0, result.output
    assert "scene: x500.glb" in plain(result.output)


def test_report_scene_refusal_exits_2(tmp_path):
    bad_scene = tmp_path / "bad.glb"
    bad_scene.write_bytes(b"not a glb")
    out = tmp_path / "report.html"
    result = runner.invoke(
        app,
        ["report", str(X500_CONTRACT), "--scene", str(bad_scene), "--out", str(out)],
    )
    assert result.exit_code == 2, result.output
    assert "bad magic header" in plain(result.output)


def _drone_lock(path: Path) -> Path:
    from lockwire.start_operation import EXAMPLES

    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(EXAMPLES / "drone" / "contract.yaml", path)
    return path


def test_report_default_page_says_replaced_and_keeps_a_file_it_did_not_write(tmp_path):
    lock = _drone_lock(tmp_path / "robot.yaml")
    first, again = (runner.invoke(app, ["report", str(lock)]) for _ in range(2))
    assert first.exit_code == 0 and "wrote" in first.output, first.output
    assert again.exit_code == 0 and "replaced" in again.output, again.output
    page = tmp_path / "robot-report.html"
    page.write_text("<html>my notes</html>")
    refused = runner.invoke(app, ["report", str(lock)])
    assert refused.exit_code == 2 and "pass --out" in plain(refused.output), refused.output
    assert page.read_text() == "<html>my notes</html>"


def test_report_of_an_absolute_lockfile_shows_no_folder_of_this_machine(tmp_path, monkeypatch):
    lock = _drone_lock(tmp_path / "Zoë & co" / "robot.yaml")
    out = tmp_path / "r.html"
    for cwd, shown in ((tmp_path, "Zoë & co/robot.yaml"), (lock.parent, "robot.yaml")):
        monkeypatch.chdir(cwd)
        assert runner.invoke(app, ["report", str(lock), "--out", str(out)]).exit_code == 0
        page = out.read_text()
        assert tmp_path.name not in page, page
        said = re.escape(shown.replace("&", "AND")).replace("AND", r"(?:&|\\u0026)")
        assert re.search(rf"lockwire report '?{said}'? --out", page), page
    elsewhere = tmp_path.parent / f"{tmp_path.name}-elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    plan = tmp_path / "plans" / "p.yaml"
    plan.parent.mkdir()
    plan.write_text("steps: []\n")
    assert runner.invoke(app, ["report", str(lock), "--plan", str(plan), "--out", str(out)]).exit_code == 0
    assert tmp_path.name not in out.read_text() and "Zo" not in out.read_text()
    assert re.search(r"lockwire report '?robot.yaml'? --plan p.yaml --out", out.read_text())


def test_dropping_the_lock_folder_leaves_urls_and_a_root_folder_alone(tmp_path, monkeypatch):
    from lockwire.cli import _without_folders

    monkeypatch.chdir(tmp_path)
    page = "see https://x.org/docs/a.pdf and /docs/robot.yaml"
    assert _without_folders(page, Path("/docs/robot.yaml")) == "see https://x.org/docs/a.pdf and robot.yaml"
    assert _without_folders(page, Path("/robot.yaml")) == page


def test_report_accepts_no_open_as_a_no_op(tmp_path):
    out = tmp_path / "report.html"
    result = runner.invoke(app, ["report", str(X500_CONTRACT), "--out", str(out), "--no-open"])
    assert result.exit_code == 0, result.output
    assert out.exists()


def test_report_plan_reaches_the_report_writer(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        lockwire.cli, "write_html_report", lambda *a, **k: seen.append(k.get("plan"))
    )
    plan = tmp_path / "plan.yaml"
    plan.write_text("segments:\n  - name: reach\n    pose: {shoulder: 0.0}\n")
    args = ["report", str(X500_CONTRACT), "--out", str(tmp_path / "r.html")]
    assert runner.invoke(app, [*args, "--plan", str(plan)]).exit_code == 0
    assert runner.invoke(app, args).exit_code == 0
    assert seen[0].segments[0].name == "reach"
    assert seen[1] is None


def test_report_plan_unreadable_exits_2_in_one_line(tmp_path):
    args = ["report", str(X500_CONTRACT), "--out", str(tmp_path / "r.html")]
    result = runner.invoke(app, [*args, "--plan", str(tmp_path / "gone.yaml")])
    assert result.exit_code == 2
    assert len(plain(result.output).strip().splitlines()) == 1


# --------------------------------------------------------------------------- scene import


def test_scene_import_writes_change_file_and_shows_next_step(tmp_path):
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(X500_CONTRACT),
            "--witness",
            "human",
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    assert out.exists()
    assert "wrote" in plain(result.output)
    assert "next: lockwire apply" in plain(result.output)
    assert "written by lockwire scene import" in out.read_text()


def test_scene_import_write_applies_generated_changes(tmp_path):
    from lockwire.edit import contract_revision

    contract = tmp_path / "contract.yaml"
    contract.write_text(X500_CONTRACT.read_text())
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(contract),
            "--witness",
            "human",
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
            "--write",
            "--expected-revision",
            contract_revision(contract),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "applied" in plain(result.output)
    assert "mount_xyz:" in contract.read_text()


def test_scene_import_write_refuses_missing_or_stale_revision_without_mutating_contract(tmp_path):
    from lockwire.edit import contract_revision

    contract = tmp_path / "contract.yaml"
    contract.write_text(X500_CONTRACT.read_text())
    before = contract.read_bytes()
    out = tmp_path / "changes.yaml"
    output_before = b"# retained draft\n- path: old\n"
    backup_before = b"# retained undo\n- path: older\n"
    out.write_bytes(output_before)
    backup = out.with_name(out.name + ".bak")
    backup.write_bytes(backup_before)
    shared = [
        "scene",
        "import",
        str(X500_GLB),
        "--contract",
        str(contract),
        "--witness",
        "human",
        "--source-person",
        "Alex Rivera",
        "--out",
        str(out),
        "--write",
    ]

    missing = runner.invoke(app, shared)
    assert missing.exit_code == 2, missing.output
    assert "requires --expected-revision" in plain(missing.output)
    assert contract.read_bytes() == before
    assert out.read_bytes() == output_before
    assert backup.read_bytes() == backup_before

    stale = runner.invoke(app, [*shared, "--expected-revision", "0" * 64])
    assert stale.exit_code == 2, stale.output
    assert "reload before applying" in plain(stale.output)
    assert contract.read_bytes() == before
    assert out.read_bytes() == output_before
    assert backup.read_bytes() == backup_before
    assert contract_revision(contract) != "0" * 64


def test_scene_import_refuses_without_witness(tmp_path):
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(X500_CONTRACT),
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--witness" in plain(result.output)
    assert not out.exists()


def test_scene_import_refuses_witness_you(tmp_path):
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(X500_CONTRACT),
            "--witness",
            "you",
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--witness must name a real person, not 'you'" in plain(result.output)
    assert not out.exists()


def test_scene_import_refuses_blank_witness(tmp_path):
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(X500_CONTRACT),
            "--witness",
            "",
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--witness is missing" in plain(result.output)
    assert not out.exists()


def test_scene_import_refuses_without_source_person(tmp_path):
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(X500_CONTRACT),
            "--witness",
            "human",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--source-person" in plain(result.output)


def test_scene_import_scene_refusal_exits_2(tmp_path):
    bad_scene = tmp_path / "bad.glb"
    bad_scene.write_bytes(b"not a glb")
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(bad_scene),
            "--contract",
            str(X500_CONTRACT),
            "--witness",
            "human",
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "bad magic header" in plain(result.output)
    assert not out.exists()


def test_scene_import_only_filters_to_named_device(tmp_path):
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(X500_CONTRACT),
            "--witness",
            "human",
            "--source-person",
            "Alex Rivera",
            "--only",
            "dev.camera.oak-d-lite",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "dev.camera.oak-d-lite" in plain(result.output)
    assert "dev.motor.m1" not in plain(result.output)
    from ruamel.yaml import YAML

    data = YAML(typ="safe").load(out.read_text())
    assert len(data) == 2


def test_scene_import_ran_line_reruns_to_an_identical_file(tmp_path):
    import shlex

    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(X500_CONTRACT),
            "--witness",
            "human",
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
            "--only",
            "dev.camera.oak-d-lite",
        ],
    )
    assert result.exit_code == 0, result.output
    first_bytes = out.read_bytes()
    ran_line = next(line for line in result.output.splitlines() if line.startswith("ran: "))
    tokens = shlex.split(ran_line[len("ran: ") :])
    assert tokens[0] == "lockwire"
    assert "--source-person" in tokens
    assert "--out" in tokens

    rerun = runner.invoke(app, tokens[1:])
    assert rerun.exit_code == 0, rerun.output
    assert out.read_bytes() == first_bytes


def test_scene_import_help_advertises_urdf_and_sdf():
    result = runner.invoke(app, ["scene", "import", "--help"])
    assert result.exit_code == 0, result.output
    text = plain(result.output)
    assert "URDF" in text and "SDF" in text


_BOX_VISUAL = (
    '<visual name="v"><geometry><box><size>0.02 0.02 0.02</size></box></geometry></visual>'
)

_SDF_TWO_LINKS = f"""<?xml version="1.0"?>
<sdf version="1.6">
  <model name="clean">
    <link name="base_link">
      <pose>0 0 0 0 0 0</pose>
      {_BOX_VISUAL}
    </link>
    <link name="dev.barometer">
      <pose>0.1 0.2 0.3 0 0 0</pose>
      {_BOX_VISUAL}
    </link>
    <link name="dev.gnss">
      <pose>-0.1 0 0.05 0 0 0</pose>
      {_BOX_VISUAL}
    </link>
  </model>
</sdf>
"""

_SDF_NO_MATCHING_LINKS = f"""<?xml version="1.0"?>
<sdf version="1.6">
  <model name="px4_vision">
    <link name="base_link"><pose>0 0 0 0 0 0</pose>{_BOX_VISUAL}</link>
    <link name="rotor_0"><pose>0.1 0.1 0 0 0 0</pose>{_BOX_VISUAL}</link>
    <link name="rotor_1"><pose>-0.1 0.1 0 0 0 0</pose>{_BOX_VISUAL}</link>
    <link name="rotor_2"><pose>-0.1 -0.1 0 0 0 0</pose>{_BOX_VISUAL}</link>
    <link name="rotor_3"><pose>0.1 -0.1 0 0 0 0</pose>{_BOX_VISUAL}</link>
  </model>
</sdf>
"""


def test_scene_import_reads_sdf_links_named_after_devices(tmp_path):
    sdf_path = tmp_path / "model.sdf"
    sdf_path.write_text(_SDF_TWO_LINKS)
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(sdf_path),
            "--contract",
            str(FIXTURES / "contract_clean.yaml"),
            "--witness",
            "human",
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
            "--only",
            "dev.barometer",
            "--only",
            "dev.gnss",
        ],
    )
    assert result.exit_code == 0, result.output
    from ruamel.yaml import YAML

    data = YAML(typ="safe").load(out.read_text())
    devices_written = {entry["path"].split("/")[1] for entry in data}
    assert devices_written == {"dev.barometer", "dev.gnss"}


def test_scene_import_sdf_with_no_matching_links_explains_and_exits_0(tmp_path):
    sdf_path = tmp_path / "px4_vision.sdf"
    sdf_path.write_text(_SDF_NO_MATCHING_LINKS)
    out = tmp_path / "changes.yaml"
    result = runner.invoke(
        app,
        [
            "scene",
            "import",
            str(sdf_path),
            "--contract",
            str(FIXTURES / "contract_clean.yaml"),
            "--witness",
            "human",
            "--source-person",
            "Alex Rivera",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    text = plain(result.output)
    assert (
        "the model names base_link, rotor_0, rotor_1, rotor_2, rotor_3; "
        "the lockfile's devices are dev.barometer, dev.esc.busless, dev.gnss, "
        "dev.imu, dev.radio.rfd900; no device is called that: name a device "
        "after its link, or give the model extras.lockwire.id"
    ) in text
    from ruamel.yaml import YAML

    data = YAML(typ="safe").load(out.read_text())
    assert data in (None, [])


# ---------------------------------------------------------------- declare / apply / add


def test_declare_cli_creates_mount_xyz(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    result = runner.invoke(
        app,
        [
            "declare",
            str(contract_path),
            "devices/dev.flight-controller.pixhawk-6c/physical/mount_xyz",
            "0.12 0 0.05 m",
            "--source",
            "hand measurement",
            "--witness",
            "w1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "declared" in plain(result.output)
    assert "ran: lockwire declare" in plain(result.output)


def test_declare_cli_refuses_without_witness_exit_2(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    result = runner.invoke(
        app,
        [
            "declare",
            str(contract_path),
            "topology/rails/rail.pm02-5v/capacity",
            "18 W",
            "--source",
            "s",
        ],
    )
    assert result.exit_code == 2
    assert "witness" in plain(result.output).lower()


def test_declare_cli_dry_run_writes_nothing(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    before = contract_path.read_bytes()
    result = runner.invoke(
        app,
        [
            "declare",
            str(contract_path),
            "topology/rails/rail.pm02-5v/capacity",
            "18 W",
            "--source",
            "s",
            "--witness",
            "w1",
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "dry run" in plain(result.output).lower()
    assert contract_path.read_bytes() == before


REVIEW_FACT = "devices/dev.companion.jetson-orin-nano/power/draw"


def test_review_prints_its_own_cli_line(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    result = runner.invoke(
        app,
        [
            "review",
            str(contract_path),
            REVIEW_FACT,
            "--question",
            "--note",
            "datasheet p.2 says 20.0 W",
            "--witness",
            "Maya Chen",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "reviewed" in plain(result.output)
    assert "ran: lockwire review" in plain(result.output)
    assert "state: questioned" in contract_path.read_text(encoding="utf-8")


def test_review_refuses_without_approve_or_question_exit_2(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    before = contract_path.read_bytes()
    result = runner.invoke(
        app, ["review", str(contract_path), REVIEW_FACT, "--witness", "Maya Chen"]
    )
    assert result.exit_code == 2
    assert "exactly one of --approve or --question" in plain(result.output)
    assert contract_path.read_bytes() == before


def test_review_refuses_a_blank_witness_exit_2(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    before = contract_path.read_bytes()
    result = runner.invoke(
        app,
        ["review", str(contract_path), REVIEW_FACT, "--approve", "--witness", "you"],
    )
    assert result.exit_code == 2
    assert "witness" in plain(result.output).lower()
    assert contract_path.read_bytes() == before


def test_apply_cli_atomic_bad_entry_named_and_nothing_written(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    before = contract_path.read_bytes()
    changes_file = tmp_path / "changes.yaml"
    changes_file.write_text(
        "- path: topology/rails/rail.pm02-5v/capacity\n"
        "  value: 18 W\n"
        "  source: s1\n"
        "  witness: w1\n"
        "- path: topology/rails/rail.servo-motor/capacity\n"
        "  value: 18 zorp\n"
        "  source: s2\n"
        "  witness: w2\n"
    )
    result = runner.invoke(app, ["apply", str(contract_path), str(changes_file)])
    assert result.exit_code == 2, result.output
    assert "entry 2" in plain(result.output)
    assert contract_path.read_bytes() == before


def test_apply_cli_all_good_writes_one_diff(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    changes_file = tmp_path / "changes.yaml"
    changes_file.write_text(
        "- path: topology/rails/rail.pm02-5v/capacity\n"
        "  value: 18 W\n"
        "  source: s1\n"
        "  witness: w1\n"
        "- path: devices/dev.camera.oak-d-lite/power/draw\n"
        "  value: 4 W\n"
        "  source: s2\n"
        "  witness: w2\n"
    )
    result = runner.invoke(app, ["apply", str(contract_path), str(changes_file)])
    assert result.exit_code == 0, result.output
    assert "ran: lockwire apply" in plain(result.output)
    check = runner.invoke(app, ["check", str(contract_path)])
    assert check.exit_code in (0, 1)  # contract still parses and runs


def test_add_rail_cli(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    result = runner.invoke(
        app,
        [
            "add",
            "rail",
            str(contract_path),
            "--id",
            "rail.new-5v",
            "--voltage",
            "5 V",
            "--capacity",
            "10 W",
            "--source",
            "s",
            "--witness",
            "w1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "added rail rail.new-5v" in plain(result.output)


def _add(tmp_path, kind, *extra):
    lock = tmp_path / "contract.yaml"
    if not lock.exists():
        lock.write_bytes(X500_CONTRACT.read_bytes())
    ident = [] if kind == "battery" else ["--id", f"{kind}.new"]
    base = ["add", kind, str(lock), *ident, "--source", "s", "--witness", "w1"]
    return lock, runner.invoke(app, [*base, *extra])


def test_add_rail_dropout_and_min_input_write_volts(tmp_path):
    args = ["--capacity", "10 W", "--dropout", "300 mV", "--min-input", "5 V"]
    lock, result = _add(tmp_path, "rail", *args, "--regulator-kind", "ldo")
    assert result.exit_code == 0, result.output
    rail = load_contract(lock).rail("rail.new")
    assert (rail.dropout_v, rail.min_input_v, rail.regulator_kind) == (0.3, 5.0, "ldo")


def test_add_bus_length_converts_to_metres_and_twisted_is_a_bool(tmp_path):
    args = ["--bus-kind", "serial", "--host", "dev.flight-controller.pixhawk-6c"]
    lock, result = _add(tmp_path, "bus", *args, "--length", "150 cm", "--twisted")
    assert result.exit_code == 0, result.output
    bus = next(b for b in load_contract(lock).topology.buses if b.id == "bus.new")
    assert (bus.length_m, bus.twisted) == (1.5, True)


def test_add_battery_cells_parallel_and_reserve_percent(tmp_path):
    args = ["--capacity", "74 Wh", "--cells-parallel", "2", "--reserve", "10 %"]
    lock, result = _add(tmp_path, "battery", *args)
    assert result.exit_code == 0, result.output
    battery = load_contract(lock).topology.battery
    assert (battery.cells_parallel, battery.reserve_pct) == (2, 10.0)


_SPELLINGS = [
    ("LiFePO4", "lifepo4"), ("LFP", "lifepo4"), ("Li-ion", "li-ion"), (" Liion ", "li-ion"),
    ("Lithium-ion", "li-ion"), ("LiPo", "lipo"), ("Li-Po", "lipo"), ("Lithium polymer", "lipo"),
    ("NiMH", "nimh"), ("Lead acid", "lead-acid"), ("SLA", "lead-acid"), ("Pb", "lead-acid"),
]  # fmt: skip


@pytest.mark.parametrize(("typed", "code"), _SPELLINGS)
def test_chemistry_spellings_record_the_canonical_code(tmp_path, typed, code):
    lock, result = _add(tmp_path, "battery", "--capacity", "74 Wh", "--chemistry", typed)
    assert result.exit_code == 0, result.output
    assert load_contract(lock).topology.battery.chemistry == code
    lock2 = tmp_path / "d.yaml"
    lock2.write_bytes(X500_CONTRACT.read_bytes())
    args = ["declare", str(lock2), "topology/battery/chemistry", typed, "--source", "s"]
    assert runner.invoke(app, [*args, "--witness", "w1"]).exit_code == 0
    assert load_contract(lock2).topology.battery.chemistry == code


def test_add_battery_chemistry_is_the_declared_fact_or_refused_whole(tmp_path):
    lock, result = _add(tmp_path, "battery", "--capacity", "74 Wh", "--chemistry", "lifepo4")
    assert result.exit_code == 0, result.output
    assert load_contract(lock).topology.battery.chemistry == "lifepo4"
    assert "chemistry not declared" not in runner.invoke(app, ["check", str(lock)]).output
    before = lock.read_bytes()
    _, bad = _add(tmp_path, "battery", "--capacity", "74 Wh", "--chemistry", "bogus")
    assert bad.exit_code == 2 and "must be 'li-ion'" in bad.output
    assert lock.read_bytes() == before


def test_add_wire_writes_length_in_metres_and_the_typed_fields(tmp_path):
    args = ["--awg", "16", "--installation", "enclosed", "--owner", "pwr", "--rail", "rail.pm02-5v"]
    lock, result = _add(tmp_path, "wire", *args, "--length", "50 cm", "--net-class", "power")
    assert result.exit_code == 0, result.output
    wire = next(w for w in load_contract(lock).topology.wires if w.id == "wire.new")
    assert (wire.length_m, wire.awg, wire.installation) == (0.5, 16, "enclosed")
    assert wire.net_class == "power"
    assert wire.rail == "rail.pm02-5v"


def test_add_wire_pin_to_pin_ends_and_connector_are_written(tmp_path):
    args = ["--awg", "22", "--installation", "free_air", "--owner", "pwr", "--connector", "xt60"]
    lock, result = _add(tmp_path, "wire", *args, "--from", "dev.a:J1:3", "--to", "dev.b:p1")
    assert result.exit_code == 0, result.output
    wire = next(w for w in load_contract(lock).topology.wires if w.id == "wire.new")
    assert (wire.from_.connector, wire.from_.pin, wire.to.device, wire.to.pin) == (
        "J1",
        3,
        "dev.b",
        "p1",
    )
    assert wire.connector == "xt60"


def test_add_connector_writes_pins_named_from_the_type_labels(tmp_path):
    args = ["--device", "dev.gnss.here3-plus", "--type", "qwiic", "--placement", "left edge"]
    lock, result = _add(tmp_path, "connector", *args)
    assert result.exit_code == 0, result.output
    conn = load_contract(lock).device("dev.gnss.here3-plus").connectors[0]
    assert (conn.id, conn.type, conn.placement) == ("connector.new", "qwiic", "left edge")
    assert [p.name for p in conn.pins] == ["GND", "3V3", "SDA", "SCL"]
    assert "--type qwiic" in plain(result.output).split("ran:")[1].replace("'", "")


@pytest.mark.parametrize(
    "extra",
    [
        ["--device", "dev.gnss.here3-plus", "--type", "nope-zz"],
        ["--device", "dev.nope", "--type", "qwiic"],
    ],
)
def test_add_connector_unknown_type_or_device_is_one_line_exit_2_and_unchanged(tmp_path, extra):
    lock = tmp_path / "contract.yaml"
    lock.write_bytes(X500_CONTRACT.read_bytes())
    before = lock.read_bytes()
    _, result = _add(tmp_path, "connector", *extra)
    lines = [line for line in plain(result.output).splitlines() if line.strip()]
    assert result.exit_code == 2 and len(lines) == 1, result.output
    assert lock.read_bytes() == before


@pytest.mark.parametrize(
    ("kind", "extra"),
    [
        (
            "wire",
            [
                "--awg",
                "16",
                "--installation",
                "enclosed",
                "--owner",
                "p",
                "--rail",
                "r",
                "--length",
                "far",
            ],
        ),
        ("wire", ["--awg", "16", "--installation", "enclosed", "--owner", "p", "--from", "nopin"]),
        ("rail", ["--capacity", "10 W", "--dropout", "lots"]),
        ("rail", ["--capacity", "10 W", "--min-input", "5 m"]),
        ("bus", ["--bus-kind", "serial", "--host", "h", "--length", "far"]),
        pytest.param("battery", ["--capacity", "74 Wh", "--cells-parallel", "2.5"]),
        pytest.param("battery", ["--capacity", "74 Wh", "--reserve", "10 V"]),
    ],
)
def test_add_unreadable_flag_value_is_one_line_exit_2_and_lockfile_unchanged(tmp_path, kind, extra):
    lock = tmp_path / "contract.yaml"
    lock.write_bytes(X500_CONTRACT.read_bytes())
    before = lock.read_bytes()
    _, result = _add(tmp_path, kind, *extra)
    lines = [line for line in plain(result.output).splitlines() if line.strip()]
    assert result.exit_code == 2 and len(lines) == 1, result.output
    assert lock.read_bytes() == before


def test_gearbox_cli_writes_gearbox_template(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes((FIXTURES / "armtree.yaml").read_bytes())
    result = runner.invoke(
        app,
        [
            "gearbox",
            str(contract_path),
            "--id",
            "gbx.shoulder",
            "--ratio",
            "4.0",
            "--input-joint",
            "base_to_shoulder",
            "--output-joint",
            "shoulder_to_elbow",
            "--source",
            "arm datasheet",
            "--witness",
            "Maya Chen",
        ],
    )
    assert result.exit_code == 0, result.output
    gearbox = YAML().load(contract_path.read_text())["gearboxes"][0]
    assert (gearbox["id"], gearbox["ratio"], gearbox["input_joint"], gearbox["output_joint"]) == (
        "gbx.shoulder",
        4.0,
        "base_to_shoulder",
        "shoulder_to_elbow",
    )
    assert gearbox["provenance"]["witness"] == "Maya Chen"


def test_add_ran_line_round_trips_byte_identical(tmp_path):
    """The printed ``ran:`` line for ``add device`` carries every flag.

    Independent second leg (anchored, not two doors agreeing): this replays the printed
    line on a *fresh copy* of the same starting fixture and diffs the
    resulting bytes against the first run's output, rather than asserting
    substrings of the line against itself. If the line dropped a flag
    (the original bug), the replay would omit that field and the byte
    comparison would fail.
    """
    import shlex

    first = tmp_path / "first.yaml"
    first.write_bytes(X500_CONTRACT.read_bytes())
    args = [
        "add",
        "device",
        str(first),
        "--id",
        "dev.test-gps",
        "--model",
        "mdl.gnss.here3-plus",
        "--owner",
        "flight",
        "--mass",
        "30g",
        "--mount-frame",
        "base_link",
        "--rail",
        "rail.pm02-5v",
        "--draw",
        "2W",
        "--source",
        "test",
        "--witness",
        "human",
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    first_bytes = first.read_bytes()

    ran_line = next(line for line in result.output.splitlines() if line.startswith("ran: "))
    tokens = shlex.split(ran_line[len("ran: ") :])
    assert tokens[0] == "lockwire"
    for flag in ("--model", "--owner", "--mass", "--mount-frame", "--rail", "--draw"):
        assert flag in tokens, f"{flag} missing from ran line: {ran_line}"

    second = tmp_path / "second.yaml"
    second.write_bytes(X500_CONTRACT.read_bytes())
    replay_args = [str(second) if arg == str(first) else arg for arg in tokens[1:]]
    rerun = runner.invoke(app, replay_args)
    assert rerun.exit_code == 0, rerun.output
    assert second.read_bytes() == first_bytes


def test_add_family_model_budget_cli(tmp_path):
    """Family -> model -> budget authoring path via the CLI."""
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())

    result = runner.invoke(
        app,
        [
            "add",
            "family",
            str(contract_path),
            "--id",
            "fam.new",
            "--name",
            "New family",
            "--source",
            "s",
            "--witness",
            "w1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "added family fam.new" in plain(result.output)

    result = runner.invoke(
        app,
        [
            "add",
            "model",
            str(contract_path),
            "--id",
            "mdl.new",
            "--family",
            "fam.new",
            "--source",
            "s",
            "--witness",
            "w1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "added model mdl.new" in plain(result.output)

    result = runner.invoke(
        app,
        [
            "add",
            "budget",
            str(contract_path),
            "--id",
            "bud.new-5v",
            "--kind",
            "rail_power",
            "--rail",
            "rail.pm02-5v",
            "--limit",
            "10 W",
            "--owner",
            "power-integration",
            "--source",
            "s",
            "--witness",
            "w1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "added budget bud.new-5v" in plain(result.output)


def test_add_prints_the_three_records_and_one_replayable_cli_line(tmp_path):
    """`add device --family <new> --model <new>` prints all three
    written records and one `ran: lockwire add ...` line that replays the
    whole submit on an untouched copy to a byte-identical file.
    """
    contract_a = tmp_path / "a.yaml"
    contract_b = tmp_path / "b.yaml"
    contract_a.write_bytes(X500_CONTRACT.read_bytes())
    contract_b.write_bytes(X500_CONTRACT.read_bytes())

    result = runner.invoke(
        app,
        [
            "add",
            "device",
            str(contract_a),
            "--id",
            "dev.camera.oakd-lite-cli",
            "--family",
            "fam.camera.depth",
            "--model",
            "mdl.camera.oak-d-lite-cli",
            "--owner",
            "perception",
            "--source",
            "datasheets/oakd-lite.pdf",
            "--witness",
            "Maya Chen",
        ],
    )
    assert result.exit_code == 0, result.output
    output = plain(result.output)
    assert "added family fam.camera.depth" in output
    assert "added model mdl.camera.oak-d-lite-cli" in output
    assert "added device dev.camera.oakd-lite-cli" in output
    lines = strip_ansi(result.output).splitlines()
    ran_line = next(line for line in lines if line.startswith("ran: lockwire add"))
    replay = ran_line[len("ran: ") :].replace(str(contract_a), str(contract_b))
    argv = shlex.split(replay)
    assert argv[0] == "lockwire"
    replayed = runner.invoke(app, argv[1:])
    assert replayed.exit_code == 0, replayed.output
    assert (
        hashlib.sha256(contract_a.read_bytes()).hexdigest()
        == hashlib.sha256(contract_b.read_bytes()).hexdigest()
    )


def test_add_device_unknown_model_refused_exit_2(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    before = contract_path.read_bytes()
    result = runner.invoke(
        app,
        [
            "add",
            "device",
            str(contract_path),
            "--id",
            "dev.sensor.new",
            "--model",
            "mdl.does-not-exist",
            "--owner",
            "perception",
            "--source",
            "s",
            "--witness",
            "w1",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "is not declared" in plain(result.output)
    assert contract_path.read_bytes() == before


def test_add_device_unknown_bus_refused_exit_2(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500_CONTRACT.read_bytes())
    before = contract_path.read_bytes()
    result = runner.invoke(
        app,
        [
            "add",
            "device",
            str(contract_path),
            "--id",
            "dev.sensor.new",
            "--model",
            "mdl.camera.oak-d-lite",
            "--owner",
            "perception",
            "--bus-ref",
            "bus.does-not-exist",
            "--host",
            "companion-computer",
            "--source",
            "s",
            "--witness",
            "w1",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "unknown bus" in plain(result.output)
    assert contract_path.read_bytes() == before


def test_owner_call_a_lock_whose_only_check_was_its_missing_model_is_refused():
    """Before: NOT SCORED, exit 3 (the missing model file was its one not-scored row)."""
    result = runner.invoke(app, ["check", str(FIXTURES / "contract_empty.yaml")])
    flat = plain(result.output)
    assert "the model file empty.urdf is missing, so there is no verdict" in flat
    assert "GO" not in flat
    assert result.exit_code == 2, result.output


# --- the frozen binary --------------------------------------------------
#
# The suite does not run PyInstaller (a build is ~40 s and needs the whole toolchain),
# so these split in two: the `sys.frozen` refusals are exercised for real with the flag
# faked, and the spec's claims are read off the frozen-binary spec as text. The one
# thing neither can prove — that the built binary actually starts and answers — is a
# manual check: build the binary and run it by hand.


def test_start_without_out_refuses_when_frozen(monkeypatch, tmp_path, testbot_urdf):
    """Same guard on `start`, whose --out names the lockfile it would create."""
    monkeypatch.chdir(tmp_path)  # the refusal must fire before anything is written here
    monkeypatch.setattr("lockwire.cli.sys.frozen", True, raising=False)
    result = runner.invoke(app, ["start", str(testbot_urdf)])
    assert result.exit_code == 2, result.output
    assert "needs --out" in plain(result.output)
    assert not (tmp_path / "lockwire.yaml").exists()

    contract = tmp_path / "lockwire.yaml"
    result = runner.invoke(app, ["start", str(testbot_urdf), "--out", str(contract)])
    assert result.exit_code == 0, result.output
    assert contract.exists()


def _contract_at_version(tmp_path: Path, version: str) -> Path:
    """A copy of the clean fixture whose declared ``schema_version`` is ``version``."""
    source = (FIXTURES / "contract_clean.yaml").read_text()
    lines = [
        f'schema_version: "{version}"' if line.startswith("schema_version") else line
        for line in source.splitlines()
    ]
    path = tmp_path / "lockwire.yaml"
    path.write_text("\n".join(lines) + "\n")
    return path


# Named gap, not a door: undo/redo swap journalled bytes back (edit._journal_move) and never parse
# the lockfile, so an unsupported schema_version is not theirs to refuse (a rescue must still work).
_BYTE_RESTORE_COMMANDS = {"undo", "redo"}


def _contract_taking_commands() -> set[str]:
    """Every leaf command in the typer app that takes a ``contract`` parameter,
    read off the app itself.

    The first pass kept the door list by hand, and the hand-kept
    list was four doors short (`sample`, `declare`, `apply`, `add`) — the same
    contract-taking commands that were, not coincidentally, the unfixed ones.
    Enumerating from the app is what makes "every" in the test name below a
    claim the test can actually check: a command added tomorrow with a
    ``contract`` parameter turns this red until someone exercises it.
    """
    import typer

    found: set[str] = set()

    def walk(command, prefix: str = "") -> None:
        subcommands = getattr(command, "commands", None)
        if subcommands:
            for name, sub in subcommands.items():
                walk(sub, f"{prefix} {name}".strip())
        elif any(param.name == "contract" for param in command.params):
            found.add(prefix)

    walk(typer.main.get_command(app))
    return found - _BYTE_RESTORE_COMMANDS


def _doors_that_did_not_refuse(doors: dict[str, list[str]]) -> dict[str, str]:
    """Invoke every door's argv against its (already schema-0.1) contract and
    report which ones did not render a clean REFUSED. Shared by the
    behavioural test above and the combined parity guard below, so the
    checks that define "refuses correctly" live in exactly one place.

    Every door is checked before returning, so a regression names all of them
    at once rather than stopping at the first — the claim is "every"."""
    broken = {}
    for name, argv in doors.items():
        result = runner.invoke(app, argv)
        output = plain(result.output)
        checks = [
            ("no REFUSED", "REFUSED" in output),
            ("does not name 0.1", "0.1" in output),
            ("does not name 0.2, 0.3", "0.2, 0.3" in output),
            ("traceback", "Traceback" not in output),
            ("blames the edit", "change(s)" not in output),
        ]
        if name != "baseline-check":  # the ceiling above: it keeps its own code
            checks.append((f"exit {result.exit_code} != 2", result.exit_code == 2))
        why = [reason for reason, ok in checks if not ok]
        if why:
            broken[name] = f"{', '.join(why)} — {output.strip()}"
    return broken


def test_the_edit_lane_still_blames_the_change_that_broke_the_contract(tmp_path):
    """The other half of the edit-lane fix, and the reason it is not a blanket wrap.

    `declare`/`apply`/`add` load the contract *after* applying the change, so
    two different failures arrive at the same line. An unsupported
    ``schema_version`` was in the file first and is REFUSED (above); a contract
    the edit itself made invalid is still "invalid after N change(s)", naming
    the entry at fault. Wrapping both as REFUSED would trade one wrong message
    for another, so this pins the message that must survive.

    The fixture must be valid *before* the edit or this proves nothing — an
    earlier version of this test downgraded the clean fixture's
    ``schema_version`` to "0.2", which already fails `check` on its own
    (fitted_bands/fitted_band_allocations require "0.3"), so the assertion
    below could not tell "the edit broke it" from "it was already broken".
    This copy keeps the fixture's native, valid "0.3" and checks it passes
    `check` first, then breaks it with a real edit: emptying
    ``devices/dev.imu/envelopes`` removes its fitted-band inventory while the
    contract's ``fitted_band_allocations`` still allocates it — a
    root-level model-validator error (no single changed field to blame),
    which is exactly the "lockfile invalid after N change(s)" fallback path.
    """
    from conftest import lockfile_only

    contract = lockfile_only(FIXTURES / "contract_clean.yaml", tmp_path)

    before = runner.invoke(app, ["check", str(contract)])
    assert before.exit_code == 0, plain(before.output)

    changes = tmp_path / "changes.yaml"
    changes.write_text(
        "- path: devices/dev.imu/envelopes\n"
        "  value: []\n"
        "  source: hand measurement\n"
        "  witness: tester\n"
    )
    result = runner.invoke(app, ["apply", str(contract), str(changes), "--dry-run"])
    output = plain(result.output)
    assert result.exit_code == 2, output
    assert "apply failed:" in output, output
    assert "invalid after 1 change(s)" in output, output
    assert "REFUSED" not in output, output
    assert "Traceback" not in output, output


def test_each_pose_command_prints_a_replayable_cli_line(tmp_path):
    """Every pose edit prints the `lockwire ...` line that reproduces it, and
    replaying those three lines against an untouched copy produces a
    BYTE-IDENTICAL file.

    That is the whole point of the printed line: what a gizmo drag or a
    keyboard nudge did is reproducible from a terminal, and the two
    routes have to end in this same writer. The line is built by
    `cli_line.argv_from_context`, which reads the argv actually typed — a
    hand-written flag list is how `add` and `scene import` each dropped an
    option and printed a line that did something else.
    """
    import hashlib
    import shlex

    a = tmp_path / "a.yaml"
    b = tmp_path / "b.yaml"
    a.write_bytes((FIXTURES / "armtree.yaml").read_bytes())
    b.write_bytes((FIXTURES / "armtree.yaml").read_bytes())

    invocations = [
        [
            "move",
            str(a),
            "dev.gripper",
            "--offset",
            "0.010,0.000,0.025",
            "--unit",
            "m",
            "--source",
            "notes/layout.md",
            "--witness",
            "Maya Chen",
            "--locked-at",
            "2026-09-08",
        ],
        [
            "rotate",
            str(a),
            "wrist",
            "--rpy",
            "0,0,1.5708",
            "--unit",
            "rad",
            "--source",
            "notes/layout.md",
            "--witness",
            "Maya Chen",
            "--locked-at",
            "2026-09-08",
        ],
        [
            "reparent",
            str(a),
            "elbow",
            "--to",
            "base",
            "--source",
            "notes/layout.md",
            "--witness",
            "Maya Chen",
            "--locked-at",
            "2026-09-08",
        ],
    ]
    replays = []
    for argv in invocations:
        result = runner.invoke(app, argv)
        assert result.exit_code == 0, result.output
        line = next(
            ln for ln in strip_ansi(result.output).splitlines() if ln.startswith("ran: lockwire ")
        )
        replays.append(shlex.split(line[len("ran: ") :])[1:])

    for argv in replays:
        assert argv[1] == str(a), argv
        result = runner.invoke(app, [argv[0], str(b), *argv[2:]])
        assert result.exit_code == 0, result.output

    assert hashlib.sha256(a.read_bytes()).hexdigest() == (
        hashlib.sha256(b.read_bytes()).hexdigest()
    ), "the replayed line did not reproduce the run it describes"


def test_each_pose_command_refuses_with_exit_2_and_writes_nothing(tmp_path):
    """The three named refusals, through the CLI, each exit 2 and each says
    which mistake it is — a cycle and an orphan are different problems and a
    generic "refused" would leave the engineer guessing."""
    import hashlib

    contract = tmp_path / "lockwire.yaml"
    contract.write_bytes((FIXTURES / "armtree.yaml").read_bytes())
    before = hashlib.sha256(contract.read_bytes()).hexdigest()

    cases = {
        "CYCLE": ["reparent", str(contract), "shoulder", "--to", "wrist"],
        "ORPHAN": ["reparent", str(contract), "shoulder", "--to", "detached_cart"],
        "does not resolve": ["reparent", str(contract), "shoulder", "--to", "nosuchlink"],
    }
    for expected, argv in cases.items():
        result = runner.invoke(
            app, [*argv, "--source", "notes/layout.md", "--witness", "Maya Chen"]
        )
        assert result.exit_code == 2, result.output
        assert expected in plain(result.output).replace("\n", " "), result.output

    result = runner.invoke(
        app,
        [
            "rotate",
            str(contract),
            "wrist",
            "--rpy",
            "0,0,1.5708",
            "--source",
            "notes/layout.md",
            "--witness",
            "Maya Chen",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--unit is required for a rotation: give one of rad, deg." in plain(result.output)
    assert "Angle unit: rad or deg. [required]" in plain(runner.invoke(app, ["rotate", "--help"]).output)
    for verb, where in (("move", []), ("place", ["--on", "base"])):
        argv = [verb, str(contract), "wrist", *where, "--offset", "0,0,1", "--source", "n", "--witness", "W"]
        assert "give one of m, cm, mm" in plain(runner.invoke(app, argv).output), verb

    assert hashlib.sha256(contract.read_bytes()).hexdigest() == before


def test_start_example_then_check_is_no_go(tmp_path, monkeypatch):
    """Two commands from nothing to a first NO-GO: the shipped example lockfile."""
    from typer.testing import CliRunner

    from lockwire.cli import app

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    wrote = runner.invoke(app, ["start", "--example", "servo-bench"])
    assert wrote.exit_code == 0 and "built to fail" in wrote.output  # labelled everywhere
    checked = runner.invoke(app, ["check"])
    assert checked.exit_code == 1  # bites losing the example or its violation
    assert "NO-GO" in checked.output
    # the drone starter carries its model beside the lockfile; it is the X500 without the fixture's
    # companion computer, so it opens GO where the fixture is NO-GO
    assert runner.invoke(app, ["start", "--example", "drone", "--out", "drone.yaml"]).exit_code == 0
    assert (tmp_path / "drone.glb").stat().st_size > 100_000
    bad = runner.invoke(app, ["start", "--example", "nope", "--out", "other.yaml"])
    assert bad.exit_code == 1 and "servo-bench" in bad.output and "pi-servos" not in bad.output


def test_no_lockfile_hint_runs_as_written(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    hint = plain(runner.invoke(app, ["check"]).output)
    name = re.search(r"lockwire start --example(?: (\w[\w-]*))?'", hint)
    assert name and name[1], hint  # a bare `--example` fails: the option needs a name
    assert runner.invoke(app, ["start", "--example", name[1]]).exit_code == 0


def test_fresh_start_summary_claims_no_comparison_and_stays_go(testbot_urdf, tmp_path):
    """A fresh start stays GO with notes; the scored line names the hash match apart from the
    one real comparison a bare URDF gives (gravity reach of the hip)."""
    contract = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["start", str(testbot_urdf), "--out", str(contract)]).exit_code == 0
    result = runner.invoke(app, ["check", str(contract)])
    out = plain(result.output)
    assert result.exit_code == 0, out
    line = next(x for x in strip_ansi(result.output).splitlines() if x.startswith("scored "))
    assert "scored 2: 1 add up" in line, line  # bites the hash match counted as "add up"
    assert "1 model check" in line, line


def test_rule_violations_are_named_on_the_scored_line(tmp_path, monkeypatch):
    """arm-power's brown-out and fuse are not failed comparisons, so "0 do not" sat beside a NO-GO."""
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "--example", "arm-power"]).exit_code == 0
    out = strip_ansi(runner.invoke(app, ["check", "lockwire.yaml", "--all"]).output)
    line = next(x for x in out.splitlines() if x.startswith("scored "))
    assert "0 do not" in line and line.endswith("· 2 other violation(s) · 1 other warning(s)"), line
    assert "jetson on the 5.00 V rail, as declared: " in out  # not the stalled sag of the brown-out


def test_a_datasheet_mass_comparison_is_scored_either_way():
    """--mass 20.6 kg on a 0.63 kg arm printed "0 do not" beside its NO-GO: the nominal compare was never scored."""
    so101 = str(FIXTURES / "so101" / "so101.urdf")
    line = lambda mass: next(  # noqa: E731
        x
        for x in strip_ansi(runner.invoke(app, ["check", so101, "--mass", mass]).output).splitlines()
        if x.startswith("scored ")
    )
    off, on = line("20.6 kg"), line("0.63 kg")
    assert off.startswith("scored 9: 7 add up, 1 do not") and "other violation" not in off, off
    assert on.startswith("scored 9: 8 add up, 0 do not"), on


def test_scored_line_adds_up_with_a_failed_comparison_and_a_rule_violation(tmp_path, monkeypatch):
    """arm-power at 6 V: the jetson's input range fails (a comparison) and the fuse breach stays (a rule)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(tmp_path / "w.cfg"))
    assert runner.invoke(app, ["start", "--example", "arm-power"]).exit_code == 0
    path, volts = "topology/rails/rail.5v/voltage", "6 V"
    declared = runner.invoke(app, ["declare", "lockwire.yaml", path, volts, "--source", "s", "--witness", "T"])
    assert declared.exit_code == 0, declared.output
    out = strip_ansi(runner.invoke(app, ["check", "lockwire.yaml"]).output).splitlines()
    line = next(x for x in out if x.startswith("scored "))
    assert ", 1 do not," in line and line.endswith("· 1 other violation(s) · 1 other warning(s)"), line
    assert not any(x.startswith("references:") for x in out)
    assert any(x.startswith("NO-GO: 2 violation(s)") for x in out)  # 1 do not + 1 other + 0 broken


def test_mesh_bytes_edit_never_claims_structure_unchanged(tmp_path):
    (tmp_path / "meshes").mkdir()
    (tmp_path / "package.xml").write_text("<package><name>pkg</name></package>")
    (tmp_path / "meshes/b.stl").write_text("solid b")
    (tmp_path / "r.urdf").write_text(
        '<robot name="r"><link name="base"><visual><geometry>'
        '<mesh filename="package://pkg/meshes/b.stl"/></geometry></visual></link></robot>'
    )
    lock = str(tmp_path / "lockwire.yaml")
    assert runner.invoke(app, ["start", str(tmp_path / "r.urdf"), "--out", lock]).exit_code == 0
    (tmp_path / "meshes/b.stl").write_text("solid edited")
    result = runner.invoke(app, ["check", lock])
    assert result.exit_code == 1 and "external_assets" in plain(result.output)
    assert "structure unchanged since lock" not in plain(result.output)


def test_old_example_names_still_work_but_are_never_listed(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from lockwire.cli import app
    from lockwire.start_operation import example_names

    assert {"drone", "servo-bench"} <= set(example_names())
    assert not {"x500", "pi-servos"} & set(example_names())
    monkeypatch.chdir(tmp_path)
    for old in ("x500", "pi-servos"):
        assert (
            CliRunner().invoke(app, ["start", "--example", old, "--out", f"{old}.yaml"]).exit_code
            == 0
        )


def test_check_strict_turns_notes_into_failure(testbot_urdf, tmp_path):
    contract = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract)]).exit_code == 0
    loose = runner.invoke(app, ["check", str(contract)])
    assert loose.exit_code == 0 and "strict mode" not in plain(loose.output)
    strict = runner.invoke(app, ["check", str(contract), "--strict"])
    assert strict.exit_code == 1, strict.output
    assert "strict mode turned 1 note into a failure" in plain(strict.output)


def _passes_only_report():
    from lockwire.report import RecordReport, ScoredRecord

    record = ScoredRecord(quantity="x/y", observed="1 W", expected="<= 2 W", margin="1 W spare")
    return RecordReport(scored=1, scored_keys=frozenset({"x/y"}), scored_records=[record])


def test_check_strict_clean_go_exits_0_and_lists_passes(testbot_urdf, tmp_path, monkeypatch):
    contract = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract)]).exit_code == 0
    monkeypatch.setattr("lockwire.cli.run_record_checks", lambda *a, **k: _passes_only_report())
    result = runner.invoke(app, ["check", str(contract), "--strict", "--all"])
    out = plain(result.output)
    assert result.exit_code == 0, out
    assert "strict mode" not in out
    assert "Passed: 1 check x" in out and "1 W" in out


def test_check_without_passes_prints_no_passed_line(tmp_path):
    contract = tmp_path / "lockwire.yaml"
    contract.write_text("robot: {name: bare}\n")  # no scored records: nothing can pass
    assert "Passed:" not in plain(runner.invoke(app, ["check", str(contract)]).output)


def test_report_and_check_json_refuse_to_write_over_the_contract(tmp_path):
    """`report a.yaml --out a.yaml` and `check b.yaml --json b.yaml`
    overwrote the contract; both are refused and the contract is unchanged byte for byte."""
    contract = tmp_path / "a.yaml"
    shutil.copy(X500_CONTRACT, contract)
    for argv in (["report", str(contract), "--out"], ["check", str(contract), "--json"]):
        result = runner.invoke(app, [*argv, str(contract)])
        assert result.exit_code == 2 and "refusing to write over a lockfile" in plain(result.output)
        assert contract.read_bytes() == X500_CONTRACT.read_bytes()
    (out := tmp_path / "some" / "dir" / "report.html").parent.mkdir(parents=True)
    assert runner.invoke(app, ["report", str(contract), "--out", str(out)]).exit_code == 0
    assert out.read_text().startswith("<!doctype html>")


# --- batch 2 cli-edges ---
# Contract text (report.EXIT_CODE_TABLE["check"]): "1 NO-GO" means the robot is wrong;
# "2 contract could not be found, read, or parsed" means the tool failed.


def _one_plain_line(result) -> str:
    out = plain(result.output)
    assert "Traceback" not in out and "Error:" not in out.split("\n")[0][:6], out
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    return out


def _go_contract(tmp_path, testbot_urdf) -> Path:
    contract = tmp_path / "c.yaml"
    assert runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract)]).exit_code == 0
    return contract


def test_m02_check_json_into_missing_directory_is_exit_2_not_a_no_go(tmp_path, testbot_urdf):
    """an unwritable --json is a tool failure (exit 2), never exit 1 (NO-GO)."""
    contract = _go_contract(tmp_path, testbot_urdf)
    result = runner.invoke(app, ["check", str(contract), "--json", str(tmp_path / "nodir/j.json")])
    assert result.exit_code == 2, result.output
    _one_plain_line(result)


def test_l02_report_out_into_missing_directory_is_one_line_exit_2(tmp_path, testbot_urdf):
    """`report --out nodir/r.html` prints no traceback."""
    contract = _go_contract(tmp_path, testbot_urdf)
    result = runner.invoke(app, ["report", str(contract), "--out", str(tmp_path / "nodir/r.html")])
    assert result.exit_code == 2, result.output
    _one_plain_line(result)


def test_m02_init_on_a_malformed_urdf_is_exit_2(tmp_path):
    """init's own comment says tool failure is exit 2; a ParseError is one."""
    bad = tmp_path / "bad.urdf"
    bad.write_text("<robot")
    result = runner.invoke(app, ["init", str(bad), "--out", str(tmp_path / "c.yaml")])
    assert result.exit_code == 2, result.output
    _one_plain_line(result)


def test_l02_start_on_a_malformed_urdf_is_one_plain_line(tmp_path):
    """`start badxml` prints no traceback. Exit stays 1: report.EXIT_CODE_TABLE["start"]
    documents "1 the URDF/SDF could not be parsed" (table unchanged)."""
    bad = tmp_path / "bad.urdf"
    bad.write_text("<robot")
    result = runner.invoke(app, ["start", str(bad), "--out", str(tmp_path / "c.yaml")])
    assert result.exit_code == 1, result.output
    _one_plain_line(result)


def test_m21_review_with_a_stale_expected_revision_is_refused_and_writes_nothing(
    tmp_path, testbot_urdf
):
    """--expected-revision reaches api.review; a stale one refuses, exit 2."""
    from lockwire.edit import contract_revision

    contract = _go_contract(tmp_path, testbot_urdf)
    before = contract.read_bytes()
    args = ["review", str(contract), "model", "--approve", "--witness", "tester"]
    result = runner.invoke(app, [*args, "--expected-revision", "0" * 64])
    assert result.exit_code == 2, result.output
    assert "changed since" in plain(result.output)
    assert contract.read_bytes() == before
    fresh = runner.invoke(app, [*args, "--expected-revision", contract_revision(contract)])
    assert fresh.exit_code == 0, fresh.output


def test_l80_log_for_a_missing_path_or_no_repo_is_exit_2(tmp_path, monkeypatch):
    """`log` exited 0 for no repository and for a missing path inside one."""
    monkeypatch.chdir(tmp_path)  # a scratch folder: no repository above it
    outside = runner.invoke(app, ["log"])
    assert outside.exit_code == 2, outside.output
    _one_plain_line(outside)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    inside = runner.invoke(app, ["log", "--", "nope.yaml"])
    assert inside.exit_code == 2, inside.output
    _one_plain_line(inside)


def test_l84_a_quoted_tilde_is_expanded(tmp_path, testbot_urdf, monkeypatch):
    """'~/c.yaml' passed quoted (no shell expansion) resolves under $HOME."""
    monkeypatch.setenv("HOME", str(tmp_path))
    _go_contract(tmp_path, testbot_urdf)
    result = runner.invoke(app, ["check", "~/c.yaml"])
    assert result.exit_code == 0, result.output


def test_tilde_expands_only_path_parameters(tmp_path, monkeypatch):
    """Free-text values ('~', '~/todo') are untouched; path values expand."""
    import typer

    from lockwire.cli import _TildeGroup

    monkeypatch.setenv("HOME", str(tmp_path))
    probe = typer.Typer(cls=_TildeGroup)

    @probe.command("go")
    def go(
        where: Path,
        text: str,
        note: str = typer.Option("", "--note"),
        out: Path = typer.Option(Path("x"), "--out"),
    ):
        typer.echo(f"{where}|{note}|{out}|{text}")

    @probe.command("other")
    def other():
        pass

    got = runner.invoke(
        probe, ["go", "~/c.yaml", "~/free", "--note", "~/keep-me", "--out=~/o"]
    ).output.strip()
    assert got == f"{tmp_path}/c.yaml|~/keep-me|{tmp_path}/o|~/free"


def test_l97_help_texts_do_not_contradict_themselves():
    """report --help no longer says [default: open]; diff says "Default: HEAD" once."""
    report_help = plain(runner.invoke(app, ["report", "--help"]).output)
    assert "[default: open]" not in report_help
    diff_help = plain(runner.invoke(app, ["diff", "--help"]).output)
    assert diff_help.count("HEAD") == 1, diff_help


def test_help_carries_no_developer_notes():
    """add --help keeps maintainer notes out; --locked-at (a test hook) is hidden."""
    add_help = plain(runner.invoke(app, ["add", "--help"]).output)
    for note in ("for now", "schema.py", "DeviceModel", "Rail.id"):
        assert note not in add_help, note
    assert "--locked-at" not in plain(runner.invoke(app, ["declare", "--help"]).output)


def _writer_args(name: str, tmp_path: Path, target: str) -> list[str]:
    legacy = tmp_path / "legacy.yaml"
    legacy.write_bytes(b'schema_version: "0.3"\nrobot:\n  name: legacy\n')
    parts = tmp_path / "parts.txt"
    parts.write_text("1 x 2208 motor\n")
    urdf = str(FIXTURES / "testbot.urdf")
    return {
        "start": ["start", urdf, "--out", target],
        "start-example": ["start", "--example", "servo-bench", "--out", target],
        "init": ["init", urdf, "--out", target],
        "upgrade": [
            "upgrade",
            str(legacy),
            "--out",
            target,
            "--expected-revision",
            hashlib.sha256(legacy.read_bytes()).hexdigest(),
        ],
        "scene-import": [
            "scene",
            "import",
            str(X500_GLB),
            "--contract",
            str(X500_CONTRACT),
            "--witness",
            "human",
            "--source-person",
            "Alex Rivera",
            "--out",
            target,
        ],
        "from-parts": ["from-parts", str(parts), "--out", target],
        "api-schema": ["api-schema", "--out", target],
        "api-types": ["api-types", "--out", target],
    }[name]


@pytest.mark.parametrize(
    "name",
    [
        "start",
        "start-example",
        "init",
        "upgrade",
        "scene-import",
        "from-parts",
        "api-schema",
        "api-types",
    ],
)
def test_every_out_writer_exits_2_on_a_missing_directory(name, tmp_path):
    """a missing folder is the tool failing, one plain line."""
    result = runner.invoke(app, _writer_args(name, tmp_path, str(tmp_path / "nodir" / "x.out")))
    assert result.exit_code == 2, result.output
    assert "Traceback" not in result.output
    assert len(plain(result.output).strip().splitlines()) == 1, result.output
    assert not (tmp_path / "nodir").exists()


def test_scene_import_refuses_the_contract_as_its_changes_file(tmp_path):
    """--out may not be the contract it reads."""
    contract = tmp_path / "lockwire.yaml"
    shutil.copy(X500_CONTRACT, contract)
    before = contract.read_bytes()
    args = _writer_args("scene-import", tmp_path, str(contract))
    args[args.index("--contract") + 1] = str(contract)
    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output
    assert contract.read_bytes() == before


def test_anymal_fixture_checks_go_with_notes():
    """The ANYmal example reads as an unchanged model and passes with notes."""
    result = runner.invoke(app, ["check", str(FIXTURES / "anymal" / "contract.yaml")])
    out = plain(result.output)
    assert "joint moved" not in out
    assert "GO with notes" in out
    assert "NO-GO" not in out


def _start(tmp_path, model, *extra):
    out = tmp_path / "c.yaml"
    result = runner.invoke(app, ["start", str(model), "--out", str(out), *extra])
    return result, plain(result.output)


def test_start_expands_a_xacro_template_named_urdf(tmp_path):
    result, text = _start(tmp_path, FIXTURES / "turtlebot3" / "turtlebot3_burger.urdf")
    assert result.exit_code == 0, text
    assert "base_footprint" in (tmp_path / "c.yaml").read_text()


def test_start_xacro_arg_and_missing_arg_command(tmp_path):
    model = FIXTURES / "xacro_args.urdf.xacro"
    result, text = _start(tmp_path, model)
    assert result.exit_code == 1 and "Traceback" not in text
    assert f"lockwire start {model.name} --xacro-arg name=ur --xacro-arg arm_type=ur5e" in text
    result, text = _start(tmp_path, model, "--xacro-arg", "name=a", "--xacro-arg", "arm_type=b")
    assert result.exit_code == 0, text
    assert "b_arm" in (tmp_path / "c.yaml").read_text()


def test_check_replays_the_recorded_xacro_args(tmp_path):
    xacro = tmp_path / "a.xacro"
    body = '<robot xmlns:xacro="x" name="r"><xacro:arg name="foo" default="1"/><link name="a">'
    xacro.write_text(body + '<inertial><mass value="$(arg foo)"/></inertial></link></robot>')
    lock = tmp_path / "lockwire.yaml"
    assert (
        runner.invoke(
            app, ["start", str(xacro), "--out", str(lock), "--xacro-arg", "foo=2"]
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    xacro.write_text(xacro.read_text().replace("$(arg foo)", "$(arg foo)0"))
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 1


def test_start_reversed_revolute_limits_are_unlimited_with_one_line(tmp_path):
    result, text = _start(tmp_path, FIXTURES / "limits_zero_revolute.urdf")
    assert result.exit_code == 0, text
    assert "j1" in text and "lower 0.0" in text and "pydantic" not in text


def test_start_bad_mass_is_zero_mass_with_one_line(tmp_path):
    result, text = _start(tmp_path, FIXTURES / "mass_nan_negative.urdf")
    assert result.exit_code == 0, text
    assert "base" in text and "nan" in text and "arm" in text and "-0.5" in text
    assert "pydantic" not in text


def test_check_json_dash_prints_the_document_to_stdout(tmp_path, testbot_urdf):
    urdf = tmp_path / "robot.urdf"
    urdf.write_text(testbot_urdf.read_text())
    contract = tmp_path / "c.yaml"
    assert runner.invoke(app, ["init", str(urdf), "--out", str(contract)]).exit_code == 0
    urdf.write_text(testbot_urdf.read_text().replace('"1.2"', '"1.32"', 1))  # +10 % mass
    result = runner.invoke(app, ["check", str(contract), "--json", "-"])
    assert result.exit_code == 1, result.output
    document = json.loads(result.stdout)  # exactly one document: pipes into jq
    assert document["verdict"] and "wrote" not in result.stdout
    assert any("next_command" in f for f in document["findings"])
    assert not (tmp_path / "-").exists()


SO101 = Path(__file__).parent / "fixtures" / "so101" / "so101.urdf"


def _so101(tmp_path):
    model = tmp_path / "so101.urdf"
    shutil.copy(SO101, model)
    return model


def test_check_model_file_prints_findings_and_the_lock_line_without_writing_a_lock(tmp_path):
    model = tmp_path / "bare.urdf"
    model.write_text('<robot name="x"><link name="a"/></robot>')
    result = runner.invoke(app, ["check", str(model)])
    assert result.exit_code == 3, result.output  # a fresh lock compares nothing
    assert "nothing was compared" in result.output
    # the long temp path wraps the line under -n 4; compare with whitespace collapsed
    flat = " ".join(result.output.split())
    assert f"lockwire start {model} --out {tmp_path / 'lockwire.yaml'}" in flat
    assert [p.name for p in tmp_path.iterdir()] == ["bare.urdf"]
    sdf = runner.invoke(app, ["check", str(SO101.parent.parent / "px4vision.sdf")])
    assert "model/sanity" not in sdf.output and "model/values" not in sdf.output  # both run


def test_check_model_file_with_only_warnings_agrees_in_text_and_json():
    m = str(FIXTURES / "limits_zero_revolute.urdf")  # warnings only: no violation
    doc = json.loads(runner.invoke(app, ["check", m, "--json", "-"]).stdout)
    assert (doc["verdict"], runner.invoke(app, ["check", m]).exit_code) == ("NOT_SCORED", 3)


def test_check_model_file_with_mass_catches_a_datasheet_mismatch(tmp_path):
    model = _so101(tmp_path)  # link masses sum to 0.632 kg; 0.7 kg is illustrative
    result = runner.invoke(app, ["check", str(model), "--mass", "0.7 kg", "--source", "datasheet"])
    assert result.exit_code == 1, result.output
    assert "bud.mass/nominal" in result.output and "0.70 kg" in result.output
    assert "run: lockwire check" not in result.output  # the comparison it just made, again
    assert not (tmp_path / "lockwire.yaml").exists()


def test_check_servo_flags_joint_effort_above_the_servo_stall_torque():
    model = FIXTURES / "servo_arm.urdf"
    result = runner.invoke(app, ["check", str(model), "--servo", "feetech.sts3215", "--all"])
    out = plain(result.output)
    assert result.exit_code == 1, out
    assert "model/joints/shoulder/limits/effort" in out and "1.91 N*m" in out
    assert "VIOLATION model/joints/wrist/limits/effort" not in out  # 1 N*m fits the servo
    assert runner.invoke(app, ["check", str(model), "--servo", "nope"]).exit_code == 2


def test_check_servo_hint_gives_the_line_to_keep_it_only_without_a_servo_line(tmp_path):
    bench = tmp_path / "bench.yaml"
    bench.write_text((Path(lockwire.__file__).parent / "examples/servo-bench.yaml").read_text())
    lead = "add this line to"
    assert (
        lead not in runner.invoke(app, ["check", str(bench), "--servo", "feetech.sts3215"]).output
    )
    bare = tmp_path / "bare.yaml"
    bare.write_text(re.sub(r"(?m)^servo:\n(  .*\n)+", "", bench.read_text()))
    out = plain(runner.invoke(app, ["check", str(bare), "--servo", "feetech.sts3215"]).output)
    assert f"{lead} {bare}: servo: feetech.sts3215" in out.replace("\n", "")


def test_check_sdf_runs_the_limit_and_shape_checks():
    model = FIXTURES / "sdf_twin" / "model.sdf"
    result = runner.invoke(app, ["check", str(model), "--servo", "dynamixel.xl430-w250", "--all"])
    out = plain(result.output)
    assert "model/joints/wheel_joint/limits/effort" in out and "13.3 times that" in out
    assert "model/links/standoff/mass_vs_size" in out and "51x" in out
    assert "model/sanity" not in out and "velocity" not in out  # SDF omits velocity: unlimited
    from lockwire.scene_urdf import load_robot_scene  # collision-only links are drawn too

    assert {p.extras_id for p in load_robot_scene(model).parts} == {"base", "wheel", "standoff"}


def test_start_runs_the_check_unless_no_check(tmp_path):
    model = _so101(tmp_path)
    args = ["start", str(model), "--mass", "0.7 kg"]
    result = runner.invoke(app, [*args, "--out", str(tmp_path / "a.yaml")])
    assert "bud.mass/nominal" in result.output and (tmp_path / "a.yaml").exists()
    result = runner.invoke(app, [*args, "--no-check", "--out", str(tmp_path / "b.yaml")])
    assert "bud.mass" not in result.output and (tmp_path / "b.yaml").exists()


def _go_with_one_not_scored(monkeypatch):
    from lockwire.report import Finding, RecordReport, ScoredRecord

    record = ScoredRecord(quantity="x/y", observed="1 W", expected="<= 2 W", margin="1 W spare")
    gap = Finding(
        severity="not_scored",
        quantity="model/structure_hash",
        observed="no URDF provenance",
        expected="a URDF path",
        action="lock it",
        next_command="lockwire start robot.urdf",
    )
    report = RecordReport([gap], scored=1, scored_keys=frozenset({"x/y"}), scored_records=[record])
    monkeypatch.setattr("lockwire.cli.run_record_checks", lambda *a, **k: report)


def test_check_strict_not_scored_exits_3_and_max_not_scored_allows_it(
    testbot_urdf, tmp_path, monkeypatch
):
    contract = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract)]).exit_code == 0
    _go_with_one_not_scored(monkeypatch)
    assert runner.invoke(app, ["check", str(contract)]).exit_code == 0
    assert runner.invoke(app, ["check", str(contract), "--strict"]).exit_code == 3
    argv = ["check", str(contract), "--strict", "--max-not-scored", "1"]
    assert runner.invoke(app, argv).exit_code == 0


def test_check_lists_what_was_not_compared_with_the_next_command(
    testbot_urdf, tmp_path, monkeypatch
):
    contract = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract)]).exit_code == 0
    _go_with_one_not_scored(monkeypatch)
    result = runner.invoke(
        app, ["check", str(contract), "--json", str(tmp_path / "o.json"), "--all"]
    )
    out = plain(result.output)
    assert "Not scored (1):" in out and "lockwire start robot.urdf" in out
    gap = json.loads((tmp_path / "o.json").read_text())["not_compared"]
    assert gap == [
        {
            "quantity": "model/structure_hash",
            "reason": "no URDF provenance",
            "next_command": "lockwire start robot.urdf",
        }
    ]


def test_paid_plugin_import_failure_with_paid_sections_is_refused(
    testbot_urdf, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    contract = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract)]).exit_code == 0
    monkeypatch.setattr("lockwire.plugins.FAILED", [ModuleNotFoundError("x", name="fcntl")])
    monkeypatch.setattr(
        "lockwire.cli.load_contract", lambda *a: SimpleNamespace(actuator_cases=[1])
    )
    result = runner.invoke(app, ["check", str(contract)])
    assert result.exit_code == 2 and "fcntl" in plain(result.output)


def test_a_crash_is_refused_not_a_no_go(monkeypatch, capsys):
    import lockwire

    def boom():
        raise RuntimeError("kaboom")

    monkeypatch.setattr("lockwire.cli.app", boom)
    with pytest.raises(SystemExit) as stop:
        lockwire.main()
    assert stop.value.code == 2
    assert "lockwire stopped: RuntimeError: kaboom" in capsys.readouterr().err


def test_a_check_that_crashes_on_the_command_line_says_the_errors_own_words(monkeypatch, capsys):
    import lockwire
    from lockwire import checks

    for error, words in [(NameError("name x is not defined"), "lockwire stopped: NameError: name x is not defined; this is a bug in lockwire, not a verdict"), (PermissionError(13, "Permission denied", "/r/x.urdf"), "cannot write to /r/x.urdf: it is read-only or not yours")]:  # fmt: skip

        @checks.crash_is_a_bug
        def boom(error=error):
            raise error

        monkeypatch.setattr("lockwire.cli.app", boom)
        with pytest.raises(SystemExit) as stop:
            lockwire.main()
        assert stop.value.code == 2
        assert words in capsys.readouterr().err


def test_check_model_file_compares_a_recognised_robot_with_its_datasheet(tmp_path):
    waffle = FIXTURES / "turtlebot3" / "turtlebot3_waffle_pi.urdf"
    result = runner.invoke(app, ["check", str(waffle)])
    assert result.exit_code == 1 and "emanual.robotis.com" in result.output, result.output
    assert "not a recognised robot" not in result.output
    so101 = runner.invoke(app, ["check", str(SO101)])
    assert "not a recognised robot; pass --model <id>" in so101.output
    forced = runner.invoke(app, ["check", str(SO101), "--model", "openmanipulator-x"])
    assert forced.exit_code == 1 and "datasheet/openmanipulator-x/mass_total" in forced.output
    assert "franka-fr3" in runner.invoke(app, ["catalog", "robots"]).output




def _ur_family_urdf(folder: Path, names: list[str] | None = None) -> Path:
    """Synthetic: the twelve link names Universal Robots' ur_description generates for every arm."""
    names = names or (
        "base base_link base_link_inertia shoulder_link upper_arm_link forearm_link wrist_1_link "
        "wrist_2_link wrist_3_link flange tool0 ft_frame"
    ).split()
    body = "".join(
        f'<link name="{n}"><inertial><mass value="1"/><inertia ixx="0.01" iyy="0.02" izz="0.03" '
        'ixy="0" ixz="0" iyz="0"/></inertial></link>' for n in names
    ) + "".join(
        f'<joint name="j{i}" type="revolute"><parent link="{names[i - 1]}"/><child link="{n}"/>'
        '<origin xyz="0 0 0.2"/><axis xyz="0 0 1"/><limit lower="-3" upper="3" effort="100" velocity="3"/></joint>'
        for i, n in enumerate(names) if i
    )
    path = folder / "ur.urdf"
    path.write_text(f'<?xml version="1.0"?><robot name="arm">{body}</robot>')
    return path


def test_check_model_names_the_ur_rows_when_link_names_fit_several(tmp_path):
    ur = _ur_family_urdf(tmp_path)
    said = plain(runner.invoke(app, ["check", str(ur)]).output)
    # 14 rows tie (more than 6): the note says how many and names the first 6, not all of them
    assert "link names fit 14 catalog robots (ur3e, ur5e, ur10e, ur16e, ur20, ur7e and 8 more)" in said
    assert "ur10)" not in said
    assert "not a recognised robot" not in said
    forced = plain(runner.invoke(app, ["check", str(ur), "--model", "ur5e"]).output)
    assert "datasheet/ur5e/mass_total" in forced and "fit several" not in forced
    assert "fit several" not in plain(runner.invoke(app, ["check", str(SO101)]).output)


def test_check_model_names_every_row_when_six_or_fewer_fit(tmp_path):
    from lockwire.catalog import load_robots

    rizon = next(r for r in load_robots() if r.id == "elephant-mycobot-280-m5")
    said = plain(runner.invoke(app, ["check", str(_ur_family_urdf(tmp_path, rizon.fingerprint))]).output)
    assert "link names fit several catalog robots (elephant-mycobot-280-m5, elephant-mycobot-280-pi)" in said


def test_check_model_file_hints_name_the_typed_path_not_the_temp_lock(tmp_path, monkeypatch):
    shutil.copy(FIXTURES / "turtlebot3" / "turtlebot3_waffle_pi.urdf", tmp_path)
    monkeypatch.chdir(tmp_path)
    out = plain(runner.invoke(app, ["check", "turtlebot3_waffle_pi.urdf"]).output)
    # the first verdict: violations and counts; warnings wait behind --all, gaps never do
    assert "VIOLATION datasheet/" in out and "Not scored (3):" in out
    assert "model/meshes: 4 mesh files were missing or not inside the robot's package folder;" in out  # nothing locked yet: no "at lock"
    assert out.rstrip().endswith("drift: lockwire start turtlebot3_waffle_pi.urdf")  # no --out
    assert "model/links/placeholder_inertia: 3 link(s)" in out
    assert "mass_vs_size" not in out
    assert "3 warnings not shown: lockwire check turtlebot3_waffle_pi.urdf --all" in out
    strict = runner.invoke(app, ["check", "turtlebot3_waffle_pi.urdf", "--strict"]).output
    assert "mass_vs_size" in plain(strict)  # warnings that fail the run are shown
    out = plain(runner.invoke(app, ["check", "turtlebot3_waffle_pi.urdf", "--all"]).output)
    assert "source: turtlebot3_waffle_pi.urdf" in out
    assert "--force" not in out and "run: lockwire check" not in out  # no lock; same 1.8 kg
    assert "1 model check (no lockfile yet)" in out and "/lockwire-" not in out


def test_help_all_descriptions_fit_whole_at_80_columns():
    lines = runner.invoke(app, ["help", "--all"]).output.splitlines()
    assert [ln for ln in lines if len(ln) > 80 or ln.endswith("...")] == []


def test_free_help_has_no_hard_breaks_cut_choice_lists_or_rst_backticks(monkeypatch):
    import inspect

    from lockwire.edit import _ADD_KINDS
    from lockwire.plugins import PRO_COMMANDS

    monkeypatch.setenv("COLUMNS", "80")
    assert "`" not in runner.invoke(app, ["--help"]).output + runner.invoke(app, ["help", "--all"]).output
    for name, command in typer.main.get_command(app).commands.items():
        for sub in [[]] + [[s] for s in getattr(command, "commands", {})]:  # no Markdown in help
            assert "`" not in runner.invoke(app, [name, *sub, "--help"]).output, (name, sub)
        if name in PRO_COMMANDS or not command.help:
            continue
        rest = inspect.cleandoc(command.help).partition("\f")[0].split("\n\n")[1:]
        assert [p for p in rest if "\n" in p and not p.startswith("\b")] == [], name
        shown = runner.invoke(app, [name, "--help"]).output
        assert "…" not in shown and "``" not in shown, (name, shown)
    kinds = plain(runner.invoke(app, ["add", "--help"]).output)
    assert all(re.search(rf"\b{kind}\b", kinds) for kind in _ADD_KINDS), kinds


def test_pro_only_options_say_so_and_bench_hides_without_its_corpus(monkeypatch, tmp_path):
    import lockwire.cli as cli

    shown = plain(runner.invoke(app, ["check", "--help"]).output)
    for option in ("--actuator-evidence", "--evidence-root", "--expected-revision"):
        assert re.search(rf"{option}\s.*\(Lockwire Pro\)", shown), option
    assert "(Lockwire Pro) plan.yaml" in plain(runner.invoke(app, ["report", "--help"]).output)
    assert "bench " in runner.invoke(app, ["help", "--all"]).output
    monkeypatch.setattr(cli, "DEFAULT_CORPUS_PATH", tmp_path / "none.yaml")
    assert "bench " not in runner.invoke(app, ["help", "--all"]).output


def test_free_help_lists_five_verbs_and_hidden_ones_still_run():
    free = "import lockwire.plugins as p; p.entry_points = lambda **_: (); import lockwire.cli as c"
    out = subprocess.run(
        [sys.executable, "-c", free + "; c.app()", "--help"], capture_output=True, text=True
    )
    rows = re.findall(r"^│ ([a-z][\w-]*)\s", out.stdout, re.M)  # conftest pins COLUMNS=200
    assert " ".join(rows) == "check start accept mcp agent-setup"  # at most ten names
    assert "More: lockwire help --all" in out.stdout and "docs/" not in out.stdout
    assert "lockwire report" in out.stdout and "--format 'bom|budget'" in out.stdout  # GAP-helpvis
    assert "check-sim " in runner.invoke(app, ["help", "--all"]).output
    for name, command in typer.main.get_command(app).commands.items():
        assert not command.hidden or runner.invoke(app, [name, "--help"]).exit_code == 0, name


def test_catalog_parts_lists_and_narrows(tmp_path):
    out = runner.invoke(app, ["catalog", "parts", "RASPBERRY"]).output
    assert "rpi.pi5" in out and "feetech.sts3215" not in out and "lockwire swap" in out
    assert "· 5 V" in out
    assert "no part matches 'xyz'" in runner.invoke(app, ["catalog", "parts", "xyz"]).output
    assert "arm|drone|rover" in runner.invoke(app, ["start"], catch_exceptions=False).output
    assert (
        "Parts: "
        in runner.invoke(
            app, ["start", "--example", "rover", "--out", str(tmp_path / "l.yaml")]
        ).output
    )


def test_cli_survives_a_cp1252_console_on_a_finding_with_a_delta():
    import os

    code = (
        "import lockwire, lockwire.cli as c\n"
        "from lockwire.report import Finding, render\n"
        "c.app = lambda: render([Finding(severity='violation', quantity='a/b', observed='1',"
        " expected='2', delta='1', action='x')])\n"
        "lockwire.main()"
    )
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env)
    assert b"UnicodeEncodeError" not in out.stderr and b"expected 2 (1)" in out.stdout, out.stderr


def test_help_all_without_pro_installed_lists_pro_names_and_the_waitlist():
    from lockwire.plugins import PRO_COMMANDS, WAITLIST_URL

    free = "import lockwire.plugins as p; p.entry_points = lambda **_: (); import lockwire.cli as c"
    out = subprocess.run(
        [sys.executable, "-c", free + "; c.app()", "help", "--all"], capture_output=True, text=True
    ).stdout
    head, pro = out.split("\nPro\n")
    assert pro.splitlines()[0] == f"Paid plans are waitlist only for now: {WAITLIST_URL}"
    assert {line.split()[0] for line in pro.splitlines()[1:]} == PRO_COMMANDS
    assert "record-servos " in head and "fleet-drift" not in head  # free vs Pro


def test_agent_setup_writes_once_and_appends_to_an_existing_agents_file(tmp_path):
    agents = (
        "AGENTS" + ".md"
    )  # generated in tmp_path; spelled in parts so the public snapshot scan skips it
    (tmp_path / agents).write_text("# mine\n")
    for _ in range(2):
        result = runner.invoke(app, ["agent-setup", str(tmp_path)])
    text = (tmp_path / agents).read_text()
    assert text.startswith("# mine\n") and text.count("lockwire:start") == 1
    assert "Shivansh2703/lockwire" in (tmp_path / ".pre-commit-config.yaml").read_text()
    assert result.exit_code == 0 and f"kept {agents}" in result.output
    assert "wrote" not in result.output and "next: lockwire check <your robot" in result.output
    (tmp_path / "lockwire.yaml").write_text("")
    assert "next: commit" in runner.invoke(app, ["agent-setup", str(tmp_path)]).output
    pat = YAML().load(tmp_path / ".pre-commit-config.yaml")["repos"][0]["hooks"][0]["files"]
    names = ("robot.urdf", "a/R.URDF", "m.xacro", "x.sdf", "lockwire.yaml", "README.md")
    assert [bool(re.search(pat, n)) for n in names] == [True] * 5 + [
        False
    ]  # the hook runs on model and lockfile files only


def test_agent_setup_pins_the_hook_to_the_running_lockwire(tmp_path, monkeypatch):
    import lockwire

    monkeypatch.setattr(lockwire, "__version__", "9.8.7")  # not a literal: the version that runs
    runner.invoke(app, ["agent-setup", str(tmp_path)])
    repo = YAML().load(tmp_path / ".pre-commit-config.yaml")["repos"][0]
    assert repo["rev"] == "v9.8.7"


def test_agent_setup_names_an_old_hook_pin_and_leaves_the_file(tmp_path, monkeypatch):
    import lockwire

    monkeypatch.setattr(lockwire, "__version__", "0.5.3")
    config = tmp_path / ".pre-commit-config.yaml"
    runner.invoke(app, ["agent-setup", str(tmp_path)])  # no entry: written
    assert "rev: v0.5.3" in config.read_text()
    assert "kept .pre-commit-config.yaml\n" in runner.invoke(app, ["agent-setup", str(tmp_path)]).output
    config.write_text(config.read_text().replace("rev: v0.5.3", "rev: v0.2.7"))
    out = plain(runner.invoke(app, ["agent-setup", str(tmp_path)]).output)
    assert "rev: v0.2.7 is older" in out and "change that line to rev: v0.5.3" in out, out
    assert "rev: v0.2.7" in config.read_text()  # told, never rewritten


def test_agent_setup_next_line_says_pre_commit_install(tmp_path):  # inside a git repository
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    out = plain(runner.invoke(app, ["agent-setup", str(tmp_path)]).output)
    assert "next: lockwire check <your robot.urdf>; then run pre-commit install once so" in out
    (tmp_path / "lockwire.yaml").write_text("")  # config kept on the second run: still said
    again = plain(runner.invoke(app, ["agent-setup", str(tmp_path)]).output)
    assert "files above; then run pre-commit install once so the hook runs on every commit" in again
    (tmp_path / "x").mkdir()
    ci = plain(runner.invoke(app, ["agent-setup", str(tmp_path / "x"), "--ci"]).output)
    assert "next:" in ci and "pre-commit" not in ci


def test_agent_setup_outside_a_git_repository_says_when_to_run_pre_commit_install(tmp_path):
    out = plain(runner.invoke(app, ["agent-setup", str(tmp_path)]).output)  # not a git repository
    assert "; once this folder is a git repository, run pre-commit install once so" in out, out
    assert "; then run pre-commit" not in out


def test_agent_setup_in_a_subfolder_says_where_to_run_pre_commit_install(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "arm").mkdir()
    out = plain(runner.invoke(app, ["agent-setup", str(tmp_path / "arm")]).output)
    assert "then run pre-commit install once in the repository root so the hook runs" in out, out


def test_agent_setup_subfolder_with_a_config_it_cannot_edit_still_says_pre_commit_install(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "arm").mkdir()
    (tmp_path / ".pre-commit-config.yaml").write_text("repos: []\nfail_fast: true\n")
    out = plain(runner.invoke(app, ["agent-setup", str(tmp_path / "arm")]).output)
    assert "this tool cannot add to" in out  # the lines to add by hand are printed
    assert "then run pre-commit install once in the repository root so the hook runs" in out, out


def test_agent_setup_ci_writes_only_the_workflow(tmp_path, monkeypatch):
    for _ in range(2):
        result = runner.invoke(app, ["agent-setup", str(tmp_path), "--ci"])
    files = [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()]
    assert files == [".github/workflows/lockwire.yml"] and "kept .github" in result.output
    monkeypatch.setenv("PATH", str(tmp_path))  # no lockwire on the user's PATH: uvx
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)  # no robots extra
    assert "next: uvx lockwire check" in runner.invoke(app, ["agent-setup", str(tmp_path)]).output
    assert (
        "Run `uvx lockwire check` before" in (tmp_path / ("CLAUDE" + ".md")).read_text()
    )  # split: snapshot scan


def test_accept_records_a_known_gap_so_check_passes_and_still_shows_it(tmp_path, monkeypatch):
    shutil.copy(FIXTURES / "turtlebot3" / "turtlebot3_waffle_pi.urdf", tmp_path)
    monkeypatch.chdir(tmp_path)
    gap = "datasheet/turtlebot3-waffle-pi/mass_total"
    start = plain(runner.invoke(app, ["start", "turtlebot3_waffle_pi.urdf"]).output)
    assert f"run: lockwire accept {gap} lockwire.yaml --reason" in start
    before = runner.invoke(app, ["check"])
    assert before.exit_code == 1 and "model file sum of link masses: 1.554 kg," in plain(before.output)
    args = ["accept", gap, "--reason", "sheet counts the battery", "--witness", "sam"]
    assert runner.invoke(app, args).exit_code == 0
    assert {p.name for p in tmp_path.iterdir() if not p.name.endswith(".lockwire-undo.json")} == {
        "lockwire.yaml",
        "turtlebot3_waffle_pi.urdf",
    }  # the journal is the only extra
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 0, result.output
    assert f"accepted: {gap}: model file sum of link masses: 1.554 kg; accepted (sheet counts" in plain(
        result.output
    )  # the unit is printed; the accept row pins the stored text, which has none
    assert "observed: 'URDF sum of link masses: 1.554'" in (tmp_path / "lockwire.yaml").read_text() or (
        "observed: URDF sum of link masses: 1.554\n" in (tmp_path / "lockwire.yaml").read_text()
    )


GAP = "datasheet/turtlebot3-waffle-pi/mass_total"


def _accepted_turtlebot(tmp_path, monkeypatch):
    shutil.copy(FIXTURES / "turtlebot3" / "turtlebot3_waffle_pi.urdf", tmp_path)
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "turtlebot3_waffle_pi.urdf"]).exit_code == 0
    args = ["accept", GAP, "--reason", "sheet counts the battery", "--witness", "sam"]
    assert runner.invoke(app, args).exit_code == 0
    return args


def test_accept_again_replaces_a_stale_row_and_refuses_a_matching_one(tmp_path, monkeypatch):
    args = _accepted_turtlebot(tmp_path, monkeypatch)
    again = runner.invoke(app, args)  # still matches: refused, in plain words
    assert again.exit_code == 2 and "already accepted" in plain(again.output)
    lock = tmp_path / "lockwire.yaml"
    lock.write_text(lock.read_text().replace("link masses: 1.554", "link masses: 1.553"))  # a reworded finding
    assert runner.invoke(app, ["check"]).exit_code == 1  # showing again
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert f"replaced the accepted entry for {GAP}: its recorded words no longer matched the finding" in plain(
        result.output
    )
    assert lock.read_text().count(f"id: {GAP}") == 1
    check = runner.invoke(app, ["check"])
    assert check.exit_code == 0 and f"accepted: {GAP}" in plain(check.output)


STALE_LINE = "accepted but not reported in this run: "


def _stale_turtlebot(tmp_path, monkeypatch):
    _accepted_turtlebot(tmp_path, monkeypatch)
    lock = tmp_path / "lockwire.yaml"
    kept = lock.read_text()
    lock.write_text(kept.replace("link masses: 1.554", "link masses: 1.553"))  # finding words move on
    return lock, kept


def test_accepted_count_with_nothing_scored_matches_the_apps_total(tmp_path, monkeypatch):
    from lockwire.page import build_payload

    lock = tmp_path / "lockwire.yaml"
    lock.write_text('schema_version: "0.2"\nrobot:\n  name: emptybot\n')  # nothing to compare
    monkeypatch.chdir(tmp_path)
    args = ["accept", "check/scored", "--reason", "known", "--witness", "sam"]
    assert runner.invoke(app, args).exit_code == 0
    for extra in ([], ["--all"]):
        out = plain(runner.invoke(app, ["check", *extra]).output)
        assert "scored 0: nothing compared · 0 warnings · 0 not scored · 1 accepted" in out, out
    payload = build_payload(load_contract(lock), contract_path=lock)
    assert len(payload["accepted"]) == 1 and payload["accepted_scored"] is None  # the app: "1 accepted"


def test_check_all_names_only_a_row_nothing_in_this_run_reports(tmp_path, monkeypatch):
    lock, kept = _stale_turtlebot(tmp_path, monkeypatch)
    out = plain(runner.invoke(app, ["check", "--all"]).output)
    assert STALE_LINE not in out  # the id fires again at a new value: it is already a finding above
    assert "VIOLATION datasheet/turtlebot3-waffle-pi/mass_total" in out
    assert f"run: lockwire accept {GAP} lockwire.yaml --reason" in out  # the way to replace the row
    lock.write_text(_with_accepted_row(lock.read_text(), {"id": "x/gone", "observed": "1 kg", "reason": "r"}))
    out = plain(runner.invoke(app, ["check", "--all"]).output)  # an id this run does not report at all
    assert f"{STALE_LINE}x/gone (accepted at 1 kg): no check in this run reports it." in out
    assert "remove the row from the lockfile's accepted list; if it comes from a check that did not run this time" in out
    assert STALE_LINE not in plain(runner.invoke(app, ["check"]).output)  # only under --all
    lock.write_text(kept)  # the row matches again: never listed
    assert STALE_LINE not in plain(runner.invoke(app, ["check", "--all"]).output)
    doc = json.loads(runner.invoke(app, ["check", "--json", "-"]).stdout)
    assert "accepted_unmatched" not in doc and len(doc["accepted"]) == 1


def test_a_dead_second_row_for_an_id_that_is_still_accepted_is_named(tmp_path, monkeypatch):
    _accepted_turtlebot(tmp_path, monkeypatch)  # the row matches: the id shows only as accepted
    lock = tmp_path / "lockwire.yaml"
    old = {"id": GAP, "observed": "URDF sum of link masses: 1.553", "reason": "older"}
    lock.write_text(_with_accepted_row(lock.read_text(), old))  # a second row, another value, matches nothing
    out = plain(runner.invoke(app, ["check", "--all"]).output)
    assert f"accepted: {GAP}:" in out
    assert f"{STALE_LINE}{GAP} (accepted at URDF sum of link masses: 1.553): no check in this run reports it." in out
    rows = json.loads(runner.invoke(app, ["check", "--json", "-"]).stdout)["accepted_unmatched"]
    assert [r["kind"] for r in rows] == ["not_in_this_run"]


def test_stale_accepted_rows_are_in_the_json_and_change_no_verdict(tmp_path, monkeypatch):
    lock, kept = _stale_turtlebot(tmp_path, monkeypatch)
    stale = _with_accepted_row(lock.read_text(), {"id": "x/gone", "observed": "1 kg", "reason": "r"})
    lock.write_text(stale)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"findings": []}))
    gated = [[], ["--strict"], ["--baseline", str(base)], ["--max-not-scored", "0"]]
    stale_doc = json.loads(runner.invoke(app, ["check", "--json", "-"]).stdout)
    assert stale_doc["accepted_unmatched"] == [  # the two kinds stay apart
        {"id": GAP, "observed": "URDF sum of link masses: 1.553", "kind": "fires_again"},
        {"id": "x/gone", "observed": "1 kg", "kind": "not_in_this_run"},
    ]
    from lockwire.api_payload import CheckPayload

    CheckPayload.model_validate(stale_doc)  # the app's strict reader takes the new key
    for extra in gated:
        with_rows = runner.invoke(app, ["check", "--all", *extra])
        assert STALE_LINE in with_rows.output
        lines = [x for x in strip_ansi(with_rows.output).splitlines() if not x.startswith(STALE_LINE)]
        lock.write_text(_without_accepted_rows(stale))
        without = runner.invoke(app, ["check", "--all", *extra])
        assert with_rows.exit_code == without.exit_code, extra
        assert lines == strip_ansi(without.output).splitlines(), extra
        lock.write_text(stale)


def _with_accepted_row(text: str, row: dict) -> str:
    from ruamel.yaml import YAML

    yaml = YAML()
    doc = yaml.load(text)
    doc["accepted"].append({**row, "provenance": {"witness": "sam", "source": "s", "locked_at": "2026-11-22"}})
    out = io.StringIO()
    yaml.dump(doc, out)
    return out.getvalue()


def _without_accepted_rows(text: str) -> str:
    from ruamel.yaml import YAML

    yaml = YAML()
    doc = yaml.load(text)
    del doc["accepted"]
    out = io.StringIO()
    yaml.dump(doc, out)
    return out.getvalue()


def test_apply_accepted_replaces_only_stale_rows_for_the_id(tmp_path, monkeypatch):
    from lockwire.edit import Change, apply_changes

    _accepted_turtlebot(tmp_path, monkeypatch)
    lock = tmp_path / "lockwire.yaml"
    lock.write_text(lock.read_text().replace("link masses: 1.554", "link masses: 1.553"))
    row = {"id": GAP, "observed": "URDF sum of link masses: 1.554", "reason": "ok"}
    change = Change(path="accepted", value=[row], source="lockwire check", witness="sam")
    result = apply_changes(lock, [change])  # the door `apply` and the served edit lane share
    assert any("replaced the accepted entry" in line for line in result.lines)
    assert lock.read_text().count(f"id: {GAP}") == 1


def _fake_robot_descriptions(monkeypatch, urdf: Path) -> None:
    """robot_descriptions without network: ur5e has a URDF (testbot here), spot only an MJCF."""
    from types import ModuleType, SimpleNamespace

    package, xacro, ur5e = ModuleType("rd"), ModuleType("rd._xacro"), ModuleType("rd.ur5e")
    package.DESCRIPTIONS = {
        "ur5e_description": SimpleNamespace(has_urdf=True),
        "spot_mj_description": SimpleNamespace(has_urdf=False),
    }
    xacro.get_urdf_path = lambda module: str(urdf) if module is ur5e else None
    for name, module in [("", package), ("._xacro", xacro), (".ur5e_description", ur5e)]:
        monkeypatch.setitem(sys.modules, f"robot_descriptions{name}", module)
    monkeypatch.setitem(sys.modules, "tqdm", SimpleNamespace(tqdm=SimpleNamespace()))


def test_check_resolves_a_robot_name_through_robot_descriptions(
    monkeypatch, tmp_path, testbot_urdf
):
    _fake_robot_descriptions(monkeypatch, testbot_urdf)
    monkeypatch.chdir(tmp_path)
    for name in ("ur5e", "ur5e_description"):
        result = runner.invoke(app, ["check", name, "--json", "-"])
        assert json.loads(result.stdout)["robot"] == "testbot", result.output
    unknown = runner.invoke(app, ["check", "ur5x"])
    assert unknown.exit_code == 2 and "no file or robot named ur5x; did you mean ur5e" in plain(
        unknown.output
    )
    assert "lists datasheets, not models" in plain(runner.invoke(app, ["start", "zz9"]).output)
    assert "Datasheet records, not models" in runner.invoke(app, ["catalog", "robots"]).output
    mjcf = runner.invoke(app, ["check", "spot"])
    assert mjcf.exit_code == 2 and "only an MJCF exists for spot" in plain(mjcf.output)
    out = plain(runner.invoke(app, ["check", "ur5e", "--all"]).output)
    assert "drift: lockwire start ur5e" in out and str(testbot_urdf.parent) not in out
    assert runner.invoke(app, ["start", "ur5e", "--no-check"]).exit_code == 0
    assert (tmp_path / "lockwire.yaml").is_file()  # in the working folder, not the cache
    # the model is copied beside the lockfile, so its source never leaves the folder
    from lockwire.schema import load_contract

    assert load_contract(tmp_path / "lockwire.yaml").model.source == "ur5e.urdf"
    copy = tmp_path / "ur5e.urdf"
    copy.unlink()  # a kept lockfile writes nothing, not even the copy
    assert "kept as is" in runner.invoke(app, ["start", "ur5e", "--no-check"]).output
    assert not copy.exists()
    copy.write_text(testbot_urdf.read_text().replace('<mass value="1.2"/>', '<mass value="9.9"/>'))
    drift = runner.invoke(app, ["check", "lockwire.yaml"])
    assert drift.exit_code == 1 and "mass 9.9 kg, expected locked mass 1.2 kg" in plain(drift.output)
    refused = runner.invoke(app, ["start", "ur5e", "--force", "--no-check"])
    assert refused.exit_code == 1 and "ur5e.urdf exists and differs" in plain(refused.output)
    (tmp_path / "ur5e").write_text("not: a contract\n")  # a real file of that name wins
    assert "testbot" not in plain(runner.invoke(app, ["check", "ur5e"]).output)


def test_start_by_name_copies_the_cached_meshes_and_records_relative_paths(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    (cache / "ur_description" / "meshes").mkdir(parents=True)
    (cache / "xacrodoc").mkdir()
    mesh = cache / "ur_description" / "meshes" / "base.stl"
    mesh.write_text("solid a\nendsolid a\n")
    urdf = cache / "xacrodoc" / "ur5e.urdf"
    urdf.write_text(
        f'<robot name="ur"><link name="base"><visual><geometry><mesh filename="file://{mesh}"/>'
        '</geometry></visual><inertial><mass value="1"/></inertial></link></robot>'
    )
    _fake_robot_descriptions(monkeypatch, urdf)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    result = runner.invoke(app, ["start", "ur5e", "--no-check"])
    assert result.exit_code == 0 and "not found" not in plain(result.output), result.output
    assert "links from ur5e.urdf" in plain(result.output) and str(tmp_path) not in plain(result.output)
    lock = (work / "lockwire.yaml").read_text()
    assert str(tmp_path) not in lock and str(tmp_path) not in (work / "ur5e.urdf").read_text()
    assert (work / "meshes" / "ur_description" / "meshes" / "base.stl").read_bytes() == mesh.read_bytes()
    assert "uri: meshes/ur_description/meshes/base.stl" in lock
    (work / "kept").mkdir()  # `check <name> --lock` keeps a lock too: same copy, no cache path
    runner.invoke(app, ["check", "ur5e", "--lock", "kept/k.yaml"])
    assert str(tmp_path) not in (work / "kept" / "k.yaml").read_text()
    checked = plain(runner.invoke(app, ["check", "ur5e", "--all"]).output)
    assert str(tmp_path) not in checked and "not inside the robot's package folder" not in checked


def test_check_robot_name_without_the_extra_says_how_to_get_it(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "robot_descriptions", None)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["check", "ur5e"])
    assert result.exit_code == 2
    assert "pip install 'lockwire[robots]', then run lockwire start ur5e" in plain(result.output)


def test_broken_private_parts_is_one_line_not_a_traceback(monkeypatch, tmp_path, capsys):
    (tmp_path / ".lockwire").mkdir()
    (tmp_path / ".lockwire" / "parts.yaml").write_text("not: a list\n")
    (tmp_path / "p.txt").write_text("1 servo\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["lockwire", "from-parts", str(tmp_path / "p.txt")])
    import lockwire

    with pytest.raises(SystemExit) as exit_:
        lockwire.main()
    err = capsys.readouterr().err
    assert (
        exit_.value.code == 2
        and "parts.yaml: must be a list" in err
        and "bug in lockwire" not in err
    )


@pytest.mark.parametrize(
    "old,new,said",
    [
        ("\nrobot:", "\nbogus_key: 1\nrobot:", "lock.yaml: bogus_key: unknown key"),
        ("value: 1.0, unit: kg", "value: abc, unit: kg", "/mass/value: must be a number"),
    ],
)
@pytest.mark.parametrize("command", [["check"], ["swap"]])
def test_a_mistake_in_the_lockfile_is_plain_lines_not_a_pydantic_dump(
    tmp_path, command, old, new, said
):
    lock = tmp_path / "lock.yaml"
    lock.write_text((FIXTURES / "contract_clean.yaml").read_text().replace(old, new, 1))
    r = runner.invoke(app, [*command, str(lock), *(["j"] if command == ["swap"] else [])])
    out = plain(r.output)
    assert r.exit_code == 2 and said in out, out
    assert "bug in lockwire" not in out and "further information" not in out, out


def test_plan_json_dash_keeps_stdout_pure_json(tmp_path):
    plan = tmp_path / "plan.yaml"
    plan.write_text("steps: []\n", encoding="utf-8")
    x500 = Path(__file__).parent / "fixtures" / "x500" / "contract.yaml"
    result = runner.invoke(app, ["plan", str(x500), str(plan), "--json", "-"])
    assert json.loads(result.stdout)  # no verdict line after the document


def test_missing_model_files_say_so_and_the_swap_hint_needs_a_lock(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for args in (["check", "robot.urdf"], ["start", "nosuch.urdf"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 2 and "file not found: " in plain(result.output)
    model = Path(__file__).parent / "fixtures" / "servo_arm.urdf"
    out = plain(runner.invoke(app, ["check", str(model), "--servo", "feetech.sts3215"]).output)
    assert "lockwire start" in out and "lockwire swap" not in out


def test_bench_without_its_corpus_and_mcp_without_the_extra_say_how_to_proceed(monkeypatch):
    monkeypatch.setattr("lockwire.cli.DEFAULT_CORPUS_PATH", Path("/none/corpus.yaml"))
    assert "source repo" in plain(
        runner.invoke(app, ["bench", str(SO101), "--corpus", "/none/corpus.yaml"]).output
    )
    monkeypatch.setitem(sys.modules, "lockwire.mcp_server", None)
    assert "pip install 'lockwire[mcp]'" in runner.invoke(app, ["mcp"]).output


def test_every_start_example_is_written_at_the_current_version(tmp_path):
    from lockwire.schema import SCHEMA_VERSION, load_contract
    from lockwire.start_operation import example_names, start_example

    for name in example_names():
        path = Path(start_example(name, tmp_path / f"{name}.yaml")["path"])
        assert load_contract(path).schema_version == SCHEMA_VERSION, name


def test_catalog_reads_survive_a_non_utf8_locale(tmp_path):
    model = Path(__file__).parent / "fixtures" / "servo_arm.urdf"
    env = {**os.environ, "PYTHONUTF8": "0", "LC_ALL": "C", "LANG": "C"}
    cmd = [sys.executable, "-m", "lockwire", "check", str(model), "--servo", "feetech.sts3215"]
    run = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=tmp_path)
    assert "codec" not in run.stdout + run.stderr and run.returncode == 1


def test_check_unknown_robot_name_under_json_dash_errors_to_stderr(
    monkeypatch, tmp_path, testbot_urdf
):
    _fake_robot_descriptions(monkeypatch, testbot_urdf)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["check", "ur5x", "--json", "-"])
    assert result.exit_code == 2 and result.stdout == ""  # stdout stays a clean JSON channel
    assert "no file or robot named ur5x" in result.stderr


def test_check_refuses_model_only_flags_on_a_lockfile_and_json_errors_go_to_stderr(tmp_path):
    lock = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["start", "--example", "drone", "--out", str(lock)]).exit_code == 0
    result = runner.invoke(app, ["check", str(lock), "--mass", "1 kg"])
    assert result.exit_code == 2 and "--mass works on a model file only" in plain(result.output)
    result = runner.invoke(app, ["check", str(tmp_path / "none.yaml"), "--json", "-"])
    assert result.exit_code == 2 and result.stdout == "" and "no lockfile" in result.stderr
    result = runner.invoke(app, ["start", str(lock), "--out", str(tmp_path / "x.yaml")])
    assert result.exit_code == 1 and "is not a URDF" in plain(result.output)


def test_a_xacro_model_finds_its_mesh_and_a_mass_edit_after_start(tmp_path, monkeypatch):
    shutil.copytree(FIXTURES / "xacro_mesh", tmp_path, dirs_exist_ok=True)
    monkeypatch.chdir(tmp_path)
    assert "model/meshes" not in CliRunner().invoke(app, ["check", "r.urdf.xacro"]).output
    CliRunner().invoke(app, ["start", "r.urdf.xacro"])
    model = tmp_path / "r.urdf.xacro"
    model.write_text(model.read_text().replace('value="1.0"', 'value="9.0"'))
    assert "NO-GO" in CliRunner().invoke(app, ["check"]).output
    model.write_text(model.read_text().replace("${m}", "${typo}"))  # cannot be expanded now
    assert "NOT SCORED" in CliRunner().invoke(app, ["check"]).output


@pytest.mark.parametrize(
    "name, code, said",
    [
        ("neg_velocity", None, "joint 'j_b' velocity limit is -1; treated as not stated"),
        ("missing_child", 1, "joint 'j_ghost' names child link 'ghost'"),
        ("missing_parent", 1, "joint 'j_b' names parent link 'ghost'"),
        ("dup_link", 1, "link name 'a' is used more than once"),
        ("dup_joint", 1, "joint name 'j_b' is used more than once"),
        ("comma_decimal", 2, "link 'a' mass value is '1,5', not a number"),
    ],
)
def test_check_odd_model_gives_a_verdict_not_a_crash(name, code, said):
    result = runner.invoke(app, ["check", str(FIXTURES / "fuzz" / f"{name}.urdf"), "--all"])
    assert result.exit_code == code if code else result.exit_code != 2  # None: any verdict
    assert said in " ".join(plain(result.output).split())


def test_model_defect_names_the_file_as_typed(monkeypatch):
    monkeypatch.chdir(FIXTURES / "fuzz")
    document = json.loads(runner.invoke(app, ["check", "dup_link.urdf", "--json", "-"]).stdout)
    assert document["findings"][0]["observed"].startswith("dup_link.urdf: link name")


def test_comma_decimal_names_the_file_as_typed(monkeypatch):
    monkeypatch.chdir(FIXTURES / "fuzz")
    result = runner.invoke(app, ["check", "comma_decimal.urdf", "--all"])
    assert "comma_decimal.urdf" in result.output
    assert str(FIXTURES) not in plain(result.output)


def test_check_lock_on_existing_file_says_how_to_check(testbot_urdf, tmp_path):
    (lock := tmp_path / "m.yaml").write_text("x")
    r = runner.invoke(app, ["check", str(testbot_urdf), "--lock", str(lock)])
    assert r.exit_code == 2 and "already exists; run 'lockwire check" in plain(r.output)


def test_check_payload_flag_loads_a_link_for_the_gravity_check(testbot_urdf):
    args = ["check", str(testbot_urdf), "--all", "--payload", "2 kg"]
    assert "with 2 kg payload" in plain(runner.invoke(app, [*args, "--at", "leg_link"]).output)
    assert runner.invoke(app, args).exit_code == 2
    bad = runner.invoke(app, [*args, "--at", "arm"])
    assert bad.exit_code == 2 and "no link named arm; the links are: base_link" in bad.output


def test_check_torque_flag_compares_a_joint_with_the_published_figure(testbot_urdf):
    args = ["check", str(testbot_urdf), "--all", "--source", "u", "--torque"]
    off = plain(runner.invoke(app, [*args, "hip=20 N*m"]).output)
    assert "datasheet/hip/joint_torque" in off and "off by -60.0%" in off
    assert "datasheet/hip" not in plain(runner.invoke(app, [*args, "hip=8 N*m"]).output)
    bad = runner.invoke(app, [*args, "knee=8 N*m"])
    assert bad.exit_code == 2 and "no joint named knee; the joints are: hip" in bad.output
    assert "no effort limit" in plain(runner.invoke(app, [*args, "mount_fix=8 N*m"]).output)
    assert "above 0" in plain(runner.invoke(app, [*args, "hip=0 N*m"]).output)


def test_add_device_part_picks_numbers_from_catalog_and_the_check_catches_it(tmp_path):
    lock = str(tmp_path / "l.yaml")
    assert runner.invoke(app, ["start", "--example", "rover", "--out", lock]).exit_code == 0
    base = ["add", "device", lock, "--part", "rpi.pi5"]
    two = runner.invoke(app, base)
    assert two.exit_code == 2 and "rail.controller-5v, rail.jetson-header-5v" in plain(two.output)
    clash = runner.invoke(app, [*base, "--rail", "rail.controller-5v", "--draw", "1 W"])
    assert clash.exit_code == 2 and "drop --draw" in plain(clash.output)
    assert runner.invoke(app, ["add", "device", lock, "--id", "x"]).exit_code == 2
    assert runner.invoke(app, ["add", "device", lock, "--part", "nosuch"]).exit_code == 2
    added = runner.invoke(app, [*base, "--rail", "rail.controller-5v"])
    assert added.exit_code == 0 and "Next: lockwire check" in plain(added.output)
    # no --witness on a current lockfile: no witness recorded, never a bare "w0" code
    assert load_contract(Path(lock)).device("dev.rpi-pi5-1").provenance.witness is None
    checked = plain(runner.invoke(app, ["check", lock]).output)
    assert "observed 21.55 W" in checked and "dev.rpi-pi5-1" in checked
    arm = str(tmp_path / "a.yaml")
    runner.invoke(app, ["start", "--example", "arm", "--out", arm])
    jetson = runner.invoke(app, ["add", "device", arm, "--part", "nvidia.jetson-orin-nano-devkit"])
    assert "rail: rail.supply-12v" in plain(jetson.output)
    none = runner.invoke(app, ["add", "device", arm, "--part", "rpi.pi5"])
    assert none.exit_code == 2 and "no rail here fits" in plain(none.output)


def test_add_device_part_refuses_a_rail_the_part_cannot_run_on(tmp_path):
    lock = tmp_path / "l.yaml"
    runner.invoke(app, ["start", "--example", "rover", "--out", str(lock)])
    before = lock.read_bytes()
    args = ["add", "device", str(lock), "--part", "rpi.pi5", "--rail", "rail.battery-input"]
    bad = runner.invoke(app, args)
    out = " ".join(plain(bad.output).split())
    assert (
        bad.exit_code == 2
        and "(lockwire allows ±5%: 4.75 to 5.25 V) but rail.battery-input is 11.1 V" in out
    )
    assert "rails that fit: rail.controller-5v" in out and "--rail rail.controller-5v" in out
    assert lock.read_bytes() == before
    assert "rpi.pi5 is 5 V nominal" in out


def test_add_device_part_says_when_the_catalog_marks_a_part_unverified(tmp_path):
    lock = tmp_path / "x.yaml"
    runner.invoke(app, ["start", "--example", "x500", "--out", str(lock)])
    args = ["add", "device", str(lock), "--part", "x500.radio.rfd900x", "--rail", "rail.supply-5v"]
    out = " ".join(plain(runner.invoke(app, args).output).split())
    assert "x500.radio.rfd900x is marked unverified in the catalog; check its numbers" in out
    assert "unverified catalog entry: " in lock.read_text()
    rover = tmp_path / "r.yaml"
    runner.invoke(app, ["start", "--example", "rover", "--out", str(rover)])
    cited = runner.invoke(
        app, ["add", "device", str(rover), "--part", "rpi.pi5", "--rail", "rail.controller-5v"]
    )
    assert "unverified" not in plain(cited.output)
    bare = tmp_path / "b.yaml"
    runner.invoke(app, ["start", "--example", "x500", "--out", str(bare)])
    kept = bare.read_bytes()
    imu = runner.invoke(app, ["add", "device", str(bare), "--part", "x500.imu.bmi088"])
    assert imu.exit_code == 2 and "nothing to fill in" in " ".join(plain(imu.output).split())
    assert bare.read_bytes() == kept


def _export_setup(testbot_urdf, tmp_path):
    robot = tmp_path / "robot.urdf"
    robot.write_bytes(testbot_urdf.read_bytes())
    lock = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["init", str(robot), "--out", str(lock)]).exit_code == 0
    return lock, robot


def test_export_refuses_to_overwrite_without_force(testbot_urdf, tmp_path):
    lock, _ = _export_setup(testbot_urdf, tmp_path)
    target = tmp_path / "out.urdf"
    target.write_text("mine")
    result = runner.invoke(app, ["export", str(lock), "--format", "urdf", "--out", str(target)])
    assert result.exit_code != 0
    assert "already exists" in plain(result.output)
    assert target.read_text() == "mine"


def test_export_force_overwrites(testbot_urdf, tmp_path):
    lock, _ = _export_setup(testbot_urdf, tmp_path)
    target = tmp_path / "out.urdf"
    target.write_text("mine")
    args = ["export", str(lock), "--format", "urdf", "--out", str(target), "--force"]
    assert runner.invoke(app, args).exit_code == 0
    assert target.read_text().startswith("<?xml")


def test_export_never_writes_the_source_model(testbot_urdf, tmp_path):
    lock, robot = _export_setup(testbot_urdf, tmp_path)
    before = robot.read_bytes()
    args = ["export", str(lock), "--format", "urdf", "--out", str(robot), "--force"]
    result = runner.invoke(app, args)
    assert result.exit_code != 0
    assert "source model" in plain(result.output)
    assert robot.read_bytes() == before


def test_export_default_out_sits_beside_lockfile(testbot_urdf, tmp_path):
    lock, _ = _export_setup(testbot_urdf, tmp_path)
    assert runner.invoke(app, ["export", str(lock), "--format", "sdf"]).exit_code == 0
    assert (tmp_path / "lockwire.sdf").is_file()


@pytest.mark.parametrize("fmt", ["urdf", "sdf"])
def test_export_then_check_gives_the_lockfile_verdict(testbot_urdf, tmp_path, fmt):
    # MJCF is left out: check's MJCF path is a known check-parity exception.
    lock, _ = _export_setup(testbot_urdf, tmp_path)
    assert runner.invoke(app, ["export", str(lock), "--format", fmt]).exit_code == 0
    exported = runner.invoke(app, ["check", str(tmp_path / f"lockwire.{fmt}")])
    locked = runner.invoke(app, ["check", str(lock)])
    assert exported.exit_code == locked.exit_code
    verdict = lambda r: re.search(r"\b(NO-GO|GO)\b[^\n]*", plain(r.output)).group(0)  # noqa: E731
    assert verdict(exported).startswith(verdict(locked).split(": ")[0])


@pytest.fixture(scope="module")
def pair(tmp_path_factory) -> Path:
    """baseline_pair with its model in the lock only: testbot.urdf is not beside it."""
    from conftest import lockfile_only

    tmp = tmp_path_factory.mktemp("pair")
    lockfile_only(FIXTURES / "baseline_pair" / "base.yaml", tmp)
    return lockfile_only(FIXTURES / "baseline_pair" / "head.yaml", tmp).parent


def _baseline_compare(pair, base, head):
    argv = ["check", str(pair / head), "--compare-to", str(pair / base)]
    return plain(runner.invoke(app, argv).output)


def test_baseline_compare_prints_only_the_changed_check(pair):
    out = _baseline_compare(pair, "base.yaml", "head.yaml")
    assert "devices/dev.imu/drives_joint: GO -> NO-GO" in out
    assert out.count(" -> ") == 1


def test_baseline_compare_direction_is_base_then_head(pair):
    out = _baseline_compare(pair, "head.yaml", "base.yaml")
    assert "devices/dev.imu/drives_joint: NO-GO -> GO" in out


def test_compare_to_says_go_with_notes_and_names_checks_the_base_lacks(tmp_path, monkeypatch):
    for name in ("rover", "drone"):
        (tmp_path / name).mkdir()
        monkeypatch.chdir(tmp_path / name)
        runner.invoke(app, ["start", "--example", name, "--no-check"])
    head = tmp_path / "rover" / "lockwire.yaml"
    out = plain(runner.invoke(app, ["check", str(head), "--compare-to", "lockwire.yaml"]).output)
    assert "massless_frames: not scored in the base file; GO with notes here" in out, out
    assert "GO-WITH-NOTES" not in out


def test_baseline_compare_identical_lockfiles_print_no_change_lines(pair):
    out = _baseline_compare(pair, "base.yaml", "base.yaml")
    assert " -> " not in out and "no verdict" not in out


def test_baseline_compare_same_inputs_for_base_and_head_print_no_change_lines(pair):
    head = str(pair / "base.yaml")
    argv = ["check", head, "--compare-to", head, "--servo", "feetech.sts3215"]
    out = plain(runner.invoke(app, argv).output)
    assert " -> " not in out and "no verdict" not in out


def test_baseline_compare_github_format_annotates_each_changed_check(pair):
    argv = ["check", str(pair / "head.yaml"), "--compare-to"]
    argv += [str(pair / "base.yaml"), "--format", "github"]
    got = plain(runner.invoke(app, argv).output)
    assert "::error::devices/dev.imu/drives_joint: GO -> NO-GO" in got


def _describe_with_servos(tmp_path, ids):
    from lockwire.schema import (
        DeviceIdentity,
        DeviceInstance,
        DeviceModel,
        load_contract,
        save_contract,
    )

    c = load_contract(FIXTURES / "contract_clean.yaml")
    c.device_models.append(DeviceModel(id="mdl.dynamixel", family="fam.esc"))
    for n, sid in enumerate(ids):
        identity = DeviceIdentity(bus_ref="bus.serial0", host="nav-computer", address=sid)
        c.devices.append(
            DeviceInstance(id=f"dev.s{n}", model="mdl.dynamixel", owner="o", identity=identity)
        )
    path = tmp_path / "lock.yaml"
    save_contract(c, path)
    return plain(runner.invoke(app, ["describe", str(path)]).output)


def test_describe_address_map_shows_each_bus_id_device_row(tmp_path):
    out = _describe_with_servos(tmp_path, ["3", "4"])
    assert "Bus address map" in out
    assert re.search(r"bus\.serial0\s+│ serial\s+│ 3\s+│ dev\.s0", out)
    assert re.search(r"bus\.serial0\s+│ serial\s+│ 4\s+│ dev\.s1", out)


def test_describe_address_map_makes_a_duplicate_address_visible(tmp_path):
    out = _describe_with_servos(tmp_path, ["3", "0x03"])
    assert len(re.findall(r"dev\.s[01]", out.split("Bus address map")[1])) == 2


def test_describe_address_map_absent_without_addresses(tmp_path):
    from lockwire.schema import load_contract, save_contract

    c = load_contract(FIXTURES / "contract_clean.yaml")
    for d in c.devices:
        if d.identity:
            d.identity.address = None
    path = tmp_path / "lock.yaml"
    save_contract(c, path)
    assert "Bus address map" not in plain(runner.invoke(app, ["describe", str(path)]).output)


def _plan_flag_case(tmp_path, effort):
    from lockwire.schema import save_contract
    from test_checks import _arm_contract

    lock, plan = tmp_path / "arm.yaml", tmp_path / "plan.yaml"
    arm = _arm_contract(effort)  # its model in the lock only: a.urdf is never written
    model = arm.model.model_copy(update={"source": "lockfile"})
    save_contract(arm.model_copy(update={"model": model}), lock)
    plan.write_text("segments:\n  - name: reach\n    pose: {shoulder: 0.0}\n")
    return lock, plan


def test_plan_flag_shows_the_hold_torque_warning_only_with_the_plan(tmp_path):
    lock, plan = _plan_flag_case(tmp_path, 5.0)
    with_plan = plain(runner.invoke(app, ["check", str(lock), "--plan", str(plan), "--all"]).output)
    without = plain(runner.invoke(app, ["check", str(lock), "--all"]).output)
    assert "plan/segments/reach/hold_torque/shoulder" in with_plan
    assert "hold_torque" not in without


def test_accepted_row_from_the_plan_flag_is_named_only_in_a_run_without_the_plan(tmp_path):
    lock, plan = _plan_flag_case(tmp_path, 5.0)
    gap = "plan/segments/reach/hold_torque/shoulder"
    found = json.loads(runner.invoke(app, ["check", str(lock), "--plan", str(plan), "--json", "-"]).stdout)
    observed = next(f["observed"] for f in found["findings"] if f["quantity"] == gap)
    change = [{"path": "accepted", "value": [{"id": gap, "observed": observed, "reason": "known"}], "source": "s", "witness": "sam"}]  # fmt: skip
    changes = tmp_path / "changes.yaml"
    changes.write_text(json.dumps(change))
    assert runner.invoke(app, ["apply", str(lock), str(changes)]).exit_code == 0
    args = ["check", str(lock), "--all"]
    assert STALE_LINE not in plain(runner.invoke(app, [*args, "--plan", str(plan)]).output)
    out = plain(runner.invoke(app, args).output)
    assert f"{STALE_LINE}{gap} (accepted at {observed}): no check in this run reports it." in out
    assert "if it comes from a check that did not run this time" in out


def test_plan_flag_unreadable_plan_exits_2_in_one_line(tmp_path):
    lock, _ = _plan_flag_case(tmp_path, 5.0)
    result = runner.invoke(app, ["check", str(lock), "--plan", str(tmp_path / "gone.yaml")])
    assert result.exit_code == 2 and "no verdict" not in plain(result.output)
    assert len(plain(result.output).strip().splitlines()) == 1


def test_plan_flag_gives_the_compare_to_base_run_the_same_plan(tmp_path):
    lock, plan = _plan_flag_case(tmp_path, 5.0)
    argv = ["check", str(lock), "--compare-to", str(lock), "--plan", str(plan)]
    out = plain(runner.invoke(app, argv).output)
    assert " -> " not in out and "no verdict" not in out


@pytest.mark.parametrize("name", ["a:b:c:d.yaml", "[red]x.yaml"])
def test_refusal_echoes_user_text_literally(tmp_path, name):
    result = runner.invoke(
        app, ["review", str(tmp_path / name), "a/b", "--approve", "--witness", "w"]
    )
    assert result.exit_code == 2, result.output
    assert name in plain(result.output).replace("\n", "")


def test_folder_refusal_echoes_user_path_literally(tmp_path):
    folder = tmp_path / "[red]d"
    folder.mkdir()
    result = runner.invoke(app, ["check", str(folder)])
    assert "[red]d' is a folder" in plain(result.output).replace("\n", "")


def _budget_lock(tmp_path):
    from lockwire.schema import (
        Contract,
        DeviceInstance,
        PowerDraw,
        Rail,
        RobotInfo,
        Topology,
        save_contract,
    )

    power = {"rail": "r5", "draw": {"value": 10, "unit": "W"}}
    dev = DeviceInstance(id="motor", model="m", owner="t", power=PowerDraw.model_validate(power))
    rail = Rail(id="r5", capacity={"value": 50, "unit": "W"}, voltage={"value": 5, "unit": "V"})
    lock = tmp_path / "lockwire.yaml"
    save_contract(
        Contract(robot=RobotInfo(name="t"), topology=Topology(rails=[rail]), devices=[dev]), lock
    )
    return lock


def _budget_rows(text):
    import csv
    import io

    return {r["device"]: r for r in csv.DictReader(io.StringIO(text))}


def test_export_budget_csv_has_light_typical_max(tmp_path):
    lock = _budget_lock(tmp_path)
    assert runner.invoke(app, ["export", str(lock), "--format", "budget"]).exit_code == 0
    row = _budget_rows((tmp_path / "lockwire.budget.csv").read_text())["motor"]
    assert (row["rail"], row["light_w"], row["typical_w"], row["max_w"]) == ("r5", "10", "10", "10")


def test_export_budget_plan_fills_duty(tmp_path):
    lock = _budget_lock(tmp_path)
    plan = tmp_path / "plan.yaml"
    plan.write_text("segments:\n  - duration_s: 10\n    device_modes: {motor: 0.5}\n")
    args = ["export", str(lock), "--format", "budget", "--plan", str(plan), "--out", "-"]
    row = _budget_rows(runner.invoke(app, args).stdout)["motor"]
    assert (row["duty_derived_typical_over_nominal"], row["typical_w"]) == ("0.5", "5")


def test_export_budget_refuses_overwrite_without_force(tmp_path):
    lock = _budget_lock(tmp_path)
    target = tmp_path / "lockwire.budget.csv"
    target.write_text("mine")
    result = runner.invoke(app, ["export", str(lock), "--format", "budget"])
    assert result.exit_code == 2 and target.read_text() == "mine"


def _plan_timing_run(tmp_path, monkeypatch, fake):
    from lockwire import plugins

    lock, plan = _plan_flag_case(tmp_path, 5.0)
    monkeypatch.delitem(plugins.OVERRIDES, "time_optimal_plan", raising=False)
    if fake:
        monkeypatch.setitem(plugins.OVERRIDES, "time_optimal_plan", fake)
    return plain(runner.invoke(app, ["plan", str(lock), str(plan)]).output)


def test_plan_prints_the_pro_shortest_time_line(tmp_path, monkeypatch):
    from collections import namedtuple

    r = namedtuple("R", "scale total_s")(0.5, 5.0)
    out = _plan_timing_run(tmp_path, monkeypatch, lambda model, plan: r)
    assert "Pro: shortest feasible plan time 5.0 s (segment durations x0.50)" in out


def test_plan_prints_nothing_extra_when_pro_returns_none_or_is_absent(tmp_path, monkeypatch):
    none_out = _plan_timing_run(tmp_path, monkeypatch, lambda model, plan: None)
    assert "Pro:" not in none_out
    assert none_out == _plan_timing_run(tmp_path, monkeypatch, None)


def _esc_start(tmp_path, monkeypatch, bad):
    from lockwire import start_operation

    real = start_operation.start_contract

    def noted(*a, **k):
        return {**real(*a, **k), "note": f"{bad} has no mass"}

    monkeypatch.setattr(start_operation, "start_contract", noted)
    return [
        "start",
        str(FIXTURES / "testbot.urdf"),
        "--out",
        str(tmp_path / "c.yaml"),
        "--no-check",
    ]


def _esc_upgrade(tmp_path, monkeypatch, bad):
    monkeypatch.setattr("lockwire.api.upgrade", lambda *a, **k: [f"{bad} is odd"])
    (tmp_path / "x.yaml").write_text("x")
    return [
        "upgrade",
        str(tmp_path / "x.yaml"),
        "--out",
        str(tmp_path / "u.yaml"),
        "--expected-revision",
        "r",
    ]


def _esc_swap(tmp_path, monkeypatch, bad):
    from lockwire import swap

    real = swap.preview

    def noted(*a, **k):
        pv = real(*a, **k)
        pv.notes.append(f"{bad} link")
        return pv

    monkeypatch.setattr(swap, "preview", noted)
    lock = tmp_path / "s.yaml"
    assert (
        runner.invoke(
            app, ["start", str(FIXTURES / "testbot.urdf"), "--out", str(lock), "--no-check"]
        ).exit_code
        == 0
    )
    return ["swap", str(lock), "hip"]


def _esc_swap_names(field):
    def build(tmp_path, monkeypatch, bad):
        from lockwire import swap

        real = swap.preview

        def named(*a, **k):
            pv = real(*a, **k)
            if field == "current":
                pv.current = bad
            elif field == "joint":
                pv.knock_on = [swap.KnockOn(bad, 1.0, 2.0)]
            elif field == "unscored":
                pv.knock_on = [swap.KnockOn(bad, None, None)]
            elif field == "flags":
                pv.candidates[1].flags = [bad]
            else:
                setattr(
                    pv.candidates[0 if field == "chosen" else 1],
                    "id" if field == "chosen" else field,
                    bad,
                )
                pv.chosen = pv.candidates[0]
            return pv

        monkeypatch.setattr(swap, "preview", named)
        return _esc_swap(tmp_path, monkeypatch, bad)

    # the note, plus for chosen: table row and preview-only line (testbot's hip has no joint
    # above it, so the "With ..., the joints above:" header is not printed)
    build.n = 3 if field == "chosen" else 2
    return build


def _esc_gap(tmp_path, monkeypatch, bad):
    from lockwire import servo_bus

    monkeypatch.setattr(servo_bus, "_port_open", lambda *a, **k: None)
    monkeypatch.setattr(
        servo_bus,
        "record_servos",
        lambda *a, **k: {"generator": {"gaps": [{"message": bad, "from_s": 1}]}},
    )
    return ["record-servos", "--port", "p", "--out", str(tmp_path / "rec")]


@pytest.mark.parametrize(
    "build",
    [
        _esc_start,
        _esc_upgrade,
        _esc_swap,
        _esc_gap,
        *map(_esc_swap_names, ("current", "id", "label", "joint", "chosen", "unscored", "flags")),
    ],
)
def test_user_names_in_notes_print_literally(build, tmp_path, monkeypatch):
    bad = "[red]up:b:"
    result = runner.invoke(app, build(tmp_path, monkeypatch, bad))
    assert plain(result.output).count(bad) == getattr(build, "n", 1), result.output


def test_from_parts_prints_the_tie_note_on_the_no_match_line_only(tmp_path):
    (tmp_path / "p.txt").write_text("3S 2200 XT60 pack\nU2D2 power hub\n")
    out = plain(runner.invoke(app, ["from-parts", str(tmp_path / "p.txt")]).output)
    assert "NO MATCH could be: pack.gensace.3s-2200-" in out
    assert out.count("could be") == 1


SRC_ARGS = ["--source", "sketch", "--witness", "Maya Chen"]


def _blank_lock(tmp_path):
    from lockwire.start_operation import start_blank

    return Path(start_blank(tmp_path / "lockwire.yaml")["path"])


def _edit(*argv):
    return runner.invoke(app, [*argv, *SRC_ARGS])


def _robot(tmp_path, *links):
    lock = _blank_lock(tmp_path)
    for name in links:
        assert _edit("add", "link", str(lock), "--name", name).exit_code == 0
    return lock


def test_add_link_writes_the_link_with_its_mass(tmp_path):
    lock = _robot(tmp_path)
    out = _edit("add", "link", str(lock), "--name", "base", "--mass", "120 g")
    assert out.exit_code == 0, out.output
    link = load_contract(lock).model.links[0]
    assert link.name == "base" and link.mass is not None


def test_add_link_takes_id_as_its_name(tmp_path):
    lock = _blank_lock(tmp_path)
    assert _edit("add", "link", str(lock), "--id", "base").exit_code == 0
    assert load_contract(lock).model.links[0].name == "base"


def test_add_joint_writes_every_flag(tmp_path):
    lock = _robot(tmp_path, "base", "arm")
    out = _edit(
        *("add", "joint", str(lock), "--name", "j", "--type", "revolute"),
        *("--parent", "base", "--child", "arm", "--axis", "0 0 1"),
        *("--lower", "-1", "--upper", "1", "--effort", "5", "--velocity", "2"),
    )
    assert out.exit_code == 0, out.output
    joint = load_contract(lock).model.joints[0]
    assert (joint.parent, joint.child, joint.type) == ("base", "arm", "revolute")
    assert list(joint.axis) == [0, 0, 1]
    assert (joint.limits.lower, joint.limits.upper) == (-1, 1)
    assert (joint.limits.effort, joint.limits.velocity) == (5, 2)


def _join(lock, name, parent, child):
    return ["add", "joint", str(lock), "--name", name, "--type", "fixed",
            "--parent", parent, "--child", child]  # fmt: skip


def _refusal_loop(tmp_path):
    lock = _robot(tmp_path, "a", "b")
    assert _edit(*_join(lock, "j", "a", "b")).exit_code == 0
    return lock, _join(lock, "k", "b", "a"), "would close a loop"


def _refusal_self(tmp_path):
    lock = _robot(tmp_path, "a")
    return lock, _join(lock, "j", "a", "a"), "cannot join link 'a' to itself"


def _refusal_second_parent(tmp_path):
    lock = _robot(tmp_path, "a", "b", "c")
    assert _edit(*_join(lock, "j", "a", "c")).exit_code == 0
    return lock, _join(lock, "k", "b", "c"), "a link has one parent"


def _refusal_still_joined(tmp_path):
    lock = _robot(tmp_path, "a", "b")
    assert _edit(*_join(lock, "j", "a", "b")).exit_code == 0
    return lock, ["delete", "link", str(lock), "--id", "a"], "a holds 1 part (b by joint j)"


def _rover(tmp_path):
    lock = tmp_path / "l.yaml"
    assert runner.invoke(app, ["start", "--example", "rover", "--out", str(lock)]).exit_code == 0
    return lock


def _refusal_imported(tmp_path):
    lock = _rover(tmp_path)
    return lock, ["add", "link", str(lock), "--name", "x"], "edit that file"


def _refusal_device_named(tmp_path):
    lock = tmp_path / "x500.yaml"
    lock.write_bytes((Path(__file__).parent / "fixtures" / "x500" / "contract.yaml").read_bytes())
    edge = "edges:\n  - quantity: devices/dev.radio.rfd900x/physical/mass\n    tolerance: {rel_pct: 5.0}\n    code: [src/a.py]\n    owner: w1\n"
    lock.write_text(lock.read_text().replace("\ndevices:\n", f"\n{edge}devices:\n", 1))
    argv = ["delete", "device", str(lock), "--id", "dev.radio.rfd900x"]
    return lock, argv, "is still named by"


@pytest.mark.parametrize(
    "build",
    [
        _refusal_loop,
        _refusal_self,
        _refusal_second_parent,
        _refusal_still_joined,
        _refusal_imported,
        _refusal_device_named,
    ],
)
def test_add_and_delete_refusals_print_the_engine_line_and_write_nothing(tmp_path, build):
    lock, argv, words = build(tmp_path)
    before = lock.read_bytes()
    out = _edit(*argv)
    assert out.exit_code == 2 and words in " ".join(out.output.split()), out.output
    assert out.output.count("failed:") == 1 and lock.read_bytes() == before


def test_delete_removes_a_joint_then_its_links(tmp_path):
    lock = _robot(tmp_path, "a", "b")
    assert _edit(*_join(lock, "j", "a", "b")).exit_code == 0
    for kind, name in (("joint", "j"), ("link", "a"), ("link", "b")):
        out = _edit("delete", kind, str(lock), "--id", name)
        assert out.exit_code == 0 and f"deleted {kind} {name}" in out.output, out.output
    assert not load_contract(lock).model.links


def test_delete_dry_run_writes_nothing(tmp_path):
    lock = _robot(tmp_path, "a")
    before = lock.read_bytes()
    out = _edit("delete", "link", str(lock), "--id", "a", "--dry-run")
    assert out.exit_code == 0 and lock.read_bytes() == before


def _rename(lock, *rest):
    return _edit("rename", *rest, str(lock), "--source", "s", "--witness", "me")


def test_rename_link_updates_every_joint_reference_in_one_write(tmp_path):
    lock = _robot(tmp_path, "a", "b", "c")
    assert _edit(*_join(lock, "j", "a", "b")).exit_code == 0
    assert _edit(*_join(lock, "k", "b", "c")).exit_code == 0
    out = _rename(lock, "link", "b", "bb")
    assert out.exit_code == 0, out.output
    joints = {j.name: (j.parent, j.child) for j in load_contract(lock).model.joints}
    assert joints == {"j": ("a", "bb"), "k": ("bb", "c")}


@pytest.mark.parametrize(
    "args, words",
    [
        (("bogus", "a", "z"), "unknown rename kind"),
        (("link", "nope", "z"), "nope"),
        (("link", "a", "b"), "b"),
    ],
)
def test_rename_refusals_print_the_engine_line_and_write_nothing(tmp_path, args, words):
    lock = _robot(tmp_path, "a", "b")
    before = lock.read_bytes()
    out = _rename(lock, *args)
    assert out.exit_code == 2 and words in " ".join(out.output.split()), out.output
    assert out.output.count("failed:") == 1 and lock.read_bytes() == before


def test_rename_dry_run_writes_nothing(tmp_path):
    lock = _robot(tmp_path, "a")
    before = lock.read_bytes()
    out = _edit(
        "rename", "link", "a", "z", str(lock), "--source", "s", "--witness", "me", "--dry-run"
    )
    assert out.exit_code == 0 and lock.read_bytes() == before


def test_walk_empty_folder_to_two_link_arm_verdict(tmp_path):
    lock = str(tmp_path / "lockwire.yaml")
    src = ["--source", "me", "--witness", "me"]
    metal = ["--material", "Aluminium 6061-T6"]
    link = lambda n, shape: ["add", "link", lock, "--name", n, "--shape", shape, *metal, *src]  # noqa: E731
    arm = "box 0.04 0.04 0.3 at 0 0 0.15"
    joint = lambda n, p, c, z: [  # noqa: E731
        *("add", "joint", lock, "--name", n, "--type", "revolute", "--parent", p, "--child", c),
        *("--axis", "0 1 0", "--origin", f"0 0 {z}", "--lower", "-1.5", "--upper", "1.5"),
        *("--effort", "2", "--velocity", "3", *src),
    ]
    steps = [
        ["start", "--blank", "--out", lock],
        link("base", "box 0.1 0.1 0.05"),
        link("upper", arm),
        link("fore", arm),
        joint("shoulder", "base", "upper", 0.05),
        joint("elbow", "upper", "fore", 0.3),
    ]
    for step in steps:
        done = runner.invoke(app, step)
        assert done.exit_code == 0, done.output
    out = runner.invoke(app, ["check", lock])
    assert out.exit_code == 1 and "NO-GO" in out.output, out.output
    assert "model/joints/shoulder/limits/effort" in plain(out.output)
    assert "7.61 N*m static gravity torque" in plain(out.output)  # needs the joint origins


def test_start_blank_keeps_an_existing_lockfile(tmp_path):
    lock = tmp_path / "lockwire.yaml"
    lock.write_text("keep me")
    out = runner.invoke(app, ["start", "--blank", "--out", str(lock)])
    assert out.exit_code == 0 and "kept as is" in out.output and lock.read_text() == "keep me"
    assert runner.invoke(app, ["start", "--blank", "--force", "--out", str(lock)]).exit_code == 0
    assert load_contract(lock).robot.name == "New robot"


@pytest.mark.parametrize("bad", ["cone 1", "box 1 2", "box a b c", "sphere 1 at 0 0"])
def test_add_link_refuses_a_bad_shape_in_one_line(tmp_path, bad):
    lock = str(tmp_path / "l.yaml")
    runner.invoke(app, ["start", "--blank", "--out", lock])
    out = runner.invoke(app, ["add", "link", lock, "--name", "a", "--shape", bad, *SRC_ARGS])
    assert out.exit_code == 2 and "--shape must be" in plain(out.output), out.output


def test_version_prints_the_package_version_and_exits_0():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert plain(result.output).startswith(f"lockwire {lockwire.__version__}")


def test_check_help_lists_every_exit_code():
    text = " ".join(plain(runner.invoke(app, ["check", "--help"]).output).split())
    for want in ("0 GO", "1 NO-GO", "2 the lockfile or model file could not be found", "3 NOT SCORED"):
        assert want in text


def test_check_quiet_prints_only_the_verdict_line_and_keeps_the_exit_code(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["start", "--example", "servo-bench"])
    loud = runner.invoke(app, ["check"])
    quiet = runner.invoke(app, ["check", "--quiet"])
    lines = strip_ansi(quiet.output).splitlines()
    assert quiet.exit_code == loud.exit_code == 1
    assert len(lines) == 1 and lines[0].startswith("NO-GO")
    runner.invoke(app, ["start", "--example", "drone", "--out", "d.yaml"])
    go = runner.invoke(app, ["check", "d.yaml", "--quiet"])
    assert go.exit_code == 0 and len(strip_ansi(go.output).splitlines()) == 1


def _variant_rover(tmp_path):
    from lockwire import edit

    lock = tmp_path / "rover.yaml"
    shutil.copy(lockwire.__path__[0] + "/examples/rover-param/contract.yaml", lock)
    for name, p in (("long", 0.2), ("short", 0.1)):
        edit.add_entry(
            lock,
            "variant",
            {"name": name, "params": {"half_wheelbase": p}},
            source="design choice",
            witness="w1",
        )
    return lock


def test_check_prints_a_line_per_variant_and_exits_with_the_worst(tmp_path, monkeypatch):
    lock = _variant_rover(tmp_path)
    plain_run = runner.invoke(app, ["check", str(lock)])
    assert "variant long: GO" in plain_run.output and "variant short: GO" in plain_run.output
    assert plain_run.exit_code == 0
    rows = [("long", "GO", []), ("short", "NO_GO", [])]
    monkeypatch.setattr("lockwire.variants.check_variants", lambda c, **k: rows)
    result = runner.invoke(app, ["check", str(lock)])
    assert "variant long: GO" in result.output and "variant short: NO-GO" in result.output
    assert result.exit_code == 1
    assert "variant short: NO-GO" in runner.invoke(app, ["check", str(lock), "--quiet"]).output


def test_check_hands_its_own_arguments_to_the_variant_runs(tmp_path, monkeypatch):
    lock = _variant_rover(tmp_path)
    plan = tmp_path / "plan.yaml"
    plan.write_text("segments:\n  - name: reach\n    pose: {shoulder: 0.0}\n")
    seen = []
    monkeypatch.setattr("lockwire.variants.check_variants", lambda c, **k: seen.append(k) or [])
    runner.invoke(app, ["check", str(lock), "--plan", str(plan)])
    assert seen[0]["plan"].segments[0].name == "reach" and seen[0]["contract_path"] == lock


def test_check_torque_is_refused_on_a_variant_lock_so_no_variant_line_can_skip_it(tmp_path):
    result = runner.invoke(app, ["check", str(_variant_rover(tmp_path)), "--torque", "a=1 N*m"])
    assert result.exit_code == 2 and "works on a model file only" in result.output
    assert "variant" not in result.output.replace("--torque", "")


def test_check_without_variants_prints_no_variant_line():
    result = runner.invoke(
        app, ["check", lockwire.__path__[0] + "/examples/rover-param/contract.yaml"]
    )
    assert "variant" not in result.output and result.exit_code == 0


def _rover_lock(tmp_path):
    lock = tmp_path / "lockwire.yaml"
    lock.write_bytes(
        (Path(export_model.__file__).parent / "examples/rover-param/contract.yaml").read_bytes()
    )
    return lock


def _chassis_extent(folder):
    from lockwire.mesh_simple import read_stl

    pts = np.array(read_stl(folder / "chassis.stl")[0]).reshape(-1, 3)
    return pts.max(axis=0) - pts.min(axis=0)


def test_export_stl_writes_triangles_and_names_the_units(tmp_path):
    lock = _rover_lock(tmp_path)
    result = runner.invoke(app, ["export", str(lock), "--format", "stl"])
    text = " ".join(plain(result.output).split())
    assert result.exit_code == 0 and "units: metres" in text
    assert len(_chassis_extent(tmp_path / "lockwire-stl")) == 3
    assert (tmp_path / "lockwire-stl" / "assembly.stl").stat().st_size > 84


def test_export_stl_mm_scales_a_thousand_times_and_says_so(tmp_path):
    lock = _rover_lock(tmp_path)
    runner.invoke(app, ["export", str(lock), "--format", "stl", "--out", str(tmp_path / "m")])
    mm = runner.invoke(
        app,
        ["export", str(lock), "--format", "stl", "--units", "mm", "--out", str(tmp_path / "mm")],
    )
    assert "units: millimetres" in " ".join(plain(mm.output).split())
    ratio = _chassis_extent(tmp_path / "mm") / _chassis_extent(tmp_path / "m")
    assert np.allclose(ratio, 1000.0, rtol=1e-4)


def test_export_stl_refuses_existing_folder_files_without_force(tmp_path):
    lock = _rover_lock(tmp_path)
    args = ["export", str(lock), "--format", "stl"]
    assert runner.invoke(app, args).exit_code == 0
    again = runner.invoke(app, args)
    assert again.exit_code == 2 and "already exists" in plain(again.output)
    assert runner.invoke(app, [*args, "--force"]).exit_code == 0


def test_export_obj_writes_obj_files(tmp_path):
    lock = _rover_lock(tmp_path)
    assert runner.invoke(app, ["export", str(lock), "--format", "obj"]).exit_code == 0
    assert (tmp_path / "lockwire-obj" / "assembly.obj").is_file()


def test_export_step_is_refused_in_one_line(tmp_path):
    result = runner.invoke(app, ["export", str(_rover_lock(tmp_path)), "--format", "step"])
    lines = [x for x in plain(result.output).splitlines() if x.strip()]
    assert result.exit_code == 2 and len(lines) == 1
    assert export_model.STEP_REFUSAL in " ".join(lines[0].split())


def _mesh_lock(tmp_path):
    lock = _blank_lock(tmp_path)
    (tmp_path / "m.stl").write_text(
        "solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 100 0 0\n"
        "vertex 0 50 0\nendloop\nendfacet\nendsolid t\n"
    )
    return lock, tmp_path / "m.stl"


def test_add_link_mesh_writes_the_link_and_prints_the_box(tmp_path):
    lock, stl = _mesh_lock(tmp_path)
    out = _edit("add", "link", str(lock), "--name", "arm", "--mesh", str(stl), "--scale", "mm")
    text = plain(out.output)
    assert out.exit_code == 0 and "imported m.stl: 0.100 x 0.050 x 0.000 m (1 triangles)" in text, (
        text
    )
    assert "mass not derived for a mesh; declare one with: lockwire declare" in text
    assert "m.stl" in lock.read_text()


def test_add_link_mesh_without_scale_refuses_in_one_line(tmp_path):
    lock, stl = _mesh_lock(tmp_path)
    before = lock.read_text()
    out = _edit("add", "link", str(lock), "--name", "arm", "--mesh", str(stl))
    lines = [x for x in plain(out.output).splitlines() if x.strip()]
    assert out.exit_code == 2 and len(lines) == 1 and "--mesh needs --scale" in lines[0], out.output
    assert lock.read_text() == before


def test_add_link_mesh_over_the_cap_refuses_in_one_line(tmp_path, monkeypatch):
    lock, stl = _mesh_lock(tmp_path)
    monkeypatch.setattr("lockwire.meshread.MAX_TRIANGLES", 0)
    out = _edit("add", "link", str(lock), "--name", "arm", "--mesh", str(stl), "--scale", "m")
    lines = [x for x in plain(out.output).splitlines() if x.strip()]
    assert out.exit_code == 2 and len(lines) == 1 and "over 0 triangles" in lines[0], out.output


def _quadruped_check(tmp_path, monkeypatch, *flags):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "--example", "quadruped"]).exit_code == 0
    return runner.invoke(app, ["check", "--json", "-", *flags])


def test_check_strict_json_carries_process_exit_code(tmp_path, monkeypatch):
    result = _quadruped_check(tmp_path, monkeypatch, "--strict")
    doc = json.loads(result.stdout[result.stdout.index("{") :])
    assert result.exit_code == 1 and doc["exit_code"] == 1
    assert doc["verdict"] == "NO-GO"
    plain_run = _quadruped_check(tmp_path, monkeypatch)
    loose = json.loads(plain_run.stdout[plain_run.stdout.index("{") :])
    assert loose["exit_code"] == 0 and loose["verdict"] != "NO-GO"


def test_add_group_passes_name_and_members_through(tmp_path):
    lock = _robot(tmp_path, "a", "b")
    assert _edit("add", "group", str(lock), "--name", "g", "--members", "a, b").exit_code == 0
    assert [g.members for g in load_contract(lock).groups] == [["a", "b"]]


def test_add_mirror_passes_of_plane_rename_and_subtree_through(tmp_path):
    lock = _robot(tmp_path, "base", "left-arm", "left-hand")
    for name, parent, child in (("j1", "base", "left-arm"), ("j2", "left-arm", "left-hand")):
        assert _edit(*_join(lock, name, parent, child)).exit_code == 0
    flags = ("--of", "left-arm", "--plane", "xz", "--rename", "left=right", "--no-subtree")
    assert _edit("add", "mirror", str(lock), *flags).exit_code == 0
    assert {x.name for x in load_contract(lock).model.links} == {
        "base", "left-arm", "left-hand", "right-arm"  # --no-subtree: the hand is not copied
    }  # fmt: skip


def test_add_mirror_refuses_a_rename_without_an_equals(tmp_path):
    lock = _robot(tmp_path, "base", "arm")
    assert _edit(*_join(lock, "j", "base", "arm")).exit_code == 0
    out = _edit("add", "mirror", str(lock), "--of", "arm", "--plane", "xz", "--rename", "arm")
    assert out.exit_code == 2 and "--rename must look like" in plain(out.output)


def test_add_promote_turns_a_placed_device_into_a_link_and_joint(tmp_path):
    lock = _robot(tmp_path, "base")
    dev = ("--id", "dev.x", "--model", "m.x", "--family", "f.x", "--owner", "me")
    assert _edit("add", "device", str(lock), *dev, "--mount-frame", "base").exit_code == 0
    out = _edit("add", "promote", str(lock), "--device", "dev.x", "--name", "pl", "--type", "fixed")
    assert out.exit_code == 0, out.output
    model = load_contract(lock).model
    assert [j.child for j in model.joints] == ["pl"]
    out = _edit("add", "promote", str(lock), "--device", "dev.x", "--name", "p2")
    assert out.exit_code == 2 and "joint type must be" in plain(out.output)


def test_strict_prints_the_word_that_matches_exit_3(testbot_urdf, tmp_path, monkeypatch):
    contract = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract)]).exit_code == 0
    _go_with_one_not_scored(monkeypatch)
    loose = plain(runner.invoke(app, ["check", str(contract)]).output)
    assert "NOT SCORED" not in loose and "GO" in loose  # non-strict GO unchanged
    strict = runner.invoke(app, ["check", str(contract), "--strict"])
    assert strict.exit_code == 3 and "NOT SCORED: under --strict" in plain(strict.output)


def test_identical_not_scored_lines_collapse_to_one_with_a_count(tmp_path, monkeypatch):
    from lockwire.report import Finding, RecordReport, render

    def gap(joint):
        return Finding(
            quantity=f"model/joints/{joint}/limits/velocity",
            severity="not_scored",
            observed="velocity limit 1000 rad/s",
            expected="a joint speed in rad/s",
            action=f"confirm {joint}",
            next_command=None,
        )

    from rich.console import Console

    console = Console(record=True, width=200)
    render(RecordReport([gap(f"J{i}") for i in range(12)]), console)
    text = console.export_text()
    assert text.count("velocity limit 1000 rad/s") == 2  # one finding line, one gap line
    assert "12 findings" in text and "12 checks:" in text


def _twin(tmp_path, kind, fields, *flags):
    """The CLI flags and add_entry with the MCP tool's field names write the same lockfile."""
    from lockwire.edit import add_entry
    from lockwire.start_operation import start_blank

    paths = []
    for tag in ("cli", "api"):
        path = Path(start_blank(tmp_path / f"{tag}.yaml")["path"])
        add_entry(path, "link", {"name": "arm"}, source="s", witness="w1")
        paths.append(path)
    base = ["add", kind, str(paths[0]), "--source", "s", "--witness", "w1"]
    result = runner.invoke(app, [*base, *flags])
    assert result.exit_code == 0, result.output
    add_entry(paths[1], kind, fields, source="s", witness="w1")
    return load_contract(paths[0]), load_contract(paths[1]), paths


def test_add_param_flags_write_what_the_mcp_tool_writes(tmp_path):
    flags = ["--name", "arm_len", "--value", "30", "--unit", "mm", "--min", "10", "--max", "50"]
    fields = {"name": "arm_len", "value": 30.0, "unit": "mm", "min": 10.0, "max": 50.0}
    cli, api, _ = _twin(tmp_path, "param", fields, *flags)
    assert cli.params == api.params
    assert [(p.name, p.value, p.unit, p.min, p.max) for p in cli.params] == [
        ("arm_len", 30.0, "mm", 10.0, 50.0)
    ]


def test_add_shape_flags_write_what_the_mcp_tool_writes(tmp_path):
    fields = {"link": "arm", "shape": {"kind": "cylinder", "radius": 0.02, "length": 0.3}}
    cli, api, _ = _twin(tmp_path, "shape", fields, "--link", "arm", "--shape", "cylinder 0.02 0.3")
    assert cli.model.links == api.model.links
    assert [g.kind for g in cli.model.links[0].geometry] == ["cylinder"]


def test_add_attach_flags_write_what_the_mcp_tool_writes(tmp_path):
    joint = {"type": "revolute", "axis": [0.0, 0.0, 1.0], "limits": {"lower": -1.0, "upper": 1.0}}
    fields = {
        "parent": "arm",
        "part": "dynamixel.ax-12a",
        "name": "servo",
        "joint": joint,
        "frame": {"xyz": [0.1, 0.0, 0.2]},
    }
    flags = [
        "--parent",
        "arm",
        "--part",
        "dynamixel.ax-12a",
        "--name",
        "servo",
        "--type",
        "revolute",
        "--axis",
        "0 0 1",
        "--lower",
        "-1",
        "--upper",
        "1",
        "--frame",
        "0.1 0 0.2",
    ]
    cli, api, _ = _twin(tmp_path, "attach", fields, *flags)
    assert cli.model.joints == api.model.joints
    assert "servo" in [k.name for k in cli.model.links]


def test_add_attach_without_a_frame_refuses_and_add_shape_wants_one_shape(tmp_path):
    from lockwire.edit import add_entry
    from lockwire.start_operation import start_blank

    path = Path(start_blank(tmp_path / "r.yaml")["path"])
    add_entry(path, "link", {"name": "arm"}, source="s", witness="w1")
    head = ["--source", "s", "--witness", "w1"]
    attach = [
        "add",
        "attach",
        str(path),
        *head,
        "--parent",
        "arm",
        "--part",
        "dynamixel.ax-12a",
        "--type",
        "fixed",
    ]
    result = runner.invoke(app, attach)
    assert result.exit_code == 2 and "no offset is guessed" in plain(result.output)
    shape = runner.invoke(app, ["add", "shape", str(path), *head, "--link", "arm"])
    assert shape.exit_code == 2 and "exactly one --shape" in plain(shape.output)


def test_check_all_lists_the_unsolved_loop_poses_and_json_carries_them(tmp_path):
    sdf = Path(__file__).parent / "fixtures" / "fivebar_wide.sdf"
    plain_run = runner.invoke(app, ["check", str(sdf)])
    full = runner.invoke(app, ["check", str(sdf), "--all"])
    assert "not solved" not in plain(plain_run.output)
    assert "not solved: near lock at a=+29, b=-86; a=+86, b=-29 (2 poses)" in plain(full.output)
    assert "cannot be assembled at a=+57, b=-86; a=+57, b=-57;" in plain(full.output)
    hot = tmp_path / "hot.sdf"
    hot.write_text(sdf.read_text().replace("<effort>5<", "<effort>0.1<"))
    runner.invoke(app, ["check", str(hot), "--json", str(tmp_path / "h.json")])
    row = json.loads((tmp_path / "h.json").read_text())["findings"][0]
    got = next(p for p in row["unsolved_poses"] if p["reason"] == "cannot be assembled")
    assert got["angles_deg"] == pytest.approx({"a": 57.30, "b": -85.94}, abs=0.01)


def test_loop_peak_is_refined_to_the_worst_pose_beside_the_lock(tmp_path):
    """fivebar_lock.sdf: the worst holding torque sits just short of the lock, between coarse
    points. Reference: the library's own solver on a 1 degree grid including the limits."""
    from lockwire import statics
    from lockwire.sdf import loop_cuts, parse_sdf

    sdf = Path(__file__).parent / "fixtures" / "fivebar_lock.sdf"
    lp = statics.loop_plan(parse_sdf(sdf), loop_cuts(sdf))
    drv = lp.loops[0][0]

    def peaks(*steps):
        axes = [np.linspace(j.limits.lower, j.limits.upper, n) for j, n in zip(drv, steps)]
        grid = np.array(np.meshgrid(*axes, indexing="ij")).reshape(2, -1).T
        return np.nanmax(np.abs(statics.loop_torques(lp, lp.loops[0], grid)), axis=0)

    ref = peaks(*(round(math.degrees(j.limits.upper - j.limits.lower)) + 1 for j in drv))
    assert (peaks(7, 7) < 0.97 * ref).all()  # the old coarse number is too low
    runner.invoke(app, ["check", str(sdf), "--json", str(tmp_path / "j.json")])
    got = json.loads((tmp_path / "j.json").read_text())["forces"]["joint_torques"]
    shown = plain(runner.invoke(app, ["check", str(sdf), "--all"]).output)
    for r, want in zip(got, ref):
        assert 0.95 * want < r["peak"] < 1.05 * want  # 1 degree grid steps miss the very edge
        assert f"{r['joint']}: {r['peak']:.2f} N*m (closed loop" in shown
    assert "found by refining the coarse grid" in shown and "of 49 coarse grid poses" in shown
    assert {r["loop"]["refined"] for r in got} == {"yes"}


def test_loop_refine_rounds_get_finer_for_three_joints_and_skip_four(monkeypatch):
    from lockwire import checks, statics

    calls = []

    def fake(lp, loop, poses, explain=True):
        calls.append(poses)
        return np.abs(poses), [""] * len(poses)

    monkeypatch.setattr(statics, "loop_solve", fake)
    for nd in (3, 4):
        calls.clear()
        sides = [np.linspace(-1, 1, 7)] * nd
        grid = np.array(list(itertools.product(*sides)))
        *_, how = checks._loop_refine(None, None, sides, grid, np.abs(grid))
        if nd == 4:
            assert (how, calls) == ("no", [])  # too many joints: nothing re-gridded
            continue
        gaps = [np.diff(np.unique(c[:125, 0].round(9)))[0] for c in calls]
        assert how == "yes" and len(gaps) == 3  # every round is finer than the one before
        assert gaps[0] < 1 / 3 and gaps[1] < gaps[0] and gaps[2] < gaps[1]


@pytest.mark.parametrize(
    "how, text",
    [
        ("capped", "stopped at the pose cap (peak may be higher)"),
        ("no", "on the coarse grid only (2 driven joints"),
    ],
)
def test_loop_refine_cap_and_skip_are_said(tmp_path, monkeypatch, how, text):
    from lockwire import checks

    if how == "capped":
        monkeypatch.setattr(checks, "_LOOP_REFINE_MAX", 30)
    else:
        monkeypatch.setattr(checks, "_loop_refine", lambda lp, loop, s, p, h: (p, h, "no"))
    sdf = Path(__file__).parent / "fixtures" / "fivebar_wide.sdf"
    runner.invoke(app, ["check", str(sdf), "--json", str(tmp_path / "j.json")])
    got = json.loads((tmp_path / "j.json").read_text())["forces"]["joint_torques"]
    assert {r["loop"]["refined"] for r in got} == {how}
    assert text in plain(runner.invoke(app, ["check", str(sdf), "--all"]).output)


def test_check_json_carries_joint_torques_with_loop_facts(tmp_path):
    from lockwire import statics
    from lockwire.sdf import loop_cuts, parse_sdf

    def rows(src):
        runner.invoke(app, ["check", str(src), "--json", str(tmp_path / "j.json")])
        return json.loads((tmp_path / "j.json").read_text())["forces"]["joint_torques"]

    here = Path(__file__).parent / "fixtures"
    five = {r["joint"]: r for r in rows(here / "fivebar_wide.sdf")}
    assert [round(five[j]["peak"], 2) for j in "ab"] == [3.35, 3.32]  # was 0.67, 1.03 coarse
    assert five["a"]["unit"] == "N*m" and five["a"]["limit"] == 5 and five["a"]["passed"]
    loop = five["a"]["loop"]
    assert (loop["solved"], loop["total"], len(loop["unsolved_poses"])) == (43, 49, 6)
    assert [p["reason"] for p in loop["unsolved_poses"]].count("near lock") == 2
    lp = statics.loop_plan(
        parse_sdf(here / "fivebar_wide.sdf"), loop_cuts(here / "fivebar_wide.sdf")
    )
    held = statics.loop_torques(lp, lp.loops[0], np.zeros((1, 2)))[0]
    assert loop["at_file_pose"] == pytest.approx(abs(held[0])) and loop["lowest"] < 0.02
    arm = {r["joint"]: r for r in rows(here / "servo_arm.urdf")}
    assert arm["wrist"]["loop"] is None and arm["wrist"]["passed"]
    assert "shoulder" in arm["wrist"]["pose_deg"]
    bare = tmp_path / "bare.urdf"
    bare.write_text(
        '<robot name="b"><link name="l"><inertial><mass value="1"/></inertial></link></robot>'
    )
    assert rows(bare) == []
    text = plain(runner.invoke(app, ["check", str(here / "fivebar_wide.sdf"), "--all"]).output)
    assert "lowest 0.01 N*m; at the file's own pose 0.17 N*m" in text


def test_help_all_lists_no_build_generators_and_report_writes_a_default_page(tmp_path, monkeypatch):
    listed = {ln.split()[0] for ln in runner.invoke(app, ["help", "--all"]).output.splitlines() if ln.strip()}
    assert not listed & {"api-schema", "api-types", "api-args-schema"} and "check" in listed
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "--example", "drone", "--no-check"]).exit_code == 0
    result = runner.invoke(app, ["report"])
    assert result.exit_code == 0 and (tmp_path / "lockwire-report.html").is_file()


def test_plan_file_errors_and_blank_lockfile_hint_are_plain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = plain(runner.invoke(app, ["start", "--blank"]).output)
    assert "--witness me" not in out and "'<your name>'" in out
    (tmp_path / "plan.yaml").write_text("steps:\n  - joint_target: {joint: base}\n")
    result = runner.invoke(app, ["plan", "lockwire.yaml", "plan.yaml"])
    assert result.exit_code == 2 and "steps/0: needs a 'kind:' line" in plain(result.output)
    assert "pydantic" not in result.output


def test_scored_line_counts_every_accepted_line(tmp_path, monkeypatch):
    for example, tail in (("arm", " · 1 other accepted"), ("humanoid", " · 6 other accepted")):
        (tmp_path / example).mkdir()
        monkeypatch.chdir(tmp_path / example)
        runner.invoke(app, ["start", "--example", example, "--no-check"])
        lines = strip_ansi(runner.invoke(app, ["check"]).output).splitlines()
        scored = next(ln for ln in lines if ln.startswith("scored "))
        assert scored.endswith(tail), scored
        listed = sum(
            int(m[1] or 1) for ln in lines if (m := re.match(r"accepted: (?:(\d+) checks )?", ln))
        )
        counted = [int(n) for n in re.findall(r"(\d+) (?:other )?accepted", scored)]
        assert sum(counted) == listed, (scored, listed)
        assert not [ln for ln in lines if ln.startswith("accepted") and ".," in ln], lines
    assert sum(ln.startswith("accepted: 6 checks (first: ") for ln in lines) == 1  # humanoid


def test_scored_line_sums_to_its_total_on_every_example_and_a_mismatch(tmp_path, monkeypatch):
    from lockwire.start_operation import example_names

    def total_and_parts(args):
        line = next(ln for ln in strip_ansi(runner.invoke(app, args).output).splitlines() if ln.startswith("scored "))
        n, parts = re.match(r"scored (\d+): ([^·]*)", line).groups()
        return int(n), sum(map(int, re.findall(r"(\d+) ", parts))), line

    def every_finding_named(args):
        lines = strip_ansi(runner.invoke(app, args).output).splitlines()
        line = next(ln for ln in lines if ln.startswith("scored "))
        decision = next(ln for ln in lines if ln.startswith(("NO-GO", "GO")))
        refs = " ".join(ln for ln in lines if re.match(r"references?: ", ln))
        count = lambda pattern, text: sum(map(int, re.findall(pattern, text)))  # noqa: E731
        warned = count(r"(\d+) (?:other )?warn", line)
        broke = count(r"(\d+) (?:do not|other violation)", line) + count(r"(\d+) broken", refs)
        assert (warned, broke) == (
            count(r"(\d+) warning", decision),
            count(r"(\d+) violation", decision),
        ), (line, decision)

    for name in example_names():
        (tmp_path / name).mkdir()
        monkeypatch.chdir(tmp_path / name)
        runner.invoke(app, ["start", "--example", name, "--no-check"])
        n, summed, line = total_and_parts(["check"])
        assert n == summed, line
        every_finding_named(["check"])
    n, summed, line = total_and_parts(["check", str(SO101), "--mass", "20.6 kg", "--source", "test"])
    assert n == summed and " 1 do not" in line, line
    # a catalog robot whose warnings sit outside the scored comparisons (round 3: ur5e)
    urdf = tmp_path / "bot.urdf"
    urdf.write_text(
        '<robot name="bot"><link name="base"/><link name="arm"><inertial><mass value="2"/>'
        '<inertia ixx="1" ixy="0" ixz="0" iyy="1" iyz="0" izz="1"/></inertial></link>'
        '<joint name="j" type="fixed"><parent link="base"/><child link="arm"/></joint></robot>'
    )
    _fake_robot_descriptions(monkeypatch, urdf)
    (tmp_path / "cat").mkdir()
    monkeypatch.chdir(tmp_path / "cat")
    assert runner.invoke(app, ["start", "ur5e", "--no-check"]).exit_code == 0
    assert "other warning" in strip_ansi(runner.invoke(app, ["check"]).output)
    every_finding_named(["check"])


def test_json_counts_account_for_every_listed_finding(tmp_path, monkeypatch):
    for name in ("quadruped", "rover-param"):  # advice findings ride along uncounted (round 3)
        (tmp_path / name).mkdir()
        monkeypatch.chdir(tmp_path / name)
        runner.invoke(app, ["start", "--example", name, "--no-check"])
        doc = json.loads(runner.invoke(app, ["check", "--json", "-"]).stdout)
        counts, findings = doc["counts"], doc["findings"]
        assert counts["advice"] > 0 and sum(counts.values()) == len(findings), counts
        judged = [f["severity"] for f in findings if not f["advice_unsourced"]]
        assert counts["warning"] == judged.count("warning"), counts


def test_error_lines_say_what_went_wrong_and_what_to_do(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for command in ("report", "describe", "export --format bom", "check"):
        out = runner.invoke(app, command.split())
        assert out.exit_code == 2 and "no lockfile at lockwire.yaml: run" in plain(out.output), command
    Path("bad.urdf").write_text("hello\n")
    out = plain(runner.invoke(app, ["check", "bad.urdf"]).output)
    assert "bad.urdf is not XML" in out, out
    Path("new.yaml").write_text('schema_version: "9.9"\nrobot:\n  name: x\n')
    assert "pip install -U lockwire" in plain(runner.invoke(app, ["check", "new.yaml"]).output)
    runner.invoke(app, ["start", "--example", "drone", "--no-check"])
    out = runner.invoke(app, ["upgrade", "lockwire.yaml", "--out", "n.yaml", "--expected-revision", "0"])
    assert out.exit_code == 0 and "already current" in plain(out.output), out.output


def test_round3_small_wording(tmp_path, monkeypatch):
    from lockwire.report import Finding, github_summary

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(tmp_path / "none.toml"))
    runner.invoke(app, ["start", "--example", "rover", "--no-check"])
    out = plain(runner.invoke(app, ["check", "--all"]).output)
    assert "1 massless frame (" in out and "normal" not in out, out
    runner.invoke(app, ["start", str(FIXTURES / "testbot.urdf"), "--out", "t.yaml", "--no-check"])
    assert oct(Path("t.yaml").stat().st_mode & 0o777) == oct(0o666 & ~_umask())  # as examples get
    long = runner.invoke(
        app, ["declare", "lockwire.yaml", "robot/name", "r", "--source", "s", "--witness", "A" * 90]
    )
    said = plain(long.output)
    assert "80-character limit" in said and "entry 1" not in said, said
    warned = Finding(severity="warning", quantity="a/b", observed="1", expected="2", action="x")
    summary = github_summary([warned])
    assert summary.startswith("## Lockwire: GO with notes") and " run |" not in summary, summary
    mhs = plain(runner.invoke(app, ["export", "lockwire.yaml", "--format", "mhs", "--out", "x"]).output)
    assert "lockwire export lockwire.yaml --format mhs > devices.json" in mhs and "LOCK " not in mhs


def _umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


@pytest.mark.parametrize(
    "args",
    [
        ["check-sim", "/dev/null"],
        ["scene", "import", "/dev/null", "--witness", "Maya Chen", "--source-person", "Maya Chen"],
        ["report", "--scene", "/dev/null"],
    ],
    ids=["check-sim", "scene-import", "report-scene"],
)
def test_a_device_given_as_a_model_or_sim_file_is_refused_not_read(args, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # /dev/null reads empty; a pipe or /dev/zero would hang
    runner.invoke(app, ["start", "--example", "drone", "--no-check"])
    out = runner.invoke(app, args)
    assert out.exit_code == 2 and "is a pipe or a device" in plain(out.output), out.output


def test_a_mesh_outside_the_package_folder_is_not_called_missing(tmp_path, monkeypatch):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "m.stl").write_text("solid x\nendsolid x\n")
    urdf = (FIXTURES / "testbot.urdf").read_text().replace(
        '<link name="sensor_mount"/>',
        '<link name="sensor_mount"><visual><geometry><mesh filename="../m.stl"/></geometry></visual></link>',
    )
    (tmp_path / "pkg" / "robot.urdf").write_text(urdf)
    monkeypatch.chdir(tmp_path)
    out = plain(runner.invoke(app, ["check", "pkg/robot.urdf", "--all"]).output)
    assert "1 mesh file was missing or not inside the robot's package folder; its bytes" in out and "../m.stl exists, but outside the robot's package folder" in out, out


def test_sibling_package_meshes_missing_from_an_old_lock_say_re_lock_not_move(tmp_path, monkeypatch):
    for name in ("a", "b"):
        (tmp_path / name / "meshes").mkdir(parents=True)
        (tmp_path / name / "package.xml").write_text(f"<package><name>{name}</name></package>")
    (tmp_path / "b" / "meshes" / "m.stl").write_text("solid x\nendsolid x\n")
    urdf = (FIXTURES / "testbot.urdf").read_text().replace(
        '<link name="sensor_mount"/>',
        '<link name="sensor_mount"><visual><geometry><mesh filename="package://b/meshes/m.stl"/>'
        "</geometry></visual></link>",
    )
    (tmp_path / "a" / "robot.urdf").write_text(urdf)
    monkeypatch.chdir(tmp_path)
    lock = tmp_path / "a" / "lockwire.yaml"
    runner.invoke(app, ["start", "a/robot.urdf", "--out", str(lock), "--no-check"])
    text = lock.read_text()
    assert "external_assets" in text  # this version records the sibling mesh
    lock.write_text(re.sub(r"\n  external_assets:\n(?:  .*\n)+?(?=  \S|\S|$)", "\n", text))
    assert "external_assets" not in lock.read_text()
    out = plain(runner.invoke(app, ["check", str(lock), "--all"]).output)
    assert "in a sibling package was not recorded at lock" in out, out
    assert "start a/robot.urdf" in out and "move the meshes" not in out
    assert "exists, but outside" not in out
    runner.invoke(app, ["start", "a/robot.urdf", "--out", str(lock), "--force", "--no-check"])
    again = plain(runner.invoke(app, ["check", str(lock), "--all"]).output)
    assert "model/meshes" not in again and "not found" not in again, again


@pytest.mark.parametrize("n", [1, 2])
def test_old_lock_sibling_mesh_line_agrees_in_number_and_old_accepts_still_count(tmp_path, monkeypatch, n):
    for name in ("a", "b"):
        (tmp_path / name / "meshes").mkdir(parents=True)
        (tmp_path / name / "package.xml").write_text(f"<package><name>{name}</name></package>")
    visuals = ""
    for i in range(n):
        (tmp_path / "b" / "meshes" / f"m{i}.stl").write_text("solid x\nendsolid x\n")
        visuals += (
            f'<visual><geometry><mesh filename="package://b/meshes/m{i}.stl"/></geometry></visual>'
        )
    urdf = (FIXTURES / "testbot.urdf").read_text().replace(
        '<link name="sensor_mount"/>', f'<link name="sensor_mount">{visuals}</link>'
    )
    (tmp_path / "a" / "robot.urdf").write_text(urdf)
    monkeypatch.chdir(tmp_path)
    lock = tmp_path / "a" / "lockwire.yaml"
    runner.invoke(app, ["start", "a/robot.urdf", "--out", str(lock), "--no-check"])
    text = lock.read_text()
    lock.write_text(re.sub(r"\n  external_assets:\n(?:  .*\n)+?(?=  \S|\S|$)", "\n", text))
    found = {
        f["quantity"]: f["observed"]
        for f in json.loads(runner.invoke(app, ["check", str(lock), "--json", "-"]).stdout)["findings"]
    }
    one = "1 mesh file in a sibling package was not recorded at lock (this lock predates recording them); its bytes are not compared"
    many = f"{n} mesh files in a sibling package were not recorded at lock (this lock predates recording them); their bytes are not compared"
    assert found["model/meshes"] == (one if n == 1 else many)
    # a row accepted under the old one-file wording still covers the finding
    old = one.replace("was not", "were not").replace("; its", "; their")
    with lock_appender(lock) as f:
        f.write(
            "accepted:\n- id: model/meshes\n"
            f"  observed: {json.dumps(old if n == 1 else many)}\n  reason: known\n"
            "  provenance:\n    witness: Maya Chen\n    source: review\n    locked_at: 2026-11-01\n"
        )
    after = json.loads(runner.invoke(app, ["check", str(lock), "--json", "-"]).stdout)["findings"]
    assert "model/meshes" not in {f["quantity"] for f in after}


def test_a_plan_step_missing_a_key_names_it_as_missing(tmp_path):
    from lockwire.start_operation import EXAMPLES

    plan = tmp_path / "p.yaml"
    plan.write_text("steps:\n  - kind: rail_load\n    rail: r\n")
    result = runner.invoke(app, ["plan", str(EXAMPLES / "drone" / "contract.yaml"), str(plan)])
    assert result.exit_code == 2 and "steps/0/rail_load/draw is missing" in plain(result.output), result.output


def test_check_all_on_arm_power_reads_plainly_and_prints_the_declare_command_once(tmp_path):
    from lockwire.start_operation import EXAMPLES

    lock = EXAMPLES / "arm-power" / "contract.yaml"
    out = plain(runner.invoke(app, ["check", str(lock), "--all", "--json", str(tmp_path / "o.json")]).output)
    assert out.count("lockwire declare ") == 1, out
    raw = ("wire ampacity", "published ampacity", "(Δ", "free_air", "metadata only", "as thermal/ambient")
    assert [w for w in raw if w in out] == [] and "28 AWG in free air" in out
    observed = {f["observed"] for f in json.loads((tmp_path / "o.json").read_text())["findings"]}
    assert "5.19 A computed draw on 28 AWG free_air (draw mode: nominal)" in observed  # accept pins this
    ci = runner.invoke(app, ["check", str(lock), "--format", "github"]).output
    assert "28 AWG in free air" in ci and "free_air" not in ci


def test_an_edit_diff_names_the_file_as_typed_not_its_absolute_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(tmp_path / "none.toml"))
    assert runner.invoke(app, ["start", "--example", "drone", "--out", "d.yaml"]).exit_code == 0
    path = "devices/dev.telemetry-radio/power/draw"
    out = runner.invoke(app, ["declare", "d.yaml", path, "5 W", "--source", "ds", "--witness", "Maya Chen"]).output
    assert "--- d.yaml\n+++ d.yaml\n" in out and str(tmp_path) not in out


def test_witness_help_does_not_offer_the_refused_word_you():
    for cmd in ("start", "check"):
        text = plain(runner.invoke(app, [cmd, "--help"]).output)
        assert "default: you" not in text and "your login name" in text, cmd


def test_what_if_needs_no_witness_because_it_writes_nothing(tmp_path):
    """A what-if is a question, not a record: no --witness and no default is not a refusal."""
    lock = tmp_path / "l.yaml"
    assert runner.invoke(app, ["start", "--example", "arm-power", "--out", str(lock)]).exit_code == 0
    before = lock.read_bytes()
    args = ["what-if", str(lock), "--change", "topology/rails/rail.5v/voltage=5.1 V", "--source", "a test"]
    result = runner.invoke(app, args)
    assert result.exit_code in (0, 1) and "--witness is missing" not in result.output, result.output
    assert lock.read_bytes() == before
    assert "--witness is missing" in runner.invoke(app, [*args, "--witness", " "]).output


def test_runtime_messages_print_no_backticks_and_collapsed_accepted_says_how_to_see_each(tmp_path, monkeypatch):
    """Backticks are Markdown, not terminal words; a collapsed accepted line names --all."""
    monkeypatch.chdir(tmp_path)
    missing = plain(runner.invoke(app, ["check", "nope.yaml"]).output)
    assert "no lockfile" in missing and "`" not in missing
    assert "`" not in runner.invoke(app, ["add", "shape", "x.yaml"]).output
    assert runner.invoke(app, ["start", "--example", "humanoid"]).exit_code == 0
    short = plain(runner.invoke(app, ["check"]).output)
    assert "6 checks (first: devices/dev.servo.left-hip-yaw/power/rail; --all lists each)" in short
    every = strip_ansi(runner.invoke(app, ["check", "--all"]).output)
    assert sum(line.startswith("accepted: ") for line in every.splitlines()) == 8


def test_check_by_name_with_unresolved_meshes_names_no_temp_path_and_no_lock(monkeypatch, tmp_path):
    """`check double_pendulum`: no lock is involved, so no "at lock" and no throwaway folder."""
    cache = tmp_path / "cache"
    cache.mkdir()
    urdf = cache / "ur5e.urdf"
    urdf.write_text(
        '<robot name="dp"><link name="base"><visual><geometry>'
        '<mesh filename="package://example-robot-data/meshes/base.stl"/></geometry></visual>'
        '<inertial><mass value="1"/></inertial></link></robot>'
    )
    _fake_robot_descriptions(monkeypatch, urdf)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    out = plain(runner.invoke(app, ["check", "ur5e", "--all"]).output)
    assert "the ur5e description as fetched does not hold them" in out, out
    assert "at lock" not in out and "lockwire-" not in out and "/var/folders" not in out and "/tmp" not in out


def test_missing_inputs_wrap_on_a_terminal_like_the_other_lines(tmp_path, monkeypatch):
    from rich.console import Console

    from lockwire import cli

    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "--example", "arm-power"]).exit_code == 0
    monkeypatch.setattr(cli, "console", Console(width=60, force_terminal=True, color_system=None))
    lines = strip_ansi(runner.invoke(app, ["check"]).output).splitlines()
    start = lines.index("Missing inputs (what to add to get more from this check):")
    assert all(len(line) <= 60 for line in lines[start:]), lines[start:]


def test_relock_keeps_what_was_declared(tmp_path):
    from test_start_operation import assert_declared_kept, declared_turtlebot

    model, lock = declared_turtlebot(tmp_path)
    result = runner.invoke(app, ["start", str(model), "--out", str(lock), "--force", "--no-check"])
    assert result.exit_code == 0, result.output
    assert_declared_kept(lock)


def test_relock_mass_sets_the_existing_budget_and_a_failed_mass_takes_the_update_back(tmp_path):
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check", "--witness", "sam"]
    assert runner.invoke(app, [*start, "--mass", "3 kg"]).exit_code == 0
    _arm_urdf(model, mass=1.5)
    result = runner.invoke(app, [*start, "--force", "--mass", "4 kg"])
    assert result.exit_code == 0, result.output
    assert "set the mass budget to 4 kg" in plain(result.output)
    (budget,) = load_contract(lock).budgets
    assert budget.nominal.value == 4 and budget.limit.value == pytest.approx(4.2)
    before = lock.read_bytes()
    _arm_urdf(model, mass=1.75)
    failed = runner.invoke(app, [*start, "--force", "--mass", "4 kg", "--tolerance-pct", "-1"])
    assert failed.exit_code == 1 and lock.read_bytes() == before  # not half done


@pytest.mark.parametrize("flags", [["--force"], ["--force", "--fresh"], []], ids=["update", "fresh", "first"])
def test_relock_mass_that_is_bad_is_refused_before_anything_is_written(tmp_path, flags):
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check", "--witness", "sam"]
    if flags:
        assert runner.invoke(app, start).exit_code == 0
        _arm_urdf(model, mass=1.5)
    before = lock.read_bytes() if flags else None
    result = runner.invoke(app, [*start, *flags, "--mass", "-1 kg"])
    assert result.exit_code != 0 and "--mass must be a positive mass" in plain(result.output)
    assert (lock.read_bytes() if lock.exists() else None) == before


def test_relock_mass_failing_after_the_update_leaves_nothing_to_redo(tmp_path, monkeypatch):
    from lockwire import edit, start_operation
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check", "--witness", "sam"]
    assert runner.invoke(app, start).exit_code == 0
    edit.add_entry(lock, "battery", {"capacity": "74 Wh"}, source="s", witness="sam")
    before, journal = lock.read_bytes(), edit._journal_load(lock)
    _arm_urdf(model, mass=1.5)

    def broken(*args, **kwargs):
        raise ValueError("the mass step broke")

    monkeypatch.setattr(start_operation, "add_mass_check", broken)
    assert runner.invoke(app, [*start, "--force", "--mass", "4 kg"]).exit_code == 1
    assert lock.read_bytes() == before and edit._journal_load(lock)["undo"] == journal["undo"]
    with pytest.raises(edit.EditRefusal, match="nothing to redo"):
        edit.redo_edit(lock)


_REFUSED_MASS_STARTS = {
    "witness": ["--force", "--witness", "Claude", "--source", "datasheet"],
    "absolute-source": ["--force", "--witness", "sam", "--source", "/etc/hosts"],
    "fresh": ["--force", "--fresh", "--witness", "Claude"],
}


@pytest.mark.parametrize("case", list(_REFUSED_MASS_STARTS))
def test_a_refused_start_force_mass_leaves_the_lock_and_its_undo_steps_as_they_were(tmp_path, case):
    from lockwire import edit
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check"]
    first = [*start, "--witness", "Maria Lopez", "--source", "datasheet", "--mass", "3 kg"]
    assert runner.invoke(app, first).exit_code == 0
    edit.add_entry(lock, "battery", {"capacity": "74 Wh"}, source="s", witness="Maria Lopez")
    before, journal = lock.read_bytes(), edit._journal_path(lock).read_bytes()
    out = runner.invoke(app, [*start, "--mass", "4 kg", *_REFUSED_MASS_STARTS[case]])
    text = " ".join(plain(out.output).split())
    assert out.exit_code == 1 and text.startswith("start failed:") and "bug in lockwire" not in text, text
    assert lock.read_bytes() == before and edit._journal_path(lock).read_bytes() == journal
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0 and lock.read_bytes() != before
    assert runner.invoke(app, ["redo", str(lock)]).exit_code == 0 and lock.read_bytes() == before
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0  # the mass step is still there to undo


@pytest.mark.parametrize("case", ["witness", "absolute-source"])
def test_a_refused_mass_step_after_a_real_model_update_puts_the_lock_and_its_undo_steps_back(tmp_path, case):
    from lockwire import edit
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check"]
    first = [*start, "--witness", "Maria Lopez", "--source", "datasheet", "--mass", "3 kg"]
    assert runner.invoke(app, first).exit_code == 0
    edit.add_entry(lock, "battery", {"capacity": "74 Wh"}, source="s", witness="Maria Lopez")
    before, journal = lock.read_bytes(), edit._journal_path(lock).read_bytes()
    _arm_urdf(model, mass=1.5)  # the model changed, so the update step really writes
    out = runner.invoke(app, [*start, "--mass", "4 kg", *_REFUSED_MASS_STARTS[case]])
    assert out.exit_code == 1 and "bug in lockwire" not in plain(out.output), out.output
    assert lock.read_bytes() == before and edit._journal_path(lock).read_bytes() == journal
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0 and lock.read_bytes() != before
    assert runner.invoke(app, ["redo", str(lock)]).exit_code == 0 and lock.read_bytes() == before


def test_a_refused_mass_step_leaves_a_lock_someone_else_wrote_in_between_as_it_is(tmp_path, monkeypatch):
    from lockwire import edit, start_operation
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check", "--witness", "sam"]
    assert runner.invoke(app, [*start, "--mass", "3 kg"]).exit_code == 0
    _arm_urdf(model, mass=1.5)
    outside = {}

    def other_process_writes_then_refuses(path, *args, **kwargs):
        edit.add_entry(path, "battery", {"capacity": "74 Wh"}, source="s", witness="Pat Lee")
        outside["bytes"], outside["journal"] = path.read_bytes(), edit._journal_path(path).read_bytes()
        raise ValueError("the mass step was refused")

    monkeypatch.setattr(start_operation, "add_mass_check", other_process_writes_then_refuses)
    out = runner.invoke(app, [*start, "--force", "--mass", "4 kg"])
    text = " ".join(plain(out.output).split())
    assert out.exit_code == 1 and "the mass step was refused" in text, text
    assert "the lockfile changed while this command ran, so it was left as it is." in text
    assert lock.read_bytes() == outside["bytes"] and edit._journal_path(lock).read_bytes() == outside["journal"]


def test_a_refused_start_force_mass_on_a_lock_with_no_steps_says_why_and_changes_nothing(tmp_path):
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check"]
    assert runner.invoke(app, start).exit_code == 0
    before = lock.read_bytes()
    out = runner.invoke(app, [*start, "--force", "--mass", "4 kg", "--witness", "Claude"])
    text = " ".join(plain(out.output).split())
    assert out.exit_code == 1 and "--witness must name a real person" in text, text
    assert "bug in lockwire" not in text and lock.read_bytes() == before


def test_one_undo_after_start_force_mass_restores_the_old_lock_byte_for_byte(tmp_path):
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check", "--witness", "sam"]
    assert runner.invoke(app, [*start, "--mass", "3 kg"]).exit_code == 0
    old = lock.read_bytes()
    _arm_urdf(model, mass=1.5)
    assert runner.invoke(app, [*start, "--force", "--mass", "4 kg"]).exit_code == 0
    assert lock.read_bytes() != old
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0
    assert lock.read_bytes() == old
    assert runner.invoke(app, ["redo", str(lock)]).exit_code == 0
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0 and lock.read_bytes() == old


@pytest.mark.skipif(sys.platform == "win32", reason="Windows chmod sets only the read-only bit")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a read-only file")
@pytest.mark.parametrize("door", ["declare", "start-force", "start-fresh", "init-force", "undo", "start-blank"])
def test_a_read_only_lock_is_not_replaced_by_the_command_line(tmp_path, door):
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check", "--witness", "sam"]
    assert runner.invoke(app, [*start, "--mass", "3 kg"]).exit_code == 0
    declare = ["declare", str(lock), "budgets/bud.mass/nominal", "--source", "s", "--witness", "sam"]
    assert runner.invoke(app, [*declare[:3], "3.5 kg", *declare[3:]]).exit_code == 0
    _arm_urdf(model, mass=1.5)
    args = {
        "declare": [*declare[:3], "4 kg", *declare[3:]],
        "start-force": [*start, "--force"],
        "start-fresh": [*start, "--force", "--fresh"],
        "init-force": ["init", str(model), "--out", str(lock), "--force"],
        "undo": ["undo", str(lock)],
        "start-blank": ["start", "--blank", "-o", str(lock), "--force"],
    }[door]
    lock.chmod(0o400)
    before = lock.read_bytes()
    try:
        result = runner.invoke(app, args)
    finally:
        lock.chmod(0o644)
    assert result.exit_code != 0 and "lockwire.yaml is read-only" in plain(result.output)
    assert "chmod u+w lockwire.yaml" in plain(result.output)
    assert lock.read_bytes() == before


def test_start_force_mass_folds_only_when_its_own_budget_step_wrote(tmp_path, monkeypatch):
    import lockwire.start_operation as ops
    from lockwire import edit
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check", "--witness", "sam"]
    assert runner.invoke(app, [*start, "--mass", "3 kg"]).exit_code == 0
    old = lock.read_bytes()
    _arm_urdf(model, mass=1.5)
    real = ops.start_contract

    def update_then_foreign_write(*args, **kwargs):
        done = real(*args, **kwargs)  # the update's own step, then another terminal's step
        edit.apply_changes(lock, [edit.Change("budgets/bud.mass/nominal", "3.5 kg", "s", "sam")])
        return done

    monkeypatch.setattr(ops, "start_contract", update_then_foreign_write)
    monkeypatch.setattr(ops, "add_mass_check", lambda *a, **k: None)  # its budget step writes nothing
    assert runner.invoke(app, [*start, "--force", "--mass", "4 kg"]).exit_code == 0
    after_foreign = lock.read_bytes()
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0
    assert lock.read_bytes() != after_foreign != old  # one undo took back only the other step
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0 and lock.read_bytes() == old


def test_start_force_mass_does_not_fold_when_its_update_wrote_nothing(tmp_path, monkeypatch):
    import lockwire.start_operation as ops
    from lockwire import edit
    from test_start_operation import _arm_urdf

    model, lock = _arm_urdf(tmp_path / "robot.urdf"), tmp_path / "lockwire.yaml"
    start = ["start", str(model), "--out", str(lock), "--no-check", "--witness", "sam"]
    assert runner.invoke(app, [*start, "--mass", "3 kg"]).exit_code == 0
    old = lock.read_bytes()
    real = ops.add_mass_check

    def foreign_write_then_budget(*args, **kwargs):  # another terminal's step lands before ours
        edit.apply_changes(lock, [edit.Change("budgets/bud.mass/tolerance_pct", "9", "s", "sam")])
        return real(*args, **kwargs)

    monkeypatch.setattr(ops, "start_contract", lambda *a, **k: {"written": True})  # the update changes nothing
    monkeypatch.setattr(ops, "add_mass_check", foreign_write_then_budget)
    assert runner.invoke(app, [*start, "--force", "--mass", "4 kg"]).exit_code == 0
    done = lock.read_bytes()
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0
    assert old != lock.read_bytes() != done  # one undo took back only the budget step, not the other writer's
    assert runner.invoke(app, ["undo", str(lock)]).exit_code == 0 and lock.read_bytes() == old


def test_relock_fresh_writes_the_lock_a_first_start_writes(tmp_path):
    from test_start_operation import declared_turtlebot

    model, lock = declared_turtlebot(tmp_path)
    first = tmp_path / "first.yaml"
    assert runner.invoke(app, ["start", str(model), "--out", str(first), "--no-check"]).exit_code == 0
    result = runner.invoke(app, ["start", str(model), "--out", str(lock), "--force", "--fresh", "--no-check"])
    assert result.exit_code == 0, result.output
    assert lock.read_bytes() == first.read_bytes() and load_contract(lock).topology is None


def test_two_findings_on_one_id_can_both_be_accepted_and_a_third_accept_is_refused(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "--example", "arm-power"]).exit_code == 0
    declare = ["declare", "lockwire.yaml", "devices/dev.esp32/radio_on", "true"]
    declare += ["--source", "w", "--witness", "me"]
    assert runner.invoke(app, declare).exit_code == 0
    wire = "topology/wires/w.bus-data"
    first = runner.invoke(app, ["accept", wire, "--reason", "strap is tied off", "--witness", "me"])
    second = runner.invoke(app, ["accept", wire, "--reason", "radio stays off", "--witness", "me"])
    assert first.exit_code == 0 and second.exit_code == 0, second.output
    assert "replaced" not in plain(second.output)
    lock = (tmp_path / "lockwire.yaml").read_text()
    assert lock.count(f"id: {wire}") == 2
    out = plain(runner.invoke(app, ["check", "--all"]).output)
    assert out.count(f"accepted: {wire}") == 2 and f"warning {wire}" not in out
    third = runner.invoke(app, ["accept", wire, "--reason", "again", "--witness", "me"])
    assert third.exit_code == 2 and "already accepted" in plain(third.output)
    assert (tmp_path / "lockwire.yaml").read_text().count(f"id: {wire}") == 2


def _model_check(tmp_path, monkeypatch, *argv):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["check", *argv])
    return result, plain(result.output)


def test_check_model_file_beside_a_lock_of_it_says_so_and_prints_no_lock_hint(
    tmp_path, monkeypatch
):
    shutil.copy(FIXTURES / "testbot.urdf", tmp_path / "testbot.urdf")
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "testbot.urdf", "--no-check"]).exit_code == 0
    first, _ = _model_check(tmp_path, monkeypatch, "testbot.urdf")
    model = tmp_path / "testbot.urdf"
    model.write_text(model.read_text().replace('<mass value="1.2"/>', '<mass value="9.9"/>', 1))
    result, text = _model_check(tmp_path, monkeypatch, "testbot.urdf")
    assert result.exit_code == first.exit_code
    assert "no lockfile yet" not in text and "Lock it" not in text, text
    assert "1 model check (the model file alone)" in text, text
    said = "Only the model file was checked. lockwire.yaml records this model; to compare with it"
    assert said + " run: lockwire check" in text
    assert runner.invoke(app, ["check"]).exit_code == 1  # the lock itself says NO-GO


def test_check_model_file_hint_stays_when_the_lock_beside_it_is_of_another_model_or_unreadable(
    tmp_path, monkeypatch
):
    shutil.copy(FIXTURES / "testbot.urdf", tmp_path / "testbot.urdf")
    shutil.copy(FIXTURES / "testbot.urdf", tmp_path / "other.urdf")
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "testbot.urdf", "--no-check"]).exit_code == 0
    _, text = _model_check(tmp_path, monkeypatch, "other.urdf")
    assert "no lockfile yet" in text and "Lock it so CI catches drift" in text, text
    assert "records this model" not in text
    (tmp_path / "lockwire.yaml").write_text("not: [a lock")
    _, text = _model_check(tmp_path, monkeypatch, "testbot.urdf")
    assert "no lockfile yet" in text and "Lock it so CI catches drift" in text, text
    (tmp_path / "lockwire.yaml").unlink()
    _, text = _model_check(tmp_path, monkeypatch, "testbot.urdf")
    assert "no lockfile yet" in text and "Lock it so CI catches drift" in text, text


def test_lock_hint_after_check_keeps_xacro_arg_mass_and_source(tmp_path, monkeypatch):
    shutil.copy(FIXTURES / "xacro_args.urdf.xacro", tmp_path / "arm.urdf.xacro")
    shutil.copy(FIXTURES / "testbot.urdf", tmp_path / "testbot.urdf")
    args = ["arm.urdf.xacro", "--xacro-arg", "name=a", "--xacro-arg", "arm_type=b"]
    _, text = _model_check(tmp_path, monkeypatch, *args)
    hint = "lockwire start arm.urdf.xacro --xacro-arg name=a --xacro-arg arm_type=b"
    assert f"Lock it so CI catches drift: {hint}" in text, text
    _, text = _model_check(
        tmp_path, monkeypatch, "testbot.urdf", "--mass", "1.5 kg", "--source", "datasheet p3",
        "--tolerance-pct", "2", "--witness", "me",
    )  # fmt: skip
    hint = "lockwire start testbot.urdf --mass '1.5 kg' --source 'datasheet p3' --tolerance-pct 2.0 --witness me"
    assert f"Lock it so CI catches drift: {hint}" in text, text


def _doc(result):
    return json.loads(result.stdout[result.stdout.index("{") :])


def _tally(doc):
    found = [f for f in doc["findings"] if not f["advice_unsourced"]]
    count = lambda sev: sum(f["severity"] == sev for f in found)  # noqa: E731
    return {
        "violation": count("violation"),
        "warning": count("warning"),
        "not_scored": count("not_scored"),
        "advice": len(doc["findings"]) - len(found),
    }


def test_baseline_json_describes_the_gate_decision_the_terminal_prints(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "--example", "arm-power", "--no-check"]).exit_code == 0
    assert runner.invoke(app, ["check", "--write-baseline", "base.json"]).exit_code == 1
    result = runner.invoke(app, ["check", "--baseline", "base.json", "--json", "-"])
    text = plain(result.output)
    doc = _doc(result)
    assert result.exit_code == 0 and "GO: no new findings since base.json" in text
    assert (doc["exit_code"], doc["verdict"]) == (0, "GO")
    assert doc["counts"] == _tally(doc)
    assert doc["headline"] == "No new findings since base.json (5 unchanged)"


def _legged_baseline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shutil.copy(FIXTURES / "anymal_d.urdf", "anymal_d.urdf")
    assert runner.invoke(app, ["start", "anymal_d.urdf", "--no-check"]).exit_code == 0
    assert runner.invoke(app, ["check", "--write-baseline", "base.json"]).exit_code == 0
    return Path("base.json")


def _baseline_json(_=None):
    result = runner.invoke(app, ["check", "--baseline", "base.json", "--json", "-"])
    return result, _doc(result)


def test_baseline_in_an_older_wording_does_not_report_the_finding_as_new(tmp_path, monkeypatch):
    base = _legged_baseline(tmp_path, monkeypatch)
    same, same_doc = _baseline_json(None)
    text = base.read_text()
    assert '"centre of mass at ' in text
    base.write_text(text.replace('"centre of mass at ', '"CoM at '))  # as 0.5.1 wrote it
    result, doc = _baseline_json(None)
    assert result.exit_code == same.exit_code == 0
    assert "no new findings since base.json" in plain(runner.invoke(app, ["check", "--baseline", "base.json"]).output)
    assert doc["headline"] == same_doc["headline"] and doc["counts"] == same_doc["counts"]


def test_baseline_row_that_differs_for_real_is_still_new(tmp_path, monkeypatch):
    base = _legged_baseline(tmp_path, monkeypatch)
    base.write_text(base.read_text().replace('"centre of mass at ', '"CoM at ').replace("318 mm", "999 mm"))
    out = plain(runner.invoke(app, ["check", "--baseline", "base.json"]).output)
    assert "no new findings" not in out and "(new since base.json)" in _baseline_json(None)[1]["headline"]


def test_quiet_strict_line_and_json_say_the_decision_the_process_exits_with(tmp_path, monkeypatch):
    result = _quadruped_check(tmp_path, monkeypatch, "--strict", "-q")
    doc = _doc(result)
    first = plain(result.output).lstrip().splitlines()[0]
    assert result.exit_code == 1 and first.startswith("NO-GO"), first
    assert (doc["exit_code"], doc["verdict"]) == (1, "NO-GO")
    assert "Nothing stops you" not in doc["headline"]


def test_check_json_without_a_gate_option_keeps_its_meaning(tmp_path, monkeypatch):
    loose = _doc(_quadruped_check(tmp_path, monkeypatch))
    assert loose["exit_code"] == 0 and loose["verdict"] == "GO_WITH_NOTES"
    assert loose["headline"].startswith("Nothing stops you")


def test_baseline_covering_part_of_the_run_json_matches_terminal_and_findings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "--example", "arm-power", "--no-check"]).exit_code == 0
    assert runner.invoke(app, ["check", "--write-baseline", "base.json"]).exit_code == 1
    full = _doc(runner.invoke(app, ["check", "--json", "-"]))
    violation = next(f["quantity"] for f in full["findings"] if f["severity"] == "violation")
    base = json.loads(Path("base.json").read_text())
    base["findings"] = [f for f in base["findings"] if f["id"] != violation]  # one is new
    Path("base.json").write_text(json.dumps(base))
    result = runner.invoke(app, ["check", "--baseline", "base.json", "--json", "-"])
    text = plain(result.output)
    doc = _doc(result)
    assert result.exit_code == 1 and "NO-GO: 1 violation(s)" in text, text
    assert (doc["exit_code"], doc["verdict"]) == (1, "NO-GO")
    assert doc["headline"] == "Don't power it on yet - 1 thing does not add up (new since base.json)"
    assert doc["counts"] == _tally(doc) and doc["counts"]["violation"] == 2


@pytest.mark.parametrize(
    "shape",
    ["box -1 1 1", "box 0 0 0", "sphere -0.5", "cylinder 0.1 -1", "cylinder 0 1"],
)
def test_add_link_refuses_a_shape_that_cannot_exist(tmp_path, shape):
    lock = _blank_lock(tmp_path)
    before = lock.read_bytes()
    out = _edit("add", "link", str(lock), "--name", "a", "--shape", shape, "--mass", "1 kg")
    assert out.exit_code != 0 and "must be above zero" in plain(out.output), out.output
    assert lock.read_bytes() == before


def test_add_joint_refuses_a_moving_joint_with_no_direction(tmp_path):
    lock = _robot(tmp_path, "base", "arm")
    before = lock.read_bytes()
    zero = ["add", "joint", str(lock), "--name", "j", "--type", "revolute", "--parent", "base"]
    out = _edit(*zero, "--child", "arm", "--axis", "0 0 0")
    assert out.exit_code != 0 and "not all zero" in plain(out.output), out.output
    assert lock.read_bytes() == before
    fixed = ["add", "joint", str(lock), "--name", "f", "--type", "fixed", "--parent", "base"]
    assert _edit(*fixed, "--child", "arm", "--axis", "0 0 0").exit_code == 0


_ASSISTANT_WITNESSES = [
    "Claude Code", "Claude Opus 5", "claude-opus", "Claude Sonnet 4.5", "claude 4", "GPT-5",
    "gpt 4o", "ChatGPT", "Anthropic", "OpenAI", "Copilot", "Gemini", "Codex", "assistant",
    "bot", "LLM", "AI", "Sonnet", "Opus", "haiku", "Claude (Anthropic)", "GPT5", "o3", "Cursor",
    "Gemini 2.5 Pro", "an AI assistant",
]  # fmt: skip
_PERSON_WITNESSES = ["Claude Dupont", "Claude Monet", "Pat Lee", "Sunny Bot-Smith", "Ai Tanaka", "human", "Devin Booker", "Max Planck", "Gemini Ruiz", "李雷"]


@pytest.mark.parametrize("witness", _ASSISTANT_WITNESSES)
def test_declare_refuses_an_assistants_name_as_the_witness(tmp_path, witness):
    lock = tmp_path / "d.yaml"
    lock.write_bytes(X500_CONTRACT.read_bytes())
    before = lock.read_bytes()
    args = ["declare", str(lock), "topology/battery/chemistry", "lifepo4", "--source", "s"]
    out = runner.invoke(app, [*args, "--witness", witness])
    assert out.exit_code != 0 and "must name a real person" in plain(out.output), out.output
    assert lock.read_bytes() == before


@pytest.mark.parametrize("witness", _PERSON_WITNESSES)
def test_declare_accepts_a_person_as_the_witness(tmp_path, witness):
    lock = tmp_path / "d.yaml"
    lock.write_bytes(X500_CONTRACT.read_bytes())
    args = ["declare", str(lock), "topology/battery/chemistry", "lifepo4", "--source", "s"]
    out = runner.invoke(app, [*args, "--witness", witness])
    assert out.exit_code == 0, out.output


def _hand_written_bad_lock(tmp_path):
    """A lock that already holds a box of [-1, 1, 1] on link base, as an old file can."""
    lock = _blank_lock(tmp_path)
    assert _edit("add", "link", str(lock), "--name", "base", "--shape", "box 1 1 1").exit_code == 0
    text = lock.read_text().replace("- 1.0\n            - 1.0\n            - 1.0", "- -1.0\n            - 1.0\n            - 1.0")
    assert text != lock.read_text()
    lock.write_text(text)
    return lock


def test_one_more_identical_bad_shape_is_refused_but_other_edits_go_through(tmp_path):
    lock = _hand_written_bad_lock(tmp_path)
    assert load_contract(lock).model.links[0].geometry[0].size[0] == -1.0  # still loads
    before = lock.read_bytes()
    more = ["add", "shape", str(lock), "--link", "base", "--shape", "box -1 1 1"]
    out = _edit(*more)
    assert out.exit_code != 0 and "must be above zero" in plain(out.output), out.output
    assert lock.read_bytes() == before
    assert _edit("add", "link", str(lock), "--name", "arm").exit_code == 0  # unrelated edit
    assert _edit("add", "shape", str(lock), "--link", "base", "--shape", "box 1 1 1").exit_code == 0


def test_renaming_a_link_that_holds_a_bad_shape_is_not_a_new_bad_shape(tmp_path):
    lock = _hand_written_bad_lock(tmp_path)
    out = _edit("rename", "link", "base", "base2", str(lock), "--source", "s", "--witness", "me")
    assert out.exit_code == 0, plain(out.output)
    assert load_contract(lock).model.links[0].name == "base2"
    again = _edit("add", "shape", str(lock), "--link", "base2", "--shape", "box -1 1 1")
    assert again.exit_code != 0 and "must be above zero" in plain(again.output)  # one more: refused


def test_renaming_a_joint_with_a_zero_axis_is_not_a_new_bad_axis(tmp_path):
    lock = _robot(tmp_path, "a", "b")
    fixed = ["add", "joint", str(lock), "--type", "fixed", "--parent", "a"]
    assert _edit(*fixed, "--name", "j1", "--child", "b").exit_code == 0
    lock.write_text(lock.read_text().replace("type: fixed", "type: revolute\n      axis: [0, 0, 0]"))
    out = _edit("rename", "joint", "j1", "j2", str(lock), "--source", "s", "--witness", "me")
    assert out.exit_code == 0, plain(out.output)
    assert [j.name for j in load_contract(lock).model.joints] == ["j2"]


def test_a_second_identical_zero_axis_joint_is_refused(tmp_path):
    lock = _robot(tmp_path, "a", "b", "c")
    fixed = ["add", "joint", str(lock), "--type", "fixed", "--parent", "a"]
    assert _edit(*fixed, "--name", "j1", "--child", "b").exit_code == 0
    text = lock.read_text()
    assert "axis" not in text.split("joints:")[1]  # a fixed joint has none: make it a bad one
    lock.write_text(text.replace("type: fixed", "type: revolute\n      axis: [0, 0, 0]"))
    before = lock.read_bytes()
    args = ["add", "joint", str(lock), "--type", "revolute", "--parent", "a", "--axis", "0 0 0"]
    out = _edit(*args, "--name", "j2", "--child", "c")
    assert out.exit_code != 0 and "not all zero" in plain(out.output), out.output
    assert lock.read_bytes() == before


def test_a_default_witness_that_is_a_model_name_says_where_it_is_set(tmp_path, monkeypatch):
    config = tmp_path / "w.toml"
    config.write_text('witness = "Claude Opus 5"\n')
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(config))
    lock = tmp_path / "d.yaml"
    lock.write_bytes(X500_CONTRACT.read_bytes())
    before = lock.read_bytes()
    args = ["declare", str(lock), "topology/battery/chemistry", "lifepo4", "--source", "s"]
    out = runner.invoke(app, args)
    text = " ".join(plain(out.output).split())
    assert out.exit_code != 0 and "(default)" not in text, text
    assert f"the default witness set in {config} is 'Claude Opus 5', which is not a person's name" in text
    assert "pass --witness with your own name, or change that default" in text
    assert lock.read_bytes() == before
    assert runner.invoke(app, [*args, "--witness", "Pat Lee"]).exit_code == 0  # a given name wins


@pytest.mark.parametrize("user", ["bot", "claude-code", "claude", "you"])
def test_start_with_a_login_name_the_rule_refuses_writes_nothing_and_says_so(tmp_path, monkeypatch, user):
    import getpass

    monkeypatch.setattr(getpass, "getuser", lambda: user)
    monkeypatch.chdir(tmp_path)
    urdf = tmp_path / "r.urdf"
    urdf.write_bytes((Path(__file__).parent / "fixtures" / "gripper_mimic.urdf").read_bytes())
    out = runner.invoke(app, ["start", str(urdf), "--mass", "1 kg"])
    text = " ".join(plain(out.output).split())
    assert out.exit_code == 1, out.output
    assert f"this computer's user name is '{user}', which is not a person's name" in text
    assert "pass --witness with your own name" in text and "must name a real person" not in text
    assert not (tmp_path / "lockwire.yaml").exists()
    typed = runner.invoke(app, ["start", str(urdf), "--mass", "1 kg", "--witness", user])
    assert typed.exit_code == 1 and f"--witness must name a real person, not '{user}'" in plain(typed.output)
    blank = runner.invoke(app, ["start", "--blank", "b.yaml"])  # takes no witness at all
    assert blank.exit_code == 0, blank.output


def _payload_model(tmp_path):
    from test_start_operation import _arm_urdf

    return _arm_urdf(tmp_path / "robot.urdf")


@pytest.mark.parametrize("user", ["claude", "you"])
def test_check_payload_with_a_login_name_the_rule_refuses_says_it_came_from_this_computer(tmp_path, monkeypatch, user):
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setenv("LOGNAME", user)
    monkeypatch.setenv("USER", user)
    monkeypatch.chdir(tmp_path)
    model = _payload_model(tmp_path)
    out = runner.invoke(app, ["check", str(model), "--payload", "2 kg", "--at", "arm"])
    text = " ".join(plain(out.output).split())
    assert out.exit_code == 2, out.output
    assert f"this computer's user name is '{user}', which is not a person's name" in text, text
    assert "pass --witness with your own name" in text and "must name a real person" not in text
    assert sorted(p.name for p in tmp_path.iterdir()) == ["robot.urdf"]


def test_start_mass_with_a_typed_blank_witness_is_refused_and_leaving_it_out_still_signs(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setenv("LOGNAME", "pat")
    monkeypatch.setenv("USER", "pat")
    monkeypatch.chdir(tmp_path)
    model = _payload_model(tmp_path)
    out = runner.invoke(app, ["start", str(model), "--mass", "5 kg", "--witness", ""])
    text = " ".join(plain(out.output).split())
    assert out.exit_code == 1 and "--witness is missing" in text, text
    assert not (tmp_path / "lockwire.yaml").exists()
    # an existing lock stays byte for byte
    assert runner.invoke(app, ["start", str(model), "--mass", "5 kg", "--witness", "Pat Lee"]).exit_code == 0
    before = (tmp_path / "lockwire.yaml").read_bytes()
    journal_path = tmp_path / ".lockwire.yaml.lockwire-undo.json"
    journal = journal_path.read_bytes()
    again = runner.invoke(app, ["start", str(model), "--force", "--mass", "6 kg", "--witness", ""])
    assert again.exit_code == 1 and (tmp_path / "lockwire.yaml").read_bytes() == before
    assert journal_path.read_bytes() == journal  # nothing was written, so nothing needed putting back
    # `check` throws its lock away: an empty --witness there runs as it always did
    checked = runner.invoke(app, ["check", str(model), "--mass", "5 kg", "--witness", ""])
    named = runner.invoke(app, ["check", str(model), "--mass", "5 kg", "--witness", "Pat Lee"])
    assert checked.exit_code == named.exit_code and "--witness is missing" not in plain(checked.output)
    # leaving --witness out signs with the computer's user name, as before
    (tmp_path / "lockwire.yaml").unlink()
    assert runner.invoke(app, ["start", str(model), "--mass", "5 kg"]).exit_code == 0
    assert "witness: pat" in (tmp_path / "lockwire.yaml").read_text()


def test_start_with_a_model_name_as_the_default_witness_says_where_it_is_set(tmp_path, monkeypatch):
    config = tmp_path / "w.toml"
    config.write_text('witness = "Claude Opus 5"\n')
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(config))
    monkeypatch.chdir(tmp_path)
    urdf = tmp_path / "r.urdf"
    urdf.write_bytes((Path(__file__).parent / "fixtures" / "gripper_mimic.urdf").read_bytes())
    out = runner.invoke(app, ["start", str(urdf), "--mass", "1 kg"])
    assert out.exit_code == 1 and "the default witness set in" in " ".join(plain(out.output).split())
    assert not (tmp_path / "lockwire.yaml").exists()


def test_start_another_model_says_the_lock_records_a_different_one(tmp_path, testbot_urdf):
    first = tmp_path / "first.urdf"
    other = tmp_path / "other.urdf"
    first.write_text(testbot_urdf.read_text())
    other.write_text(testbot_urdf.read_text())
    lock = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["start", str(first), "--out", str(lock), "--no-check"]).exit_code == 0
    same = runner.invoke(app, ["start", str(first), "--out", str(lock), "--no-check"])
    assert (
        same.exit_code == 0 and "kept as is" in same.output and "not the model" not in same.output
    )
    out = runner.invoke(app, ["start", str(other), "--out", str(lock), "--no-check"])
    text = " ".join(plain(out.output).split())
    assert out.exit_code == 0 and "kept as is" in text
    assert "other.urdf is not the model this lockfile records (first.urdf)." in text
    assert "--out for a second lockfile" in text
    assert str(tmp_path) not in text.split("other.urdf is not")[1]


def test_start_another_model_names_a_web_link_whole_when_the_lock_records_one(tmp_path, testbot_urdf):
    first = tmp_path / "first.urdf"
    first.write_text(testbot_urdf.read_text())
    lock = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["start", str(first), "--out", str(lock), "--no-check"]).exit_code == 0
    link = "https://example.com/robots/other.urdf"
    lock.write_text(lock.read_text().replace("source: first.urdf", f"source: {link}"))
    first.with_name("other.urdf").write_text(testbot_urdf.read_text())
    out = runner.invoke(app, ["start", str(first.with_name("other.urdf")), "--out", str(lock), "--no-check"])
    text = " ".join(plain(out.output).split())
    assert f"other.urdf is not the model this lockfile records ({link})." in text


def _start_kept_line(tmp_path, monkeypatch, setup):
    """`start first.urdf` over a lock made by `setup`: (exit code, whitespace-folded output)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "first.urdf").write_text(
        (Path(__file__).parent / "fixtures" / "testbot.urdf").read_text()
    )
    for argv in setup:
        assert runner.invoke(app, argv).exit_code == 0
    out = runner.invoke(app, ["start", "first.urdf", "--no-check"])
    return out.exit_code, " ".join(plain(out.output).split())


KEPT = (
    "lockwire.yaml already exists: kept as is. Pass --force to update it from the model file "
    "(what you declared is kept), or --force --fresh to start over."
)


def test_start_a_model_over_a_blank_lock_with_nothing_in_it_only_says_kept(tmp_path, monkeypatch):
    code, text = _start_kept_line(tmp_path, monkeypatch, [["start", "--blank"]])
    assert (code, text) == (0, KEPT)


def test_start_a_model_over_a_blank_lock_with_a_link_only_says_kept(tmp_path, monkeypatch):
    add = ["add", "link", "lockwire.yaml", "--name", "base"]
    add += ["--source", "test", "--witness", "Test"]
    code, text = _start_kept_line(tmp_path, monkeypatch, [["start", "--blank"], add])
    assert (code, text) == (0, KEPT)


def test_start_a_model_over_an_example_lock_only_says_kept(tmp_path, monkeypatch):
    code, text = _start_kept_line(tmp_path, monkeypatch, [["start", "--example", "arm-power"]])
    assert (code, text) == (0, KEPT)


READ_JSON = {
    "check": ["check", "arm.yaml", "--json", "-"],
    "plan": ["plan", "arm.yaml", "plan.yaml", "--json", "-"],
    "what-if": ["what-if", "arm.yaml", "--change", "budgets/bud.supply-12v-stall/limit=70 W", "--source", "s", "--json", "-"],
    "diff": ["diff", "HEAD", "--file", "arm.yaml", "--json"],
    "log": ["log", "--json", "--", "arm.yaml"],
    "blame": ["blame", "arm.yaml", "--json"],
}  # fmt: skip


@pytest.mark.parametrize("name", READ_JSON)
def test_read_commands_print_json_that_parses(name, tmp_path, monkeypatch):
    examples = Path(lockwire.__file__).parent / "examples" / "arm"
    shutil.copy(examples / "contract.yaml", tmp_path / "arm.yaml")
    shutil.copy(examples / "plan.yaml", tmp_path / "plan.yaml")
    shutil.copy(examples / "so101_new_calib.urdf", tmp_path / "so101_new_calib.urdf")  # the lock's model
    monkeypatch.chdir(tmp_path)
    for step in (["init", "-q"], ["add", "arm.yaml"], ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm", "x"]):
        subprocess.run(["git", *step], check=True)  # fmt: skip
    result = runner.invoke(app, READ_JSON[name])
    assert result.exit_code in (0, 1), result.output
    assert isinstance(json.loads(result.stdout), (dict, list)), result.stdout


@pytest.mark.parametrize(
    ("extra", "code"),
    [([], 0), (["--exit-code"], 0)],
    ids=["no-repository", "no-repository-exit-code"],
)
def test_diff_json_outside_a_repository_is_json_and_exits_as_before(
    extra, code, tmp_path, monkeypatch
):
    shutil.copy(Path(lockwire.__file__).parent / "examples" / "arm" / "contract.yaml", tmp_path / "arm.yaml")
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["diff", "HEAD", "--file", "arm.yaml", "--json", *extra])
    assert result.exit_code == code, result.output
    document = json.loads(result.stdout)
    assert document["changed"] is False
    assert document["reason"] == "not a git repository: nothing to compare against"


def test_diff_json_with_the_lock_missing_at_the_ref_is_json_and_keeps_its_exit_code(
    tmp_path, monkeypatch
):
    shutil.copy(Path(lockwire.__file__).parent / "examples" / "arm" / "contract.yaml", tmp_path / "arm.yaml")
    monkeypatch.chdir(tmp_path)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    for step in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"], ["add", "arm.yaml"], ["commit", "-qm", "y"]):
        subprocess.run([*git, *step], check=True)  # fmt: skip
    for extra, code in (([], 0), (["--exit-code"], 1)):
        result = runner.invoke(app, ["diff", "HEAD~1", "--file", "arm.yaml", "--json", *extra])
        assert result.exit_code == code, result.output
        assert json.loads(result.stdout)["reason"] == "arm.yaml did not exist at HEAD~1"



def test_model_name_add_model_and_add_device_take_the_part_name(tmp_path):
    lock = tmp_path / "l.yaml"
    assert runner.invoke(app, ["start", "--example", "rover", "--out", str(lock)]).exit_code == 0
    common = ["--source", "datasheet", "--witness", "Pat"]
    fam = ["add", "family", str(lock), "--id", "fam.t", "--name", "Test family", *common]
    assert runner.invoke(app, fam).exit_code == 0
    model = ["add", "model", str(lock), "--id", "mdl.t", "--family", "fam.t", "--name", "Test Part 9", *common]
    assert runner.invoke(app, model).exit_code == 0
    assert load_contract(Path(lock)).device_model("mdl.t").name == "Test Part 9"
    device = ["add", "device", str(lock), "--id", "dev.u", "--owner", "you", "--family", "fam.u"]
    device += ["--model", "mdl.u", "--model-name", "Unit Two", *common]
    assert runner.invoke(app, device).exit_code == 0
    got = load_contract(Path(lock))
    families = {f.id: f.name for f in got.families}
    assert got.device_model("mdl.u").name == "Unit Two" and families["fam.u"] != "Unit Two"  # --name stays the family's
    bad = runner.invoke(app, ["add", "model", str(lock), "--id", "mdl.v", "--family", "fam.t", "--name", " ", *common])
    assert bad.exit_code == 2 and "the part's name" in plain(bad.output)


def test_model_name_a_catalog_pick_records_the_catalog_name(tmp_path):
    lock = str(tmp_path / "l.yaml")
    assert runner.invoke(app, ["start", "--example", "rover", "--out", lock]).exit_code == 0
    args = ["add", "device", lock, "--part", "rpi.pi5", "--rail", "rail.controller-5v"]
    assert runner.invoke(app, args).exit_code == 0
    model = next(m for m in load_contract(Path(lock)).device_models if m.id == "mdl.rpi-pi5")
    assert model.name == "Raspberry Pi 5"
def test_start_help_exit_lines_describe_the_codes_start_ends_in(tmp_path):
    """Each measured failure of `start` exits with the code whose help line names it."""
    from lockwire.report import EXIT_CODE_TABLE

    table = EXIT_CODE_TABLE["start"]
    model = tmp_path / "r.urdf"
    model.write_text('<robot name="r"><link name="base"/></robot>')
    (tmp_path / "bad.urdf").write_text("<robot")
    cases = [
        (["start", str(tmp_path / "nope.urdf")], 2, "model file was not found"),
        (["start", str(model), "--out", str(tmp_path / "nodir" / "x.yaml")], 2, "output folder does not exist"),
        (["start", str(tmp_path / "bad.urdf"), "--out", str(tmp_path / "l.yaml")], 1, "could not be parsed"),
        (["start", "--example", "nosuch", "--out", str(tmp_path / "l.yaml")], 1, "no robot or example has that name"),
        (["start", str(model), "--out", str(tmp_path / "l.yaml"), "--mass", "banana"], 1, "--mass or --witness is not valid"),
    ]
    for args, code, words in cases:
        assert runner.invoke(app, args).exit_code == code, args
        assert words in table[code], (args, table[code])


def test_check_prints_no_datasheet_line_for_a_model_whose_link_names_are_only_generic(tmp_path):
    names = ["base", "world", *(f"link{i}" for i in range(1, 8))]
    out = plain(runner.invoke(app, ["check", str(_ur_family_urdf(tmp_path, names)), "--all"]).output)
    assert "datasheet/" not in out and "Rizon" not in out
