import json
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path
import pytest
from rich.console import Console
from typer.testing import CliRunner
from lockwire import report_html
from lockwire.checks import run_record_checks
from lockwire.cli import app
from lockwire.plan import AssertionOutcome, PlanReport
from lockwire.report import VERDICT_EXIT_CODES, VERDICT_SEP, Finding, RecordReport, ScoredRecord, render, verdict
from lockwire.report_html import render_html
from lockwire.schema import Physical, Provenance, Quantity, load_contract
from conftest import LIMIT_RAISED_MARK_TEXT


FIXTURES = Path(__file__).parent / "fixtures"
X500 = FIXTURES / "x500" / "contract.yaml"


def _cluster_finding(
    member: str,
    *,
    clustered: bool = True,
    source: str | None = None,
    cluster_root: str = "rail.5v",
) -> Finding:
    return Finding(
        severity="violation",
        quantity=f"devices/{member}/voltage",
        observed="4.4 V",
        expected="at least 4.8 V",
        dependent=member,
        owner="power",
        source=source,
        action=f"inspect {member}",
        cluster_root=cluster_root if clustered else None,
        cluster_members=(member,) if clustered else (),
    )


def _plain_render(findings: list[Finding]) -> tuple[int, str]:
    console = Console(record=True, width=200, color_system=None)
    result = render(findings, console)
    return result, console.export_text()


def test_verdict_uses_the_machine_exit_code_table(monkeypatch):
    decisions = [
        verdict([]),
        verdict(
            [
                Finding(
                    severity="warning",
                    quantity="q",
                    observed="o",
                    expected="e",
                    action="inspect q",
                )
            ]
        ),
        verdict(
            [
                Finding(
                    severity="violation",
                    quantity="q",
                    observed="o",
                    expected="e",
                    action="inspect q",
                )
            ]
        ),
        verdict(RecordReport([], scored=0)),
        verdict(PlanReport(outcomes=[AssertionOutcome(path="steps[0]", status="ERROR")])),
    ]
    assert {(decision.code, decision.exit_code) for decision in decisions} == set(
        VERDICT_EXIT_CODES.items()
    )

    monkeypatch.setitem(VERDICT_EXIT_CODES, "GO", 17)
    assert verdict([]).exit_code == 17


def test_render_wraps_at_the_default_80_column_width():
    """Pinning tests/conftest.py's COLUMNS to 200 for the whole suite so a
    parallel worker's tmp-path tail (``/popen-gwN/``) could not tip a phrase
    assertion over rich's wrap. Measurement showed that afterwards no
    test in the suite exercises the narrow, default 80-column terminal at all —
    this restores that one path, deliberately scoped to `render()` itself
    rather than reopening the pin.

    Every string here is a fixed literal, not a tmp_path or any other value
    whose length depends on the OS, the worker id or the machine — so this is
    sensitive to the console width it is given, and only to that.
    """
    finding = Finding(
        severity="violation",
        quantity="devices/pm02-5v-regulator-bank-primary/voltage",
        observed="4.4 V",
        expected="at least 4.8 V, with margin for a cold-start transient sag",
        dependent="pm02-5v-regulator-bank-primary",
        owner="power",
        source="rail.5v",
        action="inspect pm02-5v-regulator-bank-primary wiring and connector seating",
        next_command="lockwire check robots/pm02-5v-regulator-bank-primary.urdf --mass '1.8 kg' "
        "--source https://example.com/pm02.pdf",
    )
    narrow = Console(record=True, width=80, color_system=None)
    render([finding], narrow)
    wide = Console(record=True, width=200, color_system=None)
    render([finding], wide)

    narrow_text = narrow.export_text()
    wide_text = wide.export_text()
    assert narrow_text.count("\n") > wide_text.count("\n"), (
        "narrower console should wrap the finding onto more lines"
    )
    # Same content either way — width changes layout, not what is said.
    assert " ".join(narrow_text.split()) == " ".join(wide_text.split())
    assert f"  run: {finding.next_command}\n" in narrow_text  # a command never wraps


def _html_data(html: str) -> dict:
    payload = html.split("const DATA=", 1)[1].split(";\nconst NS=", 1)[0]
    return json.loads(payload)


@pytest.mark.parametrize(
    ("head", "ours"),
    [
        ("<title>lockwire lockfile report</title>", True),
        ("<title>lockwire contract report</title>", True),  # a page an older Lockwire wrote
        ("<title>my notes</title>", False),
    ],
)
def test_report_overwrites_only_a_page_it_wrote(tmp_path, head, ours):
    lock = tmp_path / "robot.yaml"
    shutil.copy(X500, lock)
    page = tmp_path / "robot-report.html"
    page.write_text(f"<html><head>{head}</head></html>")

    result = CliRunner().invoke(app, ["report", str(lock)])

    if ours:
        assert result.exit_code != 2 and "replaced" in result.output
        assert "<title>lockwire lockfile report</title>" in page.read_text()
    else:
        assert result.exit_code == 2 and "is not a Lockwire report" in result.output
        assert page.read_text() == f"<html><head>{head}</head></html>"


def test_x500_report_contains_real_pm02_no_go(tmp_path):
    out = tmp_path / "report.html"

    result = CliRunner().invoke(app, ["report", str(X500), "-o", str(out)])

    assert result.exit_code == 0
    html = out.read_text()
    finding = next(
        item
        for item in _html_data(html)["findings"]
        if item["quantity"] == "budgets/bud.power.pm02-5v"
    )
    assert finding["observed_quantity"]["value"] == pytest.approx(35.20)
    assert finding["observed_quantity"]["unit"] == "W"
    assert finding["expected_quantity"]["value"] == pytest.approx(15.60)
    assert finding["expected_quantity"]["unit"] == "W"
    # Rendered prose in the DATA payload stays unchanged for humans / existing UI.
    assert finding["observed"] == "35.20 W (draw mode: nominal)"
    assert finding["expected"] == "<= 15.60 W"
    assert '"verdict":"NO-GO"' in html
    # the radio joining the power tree also flips the
    # 7W-mode budget to a real violation (17.2 W > 15.6 W).
    assert '"violations":2' in html


def test_report_renders_witness_and_locked_at():
    """report_html.py must render witness/locked_at alongside source, same as
    gui already does — a finding with provenance shows all three.
    Mutation bite: revert the witness/locked_at threading in checks.py (the
    Finding call sites go back to setting only source) and this fails.
    """
    contract = load_contract(X500)
    html = render_html(contract)
    html_data = _html_data(html)
    finding = next(
        item
        for item in html_data["findings"]
        if item["quantity"] == "topology/buses/bus.can.dronecan/bandwidth"
    )

    assert finding["witness"] == "none named (declared, not measured)"  # the stored w0, in words
    assert finding["locked_at"] == "2026-07-25"
    assert '"witness":"none named (declared, not measured)"' in html
    assert '"locked_at":"2026-07-25"' in html


def test_redact_paths_leaves_no_absolute_path(monkeypatch):
    """--redact-paths shortens an absolute filesystem path to its
    basename and drops the owner/witness names, so a page meant to leave the
    machine doesn't carry either. Mutation bite: redact in the template
    instead of the shared string path (report_html._redact_path /
    _redact_witness) — leave one absolute path in a finding's source line —
    and this goes red.
    """
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    finding = Finding(
        severity="warning",
        quantity="devices/dev.imu/accel_z",
        observed="1 m/s^2",
        expected="2 m/s^2",
        owner="alex",
        source="/Users/alex/private/datasheet.pdf",
        witness="alex",
        action="check it",
    )
    monkeypatch.setattr(
        report_html, "run_record_checks", lambda contract, **_: RecordReport([finding])
    )

    full = render_html(contract)
    redacted = render_html(contract, redact_paths=True)

    assert "/Users/alex/private/datasheet.pdf" in full
    assert "/Users/alex" not in redacted
    assert "datasheet.pdf" in redacted

    full_data = _html_data(full)["findings"][0]
    redacted_data = _html_data(redacted)["findings"][0]
    assert full_data["owner"] == "alex"
    assert full_data["witness"] == "alex"
    assert redacted_data["owner"] is None
    assert redacted_data["witness"] is None
    assert redacted_data["source"] == "datasheet.pdf"


def test_footer_names_the_redaction():
    """The footer prints the exact command line the page was made
    with, so a reader can tell a redacted page from a full one."""
    contract = load_contract(FIXTURES / "contract_clean.yaml")

    redacted = render_html(
        contract,
        redact_paths=True,
        cli_line="lockwire report lockwire.yaml --out <this file> --redact-paths",
    )
    plain = render_html(contract, cli_line="lockwire report lockwire.yaml --out <this file>")

    assert "--redact-paths" in redacted
    assert "--redact-paths" not in plain


def test_redact_paths_sweeps_the_whole_document_not_a_field_list(monkeypatch):
    """The redaction only covered source/owner/witness — an
    absolute path in ``cli_line`` (a JSON field) or in the free-text
    observed/expected/action fields survived. Rather than test a field list
    (which a new leaky field would silently dodge), this builds a contract
    where EVERY string-shaped finding field carries an absolute path and
    asserts the redacted document's bytes contain no ``/Users/`` anywhere —
    a claim about the whole document, not about the fields anyone thought to
    name.

    Mutation bite: skip the boundary sweep in ``report_html._payload`` (or
    weaken its regex to a whole-field match like ``_redact_path``'s) and one
    of the observed/expected/action/cli_line assertions goes red, naming the
    still-leaking field.
    """
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    leaky_path = "/Users/alex/private/robot-notes/datasheet.pdf"
    # an Electron app is cross-platform, so a contract authored on
    # Windows carries Windows-shaped paths (drive-letter, and UNC) into the
    # report. The POSIX-only regex missed both on the first respin.
    windows_path = r"C:\Users\alex\Documents\datasheet.pdf"
    unc_path = r"\\fileserver\alex\datasheet.pdf"
    finding = Finding(
        severity="warning",
        quantity="devices/dev.imu/accel_z",
        observed=(f"measured against the recording at {leaky_path}, also seen at {windows_path}"),
        expected=f"threshold from the sheet at {leaky_path}, also at {unc_path}",
        owner="alex",
        source=leaky_path,
        witness="alex",
        action=f"open {leaky_path} and confirm the datasheet value",
    )
    monkeypatch.setattr(
        report_html, "run_record_checks", lambda contract, **_: RecordReport([finding])
    )

    redacted = render_html(
        contract,
        redact_paths=True,
        cli_line=f"lockwire report {leaky_path} --out <this file> --redact-paths",
    )

    assert "/Users/" not in redacted
    assert "alex" not in redacted
    # still a real, renderable document — a redactor that emptied the page
    # would trivially pass a bytes-only assertion.
    data = _html_data(redacted)
    row = data["findings"][0]
    assert "datasheet.pdf" in row["observed"]
    assert "datasheet.pdf" in row["expected"]
    assert "datasheet.pdf" in row["action"]
    assert row["source"] == "datasheet.pdf"
    assert data["cli_line"] is not None
    assert "datasheet.pdf" in data["cli_line"]
    assert "<title>" in redacted


def test_bus_bitrate_and_budget_limit_sources_transfer_to_findings():
    contract = load_contract(FIXTURES / "contract_clean.yaml")

    def provenance(source: str) -> Provenance:
        return Provenance(
            witness="w0",
            source=source,
            locked_at=date(2026, 7, 26),
        )

    bus = contract.topology.buses[0]
    bus.bitrate = 100_000
    bus.provenance = provenance("USB configured bitrate record")
    budget = next(item for item in contract.budgets if item.kind == "mass_total")
    budget.limit = Quantity(value=1, unit="g")
    budget.provenance = provenance("mass budget decision")

    findings = {finding.quantity: finding for finding in run_record_checks(contract)}

    assert findings["topology/buses/bus.usb0/bandwidth"].source == ("USB configured bitrate record")
    assert findings["budgets/bud.mass.devices"].source == "mass budget decision"


def test_budget_limit_exceeding_rail_capacity_cites_budget_source(monkeypatch):
    contract = load_contract(FIXTURES / "contract_clean.yaml")

    def provenance(source: str) -> Provenance:
        return Provenance(
            witness="w0",
            source=source,
            locked_at=date(2026, 7, 26),
        )

    rail = contract.rail("rail.5v")
    budget = next(item for item in contract.budgets if item.id == "bud.power.rail5v")
    rail.provenance = provenance("rail capacity datasheet")
    budget.limit = Quantity(value=8, unit="W")
    budget.provenance = provenance("budget limit decision")

    finding = next(
        finding
        for finding in run_record_checks(contract)
        if finding.quantity == "budgets/bud.power.rail5v/limit"
    )
    _, text_report = _plain_render([finding])
    monkeypatch.setattr(
        report_html,
        "run_record_checks",
        lambda contract, **_: RecordReport([finding]),
    )
    html = render_html(contract)
    html_data = _html_data(html)

    assert finding.observed == "8.00 W"
    assert finding.source == "budget limit decision"
    assert "source: budget limit decision" in text_report
    assert "rail capacity datasheet" not in text_report
    assert html_data["findings"][0]["source"] == "budget limit decision"
    assert "rail capacity datasheet" not in html


def test_rail_capacity_exceeded_cites_rail_source(monkeypatch):
    contract = load_contract(FIXTURES / "contract_clean.yaml")

    def provenance(source: str) -> Provenance:
        return Provenance(
            witness="w0",
            source=source,
            locked_at=date(2026, 7, 26),
        )

    rail = contract.rail("rail.5v")
    budget = next(item for item in contract.budgets if item.id == "bud.power.rail5v")
    rail.provenance = provenance("rail capacity datasheet")
    budget.limit = Quantity(value=1, unit="W")
    budget.provenance = provenance("budget limit decision")

    finding = next(
        finding
        for finding in run_record_checks(contract)
        if finding.quantity == "budgets/bud.power.rail5v"
    )
    _, text_report = _plain_render([finding])
    monkeypatch.setattr(
        report_html,
        "run_record_checks",
        lambda contract, **_: RecordReport([finding]),
    )
    html = render_html(contract)
    html_data = _html_data(html)

    assert finding.observed == "2.40 W"
    assert finding.source == "rail capacity datasheet"
    assert "source: rail capacity datasheet" in text_report
    assert "budget limit decision" not in text_report
    assert html_data["findings"][0]["source"] == "rail capacity datasheet"
    # The rule this guards is that the *finding* cites the rail, not the budget
    # limit's own decision. The whole-document proxy for that became too broad
    # once budget rows started carrying their limit's provenance: the
    # budget row is where "budget limit decision" belongs, and the finding is
    # where it must still never appear.
    assert "budget limit decision" not in json.dumps(html_data["findings"])
    budget_row = next(row for row in html_data["budgets"] if row["id"] == "bud.power.rail5v")
    assert budget_row["source"] == "budget limit decision"


def test_empty_rail_budget_row_is_not_scored_not_a_pass(empty_budget_contract):
    """A budget with zero contributing power
    witnesses must never render as a pass or as "0.00 / limit W" — that reads
    as a checked, healthy rail when nothing was measured at all. Mutation
    bite: reverting to `"pass"` for every id not in `failed` turns this red.
    """
    html_data = _html_data(render_html(empty_budget_contract))
    row = next(b for b in html_data["budgets"] if b["id"] == "bud.power.empty")

    assert row["state"] == "not_scored"  # bites it reading as "pass"
    assert row["value"] is None  # bites the vacuous "0.00 W"
    assert row["note"] == "no draw declared on this rail"


def test_empty_endurance_budget_row_is_not_scored_not_a_pass(empty_endurance_budget_contract):
    """A battery with zero
    declared draw must never render as a pass or "0.00 / 15.00 min" — that
    reads as a measured, healthy endurance when nothing was ever drawn.
    """
    html_data = _html_data(render_html(empty_endurance_budget_contract))
    row = next(b for b in html_data["budgets"] if b["id"] == "bud.endurance.empty")

    assert row["state"] == "not_scored"  # bites it reading as "pass"
    assert row["value"] is None  # bites the vacuous "0.00 min"
    assert row["note"] == "no draw declared"


def test_finding_without_source_renders_exactly_as_before(monkeypatch):
    finding = _cluster_finding("dev.camera", clustered=False)
    expected_text = (
        "VIOLATION devices/dev.camera/voltage: observed 4.4 V, expected at least 4.8 V\n"
        "  dependent: dev.camera\n"
        "  owner: power\n"
        "  action: inspect dev.camera\n"
        "\nNO-GO: 1 violation(s), 0 warning(s)\n"
    )

    assert _plain_render([finding]) == (1, expected_text)

    contract = load_contract(FIXTURES / "contract_clean.yaml")
    monkeypatch.setattr(
        report_html,
        "run_record_checks",
        lambda contract, **_: RecordReport([finding]),
    )
    html_data = _html_data(render_html(contract))
    assert html_data["findings"][0]["source"] is None


def test_cluster_root_source_survives_collapse(monkeypatch):
    findings = RecordReport(
        [
            _cluster_finding("dev.able", cluster_root="dev.zephyr"),
            _cluster_finding(
                "dev.zephyr",
                source="rail capacity datasheet",
                cluster_root="dev.zephyr",
            ),
        ]
    )

    _, text_report = _plain_render(findings)
    monkeypatch.setattr(report_html, "run_record_checks", lambda contract, **_: findings)
    html_data = _html_data(render_html(load_contract(FIXTURES / "contract_clean.yaml")))

    assert "source: rail capacity datasheet" in text_report
    assert html_data["findings"][0]["source"] == "rail capacity datasheet"
    assert html_data["findings"][0]["member_findings"][0]["source"] is None
    assert html_data["findings"][0]["member_findings"][1]["source"] == ("rail capacity datasheet")


def test_clean_contract_report_is_go_without_findings():
    html = render_html(load_contract(FIXTURES / "contract_clean.yaml"))
    html_data = _html_data(html)

    assert '"verdict":"GO"' in html
    # Clean fixture emits five not_scored findings (URDF relative path,
    # bus.serial0's known-bitrate-but-no-declared-traffic disclosure,
    # and three devices with no `physical` block at all
    # treats that the same as a `physical` block with a missing mass);
    # apply the same filtering logic as _assert_clean_baseline (test_checks.py)
    findings = html_data["findings"]
    violations = [f for f in findings if f["severity"] == "violation"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    not_scored = [f for f in findings if f["severity"] == "not_scored"]
    assert violations == []
    assert warnings == []
    assert {f["quantity"] for f in not_scored} == {
        "model/structure_hash",
        "topology/buses/bus.serial0/bandwidth",
        "devices/dev.barometer/physical/mass",
        "devices/dev.gnss/physical/mass",
        "devices/dev.esc.busless/physical/mass",
        # check_edge_tolerance discloses both fixture edges as
        # not_scored when no current reading is supplied (nothing here supplies one).
        "devices/dev.imu/physical/mass",
        "model/joints/imu_mount/limits/effort",
        "topology/battery/chemistry",  # W2-8: one line asks for the pack chemistry
        # the mass budget is not scored while device masses are unknown.
        "budgets/bud.mass.devices",
    }
    urdf = next(f for f in not_scored if f["quantity"] == "model/structure_hash")
    assert "relative path" in urdf["observed"]
    assert "not resolvable" in urdf["observed"]
    assert '"violations":0' in html


def test_clustered_findings_render_as_one_alarm_in_text_and_html(monkeypatch):
    members = ("dev.camera", "dev.compute", "dev.lidar", "dev.radio")
    findings = RecordReport([_cluster_finding(member) for member in members])

    gate_result, text_report = _plain_render(findings)
    monkeypatch.setattr(report_html, "run_record_checks", lambda contract, **_: findings)
    html_data = _html_data(render_html(load_contract(FIXTURES / "contract_clean.yaml")))

    assert text_report.count("VIOLATION") == 1
    assert len(html_data["findings"]) == 1
    assert "rail.5v" in text_report
    assert html_data["findings"][0]["cluster_root"] == "rail.5v"
    assert "4 members affected" in text_report
    assert len(html_data["findings"][0]["cluster_members"]) == 4
    for member in members:
        assert member in text_report
        assert member in html_data["findings"][0]["cluster_members"]

    # Presentation collapse cannot change the gate decision or its raw counts.
    uncollapsed_result, uncollapsed_text = _plain_render(
        [_cluster_finding(member, clustered=False) for member in members]
    )
    assert gate_result == uncollapsed_result == 1
    assert "4 violation(s), 0 warning(s)" in text_report
    assert "4 violation(s), 0 warning(s)" in uncollapsed_text
    assert html_data["verdict"] == "NO-GO"
    assert html_data["violations"] == 4
    assert html_data["warnings"] == 0


def test_single_member_cluster_renders_exactly_as_an_ordinary_finding(monkeypatch):
    clustered = _cluster_finding("dev.camera")
    ordinary = _cluster_finding("dev.camera", clustered=False)

    assert _plain_render([clustered]) == _plain_render([ordinary])
    assert _plain_render([clustered])[1] == (
        "VIOLATION devices/dev.camera/voltage: observed 4.4 V, expected at least 4.8 V\n"
        "  dependent: dev.camera\n"
        "  owner: power\n"
        "  action: inspect dev.camera\n"
        "\nNO-GO: 1 violation(s), 0 warning(s)\n"
    )

    contract = load_contract(FIXTURES / "contract_clean.yaml")
    monkeypatch.setattr(
        report_html,
        "run_record_checks",
        lambda contract, **_: RecordReport([clustered]),
    )
    clustered_data = _html_data(render_html(contract))
    monkeypatch.setattr(
        report_html,
        "run_record_checks",
        lambda contract, **_: RecordReport([ordinary]),
    )
    ordinary_data = _html_data(render_html(contract))

    for field in ("severity", "quantity", "observed", "expected", "action"):
        assert clustered_data["findings"][0][field] == ordinary_data["findings"][0][field]
    assert "member_findings" not in clustered_data["findings"][0]


def test_zero_findings_text_grammar_is_unchanged():
    result, text_report = _plain_render([])

    assert result == 0
    assert text_report == "\nGO: records agree, no findings\n"


def test_stage_none_finding_renders_exactly_as_before():
    """Record-check findings (stage=None) keep the unlabelled historical grammar."""
    finding = Finding(
        severity="violation",
        quantity="budgets/bud.power.rail5v",
        observed="6.00 W",
        expected="<= 5.00 W",
        action="reduce draw",
    )
    assert finding.stage is None
    result, text = _plain_render([finding])
    assert result == 1
    assert text == (
        "VIOLATION budgets/bud.power.rail5v: observed 6.00 W, expected <= 5.00 W\n"
        "  action: reduce draw\n"
        "\nNO-GO: 1 violation(s), 0 warning(s)\n"
    )
    assert "stage " not in text


def test_staged_findings_are_grouped_and_labelled_by_stage():
    findings = [
        Finding(
            severity="not_scored",
            quantity="preflight/stage/2/flow",
            observed="stage not yet implemented",
            expected="stage 2",
            action="await",
            stage=2,
        ),
        Finding(
            severity="not_scored",
            quantity="devices/dev.imu/enumeration",
            observed="not observed by preflight source",
            expected="present",
            action="disclose",
            stage=0,
        ),
    ]
    result, text = _plain_render(findings)
    assert result == 0
    assert "stage 0" in text
    assert "stage 2" in text
    # Stage headers appear before their findings; stage 0 before stage 2.
    assert text.index("stage 0") < text.index("devices/dev.imu/enumeration")
    assert text.index("stage 0") < text.index("stage 2")
    assert text.index("stage 2") < text.index("preflight/stage/2/flow")


def test_hostile_source_script_markup_is_escaped():
    contract = load_contract(X500)
    contract.rail("rail.pm02-5v").provenance.source = "</script><script>alert('source')</script>"

    html = render_html(contract)

    assert "</script><script>alert('source')</script>" not in html
    assert "\\u003c/script\\u003e\\u003cscript\\u003ealert" in html


def test_user_controlled_script_markup_is_escaped():
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    contract.devices[0].owner = "<script>alert('owned')</script>"
    contract.devices[0].id = "dev.<script>alert('id')</script>"

    html = render_html(contract)

    assert "<script>alert" not in html
    assert "\\u003cscript\\u003ealert" in html


def test_report_is_deterministic(monkeypatch):
    """`render_html(c) == render_html(c)` must hold within one render, not
    because the "generated" clock happens to land in the same wall-clock
    second twice (relying on that made a long-lived process
    like `lockwire serve` stamp every document with its own start time,
    which is false). Pin the clock so the property is proved, not hoped for.
    """
    contract = load_contract(X500)
    monkeypatch.setattr(report_html, "_now_utc", lambda: "2026-01-01T00:00:00Z")

    assert render_html(contract) == render_html(contract)


def test_report_generated_stamp_reflects_render_time(monkeypatch):
    """Two documents rendered at different instants carry
    DIFFERENT "generated" stamps — the bite that proves the process-import-
    time cache (`_PROCESS_GENERATED_AT`) is gone. Under `lockwire serve`
    (a long-lived process dispatching `report`/`gui` per-request) that cache
    made every document lie about when it was generated; this asserts the
    fix holds even when two renders are far enough apart to land in
    different wall-clock seconds.

    Mutation bite: reintroduce a module-level `_PROCESS_GENERATED_AT`
    computed once and read `_now_utc` (or `document_identity`) from it
    instead of calling the clock per invocation, and this goes red.
    """
    stamps = iter(["2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z"])
    monkeypatch.setattr(report_html, "_now_utc", lambda: next(stamps))

    first = report_html.document_identity(X500)
    second = report_html.document_identity(X500)

    assert first != second
    assert "2026-01-01T00:00:00Z" in first
    assert "2026-01-01T00:00:01Z" in second


def test_record_html_verdict_is_sourced_from_report_verdict(monkeypatch):
    """`report_html._payload` must decide GO/NO-GO by calling `report.verdict`, the
    same function `report_json`/`mcp_server`/the terminal already use — not by
    re-summing severities locally, which is a second implementation of the exit
    map that can silently drift from the others.

    Mutation bite: reverting `_payload` to `"NO-GO" if violations else "GO"`
    stops calling `verdict` and this fails (call count stays 0).
    """
    import lockwire.report as report_module

    calls = []
    real_verdict = report_module.verdict

    def spy(findings):
        calls.append(findings)
        return real_verdict(findings)

    monkeypatch.setattr(report_html, "verdict", spy, raising=False)

    render_html(load_contract(X500))
    assert calls, "render_html never called report.verdict()"


def test_html_rail_rollup_matches_the_gate_for_a_non_nominal_draw_mode():
    """report_html._budget_rows had its own nominal-only power rollup; the gate's
    checks._power_rollup is draw-mode-aware. On a budget that selects a named
    mode (x500's bud.power.pm02-5v.7w-mode selects the Jetson's 7W mode: 7 W +
    5 W OAK-D Lite + 5.2 W radio peak-fallback = 17.2 W), the
    rail total the HTML shows must equal the gate's total for that mode, not
    the nominal 35.2 W total.

    Mutation bite: restoring the nominal-only copy shows 35.20 W here again.
    """
    from lockwire.checks import power_rollup, run_record_checks

    contract = load_contract(X500)
    report = run_record_checks(contract)
    rows = report_html._budget_rows(contract, list(report))
    row = next(r for r in rows if r["id"] == "bud.power.pm02-5v.7w-mode")

    gate_totals, _witnesses, _battery_w, _battery_witnesses, _rail_unknown, _battery_unknown = (
        power_rollup(contract, "7W")
    )
    assert row["value"] == pytest.approx(gate_totals["rail.pm02-5v"])
    assert row["value"] == pytest.approx(17.2)


def test_html_mass_budget_and_graph_survive_a_device_with_no_declared_mass():
    """A physical block with no mass must not crash the HTML report — the
    mass_total budget row excludes it from the sum and the graph sub-label
    reads 'mass unknown', the same as a device with no physical block at all."""
    contract = load_contract(X500)
    device = contract.device("dev.companion.jetson-orin-nano")
    device.physical = Physical(mount_frame="x500_frame")

    rows = report_html._budget_rows(contract, list(run_record_checks(contract)))
    mass_row = next(r for r in rows if r["kind"] == "mass_total")
    other_devices_kg = sum(
        d.physical.mass.base()
        for d in contract.devices
        if d.physical is not None and d.physical.mass is not None
    )
    assert mass_row["value"] == pytest.approx(other_devices_kg)  # bites summing None as 0/crashing

    graph = report_html._graph(contract)
    node = next(n for n in graph["mechanical"]["nodes"] if n["id"] == device.id)
    assert node["sub"] == "mass unknown"  # bites the .base() crash on a None mass


def test_graph_nodes_carry_the_numbers_the_connection_views_draw():
    """Rail load vs capacity (overload), draw, bitrate and mass ride on the nodes as numbers."""
    nodes = {
        (lens, n["id"]): n
        for lens, g in report_html._graph(load_contract(X500)).items()
        for n in g["nodes"]
    }
    lens = "power"
    rail = nodes[lens, "rail.pm02-5v"]
    assert rail["value"] == pytest.approx(35.2) and rail["limit"] == pytest.approx(15.6)
    assert nodes[lens, "dev.companion.jetson-orin-nano"]["value"] == pytest.approx(25.0)
    assert nodes["data", "bus.uart.companion"]["value"] == pytest.approx(921600)
    assert nodes["mechanical", "x500_frame"]["value"] == pytest.approx(0.61)


def test_x500_html_report_carries_at_least_one_adds_up_row():
    """A passing comparison must show up as a row in the report_html findings
    section too, not only in the GUI. Mutation bite: deleting
    ``scores.passed`` calls empties ``payload["adds_up"]`` and this fails."""
    html = render_html(load_contract(X500))
    html_data = _html_data(html)

    assert html_data["adds_up"], "x500 fixture is expected to have scored passes"
    row = html_data["adds_up"][0]
    assert row["observed"] and row["expected"] and row["margin"]
    assert "What adds up" in html
    assert row["quantity"] in html


def test_terminal_order_puts_the_violation_before_any_info_line():
    """The terminal reads top-down — findings (what someone came to see) lead,
    the CG information lane follows, the verdict is last. Mutation bite: restoring
    INFO-first (rendering `information` before the finding groups) turns this red.
    """
    report = run_record_checks(load_contract(X500))
    _, text = _plain_render(report)

    lines = [line for line in text.splitlines() if line.strip()]
    # the "Not scored" list follows the verdict by design
    lines = lines[: next((i for i, x in enumerate(lines) if x.startswith("Not scored")), None)]
    violation_index = next(i for i, line in enumerate(lines) if line.startswith("VIOLATION"))
    info_index = next(i for i, line in enumerate(lines) if line.startswith("INFO"))
    verdict_index = next(i for i, line in enumerate(lines) if "NO-GO" in line or "GO" in line)

    assert violation_index < info_index  # bites INFO printing before the finding it buries
    assert verdict_index == len(lines) - 1  # bites the verdict moving off the last line


def test_cg_collapsed_to_one_line_when_no_contributor_is_positioned():
    """With zero positioned contributors the CG lane collapses to a single
    line instead of one 'position unresolved' line per device. Mutation bite:
    restoring the always-list-every-contributor loop makes this red (multiple
    'contributor:' lines and a shorter, unqualified 'not computable' message).
    """
    report = run_record_checks(load_contract(X500))
    _, text = _plain_render(report)

    assert "none of the 12 contributors" in text
    assert "contributor:" not in text  # bites the per-contributor listing coming back
    assert "limitation:" in text  # the limitation line is kept


def test_scored_line_reports_adds_up_do_not_and_not_scored():
    """One plain-words line, directly before the verdict, states how many
    record comparisons agreed, how many didn't, and how many couldn't be
    scored. Mutation bite: dropping this line, or computing any of its three
    counts wrong, turns this red.
    """
    report = run_record_checks(load_contract(X500))
    _, text = _plain_render(report)

    lines = [line for line in text.splitlines() if line.strip()]
    scored_index = next(i for i, line in enumerate(lines) if line.startswith("scored "))
    verdict_index = next(i for i, line in enumerate(lines) if "NO-GO" in line or "GO" in line)

    # the radio's new rail/voltage/budget comparisons add 3
    # scored units, and its 5.2 W peak draw flips bud.power.pm02-5v.7w-mode to
    # a second violation: scored 9 (7 add up, 2 do not) vs the prior 6 (5, 1).
    # its link_budget now also scores a real pass (bundled
    # antenna gain published), moving one row from not-scored to adds-up:
    # 8 add up, 6 not scored.
    # one scored key per comparison — the radio's link_budget
    # comparison no longer shares its scored key with its voltage-compat
    # comparison, so the denominator itself moves 9 -> 10 (8 add up unchanged).
    # three devices with no `physical` block at all
    # (Jetson, camera, magnetometer) are now `not_scored` for mass instead of
    # a silent skip, moving not-scored 6 -> 9 (8 add up unchanged).
    # the mass budget has three devices with unknown mass, so it moves
    # from scored to not scored (the budget total is not scored, not a partial sum), and
    # the per-device rows stay: scored 10 -> 9 (one add-up row gone), not scored 9 -> 10.
    # The starters' six bench-idle IMU bands sit inside the hard limits: 9 -> 15, 7 -> 13 add up.
    assert lines[scored_index] == "scored 15: 13 add up, 2 do not · 12 not scored"  # +model/sanity
    assert scored_index == verdict_index - 1  # directly before the verdict line


def test_scored_zero_with_a_warning_is_not_reported_as_do_not_add_up(empty_budget_contract):
    """An empty rail budget scores zero comparisons
    and fires a WARNING (not a violation) — the terminal line must not read
    "0 add up, 1 do not", which claims one comparison failed when none was
    even made. Mutation bite: leaving `do_not = violations + warnings` turns
    this red.
    """
    report = run_record_checks(empty_budget_contract)
    _, text = _plain_render(report)
    lines = [line for line in text.splitlines() if line.strip()]
    scored_index = next(i for i, line in enumerate(lines) if line.startswith("scored "))

    assert report.scored == 0
    assert lines[scored_index] == "scored 0: nothing compared · 1 warning · 1 not scored"


def test_scored_zero_stays_not_scored_even_with_a_warning(empty_budget_contract):
    """Edge case: the warning branch used to be checked
    before the scored == 0 branch, so a run that compared nothing but carried a
    warning printed "GO with notes", exit 0 — the word GO and a 0/1 exit for a
    nothing-compared verdict, exactly what must never happen. Mutation bite: swap the
    scored == 0 and warnings branches back and this goes red.
    """
    from lockwire.report import verdict

    report = run_record_checks(empty_budget_contract)
    decision = verdict(report)

    assert report.scored == 0
    assert decision.code == "NOT_SCORED"
    assert decision.exit_code == 3
    assert "1 warning(s)" in decision.summary
    assert "GO" not in decision.summary


def test_scored_line_counts_comparison_violations_only(clean_contract):
    """A reference-integrity violation (dangling drives_joint,
    never compared to a second source) is not a "do not add up" — only a
    violation whose quantity is a scored comparison counts there. Non-comparison
    violations get their own line. Mutation bite: counting all violations in
    ``do_not`` (the old ``decision.violations``) turns this into
    "scored 9: 8 add up, 2 do not", double-counting the dangling reference.
    """
    clean_contract.device("dev.gnss").drives_joint = "ghost_joint"  # reference-only violation
    budget = next(b for b in clean_contract.budgets if b.kind == "mass_total")
    budget.limit.value = 0.0001  # comparison violation: mass now exceeds it
    # a mass budget with an undeclared mass is not scored, so the
    # unmassed devices get a mass here to keep the budget a scored comparison.
    for device_id in ("dev.barometer", "dev.gnss", "dev.esc.busless"):
        device = clean_contract.device(device_id)
        device.physical = Physical(mass=Quantity(value=10, unit="g"))

    report = run_record_checks(clean_contract)
    _, text = _plain_render(report)
    lines = [line for line in text.splitlines() if line.strip()]
    scored_index = next(i for i, line in enumerate(lines) if line.startswith("scored "))
    references_index = next(
        i for i, line in enumerate(lines) if line.startswith(("reference:", "references:"))
    )

    # check_edge_tolerance discloses both fixture edges as not_scored
    # when no current reading is supplied — 5 -> 7; the three
    # device-mass disclosures are gone now the test declares those masses — 7 -> 4.
    # gravity reach is tallied (the mount joint holds) — 9 -> 10.
    assert lines[scored_index] == "scored 10: 9 add up, 1 do not · 5 not scored"
    assert lines[references_index] == "reference: 1 broken"
    assert references_index == scored_index + 1


def test_dangling_edge_path_counts_as_a_broken_reference_not_an_other_violation(clean_contract):
    """A dependency edge whose quantity path does not resolve has no reference-shaped quantity:
    the report knows it is a broken reference only by the sentence the check writes."""
    clean_contract.edges[0].quantity = "devices/dev.gone/physical/mass"
    report = run_record_checks(clean_contract)
    dangling = [f for f in report if f.quantity == "devices/dev.gone/physical/mass"]
    assert dangling and dangling[0].expected == "a lockfile path that resolves"
    _, text = _plain_render(report)
    assert "reference: 1 broken" in text and "other violation" not in text


def test_real_nogo_that_is_not_a_reference_prints_no_broken_references(clean_contract):
    """A NO-GO like a brownout is a violation, not a broken reference: the
    ``references:`` line counts only what check_reference_integrity reports."""
    clean_contract.device("dev.gnss").drives_joint = "ghost_joint"
    report = run_record_checks(clean_contract)
    report.append(
        Finding(
            severity="violation",
            quantity="power/brownout",
            observed="x",
            expected="y",
            action="fix",
        )
    )
    code, text = _plain_render(report)
    assert "reference: 1 broken" in text and "references:" not in text
    assert "2 violation(s)" in text and code == 1


def test_nogo_without_dangling_reference_prints_no_references_line(clean_contract):
    report = run_record_checks(clean_contract)
    report.append(
        Finding(
            severity="violation",
            quantity="power/brownout",
            observed="x",
            expected="y",
            action="fix",
        )
    )
    _, text = _plain_render(report)
    assert "broken" not in text and "1 violation(s)" in text


# ------------------------------------------------------------------- shared graph layout


REPORT_GRAPH_HARNESS = """
const W = 826, H = 460;
const src = SRC_GRAPH;
LAYOUT_SOURCE
EDGEPATH_SOURCE
const out = layout(src, W, H);
const byId = {};
out.nodes.forEach(n => byId[n.id] = n);
let overlaps = 0, escaped = 0;
for (let i = 0; i < out.nodes.length; i++) {
  const a = out.nodes[i];
  if (a.x - a.w / 2 < 0 || a.x + a.w / 2 > W || a.y - a.h / 2 < 0 || a.y + a.h / 2 > H) escaped++;
  for (let j = i + 1; j < out.nodes.length; j++) {
    const b = out.nodes[j];
    if (Math.abs(a.x - b.x) < (a.w + b.w) / 2 && Math.abs(a.y - b.y) < (a.h + b.h) / 2) overlaps++;
  }
}
function segsOf(d) {
  const toks = d.replace(/([MCL])/g, " $1 ").trim().split(/\\s+/);
  let i = 0, cur = null;
  const cmds = [];
  while (i < toks.length) {
    const t = toks[i];
    if (t === "M") { cur = {x: parseFloat(toks[i+1]), y: parseFloat(toks[i+2])}; i += 3; }
    else if (t === "L") {
      const p = {x: parseFloat(toks[i+1]), y: parseFloat(toks[i+2])};
      cmds.push({type: "L", p0: cur, p1: p}); cur = p; i += 3;
    } else if (t === "C") {
      const nums = toks.slice(i+1, i+7).map(parseFloat);
      const p1 = {x: nums[0], y: nums[1]}, p2 = {x: nums[2], y: nums[3]}, p3 = {x: nums[4], y: nums[5]};
      cmds.push({type: "C", p0: cur, p1: p1, p2: p2, p3: p3});
      cur = p3; i += 7;
    } else i++;
  }
  return cmds;
}
function sample(cmd, t) {
  if (cmd.type === "L") return {x: cmd.p0.x + (cmd.p1.x - cmd.p0.x) * t,
    y: cmd.p0.y + (cmd.p1.y - cmd.p0.y) * t};
  const p0 = cmd.p0, p1 = cmd.p1, p2 = cmd.p2, p3 = cmd.p3, u = 1 - t;
  return {x: u*u*u*p0.x + 3*u*u*t*p1.x + 3*u*t*t*p2.x + t*t*t*p3.x,
    y: u*u*u*p0.y + 3*u*u*t*p1.y + 3*u*t*t*p2.y + t*t*t*p3.y};
}
let crossings = 0;
const bad = [];
out.edges.forEach(e => {
  const a = byId[e.from], b = byId[e.to];
  const d = edgePath(a, b, out.nodes);
  segsOf(d).forEach(cmd => {
    for (let s = 0; s <= 40; s++) {
      const pt = sample(cmd, s / 40);
      out.nodes.forEach(n => {
        if (n === a || n === b) return;
        const shrink = 2, hw = n.w/2 - shrink, hh = n.h/2 - shrink;
        if (Math.abs(pt.x - n.x) < hw && Math.abs(pt.y - n.y) < hh) {
          crossings++; bad.push(e.from + "->" + e.to + " crosses " + n.id);
        }
      });
    }
  });
});
console.log(JSON.stringify({overlaps: overlaps, escaped: escaped, crossings: crossings,
  bad: [...new Set(bad)]}));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_x500_report_power_graph_has_no_overlaps_off_canvas_or_crossings(tmp_path):
    """The report drew its Power graph in a fixed 500x460 band with no
    wrapping, no parent grouping, and boxes fixed at 128x44 — cramming x500's
    eight power nodes (rail.pixhawk-telem1-5v, dev.companion, dev.camera and
    all four motors) into overlapping boxes with clipped labels.

    826x460 below is the report's own real SVG box for this contract, measured
    once with headless Chrome (`--dump-dom` on the rendered report at the
    1440x1000 window this project screenshots at) — the exact size
    `renderGraph()`'s `getBoundingClientRect()` sees. Mutation bite: reverting
    to the old fixed-band `layout(graph)` fails every assertion here.
    """
    html = render_html(load_contract(X500))
    payload = _html_data(html)
    src_graph = payload["graph"]["power"]
    layout_source = re.search(r"^function layout\(src,W,H\)\{.*?^\}", html, re.S | re.M)
    edgepath_source = re.search(r"^function edgePath\(a,b,nodes\)\{.*?^\}", html, re.S | re.M)
    assert layout_source is not None, "the layout function moved"
    assert edgepath_source is not None, "the edgePath function moved"
    script = tmp_path / "report_graph.mjs"
    script.write_text(
        REPORT_GRAPH_HARNESS.replace("SRC_GRAPH", json.dumps(src_graph))
        .replace("LAYOUT_SOURCE", layout_source.group(0))
        .replace("EDGEPATH_SOURCE", edgepath_source.group(0))
    )
    result = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, timeout=30, check=True
    )
    report = json.loads(result.stdout)
    assert report["overlaps"] == 0, f"{report['overlaps']} boxes overlap in the report's graph"
    assert report["escaped"] == 0, f"{report['escaped']} boxes fall off the report's canvas"
    assert report["crossings"] == 0, f"edges cross a stranger's box: {report['bad']}"


def test_report_has_print_stylesheet():
    """Print-to-PDF must not keep the sticky header or clip scrollable panes.

    Mutation bite: deleting the `@media print` block makes this go red.
    """
    html = render_html(load_contract(FIXTURES / "contract_clean.yaml"))
    assert "@media print" in html
    print_block = re.search(r"@media print\{.*?\}\}", html).group(0)
    assert "position:static" in print_block
    assert "overflow:visible" in print_block


def test_side_column_panels_do_not_shrink_so_the_column_scrolls():
    """In the wide layout the right column has a height limit and scrolls; a panel that may shrink is
    squeezed and cut instead, so the column never overflows. This pins the rule (no panel shrinks),
    not the layout itself; the layout was measured in a real hidden browser window.

    Mutation bite: dropping `.side>.panel{flex:none}` from the wide block makes this go red.
    """
    html = render_html(load_contract(FIXTURES / "contract_clean.yaml"))
    wide = re.search(r"@media\(min-width:1000px\)\{(.*?)\}\}\s*@media", html, re.S).group(1)
    assert ".side>.panel{flex:none" in wide
    assert ".side{display:flex;flex-direction:column" in html  # the column this rule is for


def test_printed_report_carries_verdict_findings_and_lockfile_name(tmp_path):
    """File > Export > Report (PDF) prints this page, so on paper it must carry the verdict and
    counts, the lockfile's name (never its folder), what to add, and every finding unbroken.

    Mutation bite: put `.shell` back in the print `display:none` list, drop the `.finding`
    print rule, or drop `__PRINT_HEAD__` from the template, and this fails.
    """
    lock = tmp_path / "robot" / "contract.yaml"
    shutil.copytree(Path(report_html.__file__).parent / "examples" / "arm-power", lock.parent)
    html = render_html(load_contract(lock), lock)
    block = re.search(r"@media print\{.*?\}\}", html).group(0)
    hidden = {s for rule in re.findall(r"([^{}]*)\{display:none\}", block) for s in rule.split(",")}
    assert not {".shell", ".side", ".panel", ".printhead"} & hidden
    assert ".finding{display:block;break-inside:avoid}" in block
    head = re.search(r'<section class="printhead">.*?</section>', html).group(0)
    assert '<p class="pverdict">NO-GO</p>' in head
    assert "<p>Lockfile: contract.yaml \u00b7 " in head and str(tmp_path) not in head
    assert "<li>ambient temperature (the robot, declared on any one device): then Lockwire can check" in head
    assert "<h2>Missing inputs: what to add</h2>" in head and "not checked" not in head.lower()  # check's words


def test_print_head_counts_equal_the_rows_printed_under_it(tmp_path):
    """`check`'s default line leaves out warnings it shows only with --all (quadruped: 1 shown,
    3 on the page), so the paper's counts are counted off the rows the page prints.

    Mutation bite: count the head from `verdict(report)` instead of the page's rows and this fails.
    """
    lock = tmp_path / "quadruped" / "contract.yaml"
    shutil.copytree(Path(report_html.__file__).parent / "examples" / "quadruped", lock.parent)
    html = render_html(load_contract(lock), lock)
    data = _html_data(html)
    sev = [f["severity"] for f in data["findings"]]
    advice = sum(f["severity"] == "warning" and f["advice_unsourced"] for f in data["findings"])
    # check's words: advice counted apart, never as a warning
    want = (
        f"On this page: {sev.count('violation')} violation(s), {sev.count('warning') - advice}"
        f" warning(s), {sev.count('not_scored')} not scored,"
        f" {advice} advice (not yet sourced, outside the verdict); {len(data['adds_up'])} add up"
    )
    checked = verdict(run_record_checks(load_contract(lock), contract_path=lock)).warnings
    assert sev.count("warning") - advice == checked < sev.count("warning")
    assert f'<p class="pcounts">{want}</p>' in html


def test_headline_is_checks_own_lines():
    """The page's header is `check`'s own "scored N" line and verdict line (it was a
    separately counted triple that said "0 add up" beside check's "1 scored"), and it still
    names the not-scored count that makes a pass conditional.

    Mutation bite: drop the scored line from `_cli_summary` and this fails.
    """
    report = run_record_checks(load_contract(X500))
    console = Console(record=True, width=10_000, color_system=None)
    render(report, console)
    printed = console.export_text().splitlines()
    head = _html_data(render_html(load_contract(X500)))["cli_summary"]
    assert head[0] in printed and head[0].startswith("scored ") and " not scored" in head[0]
    assert head[1] in printed and head[1].startswith(("GO", "NO-GO", "NOT SCORED"))


def test_report_footer_identity_in_repo():
    """Inside a repo the footer is the contract path plus the full
    commit sha (through `gitref`, the one git door), not a guess.

    Mutation bite: delete the `__DOCUMENT_IDENTITY__` replace call from
    `render_html` and this goes red (the placeholder itself would leak
    through instead of a real identity string).
    """
    contract_path = FIXTURES / "contract_demo.yaml"
    identity = report_html.document_identity(contract_path)

    assert str(contract_path) in identity
    assert "commit " in identity
    assert f"lockwire {report_html.__version__}" in identity
    assert re.search(r"generated \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", identity)

    html = render_html(load_contract(contract_path), contract_path)
    assert identity.split(" · generated ")[0] in html


def test_report_footer_identity_no_repo(tmp_path, monkeypatch):
    """Outside a repo (or with `git` unavailable) the footer degrades to a
    labelled content hash rather than raising or silently omitting identity —
    The fallback, exercised without depending on where pytest's tmp_path
    happens to sit relative to a real repo.
    """
    monkeypatch.setattr(report_html.gitref, "repo_root", lambda path: None)
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_text((FIXTURES / "contract_demo.yaml").read_text())

    identity = report_html.document_identity(contract_path)

    assert "commit " not in identity
    assert re.search(r"hash [0-9a-f]{12}\b", identity)


def test_the_html_report_budget_row_carries_the_limit_raised_mark(limit_raised_contract) -> None:
    """The standing mark reaches the report — the budget row that
    would otherwise be a plain green pass says the limit was raised."""
    findings = run_record_checks(limit_raised_contract)
    rows = report_html._budget_rows(limit_raised_contract, list(findings))
    assert rows[0]["limit_raised"] == LIMIT_RAISED_MARK_TEXT
    html = render_html(limit_raised_contract)
    assert LIMIT_RAISED_MARK_TEXT in html
    assert "b.limit_raised" in html, "the row markup must render the mark, not just carry it"


def test_limit_raised_mark_survives_a_return_to_breach(
    limit_raised_then_reraised_contract,
) -> None:
    """Raised, then re-breached. The budget's
    note still carries the standing "cleared by re-declaring the limit" mark, and
    the declared draw now exceeds that same limit again, so the row is
    `state: breach`. r2 dropped the mark here on the theory that "cleared"
    beside a NO_GO on the same budget contradicts itself — but that made the
    most alarming case in the set (someone widened a limit and the robot
    breached regardless) render identically to the most ordinary one (a limit
    nobody ever touched). The mark must survive: it is the standing line,
    and the state/verdict fields beside it already carry the live truth."""
    findings = run_record_checks(limit_raised_then_reraised_contract)
    rows = report_html._budget_rows(limit_raised_then_reraised_contract, list(findings))
    assert rows[0]["state"] == "breach"
    assert rows[0]["limit_raised"] == LIMIT_RAISED_MARK_TEXT
    html = render_html(limit_raised_then_reraised_contract)
    assert LIMIT_RAISED_MARK_TEXT in html


# ------------------------------------------------------------- deliverable


def test_the_emitted_report_carries_its_identity_line():
    """The emitted document names which commit (or,
    outside a repository, which content hash) produced it — read off the
    **emitted HTML**, never a Python string the same module produced
    (anchored, not parity).

    Mutation bite: drop `__IDENTITY__`'s substitution (or blank
    `_report_identity`) and this fails.
    """
    contract = load_contract(X500)
    html = render_html(contract)
    assert re.search(
        r"commit [0-9a-f]{12}(-dirty)?|content hash [0-9a-f]{12} \(no repository\)", html
    )


def test_fourbar_changepoint_scored_warning_is_counted(tmp_path):
    from conftest import lockfile_only

    path = lockfile_only(Path(__file__).parent / "fixtures/fourbar_changepoint/lockwire.yaml", tmp_path)
    report = run_record_checks(load_contract(path), contract_path=path)
    _, text = _plain_render(report)
    assert "scored 2: 0 add up, 0 do not, 1 warn, 1 model check" in text  # the lock is its own model


def test_html_report_carries_the_model_value_finding(tmp_path, testbot_urdf, monkeypatch):
    from lockwire.schema import Contract, RobotInfo
    from lockwire.urdf import parse_urdf

    monkeypatch.chdir(tmp_path)
    urdf = Path("robot.urdf")
    urdf.write_text(testbot_urdf.read_text())
    contract = Contract(robot=RobotInfo(name="testbot"), model=parse_urdf(urdf))
    urdf.write_text(testbot_urdf.read_text().replace('"1.2"', '"1.32"', 1))
    html = render_html(contract, tmp_path / "lockwire.yaml")
    assert f"model/links/{contract.model.links[0].name}/mass" in html


def test_report_datasheet_mass_figure_carries_its_unit_in_html_and_page_card(tmp_path, monkeypatch):
    from lockwire.page import build_payload

    shutil.copy(FIXTURES / "turtlebot3" / "turtlebot3_waffle_pi.urdf", tmp_path)
    monkeypatch.chdir(tmp_path)
    assert CliRunner().invoke(app, ["start", "turtlebot3_waffle_pi.urdf"]).exit_code == 0
    lock = tmp_path / "lockwire.yaml"
    cli = CliRunner().invoke(app, ["check", str(lock), "--all"]).output
    assert "sum of link masses: 1.554 kg," in cli
    contract = load_contract(lock)
    html = render_html(contract, lock)
    assert "sum of link masses: 1.554 kg" in html and "sum of link masses: 1.554," not in html
    card = next(c for c in build_payload(contract, contract_path=lock)["cards"] if c["quantity"].endswith("/mass_total"))
    assert "sum of link masses: 1.554 kg." in card["body"] and "sum of link masses: 1.554 kg\n" in card["raw"]


def test_scored_line_parts_add_up_to_n():
    def row(q: str, sev: str = "violation") -> Finding:
        return Finding(severity=sev, quantity=q, observed="o", expected="e", action="a")

    keys = frozenset({"a", "b", "model/structure_hash", "model/links/x/mass"})
    passed = [ScoredRecord(quantity=q, observed="o", expected="e", margin="m") for q in "ab"]
    report = RecordReport([row("model/links/x/mass")], [], scored=4, scored_keys=keys,
                          scored_records=passed, accepted=[row("a"), row("elsewhere")])  # fmt: skip
    line = next(x for x in _plain_render(report)[1].splitlines() if x.startswith("scored"))
    assert line.startswith("scored 4: 2 add up, 1 do not, 1 model check ·"), line


def _lock(tmp_path, *args):
    out = tmp_path / "l.yaml"
    assert CliRunner().invoke(app, ["start", *args, "--out", str(out)]).exit_code == 0
    return out


def test_report_five_bar_titles_badge_and_no_empty_power_panel(tmp_path):
    lock = _lock(tmp_path, str(FIXTURES / "fivebar_wide.sdf"))
    check = CliRunner().invoke(app, ["check", str(lock)]).output
    for redact in (False, True):
        html = render_html(load_contract(lock), lock, redact_paths=redact)
        data = _html_data(html)
        quantities = {f["quantity"] for f in data["findings"]}
        assert {"model/links/base/mass", "model/mirror/lower_l"} <= quantities
        assert not any(q.startswith("model") and "/" not in q for q in quantities)
        assert data["verdict"] == "GO with notes"
        assert "GO with notes:" in check
        assert 'data-lens="power"' not in html


def test_report_keeps_power_panel_for_arm_power(tmp_path):
    lock = _lock(tmp_path, "--example", "arm-power")
    html = render_html(load_contract(lock), lock)
    assert 'data-lens="power"' in html and _html_data(html)["verdict"] == "NO-GO"


@pytest.mark.parametrize(
    "start_args", [[str(FIXTURES / "fivebar_wide.sdf")], ["--example", "arm-power"]]
)
def test_redacted_report_keeps_the_lock_folder_name_out_of_the_page(tmp_path, start_args):
    """The identity footer printed the lock's own absolute path under --redact-paths."""
    lock = tmp_path / "secretname" / "l.yaml"
    lock.parent.mkdir()
    runner = CliRunner()
    assert runner.invoke(app, ["start", *start_args, "--out", str(lock)]).exit_code == 0
    out = tmp_path / "r.html"
    assert (
        runner.invoke(app, ["report", str(lock), "-o", str(out), "--redact-paths"]).exit_code == 0
    )
    assert "secretname" not in out.read_text()
    assert runner.invoke(app, ["report", str(lock), "-o", str(out)]).exit_code == 0
    assert "secretname" not in out.read_text() and "l.yaml" in out.read_text()  # nor by default
    assert "secretname" in render_html(load_contract(lock), lock)  # the page builder does know it


@pytest.mark.parametrize(
    "start_args", [[str(FIXTURES / "fivebar_wide.sdf")], ["--example", "arm-power"]]
)
def test_report_tab_grid_has_one_column_per_tab(tmp_path, start_args):
    lock = _lock(tmp_path, *start_args)
    tabs = re.search(
        r'<div class="tabs" style="grid-template-columns:repeat\((\d+),1fr\)".*?</div>',
        render_html(load_contract(lock), lock),
    )
    assert int(tabs[1]) == tabs[0].count("<button") == len(start_args) + 1


def _verdict_states():
    def one(severity):
        return [Finding(severity=severity, quantity="q", observed="o", expected="e", action="a")]

    return {
        "GO": [],
        "GO with notes": one("warning"),
        "NO-GO": one("violation"),
        "NOT SCORED": RecordReport([], scored=0),
        "REFUSED": PlanReport(outcomes=[AssertionOutcome(path="s[0]", status="ERROR")]),
    }


@pytest.mark.parametrize("badge", list(_verdict_states()))
def test_report_badge_words_match_what_check_prints_for_all_five_verdicts(badge):
    findings = _verdict_states()[badge]
    printed = _plain_render(findings)[1].strip().splitlines()[-1].split(VERDICT_SEP)[0]
    assert report_html._verdict_text(verdict(findings)) == printed == badge


def _spaced_lock(tmp_path, case):
    """A lock two folders deep under names with spaces, its model beside it, deleted, or outside."""
    lock = tmp_path / "secret name" / "sub dir" / "lockwire.yaml"
    model = tmp_path / "other place" / "model dir" / "r.urdf"
    model.parent.mkdir(parents=True)
    lock.parent.mkdir(parents=True)
    shutil.copy(FIXTURES / "gripper_mimic.urdf", model)
    assert CliRunner().invoke(app, ["start", str(model), "--out", str(lock)]).exit_code == 0
    recorded = {"beside": "r.urdf", "deleted": "r.urdf", "outside_rel": "../../other place/model dir/r.urdf",
                "outside_abs": str(model), "home": "~/My Projects/r.urdf"}[case]  # fmt: skip
    lock.write_text(re.sub(r"(?m)^(\s+source: ).*r\.urdf'?$", f"\\1'{recorded}'", lock.read_text()))
    if case in ("beside", "home"):
        dest = (
            lock.parent / "r.urdf" if case == "beside" else Path.home() / "My Projects" / "r.urdf"
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(model, dest)
    return lock


@pytest.mark.parametrize("case", ["beside", "deleted", "outside_rel", "outside_abs", "home"])
def test_redacted_report_has_no_folder_name_with_a_space_anywhere(tmp_path, monkeypatch, case):
    monkeypatch.setenv("HOME", str(tmp_path / "my home"))
    lock = _spaced_lock(tmp_path, case)
    out = tmp_path / "r.html"
    runner = CliRunner()
    result = runner.invoke(app, ["report", str(lock), "-o", str(out), "--redact-paths"])
    if case == "deleted":  # no model file, no report; the refusal names the file only
        said = " ".join(result.output.split())
        assert result.exit_code == 2 and "the model file r.urdf is missing" in said
        assert not any(word in said for word in ("secret", "sub dir", "model dir")), said
        return
    assert result.exit_code == 0
    redacted = out.read_text()
    for word in ("secret", "sub dir", "other place", "model dir", "My Projects", "my home"):
        assert word not in redacted, word
    assert "lockwire.yaml" in redacted and ("r.urdf" in redacted or case != "deleted")
    assert runner.invoke(app, ["report", str(lock), "-o", str(out)]).exit_code == 0
    assert "secret name/sub dir" not in out.read_text()  # nor by default: the lock's folders go
    assert "secret name/sub dir" in render_html(load_contract(lock), lock)  # the builder knows them


def test_redaction_cuts_a_path_that_climbs_out_of_the_folder_to_its_file_name():
    assert report_html._redact_path("../../My Projects/robot.urdf") == "robot.urdf"
    assert report_html._redact_paths_in_text("model ../../My/robot.urdf.") == "model robot.urdf."


_SPACED = [
    ("datasheet at /Users/Jane Doe/Documents/Spec Sheets/x.pdf p3", ("Jane", "Doe", "Documents", "Spec Sheets")),
    ("datasheet at ~/Jane Doe/Docs/x.pdf p3", ("Jane", "Doe", "Docs/")),
    ("see C:\\Users\\Jane Doe\\x.pdf", ("Jane", "Doe")),
    ("from /Users/Jane Doe/x.pdf and /home/jd/a b/y.pdf", ("Jane", "Doe", "/jd", "a b/")),
    ("%252FUsers%252FJane%2520Doe%252Fx.pdf", ("Jane", "Doe")),
]


def _citation_report(tmp_path, monkeypatch, source, *, redact=True):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    lock = tmp_path / "l.yaml"
    args = [str(FIXTURES / "gripper_mimic.urdf"), "--mass", "1 kg", "--source", source]
    assert CliRunner().invoke(app, ["start", *args, "--out", str(lock)]).exit_code == 0
    out = tmp_path / "r.html"
    flag = ["--redact-paths"] if redact else []
    assert CliRunner().invoke(app, ["report", str(lock), "-o", str(out), *flag]).exit_code == 0
    return out.read_text()


@pytest.mark.parametrize(("source", "names"), _SPACED)
def test_redacted_report_has_no_part_of_an_unknown_spaced_path_in_a_citation(
    tmp_path, monkeypatch, source, names
):
    html = _citation_report(tmp_path, monkeypatch, source)
    assert not [w for w in names if w in html]
    assert "x.pdf" in html or "y.pdf" in html
    assert names[0] in _citation_report(tmp_path, monkeypatch, source, redact=False)


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("see /Users/Jane Doe/x.pdf, page 3 of the sheet", "see x.pdf, page 3 of the sheet"),
        ("'/Users/Jane Doe/x.pdf' p3", "'x.pdf' p3"),
        ('"/Users/Jane Doe/x.pdf" p3', '"x.pdf" p3'),
        ("(see /Users/Jane Doe/x.pdf)", "(see x.pdf)"),
        ("a /Users/Jane Doe/x.pdf b /Users/Jane Doe/y z/w.pdf c", "a w.pdf c"),
        ("file:///Users/Jane Doe/x.pdf p3", "x.pdf p3"),
    ],
)
def test_redaction_cuts_to_the_last_separator_and_keeps_the_words_after(text, kept):
    assert report_html._redact_paths_in_text(text) == kept


@pytest.mark.parametrize(
    "text",
    [
        "https://example.com/tmp/spec.pdf",
        "see http://example.com:8080/a/b.pdf?x=1&y=/z#top for it",
        "ftp://host.example/pub/a/b.txt and (https://example.com/x/y)",
        "model/joints/a/limits/effort",
        "topology/rails/rail.5v/capacity",
        "rad/s",
        "m/s^2",
        "N*m",
        "ratio 3/4",
        "on 2026/11/15",
        "and/or",
        "input / output",
        "kg/(m/s)",
    ],
)
def test_redaction_leaves_web_addresses_quantities_units_and_lone_slashes_whole(text):
    assert report_html._redact_paths_in_text(text) == text


def test_redacted_report_keeps_a_web_address_and_a_lone_slash_whole(tmp_path, monkeypatch):
    source = "https://example.com:8080/tmp/spec.pdf?a=/b input / output rad/s 3/4"
    for redact in (True, False):
        assert source in _citation_report(tmp_path, monkeypatch, source, redact=redact)


def test_redacted_starter_report_cuts_a_spaced_citation(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    lock = _lock(tmp_path, "--example", "arm-power")
    web = "https://emanual.robotis.com/docs/en/dxl/x/xl330-m288/"
    lock.write_text(lock.read_text().replace(web, "/Users/Jane Doe/Docs/x.pdf p3", 1))
    html = render_html(load_contract(lock), lock, redact_paths=True)
    assert not [w for w in ("Jane", "Doe", "Docs/") if w in html]
    assert "x.pdf p3" in html


@pytest.mark.parametrize(
    "source",
    [
        "em dash\u2014/opt/Jane Doe/Spec Sheets/r.pdf",
        "\u201c/opt/Jane Doe/Spec Sheets/r.pdf\u201d",
        *(f"x{c}/opt/Jane Doe/Spec Sheets/r.pdf" for c in "|$*>#!?&%`\u2026\uff08\uff1a"),
        "see %2FUsers%2FJane%20Doe%2FSpec%20Sheets%2Fr.pdf",
        "//srv/Jane Doe/Spec Sheets/r.pdf",
        "a@b.c/Users/Jane Doe/Spec Sheets/r.pdf",
        "~jane/Jane Doe/Spec Sheets/r.pdf",
        "Users/Jane Doe/Spec Sheets/r.pdf",
        "D:\\Users\\Jane Doe\\Spec Sheets\\r.pdf",
        "see /Users/Jane Doe r.pdf",
        "see home/Jane Doe r.pdf",
    ],
)
def test_redacted_report_cuts_a_path_after_any_prefix_or_with_a_bare_home_root(
    tmp_path, monkeypatch, source
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    lock = tmp_path / "l.yaml"
    args = [str(FIXTURES / "gripper_mimic.urdf"), "--mass", "1 kg", "--source", "SRCMARK"]
    assert CliRunner().invoke(app, ["start", *args, "--out", str(lock)]).exit_code == 0
    lock.write_text(lock.read_text().replace("SRCMARK", json.dumps(source)))  # start refuses absolute
    html = render_html(load_contract(lock), lock, redact_paths=True)
    assert not [w for w in ("Jane", "Doe", "Spec Sheets", "srv", "jane/") if w in html]
    assert "r.pdf" in html or "u003cpath" in html
    assert "Jane" in render_html(load_contract(lock), lock)


def test_redaction_leaves_the_word_users_and_slashes_after_words_alone():
    for text in ("Users and groups", "the home screen", "5 kg/m and 3/4 a/b/c", "x@y.z only"):
        assert report_html._redact_paths_in_text(text) == text
    assert report_html._redact_paths_in_text("/Users/Jane Doe p3") == "<path>"


def test_known_relative_lock_path_with_a_space_is_replaced_by_the_known_layer(tmp_path, monkeypatch):
    """No path start, no home marker: only the recorded lock path tells the redactor."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "My Folder").mkdir()
    lock = Path("My Folder/l.yaml")
    args = [str(FIXTURES / "gripper_mimic.urdf"), "--mass", "1 kg", "--out", str(lock)]
    assert CliRunner().invoke(app, ["start", *args]).exit_code == 0
    cli = "lockwire report My Folder/l.yaml --out <this file> --redact-paths"
    html = render_html(load_contract(lock), lock, redact_paths=True, cli_line=cli)
    assert "My Folder" not in html and "l.yaml" in html


def test_enforcement_provenance_reads_plainly_for_a_two_word_enforcer():
    from lockwire.report import plain_text

    stored = "9 A (declared enforcement provenance: this file (current_limit), fuse (capacity); metadata only; does not prove physical protection)"
    assert plain_text(stored) == (
        "9 A (declared: current limit enforced by this file, capacity enforced by fuse; Lockwire cannot see that it is fitted)"
    )


def test_a_ratio_delta_prints_without_off_by():
    from lockwire.report import delta_text

    assert delta_text("1.8x the stall torque") == " (1.8 times that)"
    assert delta_text("+17.10 W (+114%)") == " (off by +17.10 W, +114%)"


def test_the_same_fact_reads_plainly_on_every_surface():
    from lockwire.page import build_payload
    from lockwire.report import github_summary
    from lockwire.start_operation import EXAMPLES
    from lockwire.whatif_table import finding_line

    raw = re.compile(r"Δ|free_air|wire ampacity|published ampacity|enforcement provenance|\(current_limit\)")
    path = EXAMPLES / "arm-power" / "contract.yaml"
    contract = load_contract(path)
    html = render_html(contract, path)
    page = json.dumps(build_payload(contract, contract_path=path), ensure_ascii=False)
    summary = github_summary(run_record_checks(contract, contract_path=path))
    for surface in (html, page, summary):
        assert not raw.search(surface.replace("/ampacity", "").replace("/current_limit", "")), raw.search(surface)
    line = finding_line({"severity": "warning", "quantity": "q", "observed": "1 A on 28 AWG free_air", "expected": "<= 1 A", "delta": "+1 A (+100%)"})
    assert line == "warning q: observed 1 A on 28 AWG in free air, expected <= 1 A (off by +1 A, +100%)"


def test_advice_is_said_in_checks_words_on_every_door(tmp_path):
    """rover-param has one advice and nothing else: the verdict line must say it (not "no
    findings"), the CI annotation is a notice (not a warning), and the JSON headline follows
    check's own "1 scored" rather than claiming nothing was compared."""
    from lockwire import api
    from lockwire.findings_export import verdict_row
    from lockwire.report import github_output

    lock = tmp_path / "rover-param" / "contract.yaml"
    shutil.copytree(Path(report_html.__file__).parent / "examples" / "rover-param", lock.parent)
    contract = load_contract(lock)
    report = run_record_checks(contract)
    line = Console().render_str(verdict(report).summary).plain.strip()
    assert line == "GO: records agree (1 scored), 1 advice (not yet sourced, outside the verdict)"
    assert verdict_row(report)["observed"].endswith(", 0 not scored, 1 advice (not yet sourced, outside the verdict)")
    notes = github_output(list(report), lock)
    assert [n[:8] for n in notes] == ["::notice"]
    assert api.check(contract)["headline"] == "Everything I checked agrees"


def test_mesh_line_says_missing_and_its_or_their_at_print_time_only():
    from lockwire.report import plain_text

    one = "1 mesh file was not inside the robot's package folder at lock; their bytes are not compared"
    two = "2 mesh files were not inside the robot's package folder; their bytes are not compared"
    assert plain_text(one) == "1 mesh file was missing or not inside the robot's package folder at lock; its bytes are not compared"
    assert plain_text(two) == "2 mesh files were missing or not inside the robot's package folder; their bytes are not compared"
    assert plain_text("URDF sum of link masses: 1.5") == "model file sum of link masses: 1.5"


def test_run_from_the_filesystem_root_keeps_every_slash(monkeypatch):
    """From `/` nothing is "inside the current folder": the path in a printed command keeps its slashes."""
    from lockwire.report import _here

    monkeypatch.setattr("os.getcwd", lambda: "/")
    cmd = "lockwire open topology/rails/rail.controller-12v/voltage"
    assert _here(cmd) == cmd
    assert _here("/etc/lock.yaml") == "/etc/lock.yaml"
