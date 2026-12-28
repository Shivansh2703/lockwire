"""The app's Check page shows a listed copy's finding with the copy's file name.

The page payload's card title names the file and says what differs; a finding that is not about a
copy keeps its text. Fixtures: fixtures/model_copies/ and fixtures/model_copies_pairings/.
"""

import re
import shutil
from pathlib import Path

import pytest
from conftest import FIXTURES
from typer.testing import CliRunner

from lockwire import api
from lockwire.cli import app

SRC = FIXTURES / "model_copies"


def _cards(tmp_path, *copies, extra=()):
    for f in SRC.iterdir():
        shutil.copy(f, tmp_path / f.name)
    for name, data in extra:
        (tmp_path / name).write_bytes(data)
    lock = tmp_path / "lockwire.yaml"
    listed = "".join(f"  - {c}\n" for c in copies)
    lock.write_text(lock.read_text().replace("model:\n", f"model:\n  other_files:\n{listed}", 1))
    return {c["quantity"]: c for c in api.page(lock)["cards"] if c["quantity"]}


def test_a_differing_value_names_the_file_and_the_value_never_says_missing(tmp_path):
    card = _cards(tmp_path, "arm_heavy.xml")["copies/arm_heavy.xml/model/links/arm/mass"]
    assert card["title"] == "arm_heavy.xml: mass differs from the lock"
    assert "missing" not in card["title"] and "missing" not in card["body"]
    assert card["body"] == "arm_heavy.xml says 1.8 kg. The lock says 1.5 kg."
    assert "sim file" not in card["body"] + card["fix"] and "arm_heavy.xml" in card["fix"]


def test_a_copy_listed_by_absolute_path_gets_the_same_card(tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "abs.xml").write_bytes((SRC / "arm_heavy.xml").read_bytes())
    cards = _cards(tmp_path, str(other / "abs.xml"))
    card = next(c for q, c in cards.items() if q.endswith("/model/links/arm/mass"))
    assert card["title"] == "abs.xml: mass differs from the lock"
    shown = card["title"] + card["body"] + card["fix"]
    assert "missing" not in shown and "sim file" not in shown.lower()


def test_a_copy_listed_with_dots_in_its_path_gets_the_same_card(tmp_path):
    (tmp_path / "up").mkdir()
    (tmp_path / "up" / "arm_heavy.xml").write_bytes((SRC / "arm_heavy.xml").read_bytes())
    cards = _cards(tmp_path, "up/../up/arm_heavy.xml")
    card = next(c for q, c in cards.items() if q.endswith("/model/links/arm/mass"))
    assert card["title"] == "up/../up/arm_heavy.xml: mass differs from the lock"  # as listed, when short
    assert "sim file" not in (card["body"] + card["fix"]).lower()


def test_a_torque_difference_names_the_file_and_the_torque_limit(tmp_path):
    pairs = FIXTURES / "model_copies_pairings"
    (tmp_path / "arm.urdf").write_text((pairs / "arm.urdf").read_text())
    text = (pairs / "arm.xml").read_text().replace('forcerange="-10 10"', 'forcerange="-50 50"')
    (tmp_path / "copy.xml").write_text(text)
    lock = tmp_path / "lockwire.yaml"
    assert CliRunner().invoke(app, ["start", str(tmp_path / "arm.urdf"), "--out", str(lock)]).exit_code == 0
    lock.write_text(re.sub(r"^model:\n", "model:\n  other_files:\n  - copy.xml\n", lock.read_text(), count=1, flags=re.M))
    titles = [c["title"] for c in api.page(lock)["cards"] if c["quantity"].startswith("copies/")]
    assert titles == ["copy.xml: torque limit differs from the lock"]


def test_a_joint_missing_from_the_copy_names_file_and_joint(tmp_path):
    cards = _cards(tmp_path, "missing_joint.xml")
    card = next(c for q, c in cards.items() if q.startswith("copies/missing_joint.xml/model/joints/"))
    assert card["title"] == "missing_joint.xml: joint j1 is missing"


def test_copies_not_compared_stay_not_scored_and_name_their_file(tmp_path):
    cards = _cards(tmp_path, "gone.xml", "bad.xml", "extra.xml", extra=[("bad.xml", b"<mujoco><body name=")])
    assert cards["copies/gone.xml"]["title"] == "gone.xml: not compared"
    assert cards["copies/bad.xml"]["title"] == "bad.xml: not compared"
    assert cards["copies/extra.xml/extra"]["title"] == "extra.xml: has parts the lock does not have"
    assert {c["severity"] for q, c in cards.items() if q.startswith("copies/")} == {"not_scored"}


def test_a_finding_that_is_not_about_a_copy_keeps_its_text(tmp_path):
    card = _cards(tmp_path, "arm_heavy.xml")["model/links/placeholder_inertia"]
    assert card["title"] == "Couldn't check placeholder inertia"
    assert card["body"] == (
        "Nothing failed here - the check could not run. 1 link(s) with three equal round-number moments: base (0.01)."
    )


SLIDER = (
    '<robot name="s"><link name="base"><inertial><mass value="2"/><origin xyz="0 0 0"/>'
    '<inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial></link>'
    '<link name="car"><inertial><mass value="1"/><origin xyz="0 0 0"/>'
    '<inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial></link>'
    '<joint name="rail" type="prismatic"><parent link="base"/><child link="car"/><axis xyz="1 0 0"/>'
    '<limit lower="0" upper="1" effort="10" velocity="1"/></joint></robot>'
)


def _slider_card(tmp_path, old, new):
    (tmp_path / "lock.urdf").write_text(SLIDER)
    (tmp_path / "copy.urdf").write_text(SLIDER.replace(old, new))
    lock = tmp_path / "lockwire.yaml"
    assert CliRunner().invoke(app, ["start", str(tmp_path / "lock.urdf"), "--out", str(lock)]).exit_code == 0
    lock.write_text(re.sub(r"^model:\n", "model:\n  other_files:\n  - copy.urdf\n", lock.read_text(), count=1, flags=re.M))
    return next(c for c in api.page(lock)["cards"] if c["quantity"].startswith("copies/"))


def test_a_sliding_joints_effort_is_a_force_limit_in_newtons(tmp_path):
    card = _slider_card(tmp_path, 'effort="10"', 'effort="50"')
    assert card["title"] == "copy.urdf: force limit differs from the lock"
    assert card["body"] == "copy.urdf says 50 N. The lock says 10 N."


def test_a_speed_limit_difference_is_titled_speed_limit(tmp_path):
    card = _slider_card(tmp_path, 'velocity="1"', 'velocity="3"')
    assert card["title"] == "copy.urdf: speed limit differs from the lock"
    assert card["severity"] == "violation"


def test_a_merged_body_is_a_not_scored_card_naming_the_file(tmp_path):
    for f in SRC.iterdir():
        shutil.copy(f, tmp_path / f.name)
    lock = tmp_path / "made.yaml"
    assert CliRunner().invoke(app, ["start", str(SRC / "merge.urdf"), "--out", str(lock)]).exit_code == 0
    lock.write_text(re.sub(r"^model:\n", "model:\n  other_files:\n  - merge_ok.xml\n", lock.read_text(), count=1, flags=re.M))
    card = next(c for c in api.page(lock)["cards"] if c["quantity"].startswith("copies/"))
    assert card["title"] == "merge_ok.xml: merged body not compared"
    assert card["severity"] == "not_scored"
    assert card["body"] == "Nothing failed here - the check could not run. Not compared: body 'base' holds imu, sensor as well."
    assert card["fix"] == "Nothing to do; they are compared only for a body that is not merged"


def _listed(tmp_path, lock_name, lock_text, copies):
    """The copy cards of a lock made from `lock_text` that lists `copies` ({listed name: file text, or None})."""
    (tmp_path / lock_name).write_text(lock_text)
    lock = tmp_path / "lockwire.yaml"
    assert CliRunner().invoke(app, ["start", str(tmp_path / lock_name), "--out", str(lock)]).exit_code == 0
    listed = "".join(f"  - {n}\n" for n in copies)
    lock.write_text(re.sub(r"^model:\n", "model:\n  other_files:\n" + listed, lock.read_text(), count=1, flags=re.M))
    for n, text in copies.items():
        if text is not None:
            where = Path(n) if Path(n).is_absolute() else tmp_path / n
            where.parent.mkdir(parents=True, exist_ok=True)
            where.write_text(text)
    return [c for c in api.page(lock)["cards"] if (c["quantity"] or "").startswith("copies/")]


def _fx(name):
    return (SRC / name).read_text()


_ARM_URDF = _fx("arm.urdf")
# (id, lock model name, lock model text, listed copy, the copy's text)
KINDS = [
    ("mass", "arm.urdf", _ARM_URDF, "arm_heavy.xml", _fx("arm_heavy.xml")),
    ("com", "arm.urdf", _ARM_URDF, "com_off.xml", _fx("arm.xml").replace('pos="0 0 0.1"', 'pos="0 0 0.5"')),
    ("torque", "arm.urdf", _ARM_URDF, "torque_off.xml", _fx("arm.xml").replace('forcerange="-10 10"', 'forcerange="-50 50"')),
    ("lower", "slider.urdf", SLIDER, "lower_off.urdf", SLIDER.replace('lower="0"', 'lower="0.5"')),
    ("upper", "slider.urdf", SLIDER, "upper_off.urdf", SLIDER.replace('upper="1"', 'upper="2"')),
    ("force", "slider.urdf", SLIDER, "force_off.urdf", SLIDER.replace('effort="10"', 'effort="50"')),
    ("speed", "slider.urdf", SLIDER, "speed_off.urdf", SLIDER.replace('velocity="1"', 'velocity="3"')),
    ("joint_missing", "arm.urdf", _ARM_URDF, "missing_joint.xml", _fx("missing_joint.xml")),
    ("link_missing", "arm.urdf", _ARM_URDF, "renamed.xml", _fx("renamed.xml")),
    ("extra_part", "arm.urdf", _ARM_URDF, "extra.xml", _fx("extra.xml")),
    ("file_not_found", "arm.urdf", _ARM_URDF, "gone.xml", None),
    ("merged_body", "merge.urdf", _fx("merge.urdf"), "merge_ok.xml", _fx("merge_ok.xml")),
]


@pytest.mark.parametrize(("kind", "lock_name", "lock_text", "copy", "text"), KINDS, ids=[k[0] for k in KINDS])
def test_a_file_name_keeps_its_own_case_in_every_kind_of_card(tmp_path, kind, lock_name, lock_text, copy, text):
    cards = _listed(tmp_path, lock_name, lock_text, {copy: text})
    assert cards, kind
    for card in cards:
        shown = card["title"] + " | " + card["body"] + " | " + card["fix"]
        assert card["title"].startswith(copy + ":"), (kind, card["title"])
        assert copy[0].upper() + copy[1:] not in shown, (kind, shown)


def test_the_missing_joint_card_for_a_lower_case_file_name(tmp_path):
    cards = _listed(tmp_path, "arm.urdf", _ARM_URDF, {"missing_joint.xml": _fx("missing_joint.xml")})
    (card,) = [c for c in cards if c["severity"] == "violation"]
    assert card["title"] == "missing_joint.xml: joint j1 is missing"
    assert card["body"] == "missing_joint.xml has no joint j1. The lock has joint j1."


def test_two_long_named_copies_with_one_base_name_show_their_listed_names(tmp_path):
    names = [str(tmp_path / ("a_folder_with_a_long_name_number_" + d) / "arm.xml") for d in ("one", "two")]
    cards = _listed(tmp_path, "arm.urdf", _ARM_URDF, {n: _fx("arm_heavy.xml") for n in names})
    cards = sorted((c for c in cards if c["severity"] == "violation"), key=lambda c: c["title"])
    assert [c["title"] for c in cards] == [f"{n}: mass differs from the lock" for n in names]
    assert [c["body"] for c in cards] == [f"{n} says 1.8 kg. The lock says 1.5 kg." for n in names]
    assert cards[0]["fix"] != cards[1]["fix"]


def test_one_long_named_copy_alone_still_shows_its_base_name(tmp_path):
    name = str(tmp_path / "a_folder_with_a_long_name_number_one" / "arm.xml")
    cards = _listed(tmp_path, "arm.urdf", _ARM_URDF, {name: _fx("arm_heavy.xml")})
    (card,) = [c for c in cards if c["severity"] == "violation"]
    assert card["title"] == "arm.xml: mass differs from the lock"
