"""Locks saved by three generations of Lockwire (the 0.5.4 release, the code before the
MuJoCo and URDF lock additions, this code) keep their verdict on an unchanged model. An older
lock says once which values it does not hold; a missing value is never a NO-GO.
Each lock was made by that generation's own code and is not edited; each gave GO, exit 0, on it."""

import re
import shutil

import pytest
from typer.testing import CliRunner

from lockwire.cli import app

from conftest import FIXTURES

runner = CliRunner()
DIR = FIXTURES / "lock_generations"
OLD_LINE = r"^\s*model/joints/\S+: .* are not in this lock, so they were not compared(?:; re-lock once to record them: (.*))?$"


@pytest.mark.parametrize("model", ["arm.xml", "arm.urdf"])
@pytest.mark.parametrize("gen", ["054", "s10", "new"])
def test_saved_lock_keeps_its_verdict_and_older_ones_say_so_once(tmp_path, gen, model):
    if model == "arm.xml":
        lock = {"054": "m054", "s10": "ms10", "new": "mnew"}[gen]
    else:
        lock = {"054": "u054", "s10": "us10", "new": "unew"}[gen]
    for name in (model, f"{lock}.yaml"):
        shutil.copy(DIR / name, tmp_path / name)
    result = runner.invoke(app, ["check", str(tmp_path / f"{lock}.yaml")])
    assert result.exit_code == 0
    old = 0 if gen == "new" else 1
    lines = re.findall(OLD_LINE, result.output, re.M)
    assert len(lines) == old
    if old:  # the default screen carries the re-lock command, for this lock's own model and file
        assert re.fullmatch(rf"lockwire start \S*{re.escape(model)} --out \S*{lock}\.yaml --force", lines[0])
    assert "re-lock once" not in result.output or old
    # the older lock adds that one line and nothing else (the MuJoCo file's own standing line stays)
    standing = 1 if model == "arm.xml" else 0
    got = re.search(r"Not scored \((\d+)\)", result.output)
    assert (int(got.group(1)) if got else 0) == standing + old
