import csv
import io
import json

from typer.testing import CliRunner

from lockwire.catalog import _SEED_PATH, _shared_catalog, _shared_robots
from lockwire.cli import app

runner = CliRunner()


def _run(*args):
    return runner.invoke(app, ["catalog", *args], catch_exceptions=False)


def test_show_a_robot_prints_link_scope_date_and_how_to_correct():
    r = _run("show", "UR5E")  # case does not matter
    row = next(x for x in _shared_robots() if x.id == "ur5e")
    mass = row.numbers["mass_total"]
    assert r.exit_code == 0
    assert row.name in r.output
    assert "    " + mass.url in r.output.splitlines()  # the link sits whole on its own line
    assert "includes the cable" in r.output and str(mass.retrieved) in r.output
    assert "CONTRIBUTING.md" in r.output.splitlines()[-1]


def test_show_a_servo_prints_kind_and_source():
    r = _run("show", "feetech.sts3215")
    part = next(p for p in _shared_catalog(_SEED_PATH).parts if p.id == "feetech.sts3215")
    assert r.exit_code == 0 and part.name in r.output
    assert "datasheet" in r.output and "    " + part.numbers["mass"].source.split()[0] in r.output.splitlines()
    assert "catalog_seed.yaml" in r.output.splitlines()[-1]


def test_show_an_unknown_id_says_so_with_near_ids_and_exits_nonzero():
    r = _run("show", "ur5ee")
    assert r.exit_code == 1 and "no robot or part has the id 'ur5ee'" in r.output
    assert "ur5e" in r.output


def test_json_holds_every_shipped_id_and_nothing_else():
    robots = json.loads(_run("robots", "--json").output)
    assert [x["id"] for x in robots] == [x.id for x in _shared_robots()]
    parts = json.loads(_run("parts", "--json").output)
    assert [x["id"] for x in parts] == [p.id for p in _shared_catalog(_SEED_PATH).parts]
    assert parts[0]["numbers"] and "source" in next(iter(parts[0]["numbers"].values()))
    narrowed = json.loads(_run("parts", "--json", "RASPBERRY").output)
    assert 0 < len(narrowed) < len(parts)


def test_csv_has_one_header_and_one_line_per_number():
    for cmd, rows in (
        ("robots", _shared_robots()),
        ("parts", _shared_catalog(_SEED_PATH).parts),
    ):
        got = list(csv.reader(io.StringIO(_run(cmd, "--csv").output)))
        assert got[0] == ["id", "quantity", "value", "unit", "kind", "scope", "source", "retrieved"]
        assert len(got) - 1 == sum(len(x.numbers) for x in rows)


def test_json_and_csv_together_are_refused_and_plain_output_is_unchanged():
    r = _run("robots", "--json", "--csv")
    assert r.exit_code == 2 and "not both" in r.output
    plain = _run("robots").output.splitlines()
    assert plain[0].startswith("Datasheet records, not models")
    assert plain[1:] == [f"{x.id}  {x.name}" for x in _shared_robots()]
    assert "no part matches 'xyz'" in _run("parts", "xyz").output


def test_every_printed_value_reads_back_exactly():
    for cmd, rows in (("robots", _shared_robots()), ("parts", _shared_catalog(_SEED_PATH).parts)):
        got = list(csv.reader(io.StringIO(_run(cmd, "--csv").output)))[1:]
        want = [(r.id, q, n.value) for r in rows for q, n in r.numbers.items()]
        assert [(a, b, float(c)) for a, b, c, *_ in got] == want
    for row, text in (
        ("actobotics.585442", "36.00389436875 g"),
        ("actobotics.585004", "163.57674843125 g"),
        ("cubemars.ak70-10", "7.534788e-05"),
        ("x500.imu.bmi088", "235.3596"),
    ):
        assert text in _run("show", row).output


def test_correction_line_says_what_contributing_says_for_each_kind(tmp_path, monkeypatch):
    robot = _run("show", "ur5e").output.splitlines()[-1]
    assert '"Dispute a robot row"' in robot and "CONTRIBUTING.md" in robot and "source" in robot
    part = _run("show", "feetech.sts3215").output.splitlines()[-1]
    assert part == (
        "A part's number is corrected by a pull request to the Lockwire repository that changes "
        "its row in src/lockwire/catalog_seed.yaml and cites the maker's page."
    )
    for row in ("ur5e", "feetech.sts3215", "sts3251"):
        assert "no paragraph" not in _run("show", row).output
    (tmp_path / ".lockwire").mkdir()
    (tmp_path / ".lockwire" / "parts.yaml").write_text(
        "- id: mine.widget\n  family: fam.servo.smart\n  name: My widget\n"
        "  numbers:\n    mass: {value: 1, unit: kg, kind: assumed, source: ASSUMED placeholder}\n"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    own = _run("show", "mine.widget").output
    assert "parts.yaml" in own.splitlines()[-1] and "CONTRIBUTING" not in own


def test_the_id_is_trimmed_and_a_long_one_is_cut_in_the_not_found_line():
    assert _run("show", "  UR5E  ").exit_code == 0
    said = _run("show", "x" * 3000).output
    assert "x" * 60 + "..." in said and "x" * 61 not in said


def test_quotes_labels_and_near_ids():
    ur = _run("show", "ur5e").output
    assert "  total mass: 20.6 kg" in ur and "  reach: 0.85 m" in ur and "  joints: 6 " in ur
    assert '""' not in ur and 'Weight including cable 20,6 kg"' in ur
    some = [r for r in _shared_catalog(_SEED_PATH).parts if any('"' in n.source for n in r.numbers.values())][0]
    assert '""' not in _run("show", some.id).output and '"""' not in _run("show", some.id).output
    near = _run("show", "sts3251").output
    assert "feetech.sts3250" in near and near.index("sts3250") < near.index("sts3215")
    none = _run("show", "nope-robot").output
    assert "Did you mean" not in none and "lockwire catalog parts" in none and "lockwire catalog robots" in none
    assert "Did you mean ur5e" in _run("show", "ur5ee").output
