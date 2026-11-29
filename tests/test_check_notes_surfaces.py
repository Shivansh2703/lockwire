"""The "values not compared" note rides as data: `check --json`, the HTML report and the page payload."""

import pytest

from lockwire import api
from lockwire.checks import run_record_checks
from lockwire.page import build_payload
from lockwire.report_html import render_html
from lockwire.schema import Contract, RobotInfo
from lockwire.urdf import parse_urdf

SAID = "were not compared because the model's structure changed"


def _contract(tmp_path, testbot_urdf, *, edited: bool):
    urdf = tmp_path / "robot.urdf"
    urdf.write_text(testbot_urdf.read_text())
    contract = Contract(robot=RobotInfo(name="testbot"), model=parse_urdf(urdf))
    if edited:  # a joint limit changes after the lock: the structure hash no longer matches
        urdf.write_text(urdf.read_text().replace('upper="1.57"', 'upper="1.2"'))
    return contract


@pytest.mark.parametrize("edited", [True, False])
def test_check_json_and_html_carry_the_note_only_when_structure_changed(tmp_path, testbot_urdf, edited):
    contract = _contract(tmp_path, testbot_urdf, edited=edited)
    document = api.check_document(contract, run_record_checks(contract))
    html = render_html(contract)
    page = build_payload(contract)  # the app's Check page reads this
    if edited:
        assert len(document["notes"]) == 1 and SAID in document["notes"][0]
        assert SAID in html  # the page data carries the line
        assert "DATA.notes" in html  # and the page draws it
        assert page["notes"] == document["notes"]
    else:
        assert "notes" not in document
        assert SAID not in html
        assert page["notes"] == []
