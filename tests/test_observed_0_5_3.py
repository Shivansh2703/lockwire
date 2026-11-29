"""Words 0.5.3 stored in a finding's observed text that this build words with "lockfile".

A lock holding an accepted finding, and a baseline file, keep the text they were written with.
Both are matched through `checks._OLD_WORDS`, so a text accepted or baselined in 0.5.3's words
must still be set aside. One test per text, each red if its old-words entry is taken out.
(The two paid preflight texts, the scene-only text and the structure-drift text are never
accepted or baselined: `lockwire accept` and `check --baseline` never see the first three, and
lock drift is never set aside or baselined, so they have no entry.)
"""

import json
import shutil
from pathlib import Path

import pytest
from conftest import lock_appender, lockfile_only
from typer.testing import CliRunner

from lockwire import checks
from lockwire.checks import canonical_observed
from lockwire.cli import app

FIXTURES = Path(__file__).parent / "fixtures"
runner = CliRunner()
LOCKFILE, CONTRACT = "lockfile", "contract"


def _open_loop(tmp_path: Path) -> tuple[str, str]:
    """A four-bar whose joint axis is not recorded: (finding id prefix, the sentence now)."""
    lock = lockfile_only(FIXTURES / "fourbar_grashof" / "lockwire.yaml", tmp_path)
    text = lock.read_text()
    lock.write_text(text.replace("      axis: [0.0, 0.0, 1.0]\n", "", 1))
    shutil.copy(lock, Path("lockwire.yaml"))
    return "model/mechanisms/", "a four-bar whose joint axes the lockfile does not record,"


SCENES = {"four_bar": _open_loop}
ENTRY = {"four_bar": "four-bar whose"}  # a word of the entry's pattern


def _findings() -> list[dict]:
    return json.loads(runner.invoke(app, ["check", "--json", "-"]).stdout)["findings"]


def _pick(prefix_or_id: str, sentence: str) -> dict:
    (found,) = [
        f
        for f in _findings()
        if f["quantity"].startswith(prefix_or_id) and sentence in f["observed"]
    ]
    return found


def _accept(rows: list[tuple[str, str]]) -> None:
    with lock_appender("lockwire.yaml") as f:
        f.write("accepted:\n")
        for q, observed in rows:
            f.write(
                f"- id: {q}\n  observed: {json.dumps(observed)}\n  reason: known\n"
                "  provenance:\n    witness: Maya Chen\n    source: review\n    locked_at: 2026-11-01\n"
            )


def _setup(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    prefix, sentence = SCENES[name](tmp_path)
    found = _pick(prefix, sentence)
    return found, sentence


def _accepted_quantities() -> list[str]:
    return [
        f["quantity"]
        for f in json.loads(runner.invoke(app, ["check", "--json", "-"]).stdout)["accepted"]
    ]


def _without_entry(monkeypatch, name):
    kept = tuple(e for e in checks._OLD_WORDS if ENTRY[name] not in e[0].pattern)
    assert len(kept) == len(checks._OLD_WORDS) - 1
    monkeypatch.setattr(checks, "_OLD_WORDS", kept)


@pytest.mark.parametrize("name", SCENES)
def test_a_finding_accepted_in_0_5_3_words_stays_accepted(name, tmp_path, monkeypatch):
    found, sentence = _setup(name, tmp_path, monkeypatch)
    old = found["observed"].replace(LOCKFILE, CONTRACT)
    assert old != found["observed"] and canonical_observed(old) == found["observed"]
    _accept([(found["quantity"], old)])
    assert found["quantity"] in _accepted_quantities()
    assert found["quantity"] not in [f["quantity"] for f in _findings()]
    _without_entry(monkeypatch, name)  # the entry is what keeps it accepted
    assert found["quantity"] in [f["quantity"] for f in _findings()]


@pytest.mark.parametrize("name", SCENES)
def test_a_finding_accepted_in_today_s_words_is_accepted(name, tmp_path, monkeypatch):
    found, _ = _setup(name, tmp_path, monkeypatch)
    _accept([(found["quantity"], found["observed"])])
    assert found["quantity"] in _accepted_quantities()


@pytest.mark.parametrize("name", SCENES)
def test_a_baseline_written_in_0_5_3_words_does_not_make_the_finding_new(
    name, tmp_path, monkeypatch
):
    found, _ = _setup(name, tmp_path, monkeypatch)
    runner.invoke(app, ["check", "--write-baseline", "now.json"])
    rows = json.loads(Path("now.json").read_text())["findings"]
    assert found["observed"] in [r["observed"] for r in rows]
    for r in rows:  # as 0.5.3 wrote it
        r["observed"] = r["observed"].replace(LOCKFILE, CONTRACT)
    Path("old.json").write_text(json.dumps({"findings": rows}))
    for baseline in ("now.json", "old.json"):
        out = runner.invoke(app, ["check", "--baseline", baseline]).output.replace("\n", " ")
        assert "no new findings since" in out, baseline
    _without_entry(monkeypatch, name)
    assert "no new findings since" not in runner.invoke(
        app, ["check", "--baseline", "old.json"]
    ).output.replace("\n", " ")


def test_relative_model_path_rows_in_0_5_1_and_0_5_3_words_read_as_today():
    now = "model file m/x.urdf: relative path, no lockfile base dir: not resolvable; structure drift not scored"
    v051 = "URDF m/x.urdf: relative path, no contract base dir — not resolvable; structure drift not scored"
    v053 = "model file m/x.urdf: relative path, no contract base dir: not resolvable; structure drift not scored"
    assert canonical_observed(v051) == canonical_observed(v053) == now


def test_relative_model_path_row_accepted_in_0_5_3_words_stays_accepted(tmp_path, monkeypatch):
    """Only reachable in-process (no lockfile folder to resolve against), so run in-process."""
    from lockwire.checks import _set_aside_accepted, check_urdf_drift
    from lockwire.schema import load_contract

    from conftest import with_web_link_model

    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", "--example", "quadruped"]).exit_code == 0
    lock = with_web_link_model(Path("lockwire.yaml"))
    web = next(
        x.split("source: ")[1] for x in lock.read_text().splitlines() if "source: https" in x
    )
    lock.write_text(lock.read_text().replace(web, "m/x.urdf"))
    (finding,) = check_urdf_drift(load_contract(lock))
    assert "no lockfile base dir" in finding.observed
    _accept([(finding.quantity, finding.observed.replace("lockfile base", "contract base"))])
    kept, accepted = _set_aside_accepted(load_contract(lock), [finding])
    assert (kept, len(accepted)) == ([], 1)
    monkeypatch.setattr(
        checks,
        "_OLD_WORDS",
        tuple(e for e in checks._OLD_WORDS if "model file (" not in e[0].pattern),
    )
    kept, accepted = _set_aside_accepted(load_contract(lock), [finding])
    assert len(kept) == 1 and accepted == []
