"""Planted-failure suite, record-level edition: every planted record failure is
caught, and the clean contract produces zero findings (false-positive budget)."""

from math import pi
import math
import re
import shutil
from pathlib import Path
from typing import Any, get_type_hints

import pytest
from pydantic import ValidationError
from rich.console import Console

from lockwire.advice import Alternative
from lockwire.checks import (
    belt_lengths,
    check_belt_length,
    check_collision_visual,
    bus_address_map,
    check_estop_wiring,
    check_connector_mating,
    check_back_power,
    check_reverse_polarity,
    check_tvs_rating,
    check_qwiic_budget,
    check_port_budget,
    check_fuse_wire,
    check_rail_source_rules,
    check_bus_wiring_rules,
    check_servo_bus,
    AMPACITY_SOURCE,
    EMPTY_SCORE_OBSERVED,
    EMPTY_SCORE_QUANTITY,
    THERMAL_TRIP_SOURCE,
    _ScoreBook,
    check_ampacity,
    check_budgets,
    check_bus_bandwidth,
    check_bus_identities,
    check_compared_from,
    check_edge_tolerance,
    check_envelopes_vs_hard_limits,
    check_zero_mass,
    check_link_budget,
    check_rail_current,
    check_rail_topology,
    check_reference_integrity,
    check_scene_placement,
    check_hold_torque,
    check_tip_over,
    check_thermal_budget,
    check_mesh_drift,
    check_model_values,
    check_urdf_drift,
    is_lock_drift,
    check_voltage_compatibility,
    compute_system_cg,
    free_space_path_loss_db,
    run_record_checks,
)
from lockwire.report import CGReport, Finding, RecordReport, render, verdict
from lockwire.scene import Scene, ScenePart
from lockwire.schema import (
    Tolerance,
    Belt,
    Pulley,
    Topology,
    Actuator,
    AntennaGain,
    Autopilot,
    Band,
    Bus,
    Contract,
    DeviceInstance,
    DeviceModel,
    DeviceThermal,
    PowerDraw,
    Rail,
    InputVoltageRange,
    LinkBudget,
    PowerMode,
    PrintedLink,
    Provenance,
    Quantity,
    Radio,
    Driver,
    RobotInfo,
    SignalSource,
    ThermalLimit,
    Wire,
    load_contract,
)
from lockwire.urdf import parse_urdf


def count_scored_comparisons(contract):
    return run_record_checks(contract).scored or 0


def _violations(findings):
    return [f for f in findings if f.severity == "violation"]


def _bench_idle_conditions_only(contract: Contract) -> Contract:
    """Isolate condition-envelope unit tests to the bench-idle single-axis surface.

    Fitted multi-axis nominal-op conditions on the clean robot. These
    unit tests prove check_condition_envelopes arithmetic against one declared
    baseline, not the full clean robot's operating set — strip other contexts.
    """
    for device in contract.devices:
        for envelope in device.envelopes:
            if envelope.context != "bench-idle":
                envelope.conditions = {}
    return contract


def _assert_clean_baseline(findings):
    """Clean fixture: zero violations/warnings; seven not_scored disclosures.

    not_scored is exempt from the zero-findings budget; a visible coverage gap
    is strictly better than an unearned GO on an unresolved relative URDF path,
    or on a bus (bus.serial0) whose bitrate is known but carries no declared
    traffic (this used to emit nothing at all).

    dev.barometer, dev.gnss and dev.esc.busless carry no
    `physical` block at all — that was previously silently excluded
    from the mass budget (a real gap, not a 0 kg contributor); now it is
    `not_scored` exactly like a `physical` block with a missing `mass`,
    raising the disclosure count from 2 to 5.

    `check_edge_tolerance` scores an edge's tolerance against a
    caller-supplied current reading; `run_record_checks` called with no
    `current_edge_values` (as every call in this module does) has no live
    reading for either fixture edge, so both are honestly `not_scored`
    rather than the prior silent no-op — raising the count from 5 to 7.

    Presence floor (LAW 1): the scored denominator must be positive —
    without it this helper is satisfiable by an empty stub that emits only the
    not_scored lines.
    """
    assert _violations(findings) == []
    assert [f for f in findings if f.severity == "warning"] == []
    not_scored = [f for f in findings if f.severity == "not_scored"]
    assert {f.quantity for f in not_scored} == {
        "model/structure_hash",
        "topology/buses/bus.serial0/bandwidth",
        "devices/dev.barometer/physical/mass",
        "devices/dev.gnss/physical/mass",
        "devices/dev.esc.busless/physical/mass",
        "devices/dev.imu/physical/mass",
        "budgets/bud.mass.devices",  # partial mass sum is not scored
        "model/joints/imu_mount/limits/effort",
        "topology/battery/chemistry",  # one line asks for the chemistry group
    }
    urdf = next(f for f in not_scored if f.quantity == "model/structure_hash")
    assert "relative path" in urdf.observed
    assert "not resolvable" in urdf.observed
    bandwidth = next(f for f in not_scored if f.quantity == "topology/buses/bus.serial0/bandwidth")
    assert (
        bandwidth.observed == "no declared traffic on this bus"
    )  # bites the not-scored disclosure regressing
    for quantity in (
        "devices/dev.barometer/physical/mass",
        "devices/dev.gnss/physical/mass",
        "devices/dev.esc.busless/physical/mass",
    ):
        mass_gap = next(f for f in not_scored if f.quantity == quantity)
        assert (
            mass_gap.observed == "mass not declared"
        )  # bites missing-mass disclosure regressing to a silent skip
    assert isinstance(findings, RecordReport)
    assert findings.scored is not None and findings.scored > 0, (
        "clean fixture scored denominator must be positive — vacuous GO otherwise"
    )


def test_clean_contract_zero_findings(clean_contract):
    _assert_clean_baseline(
        run_record_checks(clean_contract)
    )  # bites false findings on healthy v0.2


def test_voltage_compat_rejects_device_below_declared_input_range(clean_contract):
    assert (
        Path(check_voltage_compatibility.__code__.co_filename).resolve()
        == (Path(__file__).parents[1] / "src" / "lockwire" / "checks.py").resolve()
    )  # Verifies this test process imports the current worktree.
    device = clean_contract.device("dev.imu")
    model = clean_contract.device_model(device.model)
    rail = clean_contract.rail(device.power.rail)
    rail.voltage = Quantity(value=5.2, unit="V")
    rail.provenance = Provenance(
        witness="w0",
        source="rail-regulator-datasheet.pdf",
        locked_at="2026-07-26",
    )
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=7, unit="V"),
        max=Quantity(value=20, unit="V"),
    )
    model.provenance = Provenance(
        witness="w0",
        source="device-datasheet.pdf",
        locked_at="2026-07-26",
    )

    findings = check_voltage_compatibility(clean_contract)

    assert len(findings) == 1
    finding = findings[0]
    assert (
        finding.severity,
        finding.quantity,
        finding.observed,
        finding.expected,
        finding.delta,
        finding.owner,
        finding.source,
    ) == (
        "violation",
        "devices/dev.imu/power/rail",
        "rail 'rail.5v' supplies 5.20 V to device 'dev.imu'",
        "device model 'mdl.imu.bmi088' input range [7.00 V, 20.00 V]",
        "-1.80 V",
        "avery",
        (
            "rail rail.5v voltage: rail-regulator-datasheet.pdf; "
            "device model mdl.imu.bmi088 input range: device-datasheet.pdf"
        ),
    )
    # Standing question: fails if the direct power rail is not crossed against both range bounds.


def test_voltage_compat_compatible_device_is_silent(clean_contract):
    device = clean_contract.device("dev.imu")
    model = clean_contract.device_model(device.model)
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.5, unit="V"),
        max=Quantity(value=5.5, unit="V"),
    )

    assert check_voltage_compatibility(clean_contract) == []


def test_voltage_compat_output_tolerance_warns_only_past_max(clean_contract):
    device = clean_contract.device("dev.imu")
    rail = clean_contract.rail(device.power.rail)
    rail.voltage = Quantity(value=12.0, unit="V")
    rail.voltage_range = None
    model = clean_contract.device_model(device.model)
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=6.5, unit="V"), max=Quantity(value=12.0, unit="V")
    )
    rail.output_tolerance_pct = 0.0
    assert check_voltage_compatibility(clean_contract) == []
    rail.output_tolerance_pct = 4.0
    (f,) = check_voltage_compatibility(clean_contract)
    assert f.severity == "warning" and "12.48" in f.observed and "4%" in f.observed
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=6.5, unit="V"), max=Quantity(value=12.5, unit="V")
    )
    assert check_voltage_compatibility(clean_contract) == []


def test_voltage_compat_reports_each_declared_range_enforcement(clean_contract):
    device = clean_contract.device("dev.imu")
    model = clean_contract.device_model(device.model)
    rail = clean_contract.rail(device.power.rail)
    rail.voltage = Quantity(value=4.0, unit="V")
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.5, unit="V"),
        max=Quantity(value=5.5, unit="V"),
        min_enforced_by="fuse",
        max_enforced_by="driver",
    )

    finding = next(
        f for f in check_voltage_compatibility(clean_contract) if f.severity == "violation"
    )
    assert "fuse (min), driver (max)" in finding.expected
    assert "metadata only; does not prove physical protection" in finding.expected
    # Standing question: fails if an in-range rail voltage produces a false finding.


def test_voltage_compat_undeclared_device_is_silent(clean_contract):
    assert all(model.input_voltage_range is None for model in clean_contract.device_models)
    assert check_voltage_compatibility(clean_contract) == []
    # Standing question: fails if an optional undeclared range is treated as a GAP.


def test_voltage_compat_clean_fixture_has_zero_findings(clean_contract):
    _assert_clean_baseline(run_record_checks(clean_contract))
    # Standing question: fails if integrating the check changes the clean fixture's findings.


@pytest.mark.parametrize("name", ["contract.yaml", "contract_corrected.yaml"])
def test_voltage_compat_x500_fixtures_add_no_findings(name):
    contract_path = Path(__file__).parent / "fixtures" / "x500" / name

    assert check_voltage_compatibility(load_contract(contract_path)) == []
    # Standing question: fails if a change alters an out-of-fence x500 fixture without a declaration.


def test_x500_corrected_variant_has_zero_findings_and_cited_bec_margin():
    contract_path = Path(__file__).parent / "fixtures" / "x500" / "contract_corrected.yaml"
    contract = load_contract(contract_path)

    findings = run_record_checks(contract)
    assert _violations(findings) == []  # bites the original defect regrowing as a violation
    # The fixture declares bus.i2c.external (external compass bus, no
    # published bitrate); published-default
    # bitrates for the other three buses (57600/921600 bps, 5 Gbit/s); no
    # device on them declares nominal_rate_hz+payload_bytes traffic. The check
    # closes the resulting silent skip: those three now disclose
    # as their own not_scored finding (see test_x500.py for the full set).
    unrated = [
        f for f in findings if f.severity == "not_scored" and f.quantity.endswith("/bandwidth")
    ]
    assert {f.quantity for f in unrated} == {
        "topology/buses/bus.i2c.external/bandwidth",
        "topology/buses/bus.can.dronecan/bandwidth",
        "topology/buses/bus.uart.telemetry/bandwidth",
        "topology/buses/bus.uart.companion/bandwidth",
        "topology/buses/bus.usb.companion/bandwidth",
    }  # bites silent skip of None-bitrate buses and no-traffic buses
    assert {f.observed for f in unrated} == {
        "bitrate unrated; bandwidth not scored",
        "no declared traffic on this bus",
    }
    urdf_gaps = [
        f for f in findings if f.severity == "not_scored" and f.quantity == "model/structure_hash"
    ]
    assert len(urdf_gaps) == 1  # bites silent skip of Tier A without URDF provenance
    assert urdf_gaps[0].observed == "no model file in provenance; structure drift not scored"
    # the RFD900x declares a partial link_budget (mission range/fade
    # margin/installation-loss) and carrier_frequency
    # (declared band-centre 915 MHz, labelled assumption); the
    # antenna-gain gap is closed: the antenna-gain gap: RFDesign's own RFD900x modem bundle page
    # publishes a bundled antenna gain (3 dBi half-wave dipole), so
    # link_budget is now fully populated — no not_scored finding for it, just
    # a real (silent, passing) scored comparison with large headroom over the
    # 10 dB requirement at 2 km.
    link_budget_gaps = [
        f
        for f in findings
        if f.severity == "not_scored" and f.quantity == "devices/dev.radio.rfd900x/link_budget"
    ]
    assert len(link_budget_gaps) == 0
    # three devices carry no `physical` block at all (mass
    # unknown) — jetson-orin-nano, camera.oak-d-lite, magnetometer.ist8310 —
    # and this is now `not_scored` exactly like a `physical` block with a
    # missing `mass`, instead of a silent skip out of the mass budget.
    mass_gaps = [
        f for f in findings if f.severity == "not_scored" and f.quantity.endswith("/physical/mass")
    ]
    assert {f.quantity for f in mass_gaps} == {
        "devices/dev.companion.jetson-orin-nano/physical/mass",
        "devices/dev.camera.oak-d-lite/physical/mass",
        "devices/dev.magnetometer.ist8310/physical/mass",
    }
    assert {f.observed for f in mass_gaps} == {"mass not declared"}
    assert [f for f in findings if f.severity == "warning"] == []
    # Jetson, OAK-D and magnetometer masses are unknown, so the payload budget is unscored
    assert [f.quantity for f in findings if f.quantity == "budgets/bud.mass.payload"] == [
        "budgets/bud.mass.payload"
    ]
    assert [
        f
        for f in findings
        if f.severity == "not_scored"
        and f.quantity
        not in ("budgets/bud.mass.payload", "model/sanity", "topology/battery/chemistry")
        and f not in unrated
        and f not in urdf_gaps
        and f not in link_budget_gaps
        and f not in mass_gaps
    ] == []

    jetson = contract.device("dev.companion.jetson-orin-nano")
    rail = contract.rail("rail.cc-bec-pro-5v")
    assert jetson.power.rail == rail.id  # bites routing the Jetson back onto the PM02 rail
    jetson_current_a = jetson.power.draw.base() / rail.voltage.base()
    continuous_current_a = rail.capacity.base() / rail.voltage.base()
    assert jetson_current_a == pytest.approx(5.0)  # 25 W / 5 V
    assert continuous_current_a == pytest.approx(13.0)  # conservative 4S current class
    assert continuous_current_a / jetson_current_a == pytest.approx(2.6)


def test_hand_written_unresolved_device_owner_is_a_violation(tmp_path, capsys):
    contract_path = tmp_path / "lockwire.yaml"
    contract_path.write_text(
        """
schema_version: "0.2"
robot:
  name: hand-written
families:
  - id: fam.sensor
    name: Sensor
device_models:
  - id: mdl.sensor
    family: fam.sensor
devices:
  - id: dev.sensor
    model: mdl.sensor
    owner: UNRESOLVED
""".lstrip()
    )

    findings = run_record_checks(load_contract(contract_path))

    # Owner+model alone scores nothing — empty-denominator disclosure
    # is additive; the owner violation is still the only violation.
    assert findings.scored == 0
    assert len(_violations(findings)) == 1
    finding = _violations(findings)[0]
    assert (
        finding.severity,
        finding.quantity,
        finding.observed,
        finding.expected,
        finding.owner,
    ) == (
        "violation",
        "devices/dev.sensor/owner",
        "'UNRESOLVED'",
        "an accountable owner",
        None,
    )
    assert render(findings) == 1  # bites an unreviewed contract still returning GO
    assert "NO-GO" in capsys.readouterr().out


def test_blank_device_owner_is_a_violation(clean_contract):
    device = clean_contract.devices[0]
    device.owner = ""

    findings = run_record_checks(clean_contract)

    assert [
        (finding.quantity, finding.observed, finding.expected) for finding in _violations(findings)
    ] == [
        (
            f"devices/{device.id}/owner",
            "''",
            "an accountable owner",
        )
    ]  # bites owner="" returning GO


@pytest.mark.parametrize("owner", ["   ", "???"])
def test_owner_without_identifier_characters_is_a_violation(clean_contract, owner):
    device = clean_contract.devices[0]
    device.owner = owner

    findings = run_record_checks(clean_contract)

    assert [(finding.quantity, finding.observed) for finding in _violations(findings)] == [
        (f"devices/{device.id}/owner", repr(owner))
    ]  # bites whitespace-only or punctuation-only owners returning GO


def test_fully_resolved_contract_stays_clean_under_unresolved_owner_check(clean_contract):
    assert all(device.owner != "UNRESOLVED" for device in clean_contract.devices)
    _assert_clean_baseline(run_record_checks(clean_contract))  # bites making every contract NO-GO


def test_busless_device_skips_reference_integrity(clean_contract):
    assert clean_contract.device("dev.esc.busless").identity is None
    assert check_reference_integrity(clean_contract) == []


def test_busless_device_skips_bus_identity_checks(clean_contract):
    assert clean_contract.device("dev.esc.busless").identity is None
    assert check_bus_identities(clean_contract) == []


def test_busless_device_skips_bus_bandwidth_checks(clean_contract):
    """A device with no bus identity contributes no finding of its own — the
    lone finding left is bus.serial0's pre-existing no-declared-traffic
    disclosure, unrelated to the busless device."""
    assert clean_contract.device("dev.esc.busless").identity is None
    findings = check_bus_bandwidth(clean_contract)
    assert [f.quantity for f in findings] == ["topology/buses/bus.serial0/bandwidth"]


def _cg_arithmetic_contract(clean_contract, sources):
    """Make a rigid one-axis case whose CG can be checked without code-derived values."""
    budget = next(b for b in clean_contract.budgets if b.kind == "mass_total")
    budget.sources = sources
    budget.limit = Quantity(value=10.0, unit="kg")
    base, payload = clean_contract.model.links
    base.mass = Quantity(value=2.0, unit="kg")
    base.com = (0.0, 0.0, 0.0)
    payload.mass = Quantity(value=1.0, unit="kg")
    payload.com = (1.0, 0.0, 0.0)
    joint = clean_contract.model.joints[0]
    joint.type = "fixed"
    joint.origin.xyz = (2.0, 0.0, 0.0)
    imu = clean_contract.device("dev.imu")
    imu.physical.mass = Quantity(value=3.0, unit="kg")
    imu.physical.mount_frame = "imu_link"
    imu.physical.mount_xyz = (
        Quantity(value=0.0, unit="m"),
        Quantity(value=0.0, unit="m"),
        Quantity(value=0.0, unit="m"),
    )
    clean_contract.device("dev.radio.rfd900").physical = None
    return clean_contract


def test_cg_computes_clean_fixture_offsets_from_hand_anchored_sum(clean_contract):
    report = compute_system_cg(clean_contract)[0]

    # Fixture arithmetic in base_link, converted to SI:
    # m = 0.012 + 0.030 = 0.042 kg
    # Σ(m*r) = (0.012*(0.100,-0.040,0.020)
    #           + 0.030*(-0.200,0.080,0.050)) kg*m
    #         = (-0.0048, 0.00192, 0.00174) kg*m
    # CG = Σ(m*r)/Σm = (-0.1142857143, 0.0457142857, 0.0414285714) m.
    assert report.cg_m == pytest.approx((-0.1142857143, 0.0457142857, 0.0414285714))
    assert report.complete is True
    assert report.total_mass_kg == pytest.approx(0.042)
    assert len(report.contributors) == 2


def test_cg_without_device_offsets_renders_not_computable(clean_contract, capsys):
    legacy_data = clean_contract.model_dump(mode="python")
    for device in legacy_data["devices"]:
        if device.get("physical") is not None:
            device["physical"].pop("mount_xyz")
    contract_without_offsets = Contract.model_validate(legacy_data)

    report = run_record_checks(contract_without_offsets)
    render(report)
    output = capsys.readouterr().out

    assert report.information[0].cg_m is None
    assert report.information[0].complete is False
    assert "not computable" in output
    # no contributor is positioned, so the CG lane collapses to one line
    # instead of a "position unresolved" line per device.
    assert "none of the 2 contributors" in " ".join(output.split())


@pytest.mark.parametrize(
    ("sources", "expected_x", "expected_mass"),
    [
        ("devices", 2.0, 3.0),
        ("links", 1.0, 3.0),
        ("links+devices", 1.5, 6.0),
    ],
)
def test_cg_uses_mass_budget_sources_without_accidental_double_counting(
    clean_contract, sources, expected_x, expected_mass
):
    contract = _cg_arithmetic_contract(clean_contract, sources)

    # By hand: device = 3 kg at x=2 -> 2; links = (2*0 + 1*(2+1))/3 -> 1;
    # both = (2*0 + 1*3 + 3*2)/(2+1+3) -> 1.5.
    report = compute_system_cg(contract)[0]
    assert report.cg_m == pytest.approx(  # bites wrong weighted-position arithmetic
        (expected_x, 0.0, 0.0)
    )
    assert report.total_mass_kg == expected_mass  # bites ignoring Budget.sources selection
    assert report.complete is True  # bites calling a rigid, fully positioned result partial
    expected_counts = {"devices": 1, "links": 2, "links+devices": 3}
    assert len(report.contributors) == expected_counts[sources]  # bites hidden double counting


def test_cg_reports_dominant_contributors_at_composed_positions(clean_contract):
    contract = _cg_arithmetic_contract(clean_contract, "links+devices")

    report = compute_system_cg(contract)[0]
    assert (  # bites reducing CG to a bare coordinate without its dominant mass
        report.contributors[0].quantity == "devices/dev.imu/physical/mass"
    )
    assert report.contributors[0].position_m == pytest.approx(  # bites skipping mount-frame origin
        (2.0, 0.0, 0.0)
    )
    payload = next(
        item for item in report.contributors if item.quantity == "model/links/imu_link/mass"
    )
    assert payload.position_m == pytest.approx(  # bites failing to compose link COM through joint
        (3.0, 0.0, 0.0)
    )
    assert payload.moment_kgm == pytest.approx(  # bites losing the contributor's weighted pull
        (3.0, 0.0, 0.0)
    )


def test_cg_composes_fixed_joint_rotation(clean_contract):
    contract = _cg_arithmetic_contract(clean_contract, "links")
    base, payload = contract.model.links
    base.mass = Quantity(value=1.0, unit="kg")
    payload.mass = Quantity(value=1.0, unit="kg")
    contract.model.joints[0].origin.xyz = (1.0, 0.0, 0.0)
    contract.model.joints[0].origin.rpy = (0.0, 0.0, pi / 2)

    # By hand: payload local (1,0,0) rotates to (0,1,0), then translates to
    # (1,1,0); with an equal mass at the root, CG = ((0,0,0)+(1,1,0))/2.
    report = compute_system_cg(contract)[0]
    assert report.cg_m == pytest.approx(  # bites treating joint RPY as translation-only
        (0.5, 0.5, 0.0)
    )


def test_cg_is_structurally_separate_from_findings():
    return_type = get_type_hints(compute_system_cg)["return"]
    report_types = get_type_hints(RecordReport)
    information_type = report_types["information"]

    assert return_type == list[CGReport]  # bites a future CG path returning Finding
    assert information_type == list[CGReport]  # bites mixing CG into the judgement lane
    assert report_types["actuator_case_reports"] == list[Any]
    assert not issubclass(CGReport, Finding)  # bites disguising CG as a Finding subtype
    assert "severity" not in CGReport.model_fields  # bites adding warning/violation semantics to CG


def test_cg_articulation_is_explicit_and_clean_fixture_still_has_zero_findings(clean_contract):
    clean_contract.device("dev.imu").physical.mount_frame = "imu_link"
    report = run_record_checks(clean_contract)

    _assert_clean_baseline(report)  # bites severity-free CG consuming the false-positive budget
    assert len(report.information) == 1  # bites silently dropping CG on an articulated model
    cg = report.information[0]
    assert cg.complete is False  # bites silently choosing an undeclared joint configuration
    assert "configuration-dependent" in cg.limitation  # bites hiding why system CG is partial
    assert cg.mass_limitation is None  # joints move the CG, not the total; describe must not say so


def test_cg_renders_as_information_with_contributors(clean_contract, capsys):
    report = run_record_checks(_cg_arithmetic_contract(clean_contract, "links+devices"))

    exit_with_information = render(report)
    output = capsys.readouterr().out
    findings_without_cg = [finding for finding in report if not isinstance(finding, CGReport)]
    exit_without_information = render(RecordReport(findings_without_cg))
    capsys.readouterr()

    assert exit_with_information == exit_without_information  # bites CG gaining decision weight
    assert "INFO" in output and "budgets/bud.mass.devices/cg" in output  # bites hiding CG
    assert "contributor:" in output  # bites rendering a bare coordinate without its witnesses
    assert "warning" not in output.lower()  # bites forcing CG into a judgement to display it


def test_planted_rail_power_breach(clean_contract):
    radio = clean_contract.device("dev.radio.rfd900")
    radio.power.draw = Quantity(value=6.0, unit="W")

    findings = _violations(run_record_checks(clean_contract))
    assert len(findings) == 1  # bites duplicate findings for one direct rail overload
    f = findings[0]
    assert f.quantity == "budgets/bud.power.rail5v"  # bites checking the wrong budget
    assert f.owner == "avery"  # bites dropping budget ownership from the finding
    assert "dev.radio.rfd900" in f.dependent  # bites losing the overload witness
    assert "rail.5v" in f.action  # bites an action that cannot identify the overloaded rail


def test_draw_mode_peak_breaches_and_reports_selected_mode(clean_contract):
    assert (
        Path(check_budgets.__code__.co_filename).resolve()
        == (Path(__file__).parents[1] / "src" / "lockwire" / "checks.py").resolve()
    )  # Verifies this test process imports the current worktree.
    radio = clean_contract.device("dev.radio.rfd900")
    radio.power.modes = [
        PowerMode(name="peak", draw=Quantity(value=6.0, unit="W")),
    ]
    budget = next(b for b in clean_contract.budgets if b.kind == "rail_power")
    budget.draw_mode = "peak"

    findings = [
        f for f in check_budgets(clean_contract) if f.quantity == "budgets/bud.power.rail5v"
    ]

    assert len(findings) == 1
    assert findings[0].observed == "6.40 W (draw mode: peak)"
    assert findings[0].quantity == "budgets/bud.power.rail5v"
    # Standing question: forcing selection to always read nominal makes this breach disappear.


def test_draw_mode_nominal_pass_is_silent_even_when_peak_would_breach(clean_contract):
    radio = clean_contract.device("dev.radio.rfd900")
    radio.power.modes = [
        PowerMode(name="peak", draw=Quantity(value=6.0, unit="W")),
    ]
    budget = next(b for b in clean_contract.budgets if b.kind == "rail_power")
    assert budget.draw_mode == "nominal"

    # check_budgets also runs the mass_total budget, which discloses three
    # physical-less devices (busless/no-mount fixture devices) as not_scored —
    # unrelated to draw-mode selection, so scope this assertion to the rail budget.
    assert [
        f for f in check_budgets(clean_contract) if f.quantity == "budgets/bud.power.rail5v"
    ] == []
    # Settled (settled earlier): nominal selection must not invent a near-miss warning for another mode.


def test_draw_mode_single_draw_finding_is_byte_identical(clean_contract):
    radio = clean_contract.device("dev.radio.rfd900")
    radio.power.draw = Quantity(value=6.0, unit="W")

    findings = [
        f for f in check_budgets(clean_contract) if f.quantity == "budgets/bud.power.rail5v"
    ]

    expected = Finding(
        severity="violation",
        quantity="budgets/bud.power.rail5v",
        observed="6.40 W",
        expected="<= 5.00 W",
        observed_quantity=Quantity(value=6.40, unit="W"),
        expected_quantity=Quantity(value=5.00, unit="W"),
        delta="+1.40 W (+28%)",
        dependent="dev.imu, dev.radio.rfd900",
        owner="avery",
        cluster_root="rail.5v",
        action="shed load on rail 'rail.5v' or raise its capacity with provenance",
        # the alternatives half of the advice sentence — no
        # sibling rail_power budget in this fixture, so only the projected
        # regulator suggestion, fed from rail.5v's own upstream rail.22v.
        alternatives=(
            Alternative(
                text="add a 1.40 W regulator fed from rail 'rail.22v'",
                value=6.4 - 5.0,
                unit="W",
                kind="projected",
                mark="projected",
                rail="rail.5v",
            ),
        ),
    )
    assert [finding.model_dump_json() for finding in findings] == [expected.model_dump_json()]
    # Standing question: adding mode support must not change an old single-draw finding byte.


def test_x500_7w_mode_budget_fires_once_the_radio_joins_the_rail():
    """The radio's peak-fallback draw (5.2 W) now rolls onto
    rail.pm02-5v too, so the mode-aware budget flips: 7 (Jetson 7W) + 5 (camera)
    + 5.2 (radio) = 17.2 W > 15.6 W — a real violation, not a pass."""
    assert (
        Path(check_budgets.__code__.co_filename).resolve()
        == (Path(__file__).parents[1] / "src" / "lockwire" / "checks.py").resolve()
    )  # Verifies this test process imports the current worktree.
    contract = load_contract(Path(__file__).parent / "fixtures" / "x500" / "contract.yaml")

    jetson = contract.device("dev.companion.jetson-orin-nano")
    assert jetson.power.draw.base() == pytest.approx(25.0)  # nominal fallback untouched
    assert {mode.name: mode.draw.base() for mode in jetson.power.modes} == {
        "7W": 7.0,
        "15W": 15.0,
        "25W": 25.0,
    }

    radio = contract.device("dev.radio.rfd900x")
    assert radio.power.draw.base() == pytest.approx(5.2)  # transmit-peak fallback
    assert {mode.name: mode.draw.base() for mode in radio.power.modes} == {
        "transmit": 5.2,
        "receive": 0.312,
    }

    mode_budget = next(b for b in contract.budgets if b.id == "bud.power.pm02-5v.7w-mode")
    assert mode_budget.draw_mode == "7W"  # the mode-aware path names its mode

    findings = run_record_checks(contract)
    violations = [f for f in findings if f.severity == "violation"]
    warnings = [f for f in findings if f.severity == "warning"]
    assert len(violations) == 2  # nominal budget, plus the newly-real 7W-mode violation
    unrated = [
        f for f in findings if f.severity == "not_scored" and f.quantity.endswith("/bandwidth")
    ]
    # The fixture declares bus.i2c.external (external compass bus, no
    # published bitrate); published-default
    # bitrates for the other three buses; no device on them declares
    # nominal_rate_hz+payload_bytes traffic. The check closes the
    # resulting silent skip: those three now disclose too (see test_x500.py).
    assert {f.quantity for f in unrated} == {
        "topology/buses/bus.i2c.external/bandwidth",
        "topology/buses/bus.can.dronecan/bandwidth",
        "topology/buses/bus.uart.telemetry/bandwidth",
        "topology/buses/bus.uart.companion/bandwidth",
        "topology/buses/bus.usb.companion/bandwidth",
    }  # bites silent skip of None-bitrate buses and no-traffic buses
    assert warnings == []  # bites promoting unrated buses into warning noise
    assert {f.quantity for f in violations} == {
        "budgets/bud.power.pm02-5v",
        "budgets/bud.power.pm02-5v.7w-mode",
    }
    nominal = next(f for f in violations if f.quantity == "budgets/bud.power.pm02-5v")
    mode_finding = next(f for f in violations if f.quantity == "budgets/bud.power.pm02-5v.7w-mode")
    assert "draw mode: nominal" in nominal.observed  # modes present → mode named
    assert mode_finding.observed == "17.20 W (draw mode: 7W)"  # 7 + 5 + 5.2 = 17.2 W > 15.6 W


def test_x500_draw_mode_15w_budget_fires():
    """Mutating the mode-aware budget to 15W fires: 15+5+5.2=25.2 W > 15.6 W."""
    assert (
        Path(check_budgets.__code__.co_filename).resolve()
        == (Path(__file__).parents[1] / "src" / "lockwire" / "checks.py").resolve()
    )  # Verifies this test process imports the current worktree.
    contract = load_contract(Path(__file__).parent / "fixtures" / "x500" / "contract.yaml")

    mode_budget = next(b for b in contract.budgets if b.id == "bud.power.pm02-5v.7w-mode")
    mode_budget.draw_mode = "15W"  # mutate in-memory only; fixture stays on 7W

    findings = run_record_checks(contract)
    violations = [f for f in findings if f.severity == "violation"]
    mode_violation = next(
        f for f in violations if f.quantity == "budgets/bud.power.pm02-5v.7w-mode"
    )
    assert mode_violation.observed_quantity is not None
    assert mode_violation.expected_quantity is not None
    assert mode_violation.observed_quantity.value == pytest.approx(25.20)
    assert mode_violation.observed_quantity.unit == "W"
    assert mode_violation.expected_quantity.value == pytest.approx(15.60)
    assert mode_violation.expected_quantity.unit == "W"
    assert mode_violation.observed == "25.20 W (draw mode: 15W)"
    assert mode_violation.expected == "<= 15.60 W"


def test_planted_endurance_breach(clean_contract):
    budget = next(b for b in clean_contract.budgets if b.kind == "endurance")
    budget.limit = Quantity(value=100, unit="h")

    findings = _violations(run_record_checks(clean_contract))
    assert [f.quantity for f in findings] == ["budgets/bud.endurance"]  # bites missed endurance
    assert "h expected endurance" in findings[0].observed  # bites reporting power as endurance


def test_endurance_under_an_hour_prints_in_minutes(clean_contract):
    """Flight time under 1 h reads in minutes, not a fraction of an hour.

    Shrinking the battery pulls both the violation's observed hours and the
    budget's 30-min requirement below 1 h; both, and the delta, must print in
    minutes. Revert the ``_format_hours`` call sites to bare ``:.2f h`` and
    this goes red.
    """
    battery = clean_contract.topology.battery
    battery.capacity = Quantity(value=1.0, unit="Wh")  # draw ~2.82 W -> ~0.35 h actual

    findings = _violations(run_record_checks(clean_contract))
    endurance = next(f for f in findings if f.quantity == "budgets/bud.endurance")
    assert "min expected endurance" in endurance.observed
    assert "h expected endurance" not in endurance.observed
    assert endurance.expected == ">= 30.0 min"
    assert "min" in endurance.delta
    assert "h" not in endurance.delta.replace("min", "")


def test_endurance_pass_under_an_hour_prints_minutes_in_scored_record(clean_contract):
    """Passing side: the scored record's observed/expected/margin also
    print in minutes when the flight time is under an hour."""
    battery = clean_contract.topology.battery
    battery.capacity = Quantity(value=2.0, unit="Wh")  # draw ~2.82 W -> ~0.71 h, still >= 30 min

    report = run_record_checks(clean_contract)
    assert _violations(report) == []
    record = next(r for r in report.scored_records if r.quantity == "budgets/bud.endurance")
    assert record.observed.endswith(" min")
    assert record.expected == ">= 30.0 min"
    assert record.margin.endswith(" min to spare")


def test_planted_mass_breach(clean_contract):
    imu = clean_contract.device("dev.imu")
    imu.physical.mass = Quantity(value=600, unit="g")

    findings = _violations(run_record_checks(clean_contract))
    assert [f.quantity for f in findings] == [  # bites missed device mass
        "budgets/bud.mass.devices"
    ]


def test_device_with_no_declared_mass_is_not_scored_and_excluded_from_mass_budget(clean_contract):
    """A physical block with mount_frame/mount_xyz but no mass behaves
    exactly like no-physical-at-all for mass purposes — not summed as 0."""
    imu = clean_contract.device("dev.imu")
    imu.physical.mass = None

    report = run_record_checks(clean_contract)
    findings_by_quantity = {f.quantity: f for f in report}
    finding = findings_by_quantity["devices/dev.imu/physical/mass"]
    assert finding.severity == "not_scored"  # bites treating a missing mass as a violation
    assert "not declared" in finding.observed

    # the budget is not_scored naming the unknown, never a pass on the partial sum
    mass_finding = findings_by_quantity["budgets/bud.mass.devices"]
    assert mass_finding.severity == "not_scored" and "dev.imu" in mass_finding.observed
    assert not [r for r in report.scored_records if r.quantity == "budgets/bud.mass.devices"]


def test_device_with_no_physical_block_is_not_scored_same_as_declared_mass_missing(clean_contract):
    """No `physical` block at all must be treated the same as `physical.mass:
    None` — both are a coverage gap, never a silently-skipped 0 kg contributor.

    Uses dev.radio.rfd900 (not dev.imu): dev.imu is the target of a dependency
    edge on `devices/dev.imu/physical/mass`, so dropping its whole `physical`
    block also trips reference integrity (path no longer resolves) — a real
    but different finding that would mask the mass-budget bug under test.
    """
    radio = clean_contract.device("dev.radio.rfd900")
    radio.physical = None

    report = run_record_checks(clean_contract)
    findings_by_quantity = {f.quantity: f for f in report}
    finding = findings_by_quantity["devices/dev.radio.rfd900/physical/mass"]
    assert finding.severity == "not_scored"  # bites silently dropping a physical-less device
    assert "not declared" in finding.observed

    mass_finding = findings_by_quantity["budgets/bud.mass.devices"]
    assert mass_finding.severity == "not_scored" and "dev.radio.rfd900" in mass_finding.observed


def test_cg_excludes_device_with_no_declared_mass(clean_contract):
    """CG rolls up mass the same way — an undeclared mass is excluded, not zeroed."""
    imu = clean_contract.device("dev.imu")
    imu.physical.mass = None

    report = compute_system_cg(clean_contract)[0]
    ids = [c.quantity for c in report.contributors]
    assert "devices/dev.imu/physical/mass" not in ids  # bites treating None as a 0 kg contributor
    assert report.limitation is not None
    assert "dev.imu" in report.limitation and "no declared mass" in report.limitation


def test_planted_dangling_model_ref(clean_contract):
    clean_contract.device("dev.radio.rfd900").model = "mdl.nope"

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites a dangling device-to-model reference passing silently
        f.quantity == "devices/dev.radio.rfd900/model" for f in findings
    )


def test_planted_dangling_edge_path(clean_contract):
    clean_contract.edges[0].quantity = "devices/dev.gone/physical/mass"

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites an unresolvable dependency edge passing silently
        f.quantity == "devices/dev.gone/physical/mass" for f in findings
    )
    assert any("unguarded" in f.action for f in findings)  # bites loss of edge-risk guidance


def test_joint_limit_edge_resolves_and_planted_typo_fails(clean_contract):
    _assert_clean_baseline(
        run_record_checks(clean_contract)
    )  # bites rejecting a valid joint-limit path
    clean_contract.edges[1].quantity = "model/joints/imu_mount/limits/effort_typo"

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites joint-limit leaf typos passing generic path resolution
        f.quantity == "model/joints/imu_mount/limits/effort_typo" for f in findings
    )


def test_edge_tolerance_drift_past_the_band_is_a_violation(clean_contract):
    """dev.imu's mass edge declares 1.0 kg at a 5% tolerance (0.05 kg band).
    A supplied current reading 100x the declared value is a real, scored
    drift — the decisive bite the first attempt could not pass, because
    it never compared anything."""
    findings = check_edge_tolerance(clean_contract, {"devices/dev.imu/physical/mass": 100.0})
    violations = [f for f in findings if f.severity == "violation"]
    assert len(violations) == 1
    assert violations[0].quantity == "devices/dev.imu/physical/mass"
    assert violations[0].dependent == "src/estimation/ekf.cpp"


def test_edge_tolerance_drift_inside_the_band_stays_silent(clean_contract):
    """dev.imu declares 12 g; a 2.5% current reading is inside the 5% band —
    silent, and recorded against the ScoreBook denominator (this check now
    performs a real two-operand comparison)."""
    scores = _ScoreBook()
    findings = check_edge_tolerance(
        clean_contract, {"devices/dev.imu/physical/mass": 12.3}, scores=scores
    )
    assert all(f.severity != "violation" for f in findings)  # scored, in-band, silent
    assert "devices/dev.imu/physical/mass" in scores.keys


def test_edge_tolerance_absent_current_reading_is_not_scored(clean_contract):
    """No caller supplied a current reading (the CLI `check` command never
    does) — never a silent pass and never a guessed comparison."""
    findings = check_edge_tolerance(clean_contract)
    assert len(findings) == 2  # both fixture edges
    assert all(f.severity == "not_scored" for f in findings)
    assert any(
        "no current reading supplied" in f.observed
        and f.quantity == "devices/dev.imu/physical/mass"
        for f in findings
    )


def test_edge_tolerance_wired_into_run_record_checks(clean_contract):
    """The pipeline must actually pass current_edge_values through — bites
    the function existing but never being reachable from the pipeline."""
    findings = run_record_checks(
        clean_contract, current_edge_values={"devices/dev.imu/physical/mass": 100.0}
    )
    assert any(
        f.quantity == "devices/dev.imu/physical/mass" and f.severity == "violation"
        for f in findings
    )


def test_nan_edge_reading_is_not_scored(clean_contract):
    findings = run_record_checks(
        clean_contract, current_edge_values={"devices/dev.imu/physical/mass": float("nan")}
    )
    assert any("finite" in f.observed and "physical/mass" in f.quantity for f in findings)


def test_planted_envelope_exceeds_hard_limit(clean_contract):
    imu = clean_contract.device("dev.imu")
    imu.envelopes[0].signals["accel_z"].band.hi = 300.0  # hard limit is ±235.4 m/s^2

    findings = _violations(run_record_checks(clean_contract))
    assert len(findings) == 1  # bites duplicate envelope violations
    assert "re-baseline" in findings[0].action  # bites unsafe acceptance of a sick baseline
    assert (  # bites attributing the bad signal to the wrong envelope
        findings[0].quantity == "devices/dev.imu/envelopes/bench-idle/accel_z"
    )


def test_zero_mass_links_warn(testbot_urdf):
    contract = Contract(robot=RobotInfo(name="testbot"), model=parse_urdf(testbot_urdf))
    # The fixture is read by absolute path, so the source-portability warnings fire
    # here too (tests/test_source_paths.py owns that claim); they are not this test's subject.
    findings = [
        f
        for f in run_record_checks(contract)
        if not f.quantity.endswith(("/source", "placeholder_inertia"))  # imu_link: 1e-6 x3
    ]
    assert [f.severity for f in findings] == ["warning"]  # bites escalating massless links to NO-GO
    assert (  # bites losing the exact massless-link path
        findings[0].quantity == "model/links/sensor_mount/mass"
    )


def test_zero_mass_is_derived_from_links_not_cache(clean_contract):
    imu_link = next(link for link in clean_contract.model.links if link.name == "imu_link")
    imu_link.mass = None
    clean_contract.model.zero_mass_links = []

    findings = run_record_checks(clean_contract)
    assert any(  # bites trusting stale zero_mass_links over the canonical links
        f.quantity == "model/links/massless_frames" and "imu_link" in f.observed for f in findings
    )


def test_massless_leaf_frames_fold_into_one_line(clean_contract):
    m = clean_contract.model
    tip = m.links[1].model_copy(update={"name": "tip", "mass": None})  # leaf under imu_link
    m.links.append(tip)
    mount = m.joints[0].model_copy(update={"name": "tip_mount", "parent": "imu_link"})
    m.joints.append(mount.model_copy(update={"child": "tip"}))
    m.links[0].mass = None  # carries massive imu_link: keeps its own warning
    ours = [
        f.quantity
        for f in run_record_checks(clean_contract)
        if f.quantity.startswith("model/links/")
    ]
    assert [q for q in ours if q.endswith("/mass")] == [
        "model/links/base_link/mass"
    ]  # bites folding links that carry children
    assert ours.count("model/links/massless_frames") == 1  # bites one line per frame


def _add_tool_leaf(contract, name, mass):
    m = contract.model
    m.links.append(m.links[1].model_copy(update={"name": name, "mass": mass}))
    joint = m.joints[0].model_copy(
        update={"name": name + "_j", "parent": "imu_link", "child": name}
    )
    m.joints.append(joint)


def test_massless_tool_leaf_warns_unless_mass_declared(clean_contract):
    _add_tool_leaf(clean_contract, "gripper_tip", None)
    found = [
        f for f in run_record_checks(clean_contract) if f.quantity == "model/links/gripper_tip/mass"
    ]
    assert len(found) == 1 and "tool-like" in found[0].observed  # bites the fold hiding a tool link
    clean_contract.model.links[-1].mass = clean_contract.model.links[1].mass
    assert not [f for f in run_record_checks(clean_contract) if "gripper_tip" in f.quantity]


def test_massless_fixed_root_frame_folds_not_warns(clean_contract):
    m = clean_contract.model
    m.links.append(m.links[0].model_copy(update={"name": "base_footprint", "mass": None}))
    m.joints.append(
        m.joints[0].model_copy(
            update={"name": "fp", "type": "fixed", "parent": "footprint", "child": "base_link"}
        )
    )
    ours = [
        f.quantity
        for f in run_record_checks(clean_contract)
        if f.quantity.startswith("model/links/")
    ]
    assert "model/links/base_footprint/mass" not in ours  # bites a mass warning on a pure frame
    assert "model/links/massless_frames" in ours


def test_massless_base_link_root_keeps_own_warning(clean_contract):
    m = clean_contract.model
    m.links[0].mass, m.joints[0].type = None, "fixed"  # massless, unmounted root, only fixed joints
    for d in clean_contract.devices:
        if d.physical:
            d.physical.mount_frame = "imu_link"
    ours = [
        f.quantity
        for f in run_record_checks(clean_contract)
        if f.quantity.startswith("model/links/")
    ]
    assert "model/links/base_link/mass" in ours  # bites folding a real massless body into frames


def test_render_exit_codes(clean_contract, capsys):
    assert render([]) == 0  # bites treating a clean report as NO-GO

    clean_contract.device("dev.radio.rfd900").power.draw = Quantity(value=6.0, unit="W")
    findings = run_record_checks(clean_contract)
    assert render(findings) == 1  # bites violations returning a success exit code
    out = capsys.readouterr().out
    assert "NO-GO" in out  # bites rendering a violation as GO
    assert "budgets/bud.power.rail5v" in out  # bites omitting the failed quantity from output


def test_planted_cold_endurance_derating(clean_contract):
    from lockwire.schema import CapacityDerating

    budget = next(b for b in clean_contract.budgets if b.kind == "endurance")
    budget.limit = Quantity(value=30, unit="h")
    clean_contract.topology.battery.derating = [
        CapacityDerating(below_c=0, capacity_factor=0.65),
        CapacityDerating(below_c=-10, capacity_factor=0.55),
    ]

    findings = run_record_checks(clean_contract)
    assert _violations(findings) == []  # bites turning condition-limited endurance into NO-GO
    warnings = [f for f in findings if f.severity == "warning"]
    assert len(warnings) == 1  # bites warning once per colder derating row
    f = warnings[0]
    assert f.quantity == "budgets/bud.endurance"  # bites misattributing cold endurance
    assert "<= 0 C" in f.observed  # bites losing the first unsupported temperature
    assert "below 0 C" in f.action  # bites an action without an operating restriction


def test_cold_derating_silent_when_margin_holds(clean_contract):
    from lockwire.schema import CapacityDerating

    clean_contract.topology.battery.derating = [CapacityDerating(below_c=0, capacity_factor=0.65)]
    _assert_clean_baseline(
        run_record_checks(clean_contract)
    )  # bites a false warning with ample cold margin


@pytest.mark.parametrize(
    ("mutation", "quantity"),
    [
        ("bus_ref", "devices/dev.imu/identity/bus_ref"),
        ("device_host", "devices/dev.imu/identity/host"),
        ("bus_host", "topology/buses/bus.usb0/host"),
    ],
)
def test_planted_topology_reference_failure(clean_contract, mutation, quantity):
    if mutation == "bus_ref":
        clean_contract.device("dev.imu").identity.bus_ref = "bus.ghost"
    elif mutation == "device_host":
        clean_contract.device("dev.imu").identity.host = "host.ghost"
    else:
        clean_contract.topology.buses[0].host = "host.ghost"

    findings = _violations(run_record_checks(clean_contract))
    assert any(f.quantity == quantity for f in findings)  # bites dangling bus/host refs going green


def test_planted_mount_frame_failure(clean_contract):
    clean_contract.device("dev.imu").physical.mount_frame = "ghost_link"

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites fictional device mount frames passing reference integrity
        f.quantity == "devices/dev.imu/physical/mount_frame" for f in findings
    )


def test_mount_frame_warns_until_model_exists(clean_contract):
    clean_contract.model = None
    clean_contract.device("dev.imu").drives_joint = None

    findings = run_record_checks(clean_contract)
    assert any(  # bites treating an unverifiable mount frame as either silent or hard failure
        f.quantity == "devices/dev.imu/physical/mount_frame" and f.severity == "warning"
        for f in findings
    )


def test_anymal_d_drives_joint_resolves(tmp_path):
    """Once `parse_urdf` records joints, a `drives_joint` reference
    into a real URDF-sourced joint resolves cleanly (no dangling-reference
    violation) instead of every actuator reference failing."""
    from conftest import FIXTURES

    model = parse_urdf(FIXTURES / "anymal_d.urdf")
    contract = Contract(
        robot=RobotInfo(name="anymal_d"),
        model=model,
        devices=[
            DeviceInstance(
                id="dev.lf_hip", model="mdl.actuator", drives_joint="LF_HAA", owner="avery"
            )
        ],
    )
    findings = check_reference_integrity(contract)
    assert not any(f.quantity == "devices/dev.lf_hip/drives_joint" for f in findings)


def test_planted_drives_joint_failure(clean_contract):
    clean_contract.device("dev.imu").drives_joint = "ghost_joint"

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites a dangling actuator-to-joint pairing passing silently
        f.quantity == "devices/dev.imu/drives_joint" for f in findings
    )


def test_efficiency_aware_rail_rollup_breaches_parent(clean_contract):
    budget = next(b for b in clean_contract.budgets if b.kind == "rail_power")
    budget.rail = "rail.22v"
    budget.limit = Quantity(value=2.7, unit="W")

    findings = _violations(run_record_checks(clean_contract))
    rollup = next(f for f in findings if f.quantity == "budgets/bud.power.rail5v")
    assert rollup.observed == "2.82 W"  # bites omitting the child's 1/0.85 converter loss
    assert "dev.radio.rfd900" in rollup.dependent  # bites losing descendant witnesses


def test_rail_upstream_cycle_is_a_violation_not_a_hang(clean_contract):
    clean_contract.rail("rail.22v").upstream = "rail.5v"

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites infinite rail traversal or silent acceptance of a two-rail loop
        "rail.5v -> rail.22v -> rail.5v" in f.observed
        or "rail.22v -> rail.5v -> rail.22v" in f.observed
        for f in findings
    )


def test_planted_dangling_rail_upstream(clean_contract):
    clean_contract.rail("rail.5v").upstream = "rail.ghost"

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites a rail upstream reference to a nonexistent converter
        f.quantity == "topology/rails/rail.5v/upstream" for f in findings
    )


def test_dangling_upstream_leaves_endurance_not_scored_naming_the_rail(clean_contract):
    """A device behind a rail whose upstream is missing is unknown to the battery, not dropped."""
    clean_contract.rail("rail.5v").upstream = "rail.ghost"
    f = next(f for f in check_budgets(clean_contract) if f.quantity == "budgets/bud.endurance")
    assert f.severity == "not_scored" and "rail.ghost" in f.observed


def test_voltage_converter_without_efficiency_warns(clean_contract):
    rail = clean_contract.rail("rail.5v")
    rail.model_fields_set.discard("efficiency")
    rail.efficiency = 1.0
    rail.model_fields_set.discard("efficiency")

    findings = run_record_checks(clean_contract)
    assert any(  # bites silently assuming a lossless voltage converter
        f.quantity == "topology/rails/rail.5v/efficiency" and f.severity == "warning"
        for f in findings
    )


def test_voltage_converted_units_equal_value_does_not_warn(clean_contract):
    # MUTATION-BITE: 3.3 V and 3300 mV differ in the last float bit after
    # unit conversion; a bit-exact != spuriously warns on a lossless rail.
    rail = clean_contract.rail("rail.5v")
    rail.voltage = Quantity(value=3.3, unit="V")
    rail.model_fields_set.discard("efficiency")
    parent = clean_contract.rail("rail.22v")
    parent.voltage = Quantity(value=3300, unit="mV")

    findings = run_record_checks(clean_contract)
    assert not any(
        f.quantity == "topology/rails/rail.5v/efficiency" and f.severity == "warning"
        for f in findings
    )


def test_ampacity_not_scored_on_nonpositive_rail_voltage(clean_contract):
    # MUTATION-BITE: a zero-placeholder rail voltage used to `continue` silently,
    # legally disabling the fire-limit gate instead of disclosing not_scored.
    clean_contract.rail("rail.5v").voltage = Quantity(value=0, unit="V")
    clean_contract.topology.wires.append(
        Wire(
            id="wire.rail.5v",
            awg=16,
            installation="free_air",
            rail="rail.5v",
            owner="avery",
        )
    )

    findings = check_ampacity(clean_contract)
    assert any(
        f.quantity == "topology/wires/wire.rail.5v/ampacity" and f.severity == "not_scored"
        for f in findings
    )


def test_planted_rail_voltage_inversion(clean_contract):
    clean_contract.rail("rail.5v").voltage = Quantity(value=24, unit="V")

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites a child rail recorded above its upstream voltage
        f.quantity == "topology/rails/rail.5v/voltage" for f in findings
    )


def test_planted_torque_budget_breach(clean_contract):
    clean_contract.model.joints[0].limits.effort = 4.0

    findings = _violations(run_record_checks(clean_contract))
    torque = next(f for f in findings if f.quantity == "devices/dev.imu/drives_joint")
    assert "3.00 N*m" in torque.observed  # bites omitting continuous torque times gear ratio
    assert "4.00 N*m" in torque.expected  # bites comparing against the wrong joint effort


def test_zero_joint_effort_limit_is_flagged_not_passed(clean_contract):
    """URDF effort="0" means unset: it must not score as a real limit with 100% headroom."""
    from lockwire.checks import check_torque_budgets

    clean_contract.model.joints[0].limits.effort = 0.0
    findings = check_torque_budgets(clean_contract)
    assert [f.severity for f in findings] == ["warning"]  # bites passing a 0 limit
    assert "unset (0)" in findings[0].observed


def test_passive_pin_advice_leaves_the_device_site_sentence_alone(clean_contract):
    from lockwire.checks import check_torque_budgets

    clean_contract.model.joints[0].limits.effort = 0.0
    (f,) = check_torque_budgets(clean_contract)
    assert f.quantity.endswith("/drives_joint")
    assert f.action == "set the joint effort limit from the datasheet"


def test_zero_effort_warns_on_fresh_check_without_actuator(clean_contract):
    """No declared actuator needed; a bare model joint with effort 0 warns."""
    for d in clean_contract.devices:
        d.drives_joint = None
    clean_contract.model.joints[0].limits.effort = 0.0
    name = clean_contract.model.joints[0].name
    found = [f for f in run_record_checks(clean_contract) if "torque is not checked" in f.observed]
    assert [(f.severity, f.quantity) for f in found] == [
        ("warning", f"model/joints/{name}/limits/effort")
    ]


@pytest.mark.parametrize("effort", [0.0, -1.0])
def test_zero_effort_on_a_fixed_joint_gets_no_warning(clean_contract, effort):
    """A fixed joint carries no torque, so an unset (0) or invalid (negative) effort is no warning."""
    for d in clean_contract.devices:
        d.drives_joint = None
    joint = clean_contract.model.joints[0]
    joint.limits.effort = effort
    assert joint.type == "revolute"  # the revolute joint still warns (test above)
    assert [f for f in run_record_checks(clean_contract) if "torque is not checked" in f.observed]
    joint.type = "fixed"
    found = [f for f in run_record_checks(clean_contract) if "torque is not checked" in f.observed]
    assert found == []


def test_zero_effort_with_actuator_warns_once(clean_contract):
    clean_contract.model.joints[0].limits.effort = 0.0
    found = [f for f in run_record_checks(clean_contract) if "torque is not checked" in f.observed]
    assert len(found) == 1  # bites a duplicate from check_unusable_effort + check_torque_budgets


def test_planted_bus_bandwidth_breach(clean_contract):
    clean_contract.topology.buses[0].bitrate = 100_000

    findings = _violations(run_record_checks(clean_contract))
    bandwidth = next(f for f in findings if f.quantity == "topology/buses/bus.usb0/bandwidth")
    assert "102400 bit/s" in bandwidth.observed  # bites forgetting bytes-to-bits conversion
    assert "60%" in bandwidth.expected  # bites treating raw bitrate as fully usable throughput


def test_unrated_bus_emits_not_scored_finding(clean_contract):
    """None bitrate must surface as not_scored, not vanish into a silent skip."""
    bus = clean_contract.topology.buses[0]
    bus.bitrate = None
    bus.provenance = Provenance(
        witness="w0",
        source="datasheet-baud-unknown.pdf",
        locked_at="2026-07-26",
    )

    findings = check_bus_bandwidth(clean_contract)

    matches = [f for f in findings if f.quantity == "topology/buses/bus.usb0/bandwidth"]
    assert len(matches) == 1
    finding = matches[0]
    assert finding.severity == "not_scored"  # bites escalating unrated buses to warning/NO-GO
    assert finding.observed == "bitrate unrated; bandwidth not scored"
    assert "bitrate" in finding.expected
    assert finding.source == "datasheet-baud-unknown.pdf"
    assert _violations(findings) == []


def test_bus_with_bitrate_but_no_declared_traffic_is_not_scored(clean_contract):
    """A bus with a known bitrate and no driver declaring traffic used to
    emit nothing at all — not a pass, not a not_scored disclosure. Silent skip.
    """
    bus = clean_contract.topology.buses[1]
    assert bus.id == "bus.serial0"
    assert bus.bitrate is not None  # presence floor: this bus must still have a bitrate

    findings = check_bus_bandwidth(clean_contract)

    matches = [f for f in findings if f.quantity == "topology/buses/bus.serial0/bandwidth"]
    assert len(matches) == 1  # bites reverting to the silent skip
    finding = matches[0]
    assert finding.severity == "not_scored"
    assert finding.observed == "no declared traffic on this bus"
    assert "nominal_rate_hz" in finding.expected
    assert "payload_bytes" in finding.expected
    assert _violations(findings) == []


def test_bus_with_declared_traffic_gets_no_traffic_finding(clean_contract):
    """A driver declaring nominal_rate_hz+payload_bytes on the bus is scored,
    not disclosed as a blind spot (bus.usb0, carrying dev.imu's traffic)."""
    findings = check_bus_bandwidth(clean_contract)

    assert not any(f.quantity == "topology/buses/bus.usb0/bandwidth" for f in findings)


def test_unrated_bus_robot_with_no_bandwidth_concern_still_goes(clean_contract, capsys):
    """Unrated bus is visible but informational — false no-gos are the death condition."""
    clean_contract.topology.buses[0].bitrate = None

    findings = run_record_checks(clean_contract)
    unrated = [
        f
        for f in findings
        if f.severity == "not_scored" and f.quantity == "topology/buses/bus.usb0/bandwidth"
    ]
    assert len(unrated) == 1  # bites reverting to silent skip
    assert _violations(findings) == []  # bites turning not-scored into a violation
    assert [f for f in findings if f.severity == "warning"] == []  # bites warning-channel noise
    assert render(findings) == 0  # bites GO becoming NO-GO on an unrated bus
    out = capsys.readouterr().out
    assert "GO" in out
    assert "NO-GO" not in out
    assert "not scored" in out
    assert "bitrate unrated; bandwidth not scored" in out


@pytest.mark.parametrize("field", ["can_id", "address"])
def test_planted_bus_identity_collision(clean_contract, field):
    imu = clean_contract.device("dev.imu")
    radio = clean_contract.device("dev.radio.rfd900")
    radio.identity.bus_ref = imu.identity.bus_ref
    setattr(imu.identity, field, "42")
    setattr(radio.identity, field, "42")

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites duplicate CAN IDs or addresses on one bus passing silently
        f.quantity == f"topology/buses/bus.usb0/identity/{field}" for f in findings
    )


def test_duplicate_serial_warns_and_downgrades_identity(clean_contract):
    imu = clean_contract.device("dev.imu")
    radio = clean_contract.device("dev.radio.rfd900")
    imu.identity.serial_number = radio.identity.serial_number

    findings = run_record_checks(clean_contract)
    duplicates = [f for f in findings if f.quantity == "devices/identity/serial_number"]
    assert [f.severity for f in duplicates] == ["warning"]  # bites clone serials becoming NO-GO
    assert imu.identity.strength == "model"  # bites retaining false instance-strength identity
    assert radio.identity.strength == "model"  # bites downgrading only one side of a clone pair


@pytest.mark.parametrize("limit", [0.0, -1.0])
def test_non_positive_budget_limit_returns_violation_without_crash(clean_contract, limit):
    budget = next(b for b in clean_contract.budgets if b.kind == "rail_power")
    budget.limit = Quantity(value=limit, unit="W")

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites ZeroDivisionError and negative-limit silent arithmetic
        f.quantity == "budgets/bud.power.rail5v/limit" for f in findings
    )


def test_empty_rail_budget_warns(clean_contract):
    for device in clean_contract.devices:
        device.power = None

    findings = run_record_checks(clean_contract)
    assert any(  # bites a declared rail budget with zero witnesses looking green
        f.quantity == "budgets/bud.power.rail5v"
        and f.severity == "warning"
        and "zero contributing" in f.observed
        for f in findings
    )


def test_rail_budget_with_unknown_consumer_draw_is_not_scored_never_summed_as_zero(
    clean_contract,
):
    """A device with power.rail and no declared draw makes the rail's power
    budget not_scored — an unknown consumer must never be summed as 0 W."""
    imu = clean_contract.device("dev.imu")
    imu.power.draw = None

    report = run_record_checks(clean_contract)
    findings_by_quantity = {f.quantity: f for f in report}
    finding = findings_by_quantity["budgets/bud.power.rail5v"]
    assert finding.severity == "not_scored"  # bites summing the unknown draw as 0 W
    assert "dev.imu" in finding.observed and "rail.5v" in finding.observed
    assert not any(
        r.quantity == "budgets/bud.power.rail5v" for r in report.scored_records
    )  # bites it vacuous-passing despite the gap


def test_endurance_budget_with_unknown_consumer_draw_is_not_scored(clean_contract):
    """An unknown draw anywhere on the path to the battery makes endurance
    unsafe to compute."""
    imu = clean_contract.device("dev.imu")
    imu.power.draw = None

    report = run_record_checks(clean_contract)
    findings_by_quantity = {f.quantity: f for f in report}
    finding = findings_by_quantity["budgets/bud.endurance"]
    assert finding.severity == "not_scored"  # bites summing the unknown draw as 0 W
    assert "dev.imu" in finding.observed


def test_ampacity_with_unknown_consumer_draw_is_not_scored(clean_contract):
    """A wire whose rail has any unknown-draw consumer cannot be safely
    scored for ampacity — the true current is unknown, not 0 A."""
    imu = clean_contract.device("dev.imu")
    imu.power.draw = None
    clean_contract.topology.wires.append(
        Wire(id="wire.rail.5v", awg=16, installation="free_air", rail="rail.5v", owner="avery")
    )

    findings = check_ampacity(clean_contract)
    finding = next(f for f in findings if f.quantity == "topology/wires/wire.rail.5v/ampacity")
    assert finding.severity == "not_scored"  # bites computing ampacity around the gap
    assert "dev.imu" in finding.observed


def test_voltage_compat_rail_with_no_declared_voltage_is_not_scored(clean_contract):
    """A rail with no declared voltage can't be compared to a device's
    input range — not_scored, never treated as 0 V."""
    device = clean_contract.device("dev.imu")
    model = clean_contract.device_model(device.model)
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.5, unit="V"), max=Quantity(value=5.5, unit="V")
    )
    clean_contract.rail("rail.5v").voltage = None

    findings = check_voltage_compatibility(clean_contract)
    finding = next(f for f in findings if f.quantity == "devices/dev.imu/power/rail")
    assert finding.severity == "not_scored"  # bites crashing or treating voltage as 0
    assert "rail.5v" in finding.observed


def test_voltage_compat_range_vs_device_range_pass(clean_contract):
    """A rail voltage_range is scored against the device's whole range,
    compatible iff rail-range is fully inside device-range (inclusive)."""
    device = clean_contract.device("dev.imu")
    model = clean_contract.device_model(device.model)
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.5, unit="V"), max=Quantity(value=5.5, unit="V")
    )
    rail = clean_contract.rail(device.power.rail)
    rail.voltage = None
    rail.voltage_range = InputVoltageRange(
        min=Quantity(value=4.75, unit="V"), max=Quantity(value=5.25, unit="V")
    )

    findings = check_voltage_compatibility(clean_contract)
    assert findings == []  # bites a range-vs-range comparison that finds a false violation

    scores = _ScoreBook()
    check_voltage_compatibility(clean_contract, scores=scores)
    record = next(r for r in scores.records if r.quantity == "devices/dev.imu/power/rail")
    assert record.observed == "[4.75 V, 5.25 V]"
    assert record.expected == "[4.50 V, 5.50 V]"


def test_voltage_compat_range_vs_device_range_violation(clean_contract):
    device = clean_contract.device("dev.imu")
    model = clean_contract.device_model(device.model)
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.5, unit="V"), max=Quantity(value=5.5, unit="V")
    )
    rail = clean_contract.rail(device.power.rail)
    rail.voltage = None
    rail.voltage_range = InputVoltageRange(
        min=Quantity(value=4.75, unit="V"), max=Quantity(value=6.0, unit="V")
    )

    findings = check_voltage_compatibility(clean_contract)
    finding = next(f for f in findings if f.quantity == "devices/dev.imu/power/rail")
    assert finding.severity == "violation"
    assert "[4.75 V, 6.00 V]" in finding.observed
    assert "[4.50 V, 5.50 V]" in finding.expected


def test_voltage_compat_range_without_voltage_is_scored_not_no_declared_voltage(clean_contract):
    """A rail with a range and no single voltage is NOT the 'no declared
    voltage' not_scored case — the range is itself the voltage fact."""
    device = clean_contract.device("dev.imu")
    model = clean_contract.device_model(device.model)
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.5, unit="V"), max=Quantity(value=5.5, unit="V")
    )
    rail = clean_contract.rail(device.power.rail)
    rail.voltage = None
    rail.voltage_range = InputVoltageRange(
        min=Quantity(value=4.75, unit="V"), max=Quantity(value=5.25, unit="V")
    )

    scores = _ScoreBook()
    findings = check_voltage_compatibility(clean_contract, scores=scores)
    assert not any(f.severity == "not_scored" for f in findings)
    assert "devices/dev.imu/power/rail" in scores.keys


def test_rail_current_pass(clean_contract):
    rail = clean_contract.rail("rail.5v")
    rail.current_limit = Quantity(value=1.0, unit="A")  # 2.4 W / 5 V = 0.48 A, under limit

    scores = _ScoreBook()
    findings = check_rail_current(clean_contract, scores=scores)
    assert not any(f.severity == "violation" for f in findings)
    assert "topology/rails/rail.5v/current_limit" in scores.keys
    record = next(r for r in scores.records if r.quantity == "topology/rails/rail.5v/current_limit")
    assert record.observed == "0.48 A"


def test_rail_current_violation(clean_contract):
    rail = clean_contract.rail("rail.5v")
    rail.current_limit = Quantity(value=0.4, unit="A")  # 0.48 A computed > 0.4 A limit
    rail.current_limit_enforced_by = "fuse"

    findings = check_rail_current(clean_contract)
    finding = next(f for f in findings if f.quantity == "topology/rails/rail.5v/current_limit")
    assert finding.severity == "violation"
    assert "0.48 A" in finding.observed
    assert "0.40 A" in finding.expected
    assert "fuse (current_limit)" in finding.expected


def test_rail_budget_and_current_limit_are_one_rail_cluster(clean_contract):
    clean_contract.rail("rail.5v").current_limit = Quantity(value=0.4, unit="A")
    clean_contract.budgets[0].limit = Quantity(value=1.0, unit="W")
    over = [f.cluster_root for f in run_record_checks(clean_contract) if f.severity == "violation"]
    assert over == ["rail.5v", "rail.5v"]  # bites two rows for one rail, or dropping one


def test_rail_current_not_scored_no_voltage_fact(clean_contract):
    rail = clean_contract.rail("rail.5v")
    rail.current_limit = Quantity(value=1.0, unit="A")
    rail.voltage = None

    findings = check_rail_current(clean_contract)
    finding = next(f for f in findings if f.quantity == "topology/rails/rail.5v/current_limit")
    assert finding.severity == "not_scored"  # bites treating an absent voltage fact as 0 V
    assert "voltage" in finding.observed


def test_rail_current_not_scored_unknown_draw(clean_contract):
    """An unknown consumer draw makes the rail's current sum unsummable —
    not_scored, never summed as 0 A."""
    rail = clean_contract.rail("rail.5v")
    rail.current_limit = Quantity(value=1.0, unit="A")
    clean_contract.device("dev.imu").power.draw = None

    scores = _ScoreBook()
    findings = check_rail_current(clean_contract, scores=scores)
    finding = next(f for f in findings if f.quantity == "topology/rails/rail.5v/current_limit")
    assert finding.severity == "not_scored"  # bites summing the unknown draw as 0 A
    assert "dev.imu" in finding.observed
    assert "topology/rails/rail.5v/current_limit" not in scores.keys


def test_rail_current_absent_current_limit_produces_no_findings(clean_contract):
    assert all(rail.current_limit is None for rail in clean_contract.topology.rails)
    assert check_rail_current(clean_contract) == []
    # Standing question: fails if an optional undeclared current_limit is treated as a GAP.


def test_rail_current_clean_fixture_has_zero_findings(clean_contract):
    _assert_clean_baseline(run_record_checks(clean_contract))
    # Standing question: fails if integrating check_rail_current changes the clean fixture's findings.


def test_rail_topology_with_no_declared_voltage_is_not_scored(clean_contract):
    """An unvoltaged rail skips upstream/derived voltage comparisons
    rather than crashing on ``None.base()``."""
    clean_contract.rail("rail.5v").voltage = None

    findings = run_record_checks(clean_contract)
    finding = next(f for f in findings if f.quantity == "topology/rails/rail.5v/voltage")
    assert finding.severity == "not_scored"
    assert "rail.5v" in finding.observed


def test_rail_with_voltage_range_only_discloses_missing_nominal_voltage(clean_contract):
    """A rail with a voltage_range but no nominal voltage discloses
    the specific situation (range present, nominal absent) in its upstream
    voltage finding, not the generic "no declared voltage" message."""
    rail = clean_contract.rail("rail.5v")
    rail.voltage = None
    rail.voltage_range = InputVoltageRange(
        min=Quantity(value=4.5, unit="V"),
        max=Quantity(value=5.5, unit="V"),
    )

    findings = run_record_checks(clean_contract)
    finding = next(f for f in findings if f.quantity == "topology/rails/rail.5v/voltage")
    assert finding.severity == "not_scored"
    assert "voltage range but no nominal voltage" in finding.observed
    # Verify no violation for this rail
    assert not any(f.severity == "violation" and "rail.5v" in str(f.quantity) for f in findings)


def test_cg_excludes_mass_with_no_mount_frame_with_disclosure(clean_contract):
    """A mass with no mount frame still counts in the mass total (it is a
    mass) but is excluded from CG, disclosed."""
    imu = clean_contract.device("dev.imu")
    imu.physical.mount_xyz = None
    imu.physical.mount_frame = None

    cg_report = compute_system_cg(clean_contract)[0]
    imu_contributor = next(
        c for c in cg_report.contributors if c.quantity == "devices/dev.imu/physical/mass"
    )
    assert imu_contributor.position_m is None  # bites treating it as positioned
    assert not cg_report.complete  # the mass counts but leaves CG incomplete
    assert cg_report.limitation is not None
    assert "dev.imu" in cg_report.limitation and "no mount frame" in cg_report.limitation


def test_reference_integrity_skips_missing_mount_frame(clean_contract):
    """Mount_frame becoming optional must not turn an absent frame into a
    reference-integrity violation."""
    imu = clean_contract.device("dev.imu")
    imu.physical.mount_xyz = None
    imu.physical.mount_frame = None

    findings = _violations(run_record_checks(clean_contract))
    assert not any(
        f.quantity == "devices/dev.imu/physical/mount_frame" for f in findings
    )  # bites scoring a None mount_frame against model links


def test_scene_placement_not_scored_no_mount_frame(clean_contract):
    imu = clean_contract.device("dev.imu")
    imu.physical.mount_xyz = None
    imu.physical.mount_frame = None
    scene = _scene(_part("dev.imu", (0.1, -0.04, 0.02)))

    findings = check_scene_placement(clean_contract, scene)
    finding = next(f for f in findings if f.quantity == "devices/dev.imu/placement")
    assert finding.severity == "not_scored"
    assert finding.observed == "no mount frame"  # bites reusing the generic mount_xyz message


def test_empty_endurance_budget_is_not_scored_not_a_warning(empty_endurance_budget_contract):
    """A declared battery with
    zero declared draw is unmeasured, not a warning-worthy anomaly — it must
    never score (never a vacuous "0.00 min" pass). Mutation bite: reverting
    the severity to "warning" turns this red.
    """
    findings = run_record_checks(empty_endurance_budget_contract)
    endurance = next(f for f in findings if f.quantity == "budgets/bud.endurance.empty")
    assert endurance.severity == "not_scored"
    assert endurance.observed == "no draw declared"
    assert not any(  # bites it slipping into scored_records despite no draw
        r.quantity == "budgets/bud.endurance.empty" for r in findings.scored_records
    )


def test_budget_limit_cannot_exceed_rail_capacity(clean_contract):
    clean_contract.rail("rail.5v").capacity = Quantity(value=1, unit="W")
    clean_contract.rail("rail.5v").capacity_enforced_by = "fuse"

    findings = _violations(run_record_checks(clean_contract))
    capacity = next(f for f in findings if f.quantity == "budgets/bud.power.rail5v/limit")
    assert "rail capacity 1.00 W" in capacity.expected  # bites Rail.capacity remaining dead weight
    assert "declared enforcement provenance: fuse" in capacity.expected


def test_clean_contract_with_adequately_gauged_wire_stays_zero(clean_contract):
    """Declaring a wire that fits the load must not create false ampacity findings."""
    clean_contract.topology.wires.append(
        Wire(
            id="wire.rail.5v",
            awg=16,
            installation="free_air",
            rail="rail.5v",
            owner="avery",
        )
    )
    _assert_clean_baseline(
        run_record_checks(clean_contract)
    )  # bites false ampacity on healthy load; clean baseline = one URDF not_scored


def test_planted_undersized_wire_ampacity_fires(clean_contract):
    """16 AWG free-air NEC limit is 24 A; 125 W on 5 V is 25 A — must fire with those numbers."""
    assert (
        Path(check_ampacity.__code__.co_filename).resolve()
        == (Path(__file__).parents[1] / "src" / "lockwire" / "checks.py").resolve()
    )  # Verifies this test process imports the current worktree.
    clean_contract.device("dev.imu").power.draw = Quantity(value=0.0, unit="W")
    clean_contract.device("dev.radio.rfd900").power.draw = Quantity(value=125.0, unit="W")
    clean_contract.topology.wires.append(
        Wire(
            id="wire.rail.5v",
            awg=16,
            installation="free_air",
            rail="rail.5v",
            owner="avery",
        )
    )

    findings = check_ampacity(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "violation"
    assert finding.quantity == "topology/wires/wire.rail.5v/ampacity"
    assert finding.observed_quantity.value == pytest.approx(25.00)
    assert finding.observed_quantity.unit == "A"
    assert finding.expected_quantity.value == pytest.approx(24.00)
    assert finding.expected_quantity.unit == "A"
    assert "16 AWG" in finding.observed
    assert "free_air" in finding.observed
    assert finding.source == AMPACITY_SOURCE
    assert "1.00 A" in finding.delta or "1.00" in finding.delta


def _ampacity_on_5v(contract, awg, watts):
    contract.device("dev.imu").power.draw = Quantity(value=0.0, unit="W")
    contract.device("dev.radio.rfd900").power.draw = Quantity(value=watts, unit="W")
    contract.topology.wires.append(
        Wire(id="wire.rail.5v", awg=awg, installation="free_air", rail="rail.5v", owner="avery")
    )
    return check_ampacity(contract)


def test_ampacity_chassis_column_warns_for_gauge_missing_from_nec(clean_contract):
    findings = _ampacity_on_5v(clean_contract, 28, 25.0)  # 5 A on 28 AWG; chassis limit 1.4 A
    assert [f.severity for f in findings] == ["warning"]
    assert findings[0].expected_quantity.value == pytest.approx(1.4)
    assert "PowerStream" in findings[0].source and "wiring in air" in findings[0].expected


def test_ampacity_chassis_column_scores_22_awg_under_limit(clean_contract):
    scores = _ScoreBook()
    clean_contract.device("dev.imu").power.draw = Quantity(value=0.0, unit="W")
    clean_contract.device("dev.radio.rfd900").power.draw = Quantity(value=32.5, unit="W")
    clean_contract.topology.wires.append(
        Wire(id="wire.rail.5v", awg=22, installation="free_air", rail="rail.5v", owner="avery")
    )
    assert check_ampacity(clean_contract, scores=scores) == []  # 6.5 A under 7 A
    assert "topology/wires/wire.rail.5v/ampacity" in scores._keys


def test_ampacity_gauge_in_neither_table_is_not_scored_in_plain_words(clean_contract):
    (finding,) = _ampacity_on_5v(clean_contract, 40, 25.0)
    assert finding.severity == "not_scored"
    assert "not scored" in finding.observed and "chassis" in finding.observed


def test_ampacity_evaluates_worst_declared_mode_not_defaulted_nominal(clean_contract):
    """Peak above ampacity must fire even when wire.draw_mode stays nominal.

    Reviewer repro: nominal 50 W + declared peak 250 W on 16 AWG free_air (24 A)
    at 5 V → peak is 50 A. Scoring only the silent default yields zero findings
    (confident wrong pass). Option A: worst declared mode must fire and name peak.
    """
    assert (
        Path(check_ampacity.__code__.co_filename).resolve()
        == (Path(__file__).parents[1] / "src" / "lockwire" / "checks.py").resolve()
    )  # Verifies this test process imports the current worktree.
    clean_contract.device("dev.imu").power.draw = Quantity(value=0.0, unit="W")
    radio = clean_contract.device("dev.radio.rfd900")
    radio.power.draw = Quantity(value=50.0, unit="W")
    radio.power.modes = [
        PowerMode(name="peak", draw=Quantity(value=250.0, unit="W")),
    ]
    wire = Wire(
        id="wire.rail.5v",
        awg=16,
        installation="free_air",
        rail="rail.5v",
        owner="avery",
    )
    assert wire.draw_mode == "nominal"  # the silent default under test
    clean_contract.topology.wires.append(wire)

    findings = check_ampacity(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "violation"
    assert finding.quantity == "topology/wires/wire.rail.5v/ampacity"
    assert finding.observed_quantity.value == pytest.approx(50.00)
    assert finding.observed_quantity.unit == "A"
    assert finding.expected_quantity.value == pytest.approx(24.00)
    assert finding.expected_quantity.unit == "A"
    assert "peak" in finding.observed  # names the mode that breached
    assert "16 AWG" in finding.observed
    assert "free_air" in finding.observed
    assert finding.source == AMPACITY_SOURCE
    assert "26.00 A" in finding.delta or "26.00" in finding.delta


def test_planted_enclosed_wire_uses_published_enclosed_ampacity(clean_contract):
    """Enclosed limit comes from NEC 310.16 (18 A for 16 AWG), not a free-air multiplier."""
    clean_contract.device("dev.imu").power.draw = Quantity(value=0.0, unit="W")
    clean_contract.device("dev.radio.rfd900").power.draw = Quantity(value=100.0, unit="W")
    clean_contract.topology.wires.append(
        Wire(
            id="wire.rail.5v",
            awg=16,
            installation="enclosed",
            rail="rail.5v",
            owner="avery",
        )
    )

    findings = check_ampacity(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "violation"
    assert finding.observed_quantity.value == pytest.approx(20.00)
    assert finding.observed_quantity.unit == "A"
    assert finding.expected_quantity.value == pytest.approx(18.00)
    assert finding.expected_quantity.unit == "A"
    assert "enclosed" in finding.observed
    assert finding.source == AMPACITY_SOURCE


def test_unlisted_gauge_emits_not_scored(clean_contract):
    """Gauges absent from the cited NEC tables must not invent an ampacity."""
    clean_contract.topology.wires.append(
        Wire(
            id="wire.signal",
            awg=40,
            installation="free_air",
            rail="rail.5v",
            owner="avery",
        )
    )

    findings = check_ampacity(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "not_scored"
    assert finding.quantity == "topology/wires/wire.signal/ampacity"
    assert "not scored" in finding.observed
    assert finding.source == AMPACITY_SOURCE
    assert _violations(findings) == []


def test_planted_dangling_wire_rail_ref(clean_contract):
    clean_contract.topology.wires.append(
        Wire(
            id="wire.ghost",
            awg=16,
            installation="free_air",
            rail="rail.ghost",
            owner="avery",
        )
    )

    findings = _violations(run_record_checks(clean_contract))
    assert any(  # bites a dangling wire-to-rail reference passing silently
        f.quantity == "topology/wires/wire.ghost/rail" for f in findings
    )


# ---------------------------------------------------------------- URDF drift


def test_urdf_drift_clean_fixture_relative_path_is_not_scored(clean_contract):
    """Relative fixture path cannot resolve without a load dir — not_scored, not a silent GO."""
    findings = check_urdf_drift(clean_contract)
    assert findings != []  # bites the relative-path carve-out returning []
    assert len(findings) == 1
    assert findings[0].severity == "not_scored"
    assert findings[0].quantity == "model/structure_hash"
    assert "relative path" in findings[0].observed
    assert "not resolvable" in findings[0].observed
    assert _violations(findings) == []
    assert [f for f in findings if f.severity == "warning"] == []
    _assert_clean_baseline(run_record_checks(clean_contract))


def test_urdf_drift_relative_path_is_not_scored(tmp_path, testbot_urdf):
    """A relative URDF path yields not_scored — never a silent empty list."""
    model = parse_urdf(testbot_urdf)
    model.provenance = Provenance(
        witness="w2",
        source="nested/robot.urdf",
        locked_at="2026-07-26",
    )
    model.source = "nested/robot.urdf"
    contract = Contract(robot=RobotInfo(name="testbot"), model=model)

    findings = check_urdf_drift(contract)
    assert findings != []  # bites the relative-path carve-out returning []
    assert len(findings) == 1
    assert findings[0].severity == "not_scored"  # bites treating unresolved relative as a pass
    assert findings[0].quantity == "model/structure_hash"
    assert "relative path" in findings[0].observed
    assert "not resolvable" in findings[0].observed
    assert _violations(findings) == []


def test_urdf_drift_web_link_says_web_link(testbot_urdf):
    model = parse_urdf(testbot_urdf)
    url = "https://example.com/robot.urdf"
    model.provenance = Provenance(witness="w2", source=url, locked_at="2026-07-26")
    model.source = url
    findings = check_urdf_drift(Contract(robot=RobotInfo(name="testbot"), model=model))
    assert [f.severity for f in findings] == ["not_scored"]
    assert "web link" in findings[0].observed  # bites the relative-path wording
    assert "download the model file" in findings[0].action  # bites 'restore' advice for a link


def test_urdf_drift_matching_urdf_is_silent(tmp_path, testbot_urdf):
    urdf = tmp_path / "robot.urdf"
    urdf.write_text(testbot_urdf.read_text())
    contract = Contract(robot=RobotInfo(name="testbot"), model=parse_urdf(urdf))

    assert check_urdf_drift(contract) == []  # bites false drift on an unchanged URDF


def _self_sourced(tmp_path, testbot_urdf):
    urdf = tmp_path / "robot.urdf"
    urdf.write_text(testbot_urdf.read_text())
    model = parse_urdf(urdf)
    model.source = "lockfile"
    urdf.write_text(testbot_urdf.read_text().replace("</robot>", '<link name="extra"/></robot>'))
    return Contract(robot=RobotInfo(name="testbot"), model=model)


def test_self_source_has_no_drift_and_is_scored_on_its_own_structure(tmp_path, testbot_urdf):
    """The file moved on but the lock is the model: no drift, and one structure score."""
    scores = _ScoreBook()
    contract = _self_sourced(tmp_path, testbot_urdf)
    assert check_urdf_drift(contract, scores=scores) == []
    assert len(scores) == 1


def test_self_source_one_link_no_joints_is_scored_and_not_unscored(tmp_path, testbot_urdf):
    contract = _self_sourced(tmp_path, testbot_urdf)
    contract.model.joints = []
    contract.model.links = contract.model.links[:1]
    report = run_record_checks(contract)
    assert report.scored == 1
    assert verdict(report).exit_code != 3


def test_self_source_joint_naming_a_missing_link_warns(tmp_path, testbot_urdf):
    contract = _self_sourced(tmp_path, testbot_urdf)
    contract.model.joints[0].child = "nowhere"
    (finding,) = check_urdf_drift(contract)
    assert (finding.severity, contract.model.joints[0].name in finding.observed) == (
        "warning",
        True,
    )


def test_urdf_drift_added_link_names_the_link(tmp_path, testbot_urdf):
    """Mutation-bite: copy fixture URDF, add a link, check names that link."""
    urdf = tmp_path / "robot.urdf"
    urdf.write_text(testbot_urdf.read_text())
    contract = Contract(robot=RobotInfo(name="testbot"), model=parse_urdf(urdf))

    urdf.write_text(
        testbot_urdf.read_text().replace("</robot>", '  <link name="extra_payload"/>\n</robot>')
    )

    findings = check_urdf_drift(contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "violation"
    assert finding.quantity == "model/structure_hash"
    assert "extra_payload" in finding.observed  # bites reporting only 'hash differs'
    assert "link added" in finding.observed


def _drift_note(tmp_path, testbot_urdf, *edits, unrecorded=None, lock=None):
    """The note lines and findings of the drift check on an edited copy of the test URDF."""
    urdf = tmp_path / "robot.urdf"
    urdf.write_text(testbot_urdf.read_text())
    contract = Contract(robot=RobotInfo(name="testbot"), model=parse_urdf(urdf))
    for link in contract.model.links:
        if link.name == unrecorded:
            link.mass = None
    if lock:
        lock(contract)
    text = testbot_urdf.read_text()
    for old, new in edits:
        text = text.replace(old, new)
    urdf.write_text(text)
    scores = _ScoreBook()
    findings = check_urdf_drift(contract, scores=scores)
    assert [f.model_dump() for f in findings] == [
        f.model_dump() for f in check_urdf_drift(contract)
    ]  # the note changes no finding
    return scores.notes, findings


_LIMIT = ('upper="1.57" effort="8"', 'upper="1.2" effort="8"')
_MASS = ('<mass value="1.2"/>', '<mass value="2.2"/>')


def test_structure_change_says_link_values_were_not_compared(tmp_path, testbot_urdf):
    notes, findings = _drift_note(tmp_path, testbot_urdf, _LIMIT)
    assert len(findings) == 1 and findings[0].severity == "violation"
    assert len(notes) == 1 and "were not compared because the model's structure changed" in notes[0]
    assert "mass of link" not in notes[0]  # no mass changed: nothing to name
    notes, _ = _drift_note(tmp_path, testbot_urdf, ("</robot>", '<link name="x"/></robot>'))
    assert len(notes) == 1 and "not compared" in notes[0]
    assert _drift_note(tmp_path, testbot_urdf)[0] == []  # nothing changed: no note


def test_limit_change_names_the_changed_mass_only(tmp_path, testbot_urdf):
    notes, _ = _drift_note(tmp_path, testbot_urdf, _LIMIT, _MASS)
    assert "mass of link base_link: locked 1.2 kg, now 2.2 kg." in notes[0]
    assert "leg_link" not in notes[0] and "inertia:" not in notes[0]
    # a mass change beside an added link is not the limit-only case: not named
    added = ("</robot>", '<link name="x"/></robot>')
    assert "mass of link" not in _drift_note(tmp_path, testbot_urdf, added, _MASS)[0][0]
    # the lock never recorded base_link's mass: no value is printed for it
    unrecorded = _drift_note(tmp_path, testbot_urdf, _LIMIT, _MASS, unrecorded="base_link")
    assert "mass of link" not in unrecorded[0][0]


def test_mass_named_only_when_nothing_but_limits_changed(tmp_path, testbot_urdf):
    more = {
        "parent": ('<parent link="base_link"/>\n    <child link="leg_link"/>',
                   '<parent link="sensor_mount"/>\n    <child link="leg_link"/>'),
        "axis": ('<axis xyz="0 1 0"/>', '<axis xyz="1 0 0"/>'),
        "type": ('<joint name="hip" type="revolute">', '<joint name="hip" type="prismatic">'),
        "origin": ('xyz="0.1 0.0 -0.02"', 'xyz="0.2 0.0 -0.02"'),
    }
    for what, edit in more.items():
        notes, _ = _drift_note(tmp_path, testbot_urdf, _LIMIT, _MASS, edit)
        assert len(notes) == 1 and "not compared" in notes[0], what
        assert "mass of link" not in notes[0], what


def test_mass_inside_tolerance_band_is_not_named(tmp_path, testbot_urdf):
    def band(contract):
        link = next(k for k in contract.model.links if k.name == "base_link")
        link.mass_tolerance = Tolerance(rel_pct=10)

    near = ('<mass value="1.2"/>', '<mass value="1.25"/>')
    assert "mass of link" not in _drift_note(tmp_path, testbot_urdf, _LIMIT, near, lock=band)[0][0]
    assert "mass of link base_link" in _drift_note(tmp_path, testbot_urdf, _LIMIT, _MASS, lock=band)[0][0]


def test_mass_note_prints_two_different_numbers(tmp_path, testbot_urdf):
    close = ('<mass value="1.2"/>', '<mass value="1.2000015"/>')
    note = _drift_note(tmp_path, testbot_urdf, _LIMIT, close)[0][0]
    assert "locked 1.2 kg, now 1.2000015 kg" in note


def test_urdf_drift_joint_moved_with_no_recorded_joints_says_so(tmp_path, testbot_urdf):
    """A v0.1 contract (no `joints[]` recorded) still detects a moved joint via the
    hash, but can't name it — the finding must say joints aren't recorded rather
    than silently falling back to 'kinematic topology changed'."""
    from lockwire.urdf import read_urdf_topology

    urdf = tmp_path / "robot.urdf"
    urdf.write_text(testbot_urdf.read_text())
    topology = read_urdf_topology(urdf)
    model = parse_urdf(urdf)
    model.joints = []
    model.structure_hash = topology.topology_hash
    contract = Contract(robot=RobotInfo(name="testbot"), model=model)

    urdf.write_text(testbot_urdf.read_text().replace('xyz="0.1 0.0 -0.02"', 'xyz="0.2 0.0 -0.02"'))

    findings = check_urdf_drift(contract)
    assert len(findings) == 1
    assert "joints not recorded in this lockfile" in findings[0].observed


def test_urdf_drift_absent_urdf_is_not_scored(tmp_path, testbot_urdf):
    missing = tmp_path / "gone.urdf"
    model = parse_urdf(testbot_urdf)
    model.provenance = Provenance(
        witness="w2",
        source=str(missing),
        locked_at="2026-07-26",
    )
    model.source = str(missing)
    contract = Contract(robot=RobotInfo(name="testbot"), model=model)

    findings = check_urdf_drift(contract)
    assert len(findings) == 1
    assert findings[0].severity == "not_scored"  # bites treating absence as a pass or NO-GO
    assert "absent" in findings[0].observed
    assert _violations(findings) == []


def test_urdf_drift_no_urdf_provenance_is_not_scored(clean_contract):
    clean_contract.model.source = "datasheet.pdf"
    clean_contract.model.provenance = Provenance(
        witness="w0",
        source="datasheet.pdf",
        locked_at="2026-07-26",
    )

    findings = check_urdf_drift(clean_contract)
    assert len(findings) == 1
    assert findings[0].severity == "not_scored"  # bites silent skip on Tier A without a URDF
    assert findings[0].observed == "no model file in provenance; structure drift not scored"
    assert _violations(findings) == []


def _locked_then_replaced(tmp_path, testbot_urdf, text):
    broken = tmp_path / "broken.urdf"
    broken.write_text(text)
    model = parse_urdf(testbot_urdf)
    model.provenance = Provenance(witness="w2", source=str(broken), locked_at="2026-07-26")
    model.source = str(broken)
    return Contract(robot=RobotInfo(name="testbot"), model=model)


def test_urdf_drift_locked_then_unparseable_is_a_violation(tmp_path, testbot_urdf):
    contract = _locked_then_replaced(tmp_path, testbot_urdf, "not-xml")
    (f,) = check_urdf_drift(contract)
    assert f.severity == "violation" and "no longer parses since it was locked" in f.observed


def test_urdf_drift_xacro_args_missing_stays_not_scored_with_a_hint(tmp_path, testbot_urdf):
    contract = _locked_then_replaced(tmp_path, testbot_urdf, '<robot><xacro:arg name="x" ')
    (f,) = check_urdf_drift(contract)
    assert f.severity == "not_scored" and "--xacro-arg name=value" in f.action


def _orin_throttle_limit() -> ThermalLimit:
    return ThermalLimit(
        temperature=Quantity(value=99.0, unit="C"),
        kind="throttle",
        provenance=Provenance(
            witness="w0",
            source=THERMAL_TRIP_SOURCE,
            locked_at="2026-07-26",
        ),
    )


def test_planted_thermal_budget_breach_names_estimate_and_limit(clean_contract):
    """P × RθJA + Tamb above 99 °C throttle must fire with typed magnitudes."""
    assert (
        Path(check_thermal_budget.__code__.co_filename).resolve()
        == (Path(__file__).parents[1] / "src" / "lockwire" / "checks.py").resolve()
    )  # Verifies this test process imports the current worktree.
    radio = clean_contract.device("dev.radio.rfd900")
    model = clean_contract.device_model(radio.model)
    model.thermal_limit = _orin_throttle_limit()
    model.thermal_limit.temperature_enforced_by = "firmware"
    # 15 W × 5 C/W + 25 C = 100 C > 99 C throttle
    radio.power.draw = Quantity(value=15.0, unit="W")
    radio.thermal = DeviceThermal(
        resistance=Quantity(value=5.0, unit="C/W"),
        ambient=Quantity(value=25.0, unit="C"),
        provenance=Provenance(
            witness="w0",
            source="heatsink-enclosure-datasheet.pdf",
            locked_at="2026-07-26",
        ),
    )

    findings = check_thermal_budget(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "violation"
    assert finding.quantity == "devices/dev.radio.rfd900/thermal"
    assert finding.observed_quantity is not None
    assert finding.observed_quantity.value == pytest.approx(100.0)
    assert finding.observed_quantity.unit == "C"
    assert finding.expected_quantity is not None
    assert finding.expected_quantity.value == pytest.approx(99.0)
    assert finding.expected_quantity.unit == "C"
    assert "100" in finding.observed
    assert "99" in finding.expected
    assert "firmware (temperature)" in finding.expected
    assert THERMAL_TRIP_SOURCE in finding.source
    assert "heatsink-enclosure-datasheet.pdf" in finding.source
    assert "1.00 C" in finding.delta or "1" in finding.delta


def test_thermal_budget_missing_resistance_is_not_scored(clean_contract):
    """Limit without RθJA must not invent a resistance — not_scored."""
    radio = clean_contract.device("dev.radio.rfd900")
    clean_contract.device_model(radio.model).thermal_limit = _orin_throttle_limit()
    radio.thermal = DeviceThermal(
        ambient=Quantity(value=25.0, unit="C"),
    )

    findings = check_thermal_budget(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "not_scored"
    assert finding.quantity == "devices/dev.radio.rfd900/thermal"
    assert "thermal resistance" in finding.observed
    assert "not scored" in finding.observed
    assert THERMAL_TRIP_SOURCE in finding.source
    assert _violations(findings) == []


def test_thermal_budget_missing_ambient_is_not_scored(clean_contract):
    """Limit without declared ambient is not_scored, never a silent guess."""
    radio = clean_contract.device("dev.radio.rfd900")
    clean_contract.device_model(radio.model).thermal_limit = _orin_throttle_limit()
    radio.thermal = DeviceThermal(
        resistance=Quantity(value=5.0, unit="C/W"),
        provenance=Provenance(
            witness="w0",
            source="heatsink-enclosure-datasheet.pdf",
            locked_at="2026-07-26",
        ),
    )

    findings = check_thermal_budget(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "not_scored"
    assert "ambient" in finding.observed
    assert "not scored" in finding.observed
    assert _violations(findings) == []


def test_thermal_budget_under_limit_is_silent(clean_contract):
    """Estimate below the published throttle produces no finding."""
    radio = clean_contract.device("dev.radio.rfd900")
    clean_contract.device_model(radio.model).thermal_limit = _orin_throttle_limit()
    # 2 W × 5 C/W + 25 C = 35 C << 99 C
    radio.thermal = DeviceThermal(
        resistance=Quantity(value=5.0, unit="C/W"),
        ambient=Quantity(value=25.0, unit="C"),
        provenance=Provenance(
            witness="w0",
            source="heatsink-enclosure-datasheet.pdf",
            locked_at="2026-07-26",
        ),
    )

    assert check_thermal_budget(clean_contract) == []


def test_thermal_budget_undeclared_limit_is_silent(clean_contract):
    """No thermal_limit means the check is not armed — silent, not not_scored."""
    assert check_thermal_budget(clean_contract) == []


def test_thermal_budget_shutdown_kind_is_not_scored(clean_contract):
    """Shutdown alone is context, not the actionable fire threshold."""
    radio = clean_contract.device("dev.radio.rfd900")
    clean_contract.device_model(radio.model).thermal_limit = ThermalLimit(
        temperature=Quantity(value=105.0, unit="C"),
        kind="shutdown",
        provenance=Provenance(
            witness="w0",
            source=THERMAL_TRIP_SOURCE,
            locked_at="2026-07-26",
        ),
    )
    radio.thermal = DeviceThermal(
        resistance=Quantity(value=5.0, unit="C/W"),
        ambient=Quantity(value=25.0, unit="C"),
        provenance=Provenance(
            witness="w0",
            source="heatsink-enclosure-datasheet.pdf",
            locked_at="2026-07-26",
        ),
    )

    findings = check_thermal_budget(clean_contract)
    assert len(findings) == 1
    assert findings[0].severity == "not_scored"
    assert "throttle" in findings[0].observed or "throttle" in findings[0].expected
    assert _violations(findings) == []


def test_thermal_budget_worst_declared_mode_not_defaulted_nominal(clean_contract):
    """Peak dissipation above throttle must fire even when nominal would pass."""
    radio = clean_contract.device("dev.radio.rfd900")
    clean_contract.device_model(radio.model).thermal_limit = _orin_throttle_limit()
    radio.power.draw = Quantity(value=2.0, unit="W")  # nominal: 2×5+25 = 35 C
    radio.power.modes = [
        PowerMode(name="peak", draw=Quantity(value=15.0, unit="W")),  # 100 C
    ]
    radio.thermal = DeviceThermal(
        resistance=Quantity(value=5.0, unit="C/W"),
        ambient=Quantity(value=25.0, unit="C"),
        provenance=Provenance(
            witness="w0",
            source="heatsink-enclosure-datasheet.pdf",
            locked_at="2026-07-26",
        ),
    )

    findings = check_thermal_budget(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "violation"
    assert finding.observed_quantity.value == pytest.approx(100.0)
    assert finding.expected_quantity.value == pytest.approx(99.0)
    assert "peak" in finding.observed


def test_thermal_budget_clean_fixture_baseline_undisturbed(clean_contract):
    """Integrating the check must not disturb the clean fixture's findings budget."""
    _assert_clean_baseline(run_record_checks(clean_contract))


def test_thermal_budget_passes_at_exact_limit(clean_contract):
    """Estimate landing exactly on the throttle limit passes: `expected` says <=."""
    radio = clean_contract.device("dev.radio.rfd900")
    clean_contract.device_model(radio.model).thermal_limit = _orin_throttle_limit()
    # 14.8 W × 5 C/W + 25 C = 99 C (exact)
    radio.power.draw = Quantity(value=14.8, unit="W")
    radio.thermal = DeviceThermal(
        resistance=Quantity(value=5.0, unit="C/W"),
        ambient=Quantity(value=25.0, unit="C"),
        provenance=Provenance(
            witness="w0",
            source="heatsink-enclosure-datasheet.pdf",
            locked_at="2026-07-26",
        ),
    )

    assert check_thermal_budget(clean_contract) == []


def _antenna(gain_dbi: float, source: str) -> AntennaGain:
    return AntennaGain(
        gain=Quantity(value=gain_dbi, unit="dBi"),
        provenance=Provenance(
            witness="w0",
            source=source,
            locked_at="2026-07-26",
        ),
    )


def _plant_radio_link(
    contract,
    *,
    tx_power_dbm: float = 20.0,
    rx_sensitivity_dbm: float = -104.0,
    air_rate_kbit_s: float = 125.0,
    range_m: float = 10_000.0,
    fade_margin_db: float = 25.0,
    installation_loss_db: float = 2.0,
    frequency_hz: float | None = 915e6,
    tx_gain_dbi: float | None = 2.0,
    rx_gain_dbi: float | None = 2.0,
):
    """Install RFD900x-shaped link-budget operands on the clean-fixture radio."""
    radio_dev = contract.device("dev.radio.rfd900")
    model = contract.device_model(radio_dev.model)
    model.radio = Radio(
        tx_power=Quantity(value=tx_power_dbm, unit="dBm"),
        rx_sensitivity=Quantity(value=rx_sensitivity_dbm, unit="dBm"),
        air_rate=Quantity(value=air_rate_kbit_s, unit="kbit/s"),
    )
    model.provenance = Provenance(
        witness="w0",
        source="RFD900x-datasheet-V1.2.pdf",
        locked_at="2026-07-26",
    )
    radio_dev.link_budget = LinkBudget(
        required_range=Quantity(value=range_m, unit="m"),
        fade_margin_required=Quantity(value=fade_margin_db, unit="dB"),
        installation_loss=Quantity(value=installation_loss_db, unit="dB"),
        carrier_frequency=(
            None if frequency_hz is None else Quantity(value=frequency_hz, unit="Hz")
        ),
        tx_antenna=(
            None if tx_gain_dbi is None else _antenna(tx_gain_dbi, "airframe-antenna-datasheet.pdf")
        ),
        rx_antenna=(
            None if rx_gain_dbi is None else _antenna(rx_gain_dbi, "gcs-antenna-datasheet.pdf")
        ),
    )
    return radio_dev


def test_link_budget_insufficient_margin_names_shortfall(clean_contract):
    """Planted failure: fade margin below requirement fires with typed dB magnitudes."""
    assert (
        Path(check_link_budget.__code__.co_filename).resolve()
        == (Path(__file__).parents[1] / "src" / "lockwire" / "checks.py").resolve()
    )  # Verifies this test process imports the current worktree.

    radio = _plant_radio_link(clean_contract)
    radio.link_budget.fade_margin_required_enforced_by = "driver"
    # Pt=20, Gt=Gr=2, L_install=2, Sr=-104 dBm @ 125 kbit/s, 10 km @ 915 MHz.
    fspl = free_space_path_loss_db(10_000.0, 915e6)
    margin = 20.0 + 2.0 + 2.0 - fspl - 2.0 - (-104.0)
    shortfall = 25.0 - margin
    assert margin < 25.0  # precondition: this plant must be a real shortfall

    findings = check_link_budget(clean_contract)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == "violation"
    assert finding.quantity == "devices/dev.radio.rfd900/link_budget"
    assert finding.observed_quantity is not None
    assert finding.expected_quantity is not None
    assert finding.observed_quantity.unit == "dB"
    assert finding.expected_quantity.unit == "dB"
    assert finding.observed_quantity.value == pytest.approx(margin)
    assert finding.expected_quantity.value == pytest.approx(25.0)
    assert finding.delta == f"-{shortfall:.2f} dB"
    assert "installation loss" in finding.observed
    assert "RFD900x-datasheet-V1.2.pdf" in (finding.source or "")
    assert "airframe-antenna-datasheet.pdf" in (finding.source or "")
    assert "gcs-antenna-datasheet.pdf" in (finding.source or "")
    assert "driver (fade_margin_required)" in finding.expected


def test_link_budget_adequate_margin_is_silent(clean_contract):
    _plant_radio_link(
        clean_contract,
        tx_power_dbm=30.0,
        range_m=100.0,
        fade_margin_db=20.0,
        installation_loss_db=2.0,
    )
    fspl = free_space_path_loss_db(100.0, 915e6)
    margin = 30.0 + 2.0 + 2.0 - fspl - 2.0 - (-104.0)
    assert margin >= 20.0  # precondition: plant must clear the requirement

    assert check_link_budget(clean_contract) == []


def test_link_budget_undeclared_is_silent(clean_contract):
    assert all(device.link_budget is None for device in clean_contract.devices)
    assert all(model.radio is None for model in clean_contract.device_models)
    assert check_link_budget(clean_contract) == []


def test_link_budget_clean_fixture_baseline_unchanged(clean_contract):
    _assert_clean_baseline(run_record_checks(clean_contract))


def test_link_budget_missing_antenna_is_not_scored(clean_contract):
    _plant_radio_link(clean_contract, tx_gain_dbi=None, rx_gain_dbi=2.0)

    findings = check_link_budget(clean_contract)
    assert len(findings) == 1
    assert findings[0].severity == "not_scored"
    assert "tx_antenna" in findings[0].observed
    assert _violations(findings) == []


def test_link_budget_missing_frequency_is_not_scored(clean_contract):
    _plant_radio_link(clean_contract, frequency_hz=None)

    findings = check_link_budget(clean_contract)
    assert len(findings) == 1
    assert findings[0].severity == "not_scored"
    assert "carrier_frequency" in findings[0].observed
    assert _violations(findings) == []


def test_link_budget_missing_radio_datasheet_is_not_scored(clean_contract):
    radio_dev = clean_contract.device("dev.radio.rfd900")
    radio_dev.link_budget = LinkBudget(
        required_range=Quantity(value=1000.0, unit="m"),
        fade_margin_required=Quantity(value=20.0, unit="dB"),
        installation_loss=Quantity(value=2.0, unit="dB"),
        carrier_frequency=Quantity(value=915e6, unit="Hz"),
        tx_antenna=_antenna(2.0, "airframe-antenna-datasheet.pdf"),
        rx_antenna=_antenna(2.0, "gcs-antenna-datasheet.pdf"),
    )

    findings = check_link_budget(clean_contract)
    assert len(findings) == 1
    assert findings[0].severity == "not_scored"
    assert "radio datasheet" in findings[0].observed
    assert _violations(findings) == []


def test_link_budget_installation_loss_reduces_margin_by_declared_db(clean_contract):
    """A declared 3 dB installation loss reduces reported margin by exactly 3 dB."""
    _plant_radio_link(clean_contract, installation_loss_db=0.0)
    zero_loss = check_link_budget(clean_contract)
    assert len(zero_loss) == 1
    assert zero_loss[0].observed_quantity is not None
    margin_zero = zero_loss[0].observed_quantity.value

    _plant_radio_link(clean_contract, installation_loss_db=3.0)
    with_loss = check_link_budget(clean_contract)
    assert len(with_loss) == 1
    assert with_loss[0].observed_quantity is not None
    margin_three = with_loss[0].observed_quantity.value

    assert margin_zero - margin_three == pytest.approx(3.0)


def test_link_budget_omitted_installation_loss_rejects_unqualified_margin():
    """Omitting installation_loss fails validation — no unqualified margin path."""
    payload = {
        "required_range": Quantity(value=1000.0, unit="m"),
        "fade_margin_required": Quantity(value=20.0, unit="dB"),
        "carrier_frequency": Quantity(value=915e6, unit="Hz"),
        "tx_antenna": _antenna(2.0, "airframe-antenna-datasheet.pdf"),
        "rx_antenna": _antenna(2.0, "gcs-antenna-datasheet.pdf"),
    }
    with pytest.raises(ValidationError, match="installation_loss"):
        LinkBudget.model_validate(payload)


def test_link_budget_quantity_aliases_reject_wrong_dimension():
    """RF Quantity aliases bind power_level / gain / data_rate / rate dimensions."""
    with pytest.raises(ValidationError, match="RF power-level quantity"):
        Radio(
            tx_power=Quantity(value=20.0, unit="W"),
            rx_sensitivity=Quantity(value=-104.0, unit="dBm"),
            air_rate=Quantity(value=125.0, unit="kbit/s"),
        )
    with pytest.raises(ValidationError, match="RF gain quantity"):
        AntennaGain(
            gain=Quantity(value=2.0, unit="dBm"),
            provenance=Provenance(
                witness="w0",
                source="antenna.pdf",
                locked_at="2026-07-26",
            ),
        )
    with pytest.raises(ValidationError, match="data-rate quantity"):
        Radio(
            tx_power=Quantity(value=20.0, unit="dBm"),
            rx_sensitivity=Quantity(value=-104.0, unit="dBm"),
            air_rate=Quantity(value=125.0, unit="Hz"),
        )
    with pytest.raises(ValidationError, match="carrier-frequency quantity"):
        LinkBudget(
            required_range=Quantity(value=100.0, unit="m"),
            fade_margin_required=Quantity(value=20.0, unit="dB"),
            installation_loss=Quantity(value=2.0, unit="dB"),
            carrier_frequency=Quantity(value=915.0, unit="dBm"),
        )


def test_link_budget_field_validators_reject_nonpositive_operands():
    """Range/frequency/air_rate must be positive; margins and loss must be >= 0."""
    with pytest.raises(ValidationError, match="required_range must be positive"):
        LinkBudget(
            required_range=Quantity(value=0.0, unit="m"),
            fade_margin_required=Quantity(value=20.0, unit="dB"),
            installation_loss=Quantity(value=2.0, unit="dB"),
        )
    with pytest.raises(ValidationError, match="fade_margin_required must be >= 0"):
        LinkBudget(
            required_range=Quantity(value=100.0, unit="m"),
            fade_margin_required=Quantity(value=-1.0, unit="dB"),
            installation_loss=Quantity(value=2.0, unit="dB"),
        )
    with pytest.raises(ValidationError, match="installation_loss must be >= 0"):
        LinkBudget(
            required_range=Quantity(value=100.0, unit="m"),
            fade_margin_required=Quantity(value=20.0, unit="dB"),
            installation_loss=Quantity(value=-0.5, unit="dB"),
        )
    with pytest.raises(ValidationError, match="carrier_frequency must be positive"):
        LinkBudget(
            required_range=Quantity(value=100.0, unit="m"),
            fade_margin_required=Quantity(value=20.0, unit="dB"),
            installation_loss=Quantity(value=2.0, unit="dB"),
            carrier_frequency=Quantity(value=0.0, unit="Hz"),
        )
    with pytest.raises(ValidationError, match="air_rate must be positive"):
        Radio(
            tx_power=Quantity(value=20.0, unit="dBm"),
            rx_sensitivity=Quantity(value=-104.0, unit="dBm"),
            air_rate=Quantity(value=0.0, unit="kbit/s"),
        )


# ---------------------------------------------------------------- presence floor


def _plain_render(findings) -> tuple[int, str]:
    console = Console(record=True, width=200, color_system=None)
    result = render(findings, console)
    return result, console.export_text()


# Clean fixture scored set. Justification line-by-line:
# Each key is recorded only when a check compared two independent populated
# operands. For budget and ampacity rollups that means the summed witness
# MAGNITUDE is > 0 — not merely a non-empty contributor list, which is what
# cycle 3 claimed and what a list of zero-draw devices satisfies while summing
# to nothing. Every earlier version of this comment overstated its guard, and
# that is how three cycles of this defect shipped. Keep it true or delete it.
#   devices/dev.imu       — torque (joint effort vs actuator×gear) AND
#                           envelopes vs hard_limits (accel_z)
#   devices/dev.barometer is no longer scored here: its under-sampled pressure
#                           envelope was removed; the strict hard limit remains.
#   rails/rail.5v         — rail voltage vs upstream rail.22v
#   rails/rail.22v        — rail voltage vs battery voltage
#   budgets/bud.power.rail5v — limit vs rolled-up device draw (imu+radio on rail.5v)
#   budgets/bud.mass.devices — limit vs summed device masses (imu+radio physical)
#   budgets/bud.endurance — required hours vs capacity/draw (draw > 0)
#   buses/bus.usb0        — bitrate ceiling vs imu traffic (rate×payload)
# NOT scored: links (no second source; URDF unresolvable),
#   devices/dev.gnss (rate envelope only, no hard_limit / power / torque),
#   devices/dev.radio.rfd900 (mass/power are budget witnesses, not a device-side
#     D3 comparison; no envelopes, no torque, no bandwidth contributor driver),
#   devices/dev.esc.busless (owner+model only),
#   buses/bus.serial0 (bitrate set but no rate×payload contributor).
# one key per comparison — dev.imu's torque and its two envelope-vs-hard-limit
# comparisons (nominal-op and bench-idle accel_z) no longer collapse onto a shared
# "devices/dev.imu" key.
_CLEAN_SCORED_KEYS = frozenset(
    {
        "devices/dev.imu/drives_joint",
        "devices/dev.imu/envelopes/nominal-op/accel_z",
        "devices/dev.imu/envelopes/bench-idle/accel_z",
        "topology/rails/rail.5v/voltage",
        "topology/rails/rail.22v/voltage",
        "budgets/bud.power.rail5v",
        "budgets/bud.endurance",
        "buses/bus.usb0",
        "model/joints/imu_mount/limits/effort",  # gravity reach: the vertical mount joint holds
    }
)


def test_empty_model_does_not_claim_records_agree():
    """Empty scoring surface must disclose, never claim agreement.

    Presence floor (LAW 1): ``scored == 0`` is the denominator assertion —
    mutation-bite 1 deletes it and this test goes red (or the production floor
    that populates it). Without the floor, an empty stub prints "records agree".
    """
    contract = load_contract(Path(__file__).parent / "fixtures" / "contract_empty.yaml")
    findings = run_record_checks(contract)

    # THE floor — delete this line and the empty-contract test is decoration again.
    assert findings.scored == 0
    assert count_scored_comparisons(contract) == 0

    disclosures = [
        f for f in findings if f.severity == "not_scored" and f.quantity == EMPTY_SCORE_QUANTITY
    ]
    assert len(disclosures) == 1
    assert disclosures[0].observed == EMPTY_SCORE_OBSERVED

    exit_code, text = _plain_render(findings)
    assert exit_code == 3
    assert "records agree" not in text
    assert "nothing compared" in text
    assert "nothing was scored: no check had both of its numbers declared yet" in " ".join(text.split())


def test_owner_model_only_device_is_nothing_scored():
    """Case A: owner+model alone is a declaration, not a comparison .

    ``check_device_owners`` and model FK resolution run, but neither compares two
    independent populated operands. Counting ``len(devices)`` would claim
    ``records agree (1 scored)`` — the defect this test closes.
    """
    contract = load_contract(Path(__file__).parent / "fixtures" / "contract_owner_only.yaml")
    findings = run_record_checks(contract)

    assert findings.scored == 0
    assert count_scored_comparisons(contract) == 0
    assert findings.scored_keys == frozenset()
    assert any(f.severity == "not_scored" and f.quantity == EMPTY_SCORE_QUANTITY for f in findings)

    exit_code, text = _plain_render(findings)
    assert exit_code == 3
    assert "nothing compared" in text
    assert "records agree" not in text
    assert "(1 scored)" not in text


def test_clean_scored_denominator_is_comparisons_not_declarations(clean_contract):
    """Case B: denominator tracks only declarations a check actually compared.

    Pins the exact key set (see ``_CLEAN_SCORED_KEYS``). Returning a constant
    from ``count_scored_comparisons`` or counting ``len(devices)+…`` goes red.
    """
    findings = run_record_checks(clean_contract)
    _assert_clean_baseline(findings)

    assert findings.scored_keys == _CLEAN_SCORED_KEYS
    # The under-sampled barometer pressure band, dropping its
    # envelope-vs-hard-limit comparison was removed, then restored.
    assert findings.scored == len(_CLEAN_SCORED_KEYS) == 9
    assert count_scored_comparisons(clean_contract) == 9

    # Declarations that must NOT inflate the count (the constructed case
    # living inside the clean fixture).
    for absent in (
        "devices/dev.gnss",
        "devices/dev.radio.rfd900",
        "devices/dev.esc.busless",
        "buses/bus.serial0",
        "links/base_link",
        "links/imu_link",
    ):
        assert absent not in findings.scored_keys

    exit_code, text = _plain_render(findings)
    assert exit_code == 0
    assert "records agree (9 scored)" in text
    assert "nothing scored" not in text


def test_stripping_scoring_operands_drops_denominator(clean_contract):
    """Mutation-bite 2: strip operands from a scoring declaration → count drops.

    If the denominator still counted declarations, clearing the IMU payload operand
    would leave ``buses/bus.usb0`` in the count. It must leave.
    """
    before = run_record_checks(clean_contract)
    assert before.scored == 9
    assert "buses/bus.usb0" in (before.scored_keys or frozenset())

    imu = clean_contract.device("dev.imu")
    assert imu is not None and imu.driver is not None
    imu.driver.payload_bytes = None

    after = run_record_checks(clean_contract)
    assert after.scored == 8
    assert "buses/bus.usb0" not in (after.scored_keys or frozenset())
    assert count_scored_comparisons(clean_contract) == 8


def test_emptying_clean_contract_in_memory_fires_empty_score_disclosure(clean_contract):
    """Floor tracks scored comparisons, not a hardcoded empty-fixture path."""
    populated = run_record_checks(clean_contract)
    assert populated.scored is not None and populated.scored > 0

    # Empty every surface that can feed a D3 comparison.
    clean_contract.model.joints = []  # before links: a joint with a ghost link is refused
    clean_contract.model.links = []
    for device in clean_contract.devices:
        for envelope in device.envelopes:
            envelope.fitted_bands = {}
    clean_contract.fitted_band_allocations = []
    clean_contract.devices = []
    clean_contract.budgets = []
    clean_contract.edges = []
    if clean_contract.topology is not None:
        clean_contract.topology.rails = []
        clean_contract.topology.buses = []
        clean_contract.topology.wires = []

    findings = run_record_checks(clean_contract)
    assert findings.scored == 0
    assert any(
        f.severity == "not_scored"
        and f.quantity == EMPTY_SCORE_QUANTITY
        and f.observed == EMPTY_SCORE_OBSERVED
        for f in findings
    )
    exit_code, text = _plain_render(findings)
    assert exit_code == 3
    assert "records agree" not in text


def test_clean_go_line_states_scored_denominator(clean_contract):
    """Non-zero denominator appears on the GO line so a thin contract looks thin."""
    findings = run_record_checks(clean_contract)
    _assert_clean_baseline(findings)
    exit_code, text = _plain_render(findings)
    assert exit_code == 0
    assert f"records agree ({findings.scored} scored)" in text
    assert "nothing scored" not in text


# ---------------------------------------------------------------- witness-side gating


def test_rail_power_without_witnesses_is_not_scored(clean_contract):
    """Executed defect: power budget on a rail nothing draws from must not score."""
    for d in clean_contract.devices:
        if d.power is not None:
            d.power.rail = "rail.22v"
    r = run_record_checks(clean_contract)
    assert "budgets/bud.power.rail5v" not in (r.scored_keys or frozenset())


def test_mass_total_without_witnesses_is_not_scored(clean_contract):
    """Mirror: mass_total against an empty contributor set must not score."""
    for d in clean_contract.devices:
        d.physical = None
    if clean_contract.model is not None:
        for link in clean_contract.model.links:
            link.mass = None
    r = run_record_checks(clean_contract)
    assert "budgets/bud.mass.devices" not in (r.scored_keys or frozenset())


def test_no_devices_does_not_score_vacuous_budgets(clean_contract):
    """Executed defect: zero devices scored 4 including two empty-sum budgets.

    Phase 1: with devices cleared, vacuous budgets must leave the denominator.
    Rails still compare voltage vs upstream (real operands). Phase 2 strips the
    remaining scoring surface (rails/buses) and clears budgets so dangling
    ``budget.rail`` refs do not trip reference-integrity — same emptying shape
    as ``test_emptying_clean_contract_in_memory_fires_empty_score_disclosure``.
    """
    for device in clean_contract.devices:
        for envelope in device.envelopes:
            envelope.fitted_bands = {}
    clean_contract.fitted_band_allocations = []
    clean_contract.devices = []
    clean_contract.edges = []
    mid = run_record_checks(clean_contract)
    scored = mid.scored_keys or frozenset()
    assert "budgets/bud.power.rail5v" not in scored
    assert "budgets/bud.mass.devices" not in scored
    assert "budgets/bud.endurance" not in scored

    assert clean_contract.topology is not None
    clean_contract.budgets = []
    clean_contract.topology.rails = []
    clean_contract.topology.buses = []
    clean_contract.topology.wires = []
    clean_contract.model.joints = []  # gravity reach scores the mount joint

    findings = run_record_checks(clean_contract)
    assert findings.scored == 0
    assert any(
        f.severity == "not_scored"
        and f.quantity == EMPTY_SCORE_QUANTITY
        and f.observed == EMPTY_SCORE_OBSERVED
        for f in findings
    )
    exit_code, text = _plain_render(findings)
    assert exit_code == 3
    assert "records agree" not in text
    assert "nothing compared" in text


def test_ampacity_without_witnesses_is_not_scored(clean_contract):
    """Site 6: wire on a rail with zero power witnesses must not score ampacity.

    No shipped fixture declares ``wires:`` — this path is otherwise unreachable.
    """
    for d in clean_contract.devices:
        if d.power is not None:
            d.power.rail = "rail.22v"
    clean_contract.topology.wires.append(
        Wire(
            id="wire.rail.5v.empty",
            awg=16,
            installation="free_air",
            rail="rail.5v",
            owner="avery",
        )
    )
    r = run_record_checks(clean_contract)
    assert "topology/wires/wire.rail.5v.empty/ampacity" not in (r.scored_keys or frozenset())


def test_ampacity_with_witnesses_is_scored(clean_contract):
    """Honest path: ampacity with real rail draw still enters the denominator."""
    clean_contract.topology.wires.append(
        Wire(
            id="wire.rail.5v",
            awg=16,
            installation="free_air",
            rail="rail.5v",
            owner="avery",
        )
    )
    r = run_record_checks(clean_contract)
    assert "topology/wires/wire.rail.5v/ampacity" in (r.scored_keys or frozenset())


# --------------------------------------------------------------- presence floor, part 4
# A non-empty contributor list whose every contribution is ZERO is still nothing.
# Cycle 3 guarded the list; these guard the rolled-up magnitude. Each was shown
# RED on cycle 3's tree (bd6a534) before the fix.


def _zero_every_draw(contract) -> int:
    """Zero every declared draw while leaving devices attached to their rails."""
    zeroed = 0
    for device in contract.devices:
        if device.power is None:
            continue
        if device.power.draw is not None:
            device.power.draw.value = 0.0
            zeroed += 1
        for mode in (device.power.modes or {}).values():
            if getattr(mode, "draw", None) is not None:
                mode.draw.value = 0.0
    return zeroed


def test_zero_draw_witnesses_do_not_score_rail_power(clean_contract):
    """Devices stay on the rail; only the magnitudes go to zero (cycle-4 defect)."""
    assert _zero_every_draw(clean_contract) > 0, "presence floor: nothing was zeroed"

    report = run_record_checks(clean_contract)
    assert "budgets/bud.power.rail5v" not in (report.scored_keys or frozenset())


def test_zero_mass_witnesses_do_not_score_mass_total(clean_contract):
    """A non-empty list of zero-mass witnesses sums to 0.0 kg — not a comparison."""
    weighed = 0
    for device in clean_contract.devices:
        if device.physical is not None and device.physical.mass is not None:
            device.physical.mass.value = 0.0
            weighed += 1
    if clean_contract.model is not None:
        for link in clean_contract.model.links:
            if link.mass is not None:
                link.mass.value = 0.0
                weighed += 1
    assert weighed > 0, "presence floor: nothing was zeroed"

    report = run_record_checks(clean_contract)
    assert "budgets/bud.mass.devices" not in (report.scored_keys or frozenset())


def test_zero_draw_witnesses_do_not_score_ampacity(clean_contract):
    """0 W witnesses give 0 A against a published NEC limit — a vacuous pass.

    The function's own comment forbade exactly this while its guard checked only
    list non-emptiness.
    """
    clean_contract.topology.wires.append(
        Wire(
            id="wire.rail.5v",
            awg=16,
            installation="free_air",
            rail="rail.5v",
            owner="avery",
        )
    )
    assert "topology/wires/wire.rail.5v/ampacity" in (run_record_checks(clean_contract).scored_keys or frozenset()), (
        "honest path must score before the mutation, or this test proves nothing"
    )

    _zero_every_draw(clean_contract)
    report = run_record_checks(clean_contract)
    assert "wires/wire.rail.5v" not in (report.scored_keys or frozenset())


def test_one_zero_draw_device_among_positive_siblings_still_scores(clean_contract):
    """The guard must not overshoot: a real rollup survives one 0 W member.

    Scoring on the SUM rather than on every contributor is deliberate — a device
    that genuinely draws nothing in the scored mode does not erase the rail's
    other loads, and dropping the key there would under-report a real comparison.
    """
    baseline = run_record_checks(clean_contract)
    assert "budgets/bud.power.rail5v" in (baseline.scored_keys or frozenset())

    for device in clean_contract.devices:
        if device.power is not None and device.power.draw is not None:
            device.power.draw.value = 0.0
            break

    report = run_record_checks(clean_contract)
    assert "budgets/bud.power.rail5v" in (report.scored_keys or frozenset())


def test_zero_rate_traffic_does_not_score_bus_bandwidth(clean_contract):
    """Fourth form, found by supe self-checking cycle 4's own fix.

    A device declaring ``nominal_rate_hz = 0`` is a contributor carrying nothing:
    0 bps against the utilisation ceiling passes for no reason. The cycle-3
    review graded this site "soft" rather than a defect; it is the same shape as
    the three defects it found.
    """
    assert "buses/bus.usb0" in (run_record_checks(clean_contract).scored_keys or frozenset()), (
        "honest path must score first, or this test proves nothing"
    )

    zeroed = 0
    for device in clean_contract.devices:
        if device.driver is not None and device.driver.nominal_rate_hz is not None:
            device.driver.nominal_rate_hz = 0.0
            zeroed += 1
    assert zeroed > 0, "presence floor: nothing was zeroed"

    report = run_record_checks(clean_contract)
    assert "buses/bus.usb0" not in (report.scored_keys or frozenset())


def test_zero_dissipation_does_not_score_thermal_budget(clean_contract):
    """Fifth form: 0 W gives Tj = ambient, which passes a throttle limit for free.

    ``_device_worst_draw_w`` returns ``None`` only when a device declares no
    power at all — a declared ``0 W`` returns ``(0.0, "nominal")``, so the
    presence guard was satisfied while nothing was dissipated. Found by
    re-running cycle 4's closing question against the untouched sites.
    """

    def _with_draw(watts: float):
        contract = load_contract(Path(__file__).parent / "fixtures" / "contract_clean.yaml")
        radio = contract.device("dev.radio.rfd900")
        model = contract.device_model(radio.model)
        model.thermal_limit = _orin_throttle_limit()
        radio.power.draw = Quantity(value=watts, unit="W")
        radio.thermal = DeviceThermal(
            resistance=Quantity(value=5.0, unit="C/W"),
            ambient=Quantity(value=25.0, unit="C"),
            provenance=Provenance(
                witness="w0",
                source="heatsink-enclosure-datasheet.pdf",
                locked_at="2026-07-26",
            ),
        )
        return contract

    # Honest path first, or this test proves nothing.
    assert "devices/dev.radio.rfd900" in (
        run_record_checks(_with_draw(15.0)).scored_keys or frozenset()
    )

    report = run_record_checks(_with_draw(0.0))
    assert "devices/dev.radio.rfd900" not in (report.scored_keys or frozenset())


# ---------------------------------------------------------------- charged rails


def _charge_rail(contract, *, volts: float, charged_by: str | None):
    """Put a rail ABOVE its battery — the aircraft charging-bus shape."""
    rail = next(r for r in contract.topology.rails if r.id == "rail.22v")
    rail.voltage = Quantity(value=volts, unit="V")
    rail.charged_by = charged_by
    return rail


def _add_alternator(contract, *, rating: Band | None):
    """A charging device, optionally carrying a published rated output."""
    model = contract.device_models[0].model_copy(deep=True)
    model.id = "mdl.alternator"
    if rating is not None:
        model.hard_limits = {"regulated_voltage": rating}
    else:
        model.hard_limits = {}
    contract.device_models.append(model)

    device = contract.devices[0].model_copy(deep=True)
    device.id = "alternator"
    device.model = "mdl.alternator"
    contract.devices.append(device)
    return device


def test_rail_above_battery_without_charged_by_still_violates(clean_contract):
    """The catch survives. A bus above its pack with nothing declared to hold it
    there is still an unmodeled step-up, and still a violation."""
    _charge_rail(clean_contract, volts=28.0, charged_by=None)

    findings = check_rail_topology(clean_contract)

    voltage = [f for f in findings if f.quantity == "topology/rails/rail.22v/voltage"]
    assert len(voltage) == 1, f"expected the step-up catch to fire, got {findings}"
    assert voltage[0].severity == "violation"
    # Standing question: fails if the charged-rail path ever swallows the general case.


def test_charged_rail_scored_against_its_rating_is_silent(clean_contract):
    """The Cessna case: 28 V bus over a 24 V pack, held there by an alternator whose
    published rated output is 28 V. Two independently authored records that agree."""
    _add_alternator(clean_contract, rating=Band(lo=28.0, hi=28.0, unit="V"))
    _charge_rail(clean_contract, volts=28.0, charged_by="alternator")

    findings = check_rail_topology(clean_contract)

    assert [f for f in findings if f.quantity == "topology/rails/rail.22v/voltage"] == []


def test_charged_rail_outside_its_rating_violates(clean_contract):
    """A charging source is not an escape hatch: the rail is still bounded, just by
    the alternator's rating instead of by the battery."""
    _add_alternator(clean_contract, rating=Band(lo=28.0, hi=28.0, unit="V"))
    _charge_rail(clean_contract, volts=48.0, charged_by="alternator")

    findings = check_rail_topology(clean_contract)

    voltage = [f for f in findings if f.quantity == "topology/rails/rail.22v/voltage"]
    assert len(voltage) == 1, f"expected a violation against the rating, got {findings}"
    assert voltage[0].severity == "violation"
    assert "alternator" in voltage[0].expected


def test_charged_rail_without_a_rating_is_not_scored(clean_contract):
    """The gate has a correct answer for a rating it does not have, and
    reaches it instead of refusing. Not a pass — a disclosed gap."""
    _add_alternator(clean_contract, rating=None)
    _charge_rail(clean_contract, volts=28.0, charged_by="alternator")

    findings = check_rail_topology(clean_contract)

    voltage = [f for f in findings if f.quantity == "topology/rails/rail.22v/voltage"]
    assert len(voltage) == 1, f"expected a disclosure, got {findings}"
    assert voltage[0].severity == "not_scored"


def test_charged_rail_without_a_rating_is_not_counted_as_scored(clean_contract):
    """LAW 1: the presence floor must not inflate. An unrated charging source
    means that rail was NOT compared, and must not be counted as though it were."""
    _add_alternator(clean_contract, rating=None)
    _charge_rail(clean_contract, volts=28.0, charged_by="alternator")
    unrated = count_scored_comparisons(clean_contract)

    clean_contract.device_models[-1].hard_limits = {
        "regulated_voltage": Band(lo=28.0, hi=28.0, unit="V")
    }
    rated = count_scored_comparisons(clean_contract)

    assert rated == unrated + 1, f"rated={rated} unrated={unrated}"


def test_dangling_charged_by_is_a_reference_violation(clean_contract):
    """A charged_by pointing at nothing is a dangling ref like every other."""
    _charge_rail(clean_contract, volts=28.0, charged_by="no-such-device")

    findings = check_reference_integrity(clean_contract)

    dangling = [f for f in findings if f.quantity == "topology/rails/rail.22v/charged_by"]
    assert len(dangling) == 1, f"expected a dangling-ref violation, got {findings}"
    assert dangling[0].severity == "violation"


# ---------------------------------------------------------------- CG coverage signal


def _cg_line(contract) -> str:
    """The rendered CG block, as a demo audience would read it."""
    console = Console(width=200, no_color=True, force_terminal=False)
    with console.capture() as captured:
        render(RecordReport([], information=compute_system_cg(contract)), console=console)
    return captured.get()


def test_cg_prints_coverage_against_the_declared_total(clean_contract):
    """The completeness metric used to divide the model by itself: every CG whose
    contributors were all positioned read as whole, however little of the machine
    it actually held. Coverage is now stated against the budget's declared total."""
    out = _cg_line(clean_contract)

    assert "coverage:" in out, out
    assert "kg declared" in out, out


def test_cg_coverage_is_printed_even_when_every_contributor_is_positioned(clean_contract):
    """The complete branch is exactly the one that used to say nothing — a CG
    computed from 3% of an aeroplane printed bare, with no qualifier, and GO."""
    reports = compute_system_cg(clean_contract)
    assert reports, "fixture must carry a mass budget for this to mean anything"
    assert all(r.complete for r in reports), "fixture is expected fully positioned here"

    assert "coverage:" in _cg_line(clean_contract)
    # Standing question: fails if the complete path ever drops its coverage line again.


def test_cg_coverage_shrinks_when_the_declared_total_grows(clean_contract):
    """Coverage must track the DECLARED denominator, not the model's own sum."""
    budget = next(b for b in clean_contract.budgets if b.kind == "mass_total")
    budget.limit = Quantity(value=budget.limit.value * 10, unit=budget.limit.unit)

    report = compute_system_cg(clean_contract)[0]

    assert report.budget_limit_kg is not None
    share = report.positioned_mass_kg / report.budget_limit_kg
    assert share < 0.5, f"expected a small share against a 10x limit, got {share:.3f}"
    assert f"{share:.1%}" in _cg_line(clean_contract)


# ------------------------------------------------------- what adds up (scored records)


def test_check_budgets_rail_power_pass_yields_scored_record_with_headroom_margin(clean_contract):
    """A budget that passes must leave a record: capacity - draw and the percentage,
    not silence. Mutation bite: deleting the ``scores.passed`` call on the rail_power
    pass branch makes this test fail without touching a single Finding."""
    report = run_record_checks(clean_contract)
    record = next(r for r in report.scored_records if r.quantity == "budgets/bud.power.rail5v")
    assert record.observed == "2.40 W"
    assert record.expected == "<= 5.00 W"
    assert record.margin == "2.60 W headroom (52%)"


def test_check_voltage_compatibility_pass_yields_scored_record(clean_contract):
    """The compatible-rail branch (previously silent) must now leave a record."""
    device = clean_contract.device("dev.imu")
    model = clean_contract.device_model(device.model)
    model.input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.75, unit="V"),
        max=Quantity(value=5.5, unit="V"),
    )

    report = run_record_checks(clean_contract)
    records = [r for r in report.scored_records if r.quantity == "devices/dev.imu/power/rail"]
    # Exactly one record per comparison: a duplicate would inflate the presence floor's
    # pass side without touching ``scored`` (review bite, 2026-09-06).
    assert len(records) == 1
    record = records[0]
    assert record.observed == "5.00 V"
    assert record.expected == "[4.75 V, 5.50 V]"
    assert "inside the 4.75 V-5.50 V window" in record.margin


@pytest.mark.parametrize(
    "contract_path",
    [
        pytest.param(path, id=path.name)
        for path in sorted((Path(__file__).parent / "fixtures").glob("*.yaml"))
    ]
    + [
        pytest.param(path, id=f"x500/{path.name}")
        for path in sorted((Path(__file__).parent / "fixtures" / "x500").glob("*.yaml"))
    ],
)
def test_scored_records_plus_findings_equals_scored_for_every_fixture(contract_path):
    """len(scored_records) + violations + warnings == scored (presence floor),
    for every checked-in fixture that scores anything - one scored key per
    comparison, every pass leaves a record, no documented gaps."""
    report = run_record_checks(load_contract(contract_path))
    if not report.scored:
        return
    violations = sum(f.severity == "violation" for f in report)
    warnings = sum(f.severity == "warning" for f in report)
    accounted = len(report.scored_records) + violations + warnings
    assert report.scored == accounted, (
        f"{contract_path.name}: scored={report.scored} accounted={accounted}"
    )


# --------------------------------------------------------------------------- scene placement


def _part(lw_id: str, translation: tuple[float, float, float]) -> ScenePart:
    return ScenePart(
        node=lw_id,
        extras_id=lw_id,
        name_chain=(lw_id,),
        positions=(),
        normals=None,
        indices=(),
        color=(0.8, 0.8, 0.8, 1.0),
        translation=translation,
    )


def _scene(*parts: ScenePart) -> Scene:
    return Scene(
        parts=tuple(parts),
        up="z",
        nodes_with_ids={p.extras_id: p.node for p in parts if p.extras_id},
        source="synthetic.glb",
        bounds=((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
        triangles=0,
        vertices=0,
    )


def test_check_scene_placement_agrees_within_tolerance(clean_contract):
    """dev.imu declares mount_xyz (0.1, -0.04, 0.02) m in base_link, the root frame."""
    scene = _scene(_part("dev.imu", (0.1, -0.04, 0.02)))
    scores = _ScoreBook()
    findings = check_scene_placement(clean_contract, scene, scores=scores)
    assert not any(f.quantity == "devices/dev.imu/placement" for f in findings)
    passed = [r for r in scores.records if r.quantity == "devices/dev.imu/placement"]
    assert len(passed) == 1


def test_check_scene_placement_warns_past_tolerance(clean_contract):
    """6 mm off in z is past the 5 mm tolerance -> a warning, not a violation."""
    scene = _scene(_part("dev.imu", (0.1, -0.04, 0.026)))
    findings = check_scene_placement(clean_contract, scene)
    warning = next(f for f in findings if f.quantity == "devices/dev.imu/placement")
    assert warning.severity == "warning"
    assert "6.0 mm" in (warning.delta or "")


def test_check_scene_placement_bite_tolerance_change_flips_result(clean_contract, monkeypatch):
    """Bite: raising the tolerance to 1 m must turn the 6 mm warning into nothing."""
    scene = _scene(_part("dev.imu", (0.1, -0.04, 0.026)))
    monkeypatch.setattr("lockwire.checks.PLACEMENT_TOLERANCE_M", 1.0)
    findings = check_scene_placement(clean_contract, scene)
    assert not any(f.quantity == "devices/dev.imu/placement" for f in findings)


def test_check_scene_placement_not_scored_without_mount_xyz(clean_contract):
    clean_contract.device("dev.imu").physical.mount_xyz = None
    scene = _scene(_part("dev.imu", (0.1, -0.04, 0.02)))
    findings = check_scene_placement(clean_contract, scene)
    finding = next(f for f in findings if f.quantity == "devices/dev.imu/placement")
    assert finding.severity == "not_scored"
    assert finding.observed == "drawn where the model put it"


def test_check_scene_placement_missing_part_is_not_scored(clean_contract):
    scene = _scene()  # neither dev.imu nor dev.radio.rfd900 has a part
    findings = check_scene_placement(clean_contract, scene)
    finding = next(f for f in findings if f.quantity == "devices/dev.imu/placement")
    assert finding.severity == "not_scored"
    assert finding.observed == "not in the model"


def test_check_scene_placement_flags_scene_only_id(clean_contract):
    scene = _scene(
        _part("dev.imu", (0.1, -0.04, 0.02)),
        _part("dev.radio.rfd900", (-0.2, 0.08, 0.05)),
        _part("dev.foreign.gizmo", (0.0, 0.0, 0.0)),
    )
    findings = check_scene_placement(clean_contract, scene)
    unclaimed = [f for f in findings if f.quantity == "scene/dev.foreign.gizmo/unclaimed"]
    assert len(unclaimed) == 1
    assert unclaimed[0].severity == "not_scored"
    assert unclaimed[0].observed == "the model has a part the lockfile doesn't name"


def test_check_scene_placement_scores_records_pair_up(clean_contract):
    """Same presence-floor identity as every other check, scoped to this check's own book."""
    scene = _scene(
        _part("dev.imu", (0.1, -0.04, 0.02)),
        _part("dev.radio.rfd900", (-0.2, 0.08, 0.05)),
    )
    scores = _ScoreBook()
    findings = check_scene_placement(clean_contract, scene, scores=scores)
    violations = sum(f.severity == "violation" for f in findings)
    warnings = sum(f.severity == "warning" for f in findings)
    accounted = len(scores.records) + violations + warnings
    assert len(scores) == accounted


def test_checks_quotes_why_on_crossed_bound():
    """`lockwire check`/`preflight`'s refusal quotes the declared `why`
    back verbatim, not just `describe`'s reference sheet."""
    contract = load_contract(Path(__file__).parent / "fixtures" / "contract_clean.yaml")
    device = contract.device("dev.imu")
    model = contract.device_model(device.model)
    model.hard_limits["accel_z"] = Band(
        lo=-1.0, hi=1.0, unit="m/s^2", why="the die desolders past this"
    )

    hits = [
        f
        for f in check_envelopes_vs_hard_limits(contract)
        if f.severity == "violation" and f.quantity.endswith("/accel_z")
    ]
    assert hits
    assert "(why: the die desolders past this)" in hits[0].expected


def test_check_mechanisms_is_wired_into_run_record_checks_and_is_silent_on_a_tree() -> None:
    """The registry runs it, and an ordinary robot (no closed loop) pays nothing for it.

    The four-bar verdicts themselves are proved in ``tests/test_mechanism.py`` against
    literal Grashof sums; this is the wiring and the false-positive budget.
    """
    from lockwire.checks import check_mechanisms

    clean = load_contract(Path("tests/fixtures/contract_clean.yaml"))
    assert check_mechanisms(clean) == []
    assert [f for f in run_record_checks(clean) if f.quantity.startswith("model/mechanisms/")] == []

    locking = load_contract(Path("tests/fixtures/fourbar_locking/lockwire.yaml"))
    direct = check_mechanisms(locking)
    registered = [
        f for f in run_record_checks(locking) if f.quantity.startswith("model/mechanisms/")
    ]
    assert len(direct) == 1 and direct[0].severity == "violation"
    assert registered == direct


# ------------------------------------------- max_rate at check time


def test_checks_max_rate_scored_or_documented_as_na(clean_contract):
    """`Band.max_rate` is a rate of change; `check` compares one contract
    against itself and never sees two timed samples, so it cannot compute one.

    That is a decision, not an omission, and it is said out loud: every declared
    `max_rate` reaching a contract check comes back `not_scored`, naming the
    missing operand and where the bound *is* scored (`lockwire plan`, which
    compares consecutive published values). A silent pass here is how a rate
    limit stops biting. It is also not counted as a comparison — nothing was
    compared, so the scored denominator must not move."""
    model = clean_contract.device_models[0]
    channel = next(iter(model.hard_limits), None) or "accel_z"
    limit = model.hard_limits.get(channel) or Band(lo=-50.0, hi=50.0, unit="m/s^2")
    before = count_scored_comparisons(clean_contract)

    model.hard_limits[channel] = limit.model_copy(update={"max_rate": 1.5})
    devices = [d for d in clean_contract.devices if d.model == model.id]
    assert devices, "fixture must have a device on this model for the check to reach it"

    findings = run_record_checks(clean_contract)
    for device in devices:
        finding = next(
            f
            for f in findings
            if f.quantity == f"devices/{device.id}/hard_limits/{channel}/max_rate"
        )
        assert finding.severity == "not_scored"
        assert "1.5" in finding.observed
        assert "lockwire plan" in finding.action
    assert count_scored_comparisons(clean_contract) == before


# ---------------------------------------------------------------- compared-from


def _copied_catalog_mass_contract(*, mass_g: float, compared_from: str) -> Contract:
    return Contract(
        robot=RobotInfo(name="copied-catalog-mass"),
        devices=[
            DeviceInstance(
                id="dev.flight-controller",
                model="mdl.flight-controller",
                owner="test",
                physical={"mass": {"value": mass_g, "unit": "g"}},
                provenance=Provenance(
                    witness="human",
                    source="catalog comparison witness",
                    locked_at="2026-09-27",
                    compared_from=compared_from,
                ),
            )
        ],
    )


def test_compared_from_refuses_unknown_and_family_references_without_a_mass_guess():
    for ref in ("catalog.part.unknown", "fam.flight-controller.autopilot"):
        findings = check_compared_from(_copied_catalog_mass_contract(mass_g=50, compared_from=ref))
        assert len(findings) == 1
        finding = findings[0]
        assert finding.severity == "warning"
        assert ref in finding.observed
        assert "catalog part id" in finding.expected
        assert "family references are not resolved" in finding.action


def test_compared_from_match_is_not_a_new_warning():
    findings = check_compared_from(
        _copied_catalog_mass_contract(
            mass_g=59.3, compared_from="x500.flight-controller.pixhawk-6c"
        )
    )
    assert findings == []


def test_torque_constraint_row_uses_the_checks_own_numbers(clean_contract):
    """The constraint's used/limit/status match check_torque_budgets' finding."""
    from lockwire.constraints import constraint_rows

    clean_contract.model.joints[0].limits.effort = 4.0
    joint = clean_contract.model.joints[0].name
    row = next(r for r in constraint_rows(clean_contract, []) if r["id"] == f"joint-torque.{joint}")
    assert (row["used"], row["limit"], row["status"]) == (4.0, 3.0, "bad")  # same 3.00 vs 4.00
    assert (row["used_kind"], row["limit_kind"]) == ("declared", "derived")
    clean_contract.model.joints[0].limits.effort = 1.0
    row = next(r for r in constraint_rows(clean_contract, []) if r["id"] == f"joint-torque.{joint}")
    assert row["status"] == "ok"


def test_zero_mass_action_names_the_declare_command(testbot_urdf):
    contract = Contract(robot=RobotInfo(name="testbot"), model=parse_urdf(testbot_urdf))
    [finding] = check_zero_mass(contract, contract_path=Path("my.yaml"))
    assert (  # bites a warning that names no runnable fix
        "lockwire declare my.yaml model/links/sensor_mount/mass" in finding.action
    )


def _actuator(c):
    return c.device_model(next(d for d in c.devices if d.drives_joint).model).actuator


def test_peak_only_actuator_below_effort_limit_is_flagged(clean_contract):
    """A servo declared with only its stall torque can still never reach the limit."""
    from lockwire.checks import check_torque_budgets

    a = _actuator(clean_contract)
    a.torque_continuous = None
    a.torque_peak = 1.0
    clean_contract.model.joints[0].limits.effort = a.gear_ratio * 1.0 + 4.0
    [f] = check_torque_budgets(clean_contract)
    assert f.severity == "violation"  # bites ignoring torque_peak (GO on a peak-only servo)
    assert "peak (stall) geared torque" in f.observed
    assert "joint effort limit" in f.expected


def test_peak_only_actuator_above_effort_limit_passes(clean_contract):
    from lockwire.checks import check_torque_budgets

    a = _actuator(clean_contract)
    a.torque_continuous = None
    a.torque_peak = 1.0
    clean_contract.model.joints[0].limits.effort = a.gear_ratio * 1.0 - 0.5
    assert check_torque_budgets(clean_contract) == []  # bites flagging when peak covers the limit


def test_continuous_failure_is_not_double_reported_with_peak(clean_contract):
    from lockwire.checks import check_torque_budgets

    a = _actuator(clean_contract)
    a.torque_peak = a.torque_continuous * 1.5
    clean_contract.model.joints[0].limits.effort = a.torque_continuous * a.gear_ratio + 1.0
    [f] = check_torque_budgets(clean_contract)  # bites a second finding for the same joint
    assert "continuous" in f.observed


def _reach_contract(clean_contract, effort):
    from tests.test_statics import arm

    clean_contract.model = arm(shoulder_effort=effort)
    return clean_contract


def test_gravity_reach_fires_below_and_is_silent_above(clean_contract):
    from lockwire.checks import check_gravity_reach

    (f,) = check_gravity_reach(_reach_contract(clean_contract, 20.0))
    assert f.severity == "violation" and f.quantity == "model/joints/shoulder/limits/effort"
    assert float(f.observed.split()[0]) == pytest.approx(24.525, abs=0.01)
    assert "shoulder=0deg" in f.observed
    assert check_gravity_reach(_reach_contract(clean_contract, 30.0)) == []


def _noted(contract, **payloads):
    from lockwire.checks import check_gravity_reach

    for link in contract.model.links:
        if link.name in payloads:
            link.payload = Quantity(value=payloads[link.name], unit="kg")
    scores = _ScoreBook()
    check_gravity_reach(contract, scores=scores)
    scores.payload_notes()
    return scores.notes


_HELD = "Note: No joint's holding torque carries the 2 kg payload on base"


def test_a_payload_on_a_held_body_is_noted_and_one_on_a_moving_link_is_not(clean_contract):
    from tests.test_statics import chain1

    clean_contract.model = chain1()
    assert _noted(clean_contract, base=2.0) == [_HELD + ", so no joint torque changes."]
    clean_contract.model = chain1()
    assert _noted(clean_contract, l=2.0) == []


def test_two_payloads_one_held_and_one_moving_note_only_the_held_one(clean_contract):
    from tests.test_statics import chain1

    clean_contract.model = chain1()
    assert _noted(clean_contract, base=2.0, l=1.0) == [_HELD + ", so no joint torque changes."]


def test_a_held_payload_on_a_legged_robot_is_counted_in_the_standing_loads(tmp_path):
    from lockwire.checks import run_record_checks
    from tests.test_standing import _open_quadruped

    contract, where = _open_quadruped(tmp_path)
    plain = run_record_checks(contract, contract_path=where)
    next(k for k in contract.model.links if k.name == "base").payload = Quantity(value=2.0, unit="kg")
    loaded = run_record_checks(contract, contract_path=where)
    assert plain.notes == []
    assert loaded.notes == [_HELD + "; it is counted in the standing loads."]
    assert loaded.standing["rows"] != plain.standing["rows"]


_FOURBAR = "fixtures/fourbar_world/lockwire.yaml"


@pytest.mark.parametrize(
    "kw",
    [
        {"limits": {"lower": -1.2, "upper": 1.2}},  # 9.143 N*m at the limit
        {"limits": {"lower": 0.2, "upper": 1.5}},  # 9.785 N*m at the limit
    ],
)
def test_gravity_reach_samples_joint_limit_endpoints(clean_contract, kw):
    """Limit endpoints are sampled: 2 kg, CoM 0.5 m up, 9 N*m effort; the grid alone misses both."""
    from lockwire.checks import check_gravity_reach
    from tests.test_statics import chain1

    clean_contract.model = chain1(**kw)
    (f,) = check_gravity_reach(clean_contract)
    assert f.severity == "violation"


def _mutate(i, **kw):
    return lambda m: m.joints.__setitem__(i, m.joints[i].model_copy(update=kw))


@pytest.mark.parametrize(
    ("mutate", "why"),
    [
        (_mutate(0, axis=(0, 0, 0)), "'j'"),  # in domain, zero axis
        (_mutate(0, axis=None), "no axis"),  # in domain, hand-written contract without axis
        (lambda m: m.links.__setitem__(1, m.links[1].model_copy(update={"com": None})), "'l'"),
    ],
)
def test_gravity_reach_not_scored_inside_its_domain(clean_contract, mutate, why):
    """A model it tried to score and could not says why, in one finding."""
    from lockwire.checks import check_gravity_reach
    from tests.test_statics import chain1

    clean_contract.model = chain1()
    mutate(clean_contract.model)
    (f,) = check_gravity_reach(clean_contract)
    assert f.severity == "not_scored" and why in f.observed


@pytest.mark.parametrize(
    "mutate",
    [
        _mutate(0, type="fixed"),  # no rotary joint
        lambda m: m.links.__setitem__(1, m.links[1].model_copy(update={"mass": None})),  # no mass
        lambda m: m.links.append(m.links[0].model_copy(update={"name": "orphan"})),  # two roots
    ],
)
def test_gravity_reach_silent_outside_its_domain(clean_contract, mutate):
    """Trees, prismatic/floating joints and long chains are in the domain; silent only with
    no rotary joint, no link mass or no single root."""
    from lockwire.checks import check_gravity_reach
    from tests.test_statics import chain1

    clean_contract.model = chain1()
    mutate(clean_contract.model)
    assert check_gravity_reach(clean_contract) == []


def test_gravity_reach_scores_trees_and_holds_prismatic_at_zero(clean_contract):
    """The arm starter must score with its gripper (before trees, every starter was silent). A gripper tree scores the shoulder with the fingers (44.15 N*m by hand); a slide
    under a joint is held at zero and named, and the joint still scores (9.81 N*m)."""
    from lockwire.checks import check_gravity_reach
    from lockwire.schema import Joint, Link
    from tests.test_statics import chain1, gripper_arm

    clean_contract.model = gripper_arm()
    clean_contract.model.joints[0].limits.effort = 40.0
    (f,) = check_gravity_reach(clean_contract)
    assert f.quantity == "model/joints/shoulder/limits/effort"
    assert float(f.observed.split()[0]) == pytest.approx(44.145, abs=0.01)
    m = clean_contract.model = chain1(com=(0.5, 0, 0))
    m.links.append(Link(name="mid"))
    m.joints = [m.joints[0].model_copy(update={"parent": "mid"}),
                Joint(name="slide", type="prismatic", parent="base", child="mid", axis=(0, 0, 1))]  # fmt: skip
    (f,) = check_gravity_reach(clean_contract)
    assert "9.81 N*m" in f.observed and "slide held at zero" in f.observed


def test_gravity_reach_holds_a_slide_along_the_lever_at_zero(clean_contract):
    """A 2 kg link slides along x below a y-axis joint, CoM 0.3 m out, slide limits 0 to 0.5 m.
    Held at zero the lever is 0.3 m: 2 * 9.81 * 0.3 = 5.886 N*m. Held at its 0.5 m limit it would
    be 2 * 9.81 * 0.8 = 15.696 N*m and break the 9 N*m effort limit."""
    from lockwire.checks import check_gravity_reach
    from lockwire.schema import Joint, JointLimits, Link
    from tests.test_statics import chain1

    m = clean_contract.model = chain1(com=(0.3, 0, 0))
    m.links = [m.links[0], Link(name="mid"), m.links[1]]
    m.joints = [m.joints[0].model_copy(update={"child": "mid"}),
                Joint(name="slide", type="prismatic", parent="mid", child="l", axis=(1, 0, 0),
                      limits=JointLimits(lower=0.0, upper=0.5))]  # fmt: skip
    scores = _ScoreBook()
    assert check_gravity_reach(clean_contract, scores=scores) == []
    (record,) = scores.records
    assert record.observed == "5.89 N*m" and record.margin == "3.11 N*m headroom"


def test_gravity_reach_passed_entry_is_one_line_and_detail_keeps_the_pose(clean_contract):
    """The Passed list prints one line per joint; the worst pose stays in the record's detail."""
    from lockwire.checks import check_gravity_reach
    from lockwire.page import _scored_title
    from tests.test_statics import chain1

    clean_contract.model = chain1(kg=1.0)  # 1 * 9.81 * 0.5 = 4.905 N*m of 9
    scores = _ScoreBook()
    check_gravity_reach(clean_contract, scores=scores)
    (record,) = scores.records
    assert _scored_title(clean_contract, record) == (
        "j: 4.91 N*m of 9.00 N*m joint effort limit, 4.09 N*m headroom"
    )
    assert "peak over its own range" in record.detail


def _straight_arm(n, limits):
    """n y-axis joints stacked upright: 1 kg links, CoM 0.5 m up, joints 1 m apart. Torque peaks
    with the shoulder at +/-90 deg: 9.81 * (0.5+1.5+...)."""
    from lockwire.schema import Joint, JointLimits, Link
    from tests.test_statics import chain1

    links = [Link(name="b")] + [
        Link(name=f"l{i}", mass={"value": 1, "unit": "kg"}, com=(0, 0, 0.5), frame=f"l{i}")
        for i in range(n)
    ]
    joints = [
        Joint(name=f"j{i}", type="revolute", axis=(0, 1, 0), child=f"l{i}",
              parent=f"l{i - 1}" if i else "b", origin={"xyz": (0, 0, 1.0 * bool(i))},
              limits=JointLimits(effort=100.0, **limits))
        for i in range(n)
    ]  # fmt: skip
    return chain1().model_copy(update={"links": links, "joints": joints})


def test_gravity_reach_long_limited_arm_keeps_the_ninety_degree_poses(clean_contract):
    """7 joints at +/-2.9 rad: shoulder carries 9.81 * (0.5+1.5+...+6.5) = 240.3 N*m (was 71.5)."""
    from lockwire.checks import check_gravity_reach

    clean_contract.model = _straight_arm(7, {"lower": -2.9, "upper": 2.9})
    f = next(f for f in check_gravity_reach(clean_contract) if "/j0/" in f.quantity)
    assert f.severity == "violation"
    assert float(f.observed.split()[0]) == pytest.approx(240.3, abs=0.1)


def test_gravity_reach_counts_device_masses_on_links(clean_contract):
    """1 kg at (0, 0, 1) on l1 sits 2 m from the shoulder: +9.81 * 2 N*m. An unknown frame is listed."""
    from lockwire.checks import check_gravity_reach
    from lockwire.schema import JointLimits, Physical

    arm = _straight_arm(2, {})
    for j in arm.joints:
        j.limits = JointLimits(effort=1.0)
    clean_contract.model = arm

    def shoulder():
        return next(f for f in check_gravity_reach(clean_contract) if "/j0/" in f.quantity)

    before, kg = float(shoulder().observed.split()[0]), {"value": 1, "unit": "kg"}
    xyz = [{"value": v, "unit": "m"} for v in (0, 0, 1)]
    clean_contract.devices += [
        clean_contract.devices[0].model_copy(update={"id": i, "envelopes": [], "physical": p})
        for i, p in (("dev.tool", Physical(mass=kg, mount_frame="l1", mount_xyz=xyz)),
                     ("dev.lost", Physical(mass=kg, mount_frame="nowhere")))
    ]  # fmt: skip
    f = shoulder()
    assert float(f.observed.split()[0]) - before == pytest.approx(9.81 * 2, abs=0.01)
    assert "includes 1 device masses (1 kg)" in f.observed
    assert (
        "device masses not counted: " in f.observed
        and "dev.lost (frame 'nowhere' is not a link)" in f.observed
    )


def test_gravity_reach_ten_unlimited_joints_is_not_scored_naming_joints(clean_contract):
    from lockwire.checks import check_gravity_reach

    clean_contract.model = _straight_arm(10, {})
    found = check_gravity_reach(clean_contract)
    assert [f.severity for f in found] == ["not_scored"] and "j0" in found[0].observed


def test_gravity_reach_off_axis_com_peaks_at_the_true_sinusoid_maximum(clean_contract):
    """1 kg, CoM (0.5, 0, 0.5) about y: the grid saw 4.905 N*m, the true peak is 9.81 * 0.7071."""
    from lockwire.checks import check_gravity_reach
    from tests.test_statics import chain1

    m = clean_contract.model = chain1(kg=1.0, com=(0.5, 0, 0.5))
    m.joints[0].limits.effort = 6.0
    found = check_gravity_reach(clean_contract)
    assert len(found) == 1, found
    (f,) = found
    assert f.severity == "violation"
    assert float(f.observed.split()[0]) == pytest.approx(6.937, abs=0.01)


def test_gravity_reach_scores_a_slide_by_its_weight_along_the_axis(clean_contract):
    """10 kg hanging off a z slide with 1 N effort: 98.1 N along the axis."""
    from lockwire.checks import check_gravity_reach
    from lockwire.schema import Joint, JointLimits, Link
    from tests.test_statics import chain1

    m = clean_contract.model = chain1(kg=10.0, com=(0, 0, 0))
    m.joints = [Joint(name="s", type="prismatic", parent="base", child="l", axis=(0, 0, 1),
                      limits=JointLimits(effort=1.0, lower=0, upper=1))]  # fmt: skip
    m.joints.append(Joint(name="r", type="revolute", parent="l", child="t", axis=(0, 1, 0)))
    m.links.append(Link(name="t"))
    (f,) = check_gravity_reach(clean_contract)
    assert f.severity == "violation" and f.quantity == "model/joints/s/limits/effort"
    assert float(f.observed.split()[0]) == pytest.approx(98.1, abs=0.01) and "N " in f.observed


def test_gravity_reach_scores_a_tilted_slide_by_the_axis_z_share(clean_contract):
    """10 kg on a slide along (0, 0.6, 0.8) weighs 98.1 * 0.8 = 78.48 N along it: 90 N passes, 70 N fails."""
    from lockwire.checks import check_gravity_reach
    from lockwire.schema import Joint, JointLimits, Link
    from tests.test_statics import chain1

    m = clean_contract.model = chain1(kg=10.0, com=(0, 0, 0))
    m.joints = [Joint(name="s", type="prismatic", parent="base", child="l", axis=(0, 0.6, 0.8),
                      limits=JointLimits(effort=90.0, lower=0, upper=1))]  # fmt: skip
    m.joints.append(Joint(name="r", type="revolute", parent="l", child="t", axis=(0, 1, 0)))
    m.links.append(Link(name="t"))
    assert check_gravity_reach(clean_contract) == []
    m.joints[0].limits.effort = 70.0
    (f,) = check_gravity_reach(clean_contract)
    assert f.severity == "violation" and float(f.observed.split()[0]) == pytest.approx(
        78.48, abs=0.01
    )


def test_gravity_reach_scores_each_hip_over_its_own_leg(clean_contract):
    """A quadruped scores each hip (12 rotary joints were silent before): a body with four
    3-joint legs; each hip's grid is its own leg only (3^3 poses, not 3^12). Leg: 1 kg links,
    CoM 0.1 m out, joints 0.1 m apart: 9.81 * (0.1 + 0.2 + 0.3) = 5.886 N*m > 5 N*m."""
    from lockwire.checks import check_gravity_reach
    from lockwire.schema import Joint, JointLimits, Link
    from tests.test_statics import chain1

    links, joints = [Link(name="body")], []
    for leg in range(4):
        for k in range(3):
            child = f"l{leg}{k}"
            links.append(
                Link(name=child, mass={"value": 1, "unit": "kg"}, com=(0.1, 0, 0), frame=child)
            )
            joints.append(Joint(name=f"j{leg}{k}", type="revolute", axis=(0, 1, 0), child=child,
                                  parent=f"l{leg}{k - 1}" if k else "body", origin={"xyz": (0.1 * bool(k), 0, 0)},
                                  limits=JointLimits(effort=5.0 if k == 0 else 100.0)))  # fmt: skip
    clean_contract.model = chain1().model_copy(update={"links": links, "joints": joints})
    found = check_gravity_reach(clean_contract)
    assert [f.quantity.split("/")[2] for f in found] == ["j00", "j10", "j20", "j30"]
    for leg, f in enumerate(found):
        assert float(f.observed.split()[0]) == pytest.approx(5.886, abs=0.01)
        assert f.observed.count("=") == 3 and f"j{leg}2=" in f.observed  # its own leg only


def test_gravity_reach_payload_tips_a_limit_the_unloaded_arm_holds(clean_contract):
    """Payload at the tool tip counts (it used to be 0). Elbow limit 10 N*m: unloaded 9.81 * 1 * 0.5 = 4.905 holds;
    1 kg at the tool origin (1 m past the elbow) adds 9.81: 14.715 N*m, a violation."""
    from lockwire.checks import check_gravity_reach
    from lockwire.schema import Link
    from tests.test_statics import arm

    clean_contract.model = arm(elbow_effort=10.0)
    assert check_gravity_reach(clean_contract) == []
    clean_contract.model.links[3] = Link(name="tool", payload={"value": 1, "unit": "kg"})
    (f,) = check_gravity_reach(clean_contract)
    assert f.quantity == "model/joints/elbow/limits/effort" and "with 1 kg payload" in f.observed
    assert float(f.observed.split()[0]) == pytest.approx(14.715, abs=0.01)


def test_check_on_closed_chain_returns(tmp_path):
    """`lockwire check` ends and names the loop; the cap keeps the slot unhung."""
    import subprocess
    import sys
    from pathlib import Path

    from conftest import lockfile_only

    fx = str(lockfile_only(Path(__file__).parent / _FOURBAR, tmp_path))
    r = subprocess.run(
        [sys.executable, "-m", "lockwire", "check", fx], capture_output=True, text=True, timeout=30
    )
    assert r.returncode in {0, 1, 3} and "closed chain" in r.stdout + r.stderr


# ------------------------------------------------------------ batch 2 review fixes (2026-10-20)


def test_mass_total_partial_sum_is_not_scored_naming_unknowns(clean_contract):
    """3 devices with no mass must not let the partial sum pass as 'headroom'."""
    scores = _ScoreBook()
    findings = check_budgets(clean_contract, scores=scores)
    gap = next(f for f in findings if f.quantity == "budgets/bud.mass.devices")
    assert gap.severity == "not_scored" and "dev.barometer" in gap.observed
    assert "budgets/bud.mass.devices" not in scores.keys


def test_mass_total_known_masses_over_limit_is_one_counted_violation(clean_contract):
    """Known masses over the limit are ONE counted violation naming the unknowns."""
    budget = next(b for b in clean_contract.budgets if b.kind == "mass_total")
    budget.limit = Quantity(value=0.0001, unit="kg")
    scores = _ScoreBook()
    found = [
        f
        for f in check_budgets(clean_contract, scores=scores)
        if f.quantity == "budgets/bud.mass.devices"
    ]
    assert [f.severity for f in found] == ["violation"]
    assert "dev.barometer" in found[0].observed
    assert "budgets/bud.mass.devices" in scores.keys


def test_mass_total_link_without_mass_is_not_scored(clean_contract):
    """A link with no mass is an unknown too, named like a device."""
    budget = next(b for b in clean_contract.budgets if b.kind == "mass_total")
    budget.sources = "links"
    budget.limit = Quantity(value=10.0, unit="kg")
    clean_contract.model.links[1].mass = None
    gap = next(f for f in check_budgets(clean_contract) if f.quantity == "budgets/bud.mass.devices")
    assert gap.severity == "not_scored" and "imu_link" in gap.observed


def test_mass_total_counts_a_link_with_no_inertial_as_a_frame(clean_contract, tmp_path):
    """No <inertial> at all (ANYmal's root 'base') is a 0 kg frame: the total scores and says so."""
    budget = next(b for b in clean_contract.budgets if b.kind == "mass_total")
    budget.sources, budget.limit, budget.nominal = "links", Quantity(value=10.0, unit="kg"), None
    (tmp_path / "m.urdf").write_text(
        f'<robot name="r"><link name="a"/><link name="b"><inertial>{_G}</inertial></link>{_OK}</robot>'
    )
    clean_contract.model, scores = parse_urdf(tmp_path / "m.urdf"), _ScoreBook()
    assert not [f for f in check_budgets(clean_contract, scores=scores) if "mass" in f.quantity]
    (got,) = [r for r in scores.records if r.quantity == "budgets/bud.mass.devices"]
    assert "1 links with no <inertial>" in got.observed


def test_mass_nominal_is_not_a_float_equality(clean_contract):
    """100 g + 200 g is 0.30000000000000004 kg; against a 300 g nominal with no tolerance it holds."""
    budget = next(b for b in clean_contract.budgets if b.kind == "mass_total")
    budget.sources, budget.limit = "links", Quantity(value=10.0, unit="kg")
    budget.nominal, budget.tolerance_pct = Quantity(value=300, unit="g"), None
    for link, g in zip(clean_contract.model.links, (100, 200)):
        link.mass = Quantity(value=g, unit="g")
    assert not [f for f in check_budgets(clean_contract) if f.quantity.endswith("/nominal")]


def test_rail_current_scores_the_worst_declared_mode(clean_contract):
    """a 25 W peak on a 5 V / 1 A rail is 5 A, not the 0.48 A nominal."""
    clean_contract.rail("rail.5v").current_limit = Quantity(value=1.0, unit="A")
    radio = clean_contract.device("dev.radio.rfd900")
    radio.power.modes = [PowerMode(name="peak", draw=Quantity(value=25.0, unit="W"))]
    found = next(f for f in check_rail_current(clean_contract) if f.severity == "violation")
    assert "peak" in found.observed


def _imu_on_bus(c, bus_id, rate, payload):
    imu = c.device("dev.imu")
    imu.identity.bus_ref = bus_id
    imu.driver.nominal_rate_hz, imu.driver.payload_bytes = rate, payload


def test_bus_bandwidth_device_without_traffic_declaration_is_not_scored(clean_contract):
    """the radio declares no driver rate; it must be named, not dropped as 'passed'."""
    _imu_on_bus(clean_contract, "bus.serial0", 10, 64)
    scores = _ScoreBook()
    findings = check_bus_bandwidth(clean_contract, scores=scores)
    gap = next(f for f in findings if f.quantity == "topology/buses/bus.serial0/bandwidth")
    assert gap.severity == "not_scored" and "dev.radio.rfd900" in gap.observed
    assert "topology/buses/bus.serial0/bandwidth" not in scores.keys


def test_can_bus_ceiling_counts_framing_overhead(clean_contract):
    """5000 Hz x 8 B is 320 kbit/s payload (under 60% of 1 Mbit) but ~675 kbit/s on the wire."""
    bus = Bus(id="bus.can0", kind="can", host="nav-computer", bitrate=1_000_000)
    clean_contract.topology.buses.append(bus)
    _imu_on_bus(clean_contract, bus.id, 5000, 8)
    findings = check_bus_bandwidth(clean_contract)
    assert [f.severity for f in findings if f.quantity.endswith(f"{bus.id}/bandwidth")] == [
        "violation"
    ]


def test_serial_bus_ceiling_counts_8n1_framing(clean_contract):
    """90% of the ceiling in payload bits is 112% of it at 10 wire bits per byte."""
    bus = clean_contract.topology.buses[1]
    assert bus.id == "bus.serial0"
    bus.bitrate = 115_200
    _imu_on_bus(clean_contract, bus.id, 121.5, 64)  # 121.5 x 512 = 62208 = 0.9 x 69120
    assert [
        f.severity for f in check_bus_bandwidth(clean_contract) if f.severity == "violation"
    ] == ["violation"]


def test_i2c_bus_ceiling_counts_address_and_ack_framing(clean_contract):
    """105 Hz x 64 B is 53760 bit/s payload (under 60 kbit/s) but 62370 at (64 + 2) x 9 wire bits."""
    bus = Bus(id="bus.i2c0", kind="i2c", host="nav-computer", bitrate=100_000)
    clean_contract.topology.buses.append(bus)
    _imu_on_bus(clean_contract, bus.id, 105, 64)
    found = check_bus_bandwidth(clean_contract)
    assert [f.severity for f in found if f.quantity.endswith(f"{bus.id}/bandwidth")] == [
        "violation"
    ]


def test_voltage_compat_warns_on_low_side_tolerance(clean_contract):
    """5 V +/-10% is 4.5 V worst case, under a 4.75 V minimum."""
    device = clean_contract.device("dev.imu")
    rail = clean_contract.rail(device.power.rail)
    rail.voltage, rail.voltage_range, rail.output_tolerance_pct = (
        Quantity(value=5.0, unit="V"),
        None,
        10.0,
    )
    clean_contract.device_model(device.model).input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.75, unit="V"), max=Quantity(value=5.6, unit="V")
    )
    (f,) = check_voltage_compatibility(clean_contract)
    assert f.severity == "warning" and "4.5" in f.observed and f.delta.startswith("-")


def test_scene_placement_rotates_into_the_mount_frame(clean_contract):
    """imu_link is yawed 90 deg; a point 0.05 m along its x sits 0.05 m along world y."""
    joint = clean_contract.model.joints[0]
    joint.type = "fixed"
    joint.origin.xyz, joint.origin.rpy = (0.0, 0.0, 0.1), (0.0, 0.0, pi / 2)
    imu = clean_contract.device("dev.imu")
    imu.physical.mount_frame = "imu_link"
    imu.physical.mount_xyz = tuple(Quantity(value=v, unit="m") for v in (0.05, 0.0, 0.0))
    scene = _scene(_part("imu_link", (0.0, 0.0, 0.1)), _part("dev.imu", (0.0, 0.05, 0.1)))
    findings = check_scene_placement(clean_contract, scene)
    assert not any(f.quantity == "devices/dev.imu/placement" for f in findings)


def test_massless_tool0_frame_is_not_a_tool_link(clean_contract):
    """Tool0/tcp are frames on UR/ABB arms; a gripper word still warns."""
    for name in ("tool0", "tcp_frame"):
        _add_tool_leaf(clean_contract, name, None)
    found = [f for f in run_record_checks(clean_contract) if "tool-like" in f.observed]
    assert found == []


def test_rail_current_nonpositive_voltage_is_not_scored(clean_contract):
    """0 V crashed with ZeroDivisionError; negative was skipped silently."""
    rail = clean_contract.rail("rail.5v")
    rail.current_limit = Quantity(value=1.0, unit="A")
    for volts in (0.0, -5.0):
        rail.voltage, rail.voltage_range = Quantity(value=volts, unit="V"), None
        (f,) = [
            f for f in check_rail_current(clean_contract) if f.quantity.endswith("current_limit")
        ]
        assert f.severity == "not_scored" and "voltage" in f.observed


def test_output_tolerance_that_looks_like_a_fraction_warns(clean_contract):
    """0.05 meant as 5% passes the schema; the check names the field."""
    device = clean_contract.device("dev.imu")
    clean_contract.rail(device.power.rail).output_tolerance_pct = 0.05
    clean_contract.device_model(device.model).input_voltage_range = InputVoltageRange(
        min=Quantity(value=4.0, unit="V"), max=Quantity(value=6.0, unit="V")
    )
    found = [f for f in check_voltage_compatibility(clean_contract) if f.severity == "warning"]
    assert any("output_tolerance_pct" in f.quantity for f in found)


def _lock_with_unset_axes(tmp_path, joint_type, axis_xml=""):
    """A URDF with one joint, locked the way older versions wrote it (no axis)."""
    from lockwire.schema import _model_structure_hash

    urdf = tmp_path / "robot.urdf"
    urdf.write_text(
        '<robot name="r"><link name="a"/><link name="b"/>'
        f'<joint name="j" type="{joint_type}"><parent link="a"/><child link="b"/>'
        '<limit lower="-1" upper="1" effort="1" velocity="1"/></joint></robot>'
    )
    model = parse_urdf(urdf)
    for joint in model.joints:
        joint.axis = None
    model.structure_hash = _model_structure_hash(model.links, model.joints)
    if axis_xml:
        urdf.write_text(urdf.read_text().replace("<limit", f"{axis_xml}<limit"))
    return Contract(robot=RobotInfo(name="r"), model=model)


@pytest.mark.parametrize("joint_type", ["revolute", "fixed"])
def test_old_lock_with_no_axis_reads_unchanged(tmp_path, joint_type):
    """A lock written before axes were filled in still reads as an unchanged URDF."""
    assert check_urdf_drift(_lock_with_unset_axes(tmp_path, joint_type)) == []


def test_real_axis_change_still_reported(tmp_path):
    """Turning a revolute joint to a different axis is still a moved joint."""
    contract = _lock_with_unset_axes(tmp_path, "revolute", '<axis xyz="0 0 1"/>')
    findings = check_urdf_drift(contract)
    assert [f.severity for f in findings] == ["violation"]
    assert "axis changed" in findings[0].observed


@pytest.mark.parametrize("nominal_kg, flagged", [(1.25, True), (1.1, False)])
def test_mass_total_nominal(clean_contract, nominal_kg, flagged):
    """Links summing to 1.09 kg against a datasheet 1.25 kg at 5% is flagged; 1.1 kg is not."""
    budget = next(b for b in clean_contract.budgets if b.kind == "mass_total")
    budget.sources, budget.limit = "links", Quantity(value=10.0, unit="kg")
    budget.nominal, budget.tolerance_pct = Quantity(value=nominal_kg, unit="kg"), 5.0
    for link, kg in zip(clean_contract.model.links, (0.59, 0.5)):
        link.mass = Quantity(value=kg, unit="kg")
    found = [f for f in check_budgets(clean_contract) if f.quantity.endswith("/nominal")]
    assert bool(found) is flagged and (not flagged or "-13%" in found[0].delta)


def _mass_edited_contract(tmp_path, testbot_urdf, monkeypatch):
    monkeypatch.chdir(tmp_path)
    urdf = Path("robot.urdf")
    urdf.write_text(testbot_urdf.read_text())
    contract = Contract(robot=RobotInfo(name="testbot"), model=parse_urdf(urdf))
    urdf.write_text(testbot_urdf.read_text().replace('"1.2"', '"1.32"', 1))  # +10 % mass
    return contract


def test_model_values_mass_edit_is_a_violation_with_a_relock_command(
    tmp_path, testbot_urdf, monkeypatch
):
    contract = _mass_edited_contract(tmp_path, testbot_urdf, monkeypatch)
    lock = tmp_path / "lockwire.yaml"
    assert check_urdf_drift(contract) == []  # the structure hash alone cannot see it
    assert check_model_values(contract) == []  # never the cwd's copy
    (finding,) = check_model_values(contract, contract_path=lock)
    assert finding.severity == "violation"
    assert finding.quantity == f"model/links/{contract.model.links[0].name}/mass"
    assert "start" in finding.next_command and "--force" in finding.next_command
    run = run_record_checks(contract, contract_path=lock)
    assert any(f.quantity.endswith("/mass") for f in run)
    assert _plain_render(run)[1].count("unchanged") == 0  # never claims 'unchanged'


def test_sdf_with_include_flags_both_bad_inertias_and_a_mass_edit(tmp_path, monkeypatch):
    from lockwire.checks import check_inertia_valid, check_mesh_drift
    from pytest import approx

    from lockwire.scene_urdf import load_robot_scene
    from lockwire.sdf import parse_sdf

    shutil.copytree(Path(__file__).parent / "fixtures" / "sdf_include", tmp_path / "m")
    monkeypatch.chdir(tmp_path / "m" / "porter")  # a lock names its model relative to itself
    sdf = Path("model.sdf")
    contract = Contract(robot=RobotInfo(name="porter"), model=parse_sdf(sdf))
    flagged = {f.quantity for f in check_inertia_valid(contract)}
    assert flagged == {"model/links/body/inertia", "model/links/Suspension::link/inertia"}
    meshes = check_mesh_drift(contract, contract_path=Path("lockwire.yaml"))
    assert contract.model.mesh_refs and not [f for f in meshes if f.severity == "violation"]
    (part,) = load_robot_scene(sdf).parts  # the 3D scene shows the included part, placed
    assert part.extras_id == "Suspension::link" and part.translation == approx((0, 0.158, 0.09))
    sdf.write_text(sdf.read_text().replace("<mass>59</mass>", "<mass>65</mass>"))
    (finding,) = check_model_values(contract, contract_path=Path("lockwire.yaml"))
    assert finding.severity == "violation" and finding.quantity == "model/links/body/mass"


def test_every_next_command_names_a_real_cli_verb(tmp_path, testbot_urdf, monkeypatch):
    from conftest import FIXTURES
    from typer.main import get_command

    from lockwire.cli import app

    verbs = set(get_command(app).commands)
    contracts = [load_contract(p) for p in sorted(FIXTURES.glob("contract_*.yaml"))]
    contracts.append(_mass_edited_contract(tmp_path, testbot_urdf, monkeypatch))
    commands = [f.next_command for c in contracts for f in run_record_checks(c) if f.next_command]
    assert commands  # bites a vacuous pass
    assert all(cmd.split()[1] in verbs for cmd in commands), commands


def _locked(tmp_path, model, mass=None):
    from lockwire.schema import load_contract
    from lockwire.start_operation import model_lock

    tmp_path.mkdir(parents=True, exist_ok=True)
    return load_contract(
        model_lock(Path(__file__).parent / "fixtures" / model, tmp_path, mass=mass)
    )


@pytest.mark.parametrize(
    ("model", "delta"),
    [
        ("turtlebot3/turtlebot3_waffle_pi.urdf", "-13.7%"),
        ("open_manipulator_x/open_manipulator_x.urdf", "-15.1%"),
    ],
)
def test_datasheet_mass_outside_5_percent_is_a_violation_naming_the_sheet(tmp_path, model, delta):
    from lockwire.checks import check_datasheet_agreement

    (mass,) = [
        f for f in check_datasheet_agreement(_locked(tmp_path, model)) if "mass" in f.quantity
    ]
    assert mass.severity == "violation" and mass.delta == delta
    assert mass.source.startswith("https://") and f"--source {mass.source}" in mass.next_command


def test_datasheet_agreement_passes_burger_and_dof_and_yields_to_mass_and_deviations(
    tmp_path, monkeypatch
):
    from lockwire import catalog
    from lockwire.checks import _ScoreBook, check_datasheet_agreement

    burger = _locked(tmp_path / "a", "turtlebot3/turtlebot3_burger.urdf")
    scores = _ScoreBook()
    assert check_datasheet_agreement(burger, scores=scores) == [] and len(scores) == 2
    with_mass = _locked(tmp_path / "b", "turtlebot3/turtlebot3_waffle_pi.urdf", "1.6 kg")
    assert not [f for f in check_datasheet_agreement(with_mass) if "mass" in f.quantity]
    heavy = _locked(tmp_path / "c", "turtlebot3/turtlebot3_waffle_pi.urdf", "2 kg")
    found = check_datasheet_agreement(heavy)[0]
    assert "declared mass: 2 kg" in found.expected and found.next_command is None
    robots = catalog.load_robots()
    row = next(r for r in robots if r.id == "turtlebot3-burger")
    row.numbers["dof"].value = 3
    row.known_urdf_deviations = ["mass_total: ships without its battery"]
    monkeypatch.setattr(catalog, "load_robots", lambda: robots)
    dof, mass = check_datasheet_agreement(burger)
    assert dof.severity == "violation" and dof.observed.endswith(": 2")
    assert mass.severity == "not_scored" and "ships without its battery" in mass.observed


def test_datasheet_reach_is_straight_line_and_dof_counts_types_not_followers(tmp_path):
    from lockwire.checks import check_datasheet_agreement

    def joint(name, kind, child, xyz, extra=""):
        lim = (
            '<limit lower="-1" upper="1" effort="1" velocity="1"/>' if kind != "continuous" else ""
        )
        parent = "base" if child == "l1" else "l1"
        return (
            f'<joint name="{name}" type="{kind}"><parent link="{parent}"/><child link="{child}"/>'
            f'<origin xyz="{xyz}"/><axis xyz="0 0 1"/>{lim}{extra}</joint>'
        )

    urdf = tmp_path / "arm.urdf"
    urdf.write_text(
        '<robot name="arm"><link name="base"/><link name="l1"/><link name="l2"/><link name="l3"/>'
        + joint("j1", "revolute", "l1", "0 0 0.3")  # 90 degree elbow: 0.3 up, 0.4 across
        + joint("j2", "continuous", "l2", "0.4 0 0")
        + joint("j3", "revolute", "l3", "0 0 0", '<mimic joint="j1"/>')
        + "</robot>"
    )
    from lockwire.schema import load_contract
    from lockwire.start_operation import model_lock

    (tmp_path / "lock").mkdir()
    c = load_contract(model_lock(urdf, tmp_path / "lock"))
    # straight line 0.5 m (summed offsets: 0.7) agrees with the 0.5 m UR3e sheet: no reach finding
    got = check_datasheet_agreement(c, model="ur3e")
    assert not [f for f in got if "reach" in f.quantity]
    (dof,) = [f for f in got if "dof" in f.quantity]  # j1 + j2; the mimic follower is not counted
    assert dof.observed.endswith(": 2")
    (note,) = [f for f in check_datasheet_agreement(c, model="ur5e") if "reach" in f.quantity]
    assert (
        note.severity == "not_scored"
        and "straight-line" in note.observed
        and "0.5" in note.observed
    )


# ---------------------------------------------------------------- check pack 1

_PACK1 = Path(__file__).parent / "fixtures" / "pack1" / "pack1.urdf"
_AUBO = Path(__file__).parent / "fixtures" / "aubo_tensor.urdf"
_PACK4 = Path(__file__).parent / "fixtures" / "pack4" / "pack4.urdf"
_PACK5 = Path(__file__).parent / "fixtures" / "pack5" / "pack5.urdf"


@pytest.mark.parametrize(
    ("urdf", "quantity", "severity"),
    [
        (_PACK1, "model/sanity/j_inverted/limits", "violation"),
        (_PACK1, "model/sanity/j_no_velocity/velocity", "warning"),
        (_PACK1, "model/sanity/j_no_velocity/axis", "not_scored"),
        (_PACK1, "model/sanity/loops", "violation"),
        (_PACK1, "model/sanity/j_mimic/mimic", "warning"),
        (_PACK1, "model/sanity/meshes", "not_scored"),
        (_AUBO, "model/links/forearm_link/inertia", "warning"),
        (_PACK1, "model/links/placeholder_inertia", "not_scored"),
        (_PACK1, "model/links/heavy/mass_vs_size", "warning"),
        (_PACK1, "model/links/offset/mass_vs_size", "warning"),
        (_PACK1, "model/joints/j_degrees/limits", "not_scored"),
        (_PACK1, "model/joints/j_fast/limits/velocity", "not_scored"),
        (_PACK1, "model/joints/j_far/origin", "not_scored"),
        (_PACK1, "model/links/spin/mass_vs_size", "warning"),
        (_PACK1, "model/joints/j_degrees/limits/max_velocity", "violation"),
        (_PACK4, "model/sanity/control/sholder", "warning"),  # joint the model lacks
        (_PACK4, "model/sanity/control/grip_b", "warning"),  # commanding a mimic
        (_PACK4, "model/sanity/frames/camera_optical_frame/optical", "warning"),
        (_PACK4, "model/sanity/tree/roots", "violation"),
        (_PACK4, "model/sanity/tree/map_odom", "warning"),
        (_PACK4, "model/sanity/tree/floating", "warning"),
        (_PACK4, "model/sanity/grip_a/mimic_target", "not_scored"),  # mimic of a mimic
        (_PACK4, "model/sanity/grip_c/mimic_target", "violation"),  # target missing
        (_PACK5, "model/sanity/shoulder/soft_limits", "warning"),  # wider than hard
        (_PACK5, "model/sanity/elbow/soft_limits", "warning"),  # left at 0
        (_PACK5, "model/sanity/pinch/soft_limits", "warning"),  # one side left out
        (_PACK5, "model/sanity/gazebo/wirst", "warning"),
        (_PACK5, "model/sanity/gazebo/sensors/cam", "warning"),
        (_PACK5, "model/sanity/base/mesh_scale", "warning"),
    ],
)
def test_check_pack_1_model_mistakes(urdf, quantity, severity, monkeypatch):
    monkeypatch.chdir(urdf.parent)  # a lock names its model relative to itself
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path(urdf.name)))
    run = run_record_checks(contract, contract_path=Path("lockwire.yaml"))
    found = [f for f in run if f.quantity == quantity]
    assert [f.severity for f in found] == [severity]  # bites the planted mistake passing
    assert not [f for f in run if "/lens_optical_frame/" in f.quantity]  # split turn is sound
    assert found[0].next_command.split()[1] in ("start", "check")  # a real verb


def test_sdf_closed_loop_is_no_fault_and_its_hips_are_scored_through_the_loop(monkeypatch):
    """SDF allows a closed loop: no finding for the loop itself, the hips inside it are scored
    with the loop solved, the open tail scores as before,
    and a lock with no model file beside it says the loop is not scored instead of guessing."""
    from lockwire.sdf import parse_sdf

    monkeypatch.chdir(Path(__file__).parent / "fixtures")
    contract = Contract(robot=RobotInfo(name="p"), model=parse_sdf(Path("fivebar.sdf")))
    run = run_record_checks(contract, contract_path=Path("lockwire.yaml"))
    got = {f.quantity: f for f in run}
    assert "model/sanity/loops" not in got and "model/joints/limits/effort" not in got
    assert got["model/joints/a/limits/effort"].severity == "violation"  # 0.0001 N*m cannot hold
    assert "closed loop solved" in got["model/joints/a/limits/effort"].observed
    assert "model/joints/b/limits/effort" not in got  # 3 N*m holds its share
    assert got["model/joints/tail/limits/effort"].severity == "violation"
    par = Contract(robot=RobotInfo(name="p"), model=parse_sdf(Path("fourbar_par.sdf")))
    seen = {f.quantity: f.observed for f in run_record_checks(par, contract_path=Path("x.yaml"))}
    assert "found by refining the coarse grid" in seen["model/joints/drive/limits/effort"]  # crosses flat
    bare = {
        f.quantity: f.severity for f in run_record_checks(contract)
    }  # no file to read pins from
    assert (
        bare["model/joints/limits/effort"] == "not_scored"
        and "model/joints/a/limits/effort" not in bare
    )


_G = '<mass value="1"/><inertia ixx="0.01" iyy="0.01" izz="0.01"/>'
_J = '<joint name="j" type="revolute"><parent link="a"/><child link="b"/><limit {} effort="1" velocity="1"/>{}</joint>'
_OK = _J.format('lower="-1" upper="1"', "")
_LOOP = '<joint name="k" type="fixed"><parent link="b"/><child link="a"/></joint>'
_SLIDE = (
    _OK
    + '<joint name="s" type="prismatic"><parent link="b"/><child link="c"/><axis xyz="0 0 1"/><limit lower="-0.005" upper="0.005" effort="1" velocity="1"/></joint>'
)
_MIMIC = '<joint name="m" type="revolute"><parent link="b"/><child link="c"/><limit lower="-1" upper="1" effort="1" velocity="0"/><mimic joint="{}"/></joint>'
_COM = '<origin xyz="0 0.2 0"/>'  # 1.96 N*m on a 1 N*m joint
_DRIVEN = '<transmission><joint name="j"/><actuator><mechanicalReduction>{}</mechanicalReduction></actuator></transmission>'


def _bot(b=_G, vis="", c=False, joint=_OK):
    link = lambda n, x, v="": f'<link name="{n}"><inertial>{x}</inertial>{v}</link>'  # noqa: E731
    return link("a", _G) + link("b", b, vis) + (link("c", _G) if c else "") + joint


def _mesh(scale):
    return f'<visual><geometry><mesh filename="m.stl" scale="{scale}"/></geometry></visual>'


@pytest.mark.parametrize(
    ("body", "quantity", "severity"),
    [
        (_bot('<mass value="NaN"/>'), "b/mass_value", "violation"),
        (_bot('<mass value="-2"/>'), "b/mass_value", "violation"),
        (_bot('<mass value="1"/>'), "b/no_inertia", "warning"),
        (_bot(c=True), "tree/roots", "violation"),
        (_bot(joint=_OK + _LOOP), "tree/roots", "violation"),
        (
            _bot(joint=_OK.replace("<child", "<mimic joint='x'/><child")),
            "j/mimic_target",
            "violation",
        ),
        (_bot(joint=_J.format('lower="1" upper="-1"', "")), "j/limits", "violation"),
        (_bot('<mass value="1"/><inertia ixx="-1" iyy="1" izz="1"/>'), "b/inertia", "violation"),
        (_bot(vis=_mesh("nan 1 1")), "b/mesh_scale_value", "warning"),
        (_bot(vis=_mesh("0 0 0")), "b/mesh_scale_value", "warning"),
        (_bot(vis=_mesh("1,5 1 1")), "b/mesh_scale_value", "warning"),
        (_bot(vis=_mesh("-1 1 1")), "b/mesh_scale_value", None),  # a mirror is legitimate
        (_bot(c=True, joint=_SLIDE), "s/limits/effort", "violation"),  # 9.81 N on a 1 N slide
        (_bot(c=True, joint=_SLIDE + _DRIVEN.format(1)), "s/limits/effort", "not_scored"),
        (_bot(_COM + _G, joint=_OK + _DRIVEN.format(25)), "j/limits/effort", "warning"),  # Cassie
        (_bot(_COM + _G, joint=_OK + _DRIVEN.format(0.07)), "j/limits/effort", "violation"),
        (_bot(_G.replace('"1"', '"100"')), "b/mass_vs_size", "warning"),  # B2 head_Link
        (_bot(joint=_OK.replace('velocity="1"', 'velocity="0"')), "j/velocity", "warning"),
        (_bot(c=True, joint=_OK + _MIMIC.format("j")), "m/velocity", None),  # follower: no noise
        (_bot(c=True, joint=_OK + _MIMIC.format("x")), "m/velocity", "warning"),  # target missing
        (_bot('<mass value="0.213"/><inertia/>'), "b/inertia", "violation"),  # Dobot elbow
        (_bot('<mass value="1e-9"/><inertia/>'), "b/inertia", None),  # SO-101 frame stand-in
    ],
)
def test_broken_models_are_flagged(body, quantity, severity, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("m.urdf").write_text(f'<robot name="r">{body}</robot>')
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("m.urdf")))
    run = run_record_checks(contract, contract_path=Path("lockwire.yaml"))
    got = [
        f.severity for f in run if f.quantity.startswith("model/") and f.quantity.endswith(quantity)
    ]
    assert got == ([severity] if severity else [])


@pytest.mark.parametrize(
    ("body", "said"), [("", "has no <link>"), ('<link name=""/>', "empty name")]
)
def test_model_without_a_named_link_is_refused(body, said, tmp_path):
    (tmp_path / "m.urdf").write_text(f'<robot name="r">{body}</robot>')
    with pytest.raises(ValueError, match=said):
        parse_urdf(tmp_path / "m.urdf")


def test_check_pack_4_is_silent_on_sound_models(monkeypatch):
    from lockwire.checks import CHECK_PACK_4, CHECK_PACK_5

    for rel in ("turtlebot3/turtlebot3_waffle_pi.urdf", "so101/so101.urdf", "pack1/pack1.urdf"):
        urdf = Path(__file__).parent / "fixtures" / rel  # waffle_pi has a real optical frame
        monkeypatch.chdir(urdf.parent)
        contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path(urdf.name)))
        assert [
            f
            for chk in (*CHECK_PACK_4, *CHECK_PACK_5)
            for f in chk(contract, contract_path=Path("lockwire.yaml"))
        ] == []


def test_check_pack_5_flags_only_the_planted_mistakes(monkeypatch):
    from lockwire.checks import CHECK_PACK_5

    monkeypatch.chdir(_PACK5.parent)  # sound roll, hand, imu and the odd scale stay silent
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path(_PACK5.name)))
    found = [f for chk in CHECK_PACK_5 for f in chk(contract, contract_path=Path("lockwire.yaml"))]
    assert sorted(f.quantity.removeprefix("model/sanity/") for f in found) == sorted(
        "shoulder/soft_limits elbow/soft_limits pinch/soft_limits twist/soft_limits gazebo/wirst "
        "gazebo/sensors/cam base/mesh_scale".split()
    )


def test_xacro_standoff_inertia_above_its_cylinder_is_flagged(monkeypatch):
    monkeypatch.chdir(Path(__file__).parent / "fixtures")
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("standoff.urdf.xacro")))
    run = run_record_checks(contract, contract_path=Path("lockwire.yaml"))
    assert not [f for f in run_record_checks(contract) if "mass_vs_size" in f.quantity]  # no cwd
    (found,) = [f for f in run if f.quantity.endswith("mass_vs_size")]
    assert found.quantity == "model/links/standoff/mass_vs_size" and "51x" in found.observed
    assert found.action.startswith("compute standoff's inertia")


def _cold(c):
    c.devices[0].thermal = DeviceThermal(ambient=Quantity(value=-10, unit="C"))


def _i2c(c):
    c.topology.buses[0].kind = "i2c"
    c.devices[0].identity.address = "0x7A"


def _signals(c):
    az = SignalSource(field="linear_acceleration.z", unit="m/s^2")
    c.devices[0].driver = Driver(msg_type="sensor_msgs/msg/Imu", signals={"az": az})


@pytest.mark.parametrize(
    ("plant", "quantity", "severity"),
    [
        (
            lambda c: setattr(c.topology.battery, "capacity", Quantity(value=200, unit="Wh")),
            "topology/battery/capacity",
            "warning",
        ),
        (
            lambda c: setattr(c.topology.battery, "capacity", Quantity(value=120, unit="Wh")),
            "topology/battery/capacity",
            "not_scored",
        ),
        (_cold, "topology/battery/derating", "warning"),
        (_i2c, "devices/dev.imu/identity/address", "warning"),
        (_signals, "devices/watchdog", "not_scored"),
    ],
)
def test_check_pack_1_contract_mistakes(clean_contract, plant, quantity, severity):
    plant(clean_contract)
    found = [f for f in run_record_checks(clean_contract) if f.quantity == quantity]
    assert [f.severity for f in found] == [severity]  # bites the planted mistake passing
    assert found[0].next_command.startswith("lockwire describe")


def test_pre_05_lock_of_an_empty_axis_warns_loads_and_upgrades_with_a_notice(tmp_path):
    """0.4 read <axis/> as 0 0 1: a warning, not drift; the same lock at 0.5 is drift."""
    import hashlib

    from lockwire import api
    from lockwire.schema import _model_structure_hash, load_contract, save_contract

    urdf = tmp_path / "robot.urdf"
    urdf.write_text(
        '<robot name="r"><link name="a"/><link name="b"/><joint name="j" type="revolute">'
        '<parent link="a"/><child link="b"/><axis/></joint></robot>'
    )
    model = parse_urdf(urdf)
    assert model.joints[0].axis == (1.0, 0.0, 0.0)
    model.joints[0].axis = (0.0, 0.0, 1.0)
    model.structure_hash = _model_structure_hash(model.links, model.joints)
    old = tmp_path / "old.yaml"
    def as_written_by_0_5_3(version):  # save_contract now writes 0.9: put back what an old lock looked like
        save_contract(Contract(schema_version=version, robot=RobotInfo(name="r"), model=model), old)
        text = old.read_text().replace("schema_version: '0.9'", f"schema_version: '{version}'")
        old.write_text(text.removesuffix("lockfile_end: complete\n"))

    as_written_by_0_5_3("0.4")
    (f,) = check_urdf_drift(load_contract(old))
    assert f.severity == "warning" and f.observed.endswith("reads 1 0 0: joint j")
    raw = old.read_bytes()
    notices = api.upgrade(
        old, out=tmp_path / "new.yaml", expected_revision=hashlib.sha256(raw).hexdigest()
    )
    assert notices == [f.observed]
    (f,) = check_urdf_drift(load_contract(tmp_path / "new.yaml"))
    assert f.severity == "violation" and "axis changed" in f.observed
    for version in ("0.5", "0.6"):  # 0.5 already read <axis/> as 1 0 0: drift, not legacy
        as_written_by_0_5_3(version)
        (f,) = check_urdf_drift(load_contract(old))
        assert f.severity == "violation" and "axis changed" in f.observed


def _li_ion_pack(c, lo=20, hi=24, **fields):
    c.rail("rail.22v").voltage_range = InputVoltageRange(
        min=Quantity(value=lo, unit="V"), max=Quantity(value=hi, unit="V")
    )
    for k, v in {"chemistry": "li-ion", "cells_series": 6, **fields}.items():
        setattr(c.topology.battery, k, v)
    return {(f.severity, f.quantity) for f in run_record_checks(c)}


def test_battery_chemistry_absent_asks_once(clean_contract):
    gap = [f for f in run_record_checks(clean_contract) if "battery/" in f.quantity]
    assert [f.quantity for f in gap] == ["topology/battery/chemistry"]  # bites silence or noise
    assert "declare" in gap[0].next_command  # bites a line naming no command that sets it


def test_battery_cell_window_vs_rail(clean_contract):
    got = _li_ion_pack(clean_contract)  # 6S li-ion spans 18.0-25.2 V; the rail takes 20-24
    assert ("violation", "topology/rails/rail.22v/voltage_range/min") in got  # bites brown-out
    assert ("violation", "topology/rails/rail.22v/voltage_range/max") in got  # bites over-volt


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"c_rate_burst": 0.01}, ("violation", "topology/battery/c_rate_burst")),
        ({"c_rate_continuous": 0.02}, ("warning", "topology/battery/c_rate_continuous")),
        (
            {"internal_resistance_mohm": 50000.0},
            ("warning", "topology/battery/internal_resistance_mohm"),
        ),
        (
            {"discharge_temp_c": Band(lo=10, hi=30, unit="C")},
            ("warning", "topology/battery/discharge_temp_c"),
        ),
        ({"mass": Quantity(value=0.1, unit="kg")}, ("warning", "topology/battery/mass")),
        # 6S li-ion: charger cap 6 x 4.25 = 25.5 V, 1C = 4.5 A, cell floor 6 x 3.0 = 18 V
        (
            {"charger_voltage": Quantity(value=26, unit="V")},
            ("violation", "topology/battery/charger_voltage"),
        ),
        ({"charger_float": True}, ("violation", "topology/battery/charger_float")),
        (
            {"charger_current": Quantity(value=10, unit="A")},
            ("warning", "topology/battery/charger_current"),
        ),
        (
            {"cutoff_voltage": Quantity(value=16, unit="V")},
            ("warning", "topology/battery/cutoff_voltage"),
        ),
    ],
)
def test_battery_pack_checks_bite(clean_contract, fields, expected):
    assert expected in _li_ion_pack(clean_contract, **fields)  # bites each Pack-2 check


def test_battery_pack_checks_silent_with_margin(clean_contract):
    got = _li_ion_pack(
        clean_contract,
        lo=17,
        hi=26,
        c_rate_continuous=10.0,
        c_rate_burst=20.0,
        internal_resistance_mohm=30.0,
        mass=Quantity(value=1.0, unit="kg"),
        charger_voltage=Quantity(value=25.2, unit="V"),
        charger_float=False,
        charger_current=Quantity(value=4, unit="A"),
        cutoff_voltage=Quantity(value=18.6, unit="V"),
    )
    assert not [q for s, q in got if "battery" in q or "rail.22v" in q]  # bites a false finding


def test_pack3_non_physics_checks_bite_then_fall_silent(clean_contract):
    c = clean_contract
    c.robot.region = "eu"
    _plant_radio_link(c, frequency_hz=2.44e9)  # 20 dBm + 2 dBi = 22 dBm radiated; EU cap is 20
    c.device("dev.imu").power.draw = Quantity(value=20, unit="W")  # 4 A on the 5 V rail
    wire = Wire(id="w", awg=10, installation="free_air", rail="rail.5v", owner="x")
    wire.connector = "jst-xh"  # rated 3 A
    c.topology.wires.append(wire)
    link = PrintedLink(material="PLA", infill_pct=20, walls=2, layers="along", diameter_mm=10)
    link.threadlocker = True
    c.schema_version = "0.6"  # printed: is a 0.6 line
    c.printed = {"arm": link}
    c.autopilot = Autopilot(firmware="ardupilot", params={"FS_THR_ENABLE": 0, "BATT_LOW_VOLT": 17})
    new = {
        ("warning", "devices/dev.radio.rfd900/link_budget/tx_power"),
        ("violation", "topology/wires/w/connector"),
        ("warning", "printed/arm/threadlocker"),
        ("violation", "autopilot/params/FS_THR_ENABLE"),
        ("warning", "autopilot/params/BATT_LOW_VOLT"),  # 17 V is under 6 x 3.0 V
    }
    assert new <= _li_ion_pack(c)  # bites each check that stays quiet
    c.robot.region = "us"  # 20 dBm at the port is inside the US 30 dBm cap
    wire.connector = "xt60"  # rated 30 A
    link.threadlocker = False
    c.autopilot.params = {"FS_THR_ENABLE": 1, "BATT_LOW_VOLT": 21}
    assert not new & _li_ion_pack(c)  # bites a check that fires on a healthy value


@pytest.mark.parametrize(
    ("region", "tx", "gain", "fires"),
    [
        ("us", 28, 12, True),  # 28 dBm > 30 - (12 - 6) = 24 dBm cap
        ("us", 28, 2, False),  # same power, small antenna: under the 30 dBm cap
        ("in", 31, 2, True),  # > 30 dBm output
        ("in", 28, 10, True),  # output fine, 38 dBm radiated > 36
        ("in", 28, 2, False),
    ],
)
def test_radio_power_us_and_in(clean_contract, region, tx, gain, fires):
    clean_contract.robot.region = region
    _plant_radio_link(clean_contract, frequency_hz=2.44e9, tx_power_dbm=tx, tx_gain_dbi=gain)
    got = {(f.severity, f.quantity) for f in run_record_checks(clean_contract)}
    assert (("warning", "devices/dev.radio.rfd900/link_budget/tx_power") in got) is fires


def test_lifepo4_charger_and_cutoff(clean_contract):
    q, lfp = Quantity, {"chemistry": "lifepo4"}  # _li_ion_pack resets chemistry unless passed
    # 6S LFP: charger cap 6 x 3.65 = 21.9 V with no li-ion tolerance; cell floor 6 x 2.5 = 15 V
    over = _li_ion_pack(clean_contract, **lfp, charger_voltage=q(value=22, unit="V"))
    assert ("violation", "topology/battery/charger_voltage") in over
    low = _li_ion_pack(clean_contract, **lfp, charger_voltage=q(value=21.9, unit="V"))
    assert ("violation", "topology/battery/charger_voltage") not in low
    assert ("warning", "topology/battery/cutoff_voltage") not in _li_ion_pack(
        clean_contract,
        **lfp,
        cutoff_voltage=q(value=16, unit="V"),  # < li-ion's 18 V, > LFP's 15
    )
    assert ("warning", "topology/battery/cutoff_voltage") in _li_ion_pack(
        clean_contract, **lfp, cutoff_voltage=q(value=14, unit="V")
    )


@pytest.mark.parametrize(
    ("firmware", "params", "expected"),
    [
        ("px4", {"COM_LOW_BAT_ACT": 0}, ("warning", "autopilot/params/COM_LOW_BAT_ACT")),
        ("ardupilot", {"BATT_FS_LOW_ACT": 0}, ("warning", "autopilot/params/BATT_FS_LOW_ACT")),
        ("ardupilot", {"BATT_LOW_VOLT": 0}, ("warning", "autopilot/params/BATT_LOW_VOLT")),
    ],
)
def test_autopilot_failsafe_off_branches(clean_contract, firmware, params, expected):
    clean_contract.autopilot = Autopilot(firmware=firmware, params=params)
    assert expected in _li_ion_pack(clean_contract)
    clean_contract.autopilot = Autopilot(firmware=firmware, params={k: 21 for k in params})
    assert expected not in _li_ion_pack(clean_contract)  # a nonzero action is healthy


def test_accepted_finding_is_set_aside_at_its_pinned_value_and_fires_when_it_changes(tmp_path):
    from lockwire.schema import AcceptedFinding, Provenance

    contract = _locked(tmp_path, "turtlebot3/turtlebot3_waffle_pi.urdf")
    gap = "datasheet/turtlebot3-waffle-pi/mass_total"
    prov = Provenance(witness="sam", source="sheet", locked_at="2026-11-06")
    row = AcceptedFinding(
        id=gap, observed="URDF sum of link masses: 1.554", reason="battery", provenance=prov
    )
    contract.accepted = [row]
    report = run_record_checks(contract)
    assert gap not in {f.quantity for f in report}
    assert [f.action for f in report.accepted] == ["accepted (battery, witness sam, 2026-11-06)"]
    contract.accepted = [row.model_copy(update={"observed": "URDF sum of link masses: 1.4"})]
    assert gap in {f.quantity for f in run_record_checks(contract) if f.severity == "violation"}


_MESH_URDF = """<robot name="r"><link name="base"><visual><geometry>
<mesh filename="package://pkg/meshes/b.stl" scale="1 1 1"/></geometry></visual></link></robot>"""


@pytest.mark.parametrize(
    ("edit", "quantity"),
    [
        (None, "model/external_assets/meshes/b.stl"),
        (('"1 1 1"', '"2 2 2"'), "model/links/base/mesh"),
        (("b.stl", "c.stl"), "model/links/base/mesh"),
        (
            ('<mesh filename="package://pkg/meshes/b.stl" scale="1 1 1"/>', ""),
            "model/links/base/mesh",
        ),
    ],
)
def test_mesh_edit_after_lock_is_lock_drift(tmp_path, edit, quantity):
    from lockwire.schema import load_contract
    from lockwire.start_operation import start_contract

    (tmp_path / "meshes").mkdir()
    (tmp_path / "package.xml").write_text("<package><name>pkg</name></package>")
    (tmp_path / "meshes/b.stl").write_text("solid b")
    (tmp_path / "meshes/c.stl").write_text("solid c")
    urdf, lock = tmp_path / "r.urdf", tmp_path / "lockwire.yaml"
    urdf.write_text(_MESH_URDF)
    start_contract(urdf, out=lock)
    assert check_mesh_drift(load_contract(lock), contract_path=lock) == []
    if edit is None:
        (tmp_path / "meshes/b.stl").write_text("solid edited")
    else:
        urdf.write_text(_MESH_URDF.replace(*edit))
    (finding,) = check_mesh_drift(load_contract(lock), contract_path=lock)
    assert finding.quantity == quantity and is_lock_drift(finding)
    assert not is_lock_drift(finding.model_copy(update={"severity": "warning"}))


def test_unrecorded_meshes_are_not_compared_not_silent(tmp_path):
    from lockwire.schema import load_contract
    from lockwire.start_operation import start_contract

    urdf, lock = tmp_path / "r.urdf", tmp_path / "lockwire.yaml"
    urdf.write_text(_MESH_URDF)  # package://pkg does not resolve: bytes not pinned
    start_contract(urdf, out=lock)
    (finding,) = check_mesh_drift(contract := load_contract(lock), contract_path=lock)
    # where the file is goes in the action: the stored observed names no file
    assert finding.severity == "not_scored" and finding.observed.startswith("1 mesh file was not inside")
    assert "outside the robot's package folder" in finding.action
    contract.model.mesh_refs = None  # a lock written before mesh refs were recorded
    (finding,) = check_mesh_drift(contract, contract_path=lock)
    assert finding.severity == "not_scored" and "predates" in finding.observed


def test_an_old_lock_without_mesh_refs_prints_the_line_the_s14_t4_tip_printed(tmp_path):
    """Printed before the re-lock hint was added, for this same lock; the newer printer must not change it."""
    from typer.testing import CliRunner

    from lockwire.cli import app

    urdf, lock = tmp_path / "r.urdf", tmp_path / "lockwire.yaml"
    urdf.write_text(_MESH_URDF)
    runner = CliRunner()
    assert runner.invoke(app, ["start", str(urdf), "--out", str(lock)]).exit_code == 0
    text = re.sub(r"^  mesh_refs:.*\n(?:    .*\n|  - .*\n)*", "", lock.read_text(), flags=re.M)
    lock.write_text(text)
    lines = [x for x in runner.invoke(app, ["check", str(lock), "--all"]).output.splitlines()]
    assert [x for x in lines if x.startswith("  model/meshes:")] == [
        "  model/meshes: this lock predates recorded mesh files and scales; a mesh edit is not "
        f"compared -> lockwire start {urdf} --out {lock} --force"
    ]


def test_datasheet_mass_row_sums_the_model_file_as_it_is_now(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from lockwire.cli import app

    model = tmp_path / "waffle.urdf"
    text = (Path(__file__).parent / "fixtures/turtlebot3/turtlebot3_waffle_pi.urdf").read_text()
    model.write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    CliRunner().invoke(app, ["start", "waffle.urdf"])
    model.write_text(text.replace("1.3729096", "2.0"), encoding="utf-8")
    assert "2.181" in CliRunner().invoke(app, ["check", "--all"]).output
    from lockwire.checks import _model_file_links as links

    assert links(load_contract(tmp_path / "lockwire.yaml"), None) == []  # never the cwd's copy


def test_gravity_reach_survives_a_dbl_max_limit(clean_contract):
    """Ingenuity's DBL_MAX limits once crashed formatting the pose angle (OverflowError)."""
    from lockwire.checks import check_gravity_reach
    from tests.test_statics import chain1

    clean_contract.model = chain1(limits={"lower": -1.79769e308, "upper": 1.79769e308})
    check_gravity_reach(clean_contract)


def test_relock_command_replays_recorded_xacro_args(tmp_path):
    from lockwire.checks import _relock_command

    lock = tmp_path / "x.yaml"
    assert "--xacro-arg" not in _relock_command(Path("m.xacro"), lock)
    cmd = _relock_command(Path("m.xacro"), lock, {"foo": "2", "n": "a b"})
    assert "--xacro-arg foo=2 --xacro-arg 'n=a b' --force" in cmd


@pytest.mark.parametrize(("effort", "delta"), [("35.55", "-21.0%"), ("45", ""), ("60", "+33.3%")])
def test_datasheet_joint_torque_two_sided_at_10_percent(tmp_path, effort, delta):
    from lockwire.checks import check_datasheet_agreement

    urdf = Path(__file__).parent / "fixtures" / "unitree_like" / "go2_calf35.urdf"
    (tmp_path / "m.urdf").write_text(urdf.read_text().replace("35.55", effort))
    got = check_datasheet_agreement(_locked(tmp_path / "a", str(tmp_path / "m.urdf")))
    want = [("warning", "joint_torque_max", delta)] if delta else []
    assert [(f.severity, f.quantity.split("/")[-1], f.delta) for f in got] == want
    assert all(f.source == "https://www.unitree.com/go2/" for f in got)


def test_continuous_joint_inside_a_limited_chain(monkeypatch):
    urdf = Path(__file__).parent / "fixtures" / "unitree_like" / "continuous_leg.urdf"
    monkeypatch.chdir(urdf.parent)
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path(urdf.name)))
    got = [f.quantity for f in run_record_checks(contract, contract_path=Path("lockwire.yaml"))]
    assert [q for q in got if q.endswith("/continuous")] == ["model/sanity/thigh_joint/continuous"]


def test_duplicate_inertial_across_a_fixed_joint_only(monkeypatch):
    from lockwire.checks import check_duplicate_inertial

    monkeypatch.chdir(Path(__file__).parent / "fixtures" / "unitree_like")
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("dup_inertial.urdf")))
    got = check_duplicate_inertial(contract, contract_path=Path("lockwire.yaml"))
    assert [(f.severity, f.quantity) for f in got] == [
        ("warning", "model/links/thigh_protect/duplicate_inertial")
    ]  # mirrored thigh_r hangs off a revolute joint: not flagged
    assert "thigh" in got[0].observed and "3.591 kg" in got[0].observed


def test_mirror_flags_a_left_right_pair_that_differs(monkeypatch):
    from lockwire.checks import check_mirror

    monkeypatch.chdir(Path(__file__).parent / "fixtures" / "unitree_like")
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("mirror.urdf")))
    got = check_mirror(contract, contract_path=Path("lockwire.yaml"))
    assert [f.quantity for f in got] == ["model/mirror/FL_hip"]  # RL/RR differ by 0.3%: rounding
    assert "moment 1 0.003319 vs 0.002643" in got[0].observed


def test_sibling_effort_flags_a_same_name_chained_pair_only(monkeypatch):
    from lockwire.checks import check_sibling_effort

    monkeypatch.chdir(Path(__file__).parent / "fixtures" / "unitree_like")
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("sibling_neck.urdf")))
    got = check_sibling_effort(contract, contract_path=Path("lockwire.yaml"))
    assert [(f.severity, f.quantity) for f in got] == [
        ("not_scored", "model/sibling/head_yaw_joint")
    ]
    assert "0.86 vs head_pitch_joint 33" in got[0].observed  # wrist 30x away: other prefix


def _advice(severity="violation"):
    return Finding(
        severity=severity, quantity="x/y", observed="o", expected="e", action="a",
        advice_unsourced=True,
    )  # fmt: skip


@pytest.mark.parametrize("severity", ["violation", "warning"])
def test_advice_only_report_is_go_exit_0_even_strict(severity):
    from lockwire.report import strict_exit, verdict

    report = RecordReport([_advice(severity)], None, scored=3)
    decision = verdict(report)
    assert (decision.code, decision.exit_code) == ("GO", 0)
    out = strict_exit(report, 0, Console(), strict=True, max_not_scored=None)
    assert out == 0


def test_advice_finding_renders_label_not_severity():
    console = Console(record=True, width=200)
    render(RecordReport([_advice()], None, scored=3), console)
    text = console.export_text()
    assert "advice: not yet sourced" in text
    assert "VIOLATION" not in text


def test_requires_missing_input_emits_nothing_and_no_not_scored(clean_contract):
    from lockwire.checks import requires

    ran = []

    @requires("no_such_field")
    def probe(c, *, contract_path=None):
        ran.append(1)
        return [_advice()]

    assert probe(clean_contract) == []
    assert ran == []

    @requires("servo")
    def present(c, *, contract_path=None):
        return [_advice()]

    assert len(present(clean_contract.model_copy(update={"servo": "x"}))) == 1


def test_engine_registry_runs_present_module_skips_absent_and_propagates_other_errors(
    clean_contract, monkeypatch
):
    import sys
    import types

    from lockwire import checks, plan  # noqa: F401  (plan imports controls before the fake)

    fake = types.ModuleType("lockwire.controls")
    fake.ENGINE_CHECKS = (lambda c, *, contract_path=None: [_advice("warning")],)
    monkeypatch.setitem(sys.modules, "lockwire.controls", fake)
    assert sum(f.advice_unsourced for f in checks.run_record_checks(clean_contract)) == 1
    monkeypatch.delitem(sys.modules, "lockwire.controls")
    bare = types.ModuleType("lockwire.motor_card")
    monkeypatch.setitem(sys.modules, "lockwire.motor_card", bare)
    assert sum(f.advice_unsourced for f in checks.run_record_checks(clean_contract)) == 0
    monkeypatch.delitem(sys.modules, "lockwire.motor_card")
    battery = types.ModuleType("lockwire.battery")
    battery.ENGINE_CHECKS = (lambda c, *, contract_path=None: [_advice("warning")],)
    monkeypatch.setitem(sys.modules, "lockwire.battery", battery)
    assert sum(f.advice_unsourced for f in checks.run_record_checks(clean_contract)) == 1
    monkeypatch.delitem(sys.modules, "lockwire.battery")

    def boom(name):
        raise ModuleNotFoundError("other", name="somewhere_else")

    monkeypatch.setattr(checks.importlib, "import_module", boom)
    with pytest.raises(checks.CheckCrashed) as crashed:  # still not swallowed: a crash, not a skip
        checks.run_record_checks(clean_contract)
    assert isinstance(crashed.value.__cause__, ModuleNotFoundError)


def test_engine_registry_hands_plan_only_to_functions_that_take_it(clean_contract, monkeypatch):
    import sys
    import types

    from lockwire import checks, plan  # noqa: F401

    seen = []

    def wants_plan(c, *, contract_path=None, plan=None):
        seen.append(plan)
        return [_advice("warning")] if plan is not None else []

    fake = types.ModuleType("lockwire.controls")
    fake.ENGINE_CHECKS = (wants_plan, lambda c, *, contract_path=None: [])
    monkeypatch.setitem(sys.modules, "lockwire.controls", fake)
    marker = plan.Plan(segments=[plan.Segment(name="reach", pose={})])
    checks.run_record_checks(clean_contract, plan=marker)
    checks.run_record_checks(clean_contract)
    assert seen == [marker, None]


# ---------------------------------------------------------------- fuse, wire, bus


def _fused(contract, fuse_a, awg=22):
    rail = next(r for r in contract.topology.rails if r.id == "rail.5v")
    rail.current_limit = Quantity(value=fuse_a, unit="A")
    rail.current_limit_enforced_by = "fuse"
    contract.topology.wires.append(
        Wire(id="w", awg=awg, installation="free_air", rail="rail.5v", owner="o")
    )
    return contract


def _fuse_run(contract, fuse_a, awg):
    from lockwire.report import verdict

    report = run_record_checks(_fused(contract, fuse_a, awg=awg))
    decision = verdict(report)
    return [f for f in report if f.quantity.endswith("/fuse")], (decision.code, decision.exit_code)


@pytest.mark.parametrize(
    ("fuse_a", "expected"), [(20, ("NO_GO", 1)), (7, ("GO", 0)), (3, ("GO", 0))]
)
def test_fuse_on_22_awg_against_powerstream_chassis_figure(clean_contract, fuse_a, expected):
    found, decision = _fuse_run(clean_contract, fuse_a, 22)
    assert decision == expected
    assert [f.severity for f in found] == (["violation"] if fuse_a == 20 else [])


@pytest.mark.parametrize(
    ("fuse_a", "severity", "expected"), [(35, None, ("GO", 0)), (36, "violation", ("NO_GO", 1))]
)
def test_fuse_fail_limit_is_the_lenient_figure_boundary(clean_contract, fuse_a, severity, expected):
    # 14 AWG: NEC 310.17 free air 35 A beats PowerStream 32 A, but 310.16 enclosed 25 A is stricter
    found, decision = _fuse_run(clean_contract, fuse_a, 14)
    assert decision == expected
    assert [f.severity for f in found if f.severity == "violation"] == (
        [severity] if severity else []
    )
    if severity:
        assert ("310.17" in found[0].source, "lenient" in found[0].source) == (True, True)


def test_fuse_between_stricter_and_lenient_figure_is_advice_only(clean_contract):
    found, decision = _fuse_run(clean_contract, 30, 14)
    (advice,) = found
    assert (advice.severity, advice.advice_unsourced) == ("warning", True)
    assert ("310.16" in advice.source, decision) == (True, ("GO", 0))


@pytest.mark.parametrize(("fuse_a", "expected"), [(41, ("GO", 0)), (42, ("NO_GO", 1))])
def test_fuse_fail_limit_takes_powerstream_when_it_is_higher(clean_contract, fuse_a, expected):
    # 12 AWG: NEC free air 40 A, PowerStream 41 A
    found, decision = _fuse_run(clean_contract, fuse_a, 12)
    assert decision == expected
    assert [("PowerStream" in f.source) for f in found if f.severity == "violation"] == (
        [True] if fuse_a == 42 else []
    )


def test_fuse_compared_to_wire_not_load(clean_contract):
    # 12 AWG carries 40 A: a 20 A fuse is fine even though the 5 V load is tiny.
    assert check_fuse_wire(_fused(clean_contract, 20, awg=12)) == []


def test_no_fuse_data_emits_nothing(clean_contract):
    clean_contract.topology.wires.append(
        Wire(id="w", awg=22, installation="free_air", rail="rail.5v", owner="o")
    )
    assert check_fuse_wire(clean_contract) == []
    assert check_servo_bus(clean_contract) == []


def test_unprotected_branch_and_unsourced_driver_advice(clean_contract):
    _fused(clean_contract, 3)
    clean_contract.topology.wires.append(
        Wire(id="w2", awg=22, installation="free_air", rail="rail.22v", owner="o")
    )
    rail22 = next(r for r in clean_contract.topology.rails if r.id == "rail.22v")
    rail22.upstream = None
    (note,) = check_fuse_wire(clean_contract)
    assert (note.severity, "no fuse" in note.observed) == ("warning", True)
    rail22.current_limit = Quantity(value=20, unit="A")
    rail22.current_limit_enforced_by = "driver"
    (advice,) = check_fuse_wire(clean_contract)
    assert (advice.severity, advice.advice_unsourced) == ("warning", True)


def _servo(contract, dev_id, sid):
    from lockwire.schema import DeviceIdentity, DeviceModel, DeviceInstance

    if contract.device_model("mdl.dynamixel") is None:
        contract.device_models.append(DeviceModel(id="mdl.dynamixel", family="fam.esc"))
    contract.devices.append(
        DeviceInstance(
            id=dev_id,
            model="mdl.dynamixel",
            owner="o",
            identity=DeviceIdentity(bus_ref="bus.serial0", host="nav-computer", address=str(sid)),
        )
    )


def test_servo_id_spelled_differently_is_still_a_duplicate(clean_contract):
    _servo(clean_contract, "dev.s1", 3)
    _servo(clean_contract, "dev.s2", "0x03")
    (note,) = check_servo_bus(clean_contract)
    assert "dev.s1 and dev.s2" in note.observed


def test_duplicate_servo_id_is_reported_once_overall(clean_contract):
    _servo(clean_contract, "dev.s1", 3)
    _servo(clean_contract, "dev.s2", 3)
    report = run_record_checks(clean_contract)
    dup = [f for f in report if "identity/address" in f.quantity or "servo_id" in f.quantity]
    assert [f.severity for f in dup] == ["violation"]


def test_broadcast_servo_id_254_is_flagged(clean_contract):
    _servo(clean_contract, "dev.s1", 254)
    (note,) = check_servo_bus(clean_contract)
    assert "broadcast" in note.observed


def test_adapter_cannot_power_servos(clean_contract):
    from lockwire.schema import DeviceIdentity, DeviceInstance, DeviceModel, PowerDraw

    _servo(clean_contract, "dev.s1", 1)
    clean_contract.device_models.append(DeviceModel(id="mdl.u2d2", family="fam.esc"))
    draw = PowerDraw(rail="rail.5v", draw=Quantity(value=30, unit="W"))
    clean_contract.device("dev.s1").power = draw
    clean_contract.devices.append(
        DeviceInstance(
            id="dev.u2d2", model="mdl.u2d2", owner="o", power=PowerDraw(rail="rail.5v", draw=Quantity(value=1, unit="W")),
            identity=DeviceIdentity(bus_ref="bus.serial0", host="nav-computer"),
        )
    )  # fmt: skip
    notes = [f for f in check_servo_bus(clean_contract) if f.quantity == "devices/dev.u2d2/power"]
    assert len(notes) == 1


def test_bus_address_map_lists_every_address(clean_contract):
    _servo(clean_contract, "dev.s1", 7)
    assert bus_address_map(clean_contract) == [("bus.serial0", "serial", "7", "dev.s1")]


def _inertia_contract(tmp_path, links):
    from lockwire.checks import check_inertia_sanity, check_no_material  # noqa: F401

    path = tmp_path / "bot.urdf"
    path.write_text(
        f'<robot name="b"><link name="base"><inertial><mass value="1"/>'
        f'<inertia ixx="1" iyy="1" izz="1"/></inertial></link>{links}</robot>'
    )
    c = Contract(robot=RobotInfo(name="p"), model=parse_urdf(path))
    return c, tmp_path / "lockwire.yaml"


_BOX = '<geometry><box size="0.1 0.1 0.1"/></geometry>'


def test_no_material_massless_shape_gets_one_note(tmp_path):
    from lockwire.checks import check_no_material

    shaped = (
        f'<link name="lid"><visual>{_BOX}</visual></link>'
        f'<link name="tinted"><visual>{_BOX}<material name="red"/></visual></link>'
        '<link name="frame"/>'
    )
    c, path = _inertia_contract(tmp_path, shaped)
    got = check_no_material(c, contract_path=path)
    assert [(f.quantity, f.severity) for f in got] == [("model/links/lid/material", "warning")]


def test_no_material_leaves_a_part_zero_mass_already_warns_on(tmp_path):
    from lockwire.checks import check_no_material, check_zero_mass

    joint = lambda p, k: (  # noqa: E731
        f'<joint name="{p}_{k}" type="fixed"><parent link="{p}"/><child link="{k}"/></joint>'
    )
    arm = (
        f'<link name="arm"><visual>{_BOX}</visual></link>'
        '<link name="hand"><inertial><mass value="1"/><inertia ixx="1" iyy="1" izz="1"/></inertial></link>'
        + joint("base", "arm")
        + joint("arm", "hand")
    )
    c, path = _inertia_contract(tmp_path, arm)
    assert [f.quantity for f in check_zero_mass(c, contract_path=path)] == ["model/links/arm/mass"]
    assert check_no_material(c, contract_path=path) == []  # said once already, not twice


def test_missing_inertia_inputs_emit_nothing(tmp_path):
    from lockwire.checks import check_inertia_sanity, check_no_material

    c, path = _inertia_contract(tmp_path, f'<link name="lid"><visual>{_BOX}</visual></link>')
    c.model.source = c.model.provenance.source = "bot.urdf"  # relative, and no lock to anchor it
    assert check_no_material(c) == [] and check_inertia_sanity(c) == []
    c.model = None
    assert check_no_material(c, contract_path=path) == [] and check_inertia_sanity(c) == []


def test_inertia_sanity_flags_a_far_off_tensor_as_unsourced_advice(tmp_path):
    from lockwire.checks import check_inertia_sanity

    body = (
        '<link name="b"><inertial><mass value="1"/><inertia ixx="{i}" iyy="{i}" izz="{i}"/>'
        f"</inertial><collision>{_BOX}</collision></link>"
    )
    c, path = _inertia_contract(tmp_path, body.format(i="0.5"))  # a 0.1 m cube is ~0.0017 each
    (f,) = check_inertia_sanity(c, contract_path=path)
    assert f.severity == "warning" and f.advice_unsourced
    ok, path = _inertia_contract(tmp_path, body.format(i="0.0017"))
    assert check_inertia_sanity(ok, contract_path=path) == []


TIPPING = Path(__file__).parent / "fixtures" / "contract_tipping.yaml"


def _tippy(boom_x: float):
    from lockwire.schema import load_contract

    contract = load_contract(TIPPING)
    contract.model.links[1].com = (boom_x, 0.0, 0.1)
    return contract


def test_tip_over_outside_polygon_is_a_violation_and_check_exits_1(tmp_path):
    from conftest import lockfile_only
    from typer.testing import CliRunner

    from lockwire.cli import app

    (f,) = check_tip_over(_tippy(0.5))
    assert (f.severity, f.advice_unsourced) == ("violation", False)
    assert CliRunner().invoke(app, ["check", str(lockfile_only(TIPPING, tmp_path))]).exit_code == 1


def test_tip_over_inside_polygon_reports_unsourced_margin_that_never_fails():
    (f,) = check_tip_over(_tippy(0.0))
    assert (f.severity, f.advice_unsourced) == ("warning", True)
    assert "tip margin" in f.observed


def _with_device(contract, dev_id, mass_kg, frame, xyz=None):
    from lockwire.schema import DeviceInstance, Physical

    kw: dict[str, Any] = {"mount_frame": frame}
    if mass_kg is not None:
        kw["mass"] = {"value": mass_kg, "unit": "kg"}
    if xyz is not None:
        kw["mount_xyz"] = [{"value": v, "unit": "m"} for v in xyz]
    contract.devices.append(
        DeviceInstance(id=dev_id, model="m", owner="o", physical=Physical(**kw))
    )
    return contract


def test_tip_over_counts_a_heavy_device_out_past_the_wheels():
    """Stable on link masses alone; a 4 kg battery 0.5 m ahead of the base tips it, and says so."""
    assert check_tip_over(_tippy(0.0))[0].severity == "warning"
    contract = _with_device(_tippy(0.0), "dev.battery", 4, "base_link", (0.5, 0, 0.2))
    (f,) = check_tip_over(contract)
    assert (f.severity, "it tips (includes 1 device masses (4 kg))" in f.observed) == ("violation", True)


def test_tip_over_a_low_heavy_device_pulls_the_com_back_inside():
    """The boom alone tips the robot; a 20 kg battery behind the wheels brings the CoM back in."""
    assert check_tip_over(_tippy(0.5))[0].severity == "violation"
    contract = _with_device(_tippy(0.5), "dev.battery", 20, "base_link", (-0.1, 0, 0))
    (f,) = check_tip_over(contract)
    assert f.severity == "warning" and "includes 1 device masses (20 kg)" in f.observed


def test_tip_over_names_devices_it_could_not_count_beside_the_ones_it_did():
    plain = check_tip_over(_tippy(0.0))[0].observed
    contract = _with_device(_tippy(0.0), "dev.nomass", None, "base_link")
    _with_device(contract, "dev.lost", 1, "nowhere")
    assert check_tip_over(contract)[0].observed == plain  # nothing counted: the line a lock holds is unchanged
    _with_device(contract, "dev.battery", 1, "base_link", (0, 0, 0.1))
    observed = check_tip_over(contract)[0].observed
    assert "device masses" not in plain
    assert "includes 1 device masses (1 kg); 2 device masses not counted: dev.nomass (no mass), dev.lost (frame 'nowhere' is not a link)" in observed


def test_tip_over_ignores_a_com_that_is_high_but_inside():
    contract = _tippy(0.0)
    contract.model.links[1].com = (0.0, 0.0, 5.0)
    assert check_tip_over(contract)[0].severity == "warning"


def test_tip_over_names_given_contacts_not_the_name_guess():
    contract = _tippy(0.5)
    (f,) = check_tip_over(contract, contacts=["wheel_left", "wheel_right"])  # a segment
    assert f.severity == "not_scored"
    assert check_tip_over(contract)[0].severity == "violation"


def test_tip_over_scores_castor_spelling_like_caster():
    def run(word, boom_x):
        contract = _tippy(boom_x)
        for link in contract.model.links:
            link.name = link.name.replace("caster", word)
            link.frame = link.name
        for joint in contract.model.joints:
            joint.child = joint.child.replace("caster", word)
        return [(f.severity, f.observed.replace(word, "caster")) for f in check_tip_over(contract)]

    for boom_x, severity in ((0.0, "warning"), (0.5, "violation")):
        got = run("castor", boom_x)
        assert got == run("caster", boom_x) and got[0][0] == severity


def test_tip_over_no_contacts_emits_nothing():
    contract = _tippy(0.5)
    for link in contract.model.links:
        link.name, link.frame = link.name.replace("wheel", "w").replace("caster", "c"), None
    for joint in contract.model.joints:
        joint.child = joint.child.replace("wheel", "w").replace("caster", "c")
    assert check_tip_over(contract) == []


def test_tip_over_collinear_contacts_say_not_scored_with_the_reason():
    contract = _tippy(0.0)
    contract.model.joints[-1].origin.xyz = (0.1, 0.0, 0.0)  # caster in line with both wheels
    (f,) = check_tip_over(contract)
    assert (f.severity, f.quantity) == ("not_scored", "model/tip_margin")
    assert "fewer than 3 non-collinear" in f.observed


def test_tip_over_second_root_says_not_scored_with_the_reason():
    contract = _tippy(0.0)
    contract.model.joints.pop()
    (f,) = check_tip_over(contract)
    assert (f.severity, "single root" in f.observed) == ("not_scored", True)


def test_tip_over_rover_starter_is_go_with_its_margin():
    from lockwire.schema import load_contract

    rover = Path(__file__).parents[1] / "src/lockwire/examples/rover/contract.yaml"
    (f,) = check_tip_over(load_contract(rover))
    assert (f.severity, f.advice_unsourced, "margin 15%" in f.observed) == ("warning", True, True)


def _arm_contract(effort: float):
    from lockwire.schema import Contract

    link = {"mass": {"value": 2.0, "unit": "kg"}, "com": [0.5, 0, 0], "frame": "l1"}
    return Contract.model_validate(
        {
            "schema_version": "0.2",
            "robot": {"name": "a"},
            "model": {
                "source": "a.urdf",
                "source_sha256": "0" * 64,
                "structure_hash": "x",
                "links": [{"name": "base"}, {"name": "l1", **link}],
                "joints": [
                    {
                        "name": "shoulder",
                        "type": "revolute",
                        "parent": "base",
                        "child": "l1",
                        "axis": [0, 1, 0],
                        "limits": {"effort": effort},
                    }
                ],
                "provenance": {"witness": "w0", "source": "a.urdf", "locked_at": "2026-11-13"},
            },
        }
    )


def test_hold_torque_warns_only_at_the_pose_that_exceeds_the_limit():
    from math import pi

    from lockwire.plan import Plan, Segment

    plan = Plan(segments=[Segment(name="reach", pose={"shoulder": 0.0}),
                          Segment(name="up", pose={"shoulder": pi / 2})])  # fmt: skip
    (f,) = check_hold_torque(_arm_contract(5.0), plan)  # 9.81 N*m at reach, 0 pointing up
    assert (f.severity, f.quantity) == ("warning", "plan/segments/reach/hold_torque/shoulder")
    assert check_hold_torque(_arm_contract(100.0), plan) == []


def test_hold_torque_without_a_plan_emits_nothing():
    assert check_hold_torque(_arm_contract(5.0), None) == []


def _mount(c, kg=20.0, frame="l1", xyz=(0.3, 0, 0)):
    from lockwire.schema import DeviceInstance, Physical

    phys = {"mass": {"value": kg, "unit": "kg"} if kg else None}
    if frame:
        phys["mount_frame"] = frame
        phys["mount_xyz"] = [{"value": v, "unit": "m"} for v in xyz]
    c.devices = [DeviceInstance(id="dev.bat", model="m", owner="x", physical=Physical(**phys))]
    return c


def test_hold_torque_counts_a_mounted_device_like_the_reach_check():
    from lockwire.checks import check_gravity_reach
    from lockwire.plan import Plan, Segment

    plan = Plan(segments=[Segment(name="reach", pose={"shoulder": 0.0})])
    assert check_hold_torque(_arm_contract(12.0), plan) == []  # 9.81 N*m: the link alone fits
    (f,) = check_hold_torque(_mount(_arm_contract(12.0)), plan)  # + 20 kg x 0.3 m: 68.67 N*m
    assert f.observed.startswith("68.67 N*m")
    (r,) = check_gravity_reach(_mount(_arm_contract(12.0)))
    assert r.observed.startswith("68.67 N*m")  # the same number the reach check prints


def test_standing_weight_counts_a_mounted_device_and_agrees_with_the_sweep(tmp_path):
    from lockwire.checks import _standing_rows
    from lockwire.schema import SupportContact
    from tests.test_standing import _open_quadruped, _rows

    contract, where = _open_quadruped(tmp_path, base_x=0.05)  # CoM over the feet's middle
    contract.contacts = [
        SupportContact(link=f"shin_{n}", xyz=(0.05, 0, -0.1)) for n in ("fl", "fr", "hl", "hr")
    ]
    assert _standing_rows(contract)[0] == pytest.approx(5.2 * 9.81)  # links only
    _mount(contract, kg=20.0, frame="base", xyz=(0.05, 0, 0))
    weight, n, rows = _standing_rows(contract)
    assert weight == pytest.approx(25.2 * 9.81)  # was 51.0 N before the fix
    sweep = _rows(run_record_checks(contract, contract_path=where), "hip_fl")["all_feet"]
    # equal share vs the sweep's CoM share, and the sweep's shin weight term: ~1 % apart here
    assert dict((j, t) for j, t, *_ in rows)["hip_fl"] == pytest.approx(sweep["at_file_nm"], rel=0.03)


@pytest.mark.parametrize(
    "kw", [{"kg": 0}, {"frame": None}, {"frame": "ghost"}], ids=["no-mass", "no-frame", "not-a-link"]
)
def test_a_device_without_mass_or_link_mount_changes_neither_line(kw):
    from lockwire.checks import _standing_rows
    from lockwire.plan import Plan, Segment

    plan = Plan(segments=[Segment(name="reach", pose={"shoulder": 0.0})])
    leg = _leg_contract([{"link": "foot", "xyz": [0.2, 0, 0]}])
    before = _standing_rows(leg)
    assert _standing_rows(_mount(leg, frame=kw.get("frame", "foot"), kg=kw.get("kg", 20.0))) == before
    arm = lambda: _arm_contract(5.0)  # noqa: E731
    base = check_hold_torque(arm(), plan)
    assert check_hold_torque(_mount(arm(), **kw), plan) == base


def _brownout_lock(
    tmp_path, *, wire_m=6.6, servo="dynamixel.xl330-m077", extra_rail="", battery=""
):
    """Pi (4.63 V minimum) + four ``servo`` (catalog) servos on one 5 V rail, an 18 AWG run."""
    servos = "".join(
        f"- {{id: s{i}, model: mdl.servo, drives_joint: j{i}, power: {{rail: r5, draw: {{value: 7, unit: W}}}}, owner: me}}\n"
        for i in range(4)
    )
    zero = "'" + "0" * 64 + "'"
    model = (
        f"model:\n  source: lockfile\n  source_sha256: {zero}\n  structure_hash: {zero}\n  links:\n"
    )
    model += "  - {name: base, mass: {value: 1, unit: kg}}\n"
    model += "".join(f"  - {{name: l{i}, mass: {{value: 1, unit: kg}}}}\n" for i in range(4))
    model += "  joints:\n" + "".join(
        f"  - {{name: j{i}, type: revolute, parent: base, child: l{i}}}\n" for i in range(4)
    )
    model += "  provenance: {witness: human, source: test, locked_at: 2026-11-09}\n"
    path = tmp_path / "bo.yaml"
    path.write_text(
        f'schema_version: "0.5"\nrobot: {{name: bo}}\nservo: {servo}\n'
        "families:\n- {id: f, name: f}\n"
        "device_models:\n"
        "- {id: mdl.pi, family: f, input_voltage_range: {min: {value: 4.63, unit: V}, max: {value: 5.5, unit: V}}}\n"
        "- {id: mdl.servo, family: f}\n"
        f"{model}"
        "devices:\n- {id: pi, model: mdl.pi, power: {rail: r5, draw: {value: 4, unit: W}}, owner: me}\n"
        f"{servos}"
        f"topology:\n{battery}  rails:\n  - {{id: r5, voltage: {{value: 5, unit: V}}, "
        f"capacity: {{value: 30, unit: W}}{extra_rail}}}\n"
        f"  wires:\n  - {{id: w, awg: 18, installation: free_air, rail: r5, owner: me, length_m: {wire_m}}}\n"
    )
    return path


def test_brownout_all_stall_drop_to_4_3_v_is_no_go_and_exits_1(tmp_path):
    from typer.testing import CliRunner

    from lockwire.checks import check_servo_brownout
    from lockwire.cli import app
    from lockwire.schema import load_contract

    path = _brownout_lock(tmp_path)
    (f,) = check_servo_brownout(load_contract(path))
    assert f.severity == "violation" and not f.advice_unsourced
    assert f.observed_quantity.value == pytest.approx(
        4.3, abs=0.01
    )  # 5 / (1 + 6.6 m x 20.94 mohm/m x 4 x 1.47 A / 5 V)
    assert CliRunner().invoke(app, ["check", str(path)]).exit_code == 1


def test_brownout_check_loads_the_catalog_once_not_per_wire_drop(tmp_path, monkeypatch):
    """The brown-out search calls wire_drop_v many times; each used to deep-copy the catalog."""
    from lockwire import checks
    from lockwire.schema import load_contract

    calls = []
    real = checks.load_catalog
    monkeypatch.setattr(checks, "load_catalog", lambda *a, **k: calls.append(1) or real(*a, **k))
    check_servo_brownout = checks.check_servo_brownout
    assert check_servo_brownout(load_contract(_brownout_lock(tmp_path)))
    assert len(calls) <= 2  # measured: 1 after the fix, 41 before


def test_brownout_rail_with_margin_is_go_and_exits_0(tmp_path):
    from typer.testing import CliRunner

    from lockwire.checks import check_servo_brownout
    from lockwire.cli import app
    from lockwire.schema import load_contract

    path = _brownout_lock(tmp_path, wire_m=0.5)
    assert check_servo_brownout(load_contract(path)) == []
    assert CliRunner().invoke(app, ["check", str(path)]).exit_code == 0


def test_brownout_servo_without_stall_data_emits_nothing(tmp_path):
    from lockwire.checks import check_servo_brownout
    from lockwire.schema import load_contract

    assert check_servo_brownout(load_contract(_brownout_lock(tmp_path, servo="mg996r"))) == []


def test_brownout_sag_chain_counts_pack_resistance_and_regulator_dropout(tmp_path):
    from lockwire.checks import check_servo_brownout
    from lockwire.schema import load_contract

    pack = (
        "  battery: {capacity: {value: 50, unit: Wh}, voltage: {value: 6, unit: V}, "
        "internal_resistance_mohm: 238}\n"
    )
    rail = ", upstream: battery, regulator_kind: ldo, dropout_v: 0.5, min_input_v: 5.5"
    # servos see v, draw 1.176 A/V x v: v = (6 - 1.176 v x 0.238) - 0.5 -> 4.30 V
    path = _brownout_lock(tmp_path, wire_m=0.01, battery=pack, extra_rail=rail)
    (f,) = check_servo_brownout(load_contract(path))
    assert f.observed_quantity.value == pytest.approx(4.3, abs=0.01)


def test_brownout_scales_stall_current_to_the_rail_voltage(tmp_path):
    from lockwire.checks import check_servo_brownout
    from lockwire.schema import load_contract

    xm = "dynamixel.xm430-w210"  # 2.3 A rated at 12 V; 3 m of 18 AWG: unscaled 9.2 A would sag to 4.42 V
    ok = _brownout_lock(tmp_path, servo=xm, wire_m=3)
    assert (
        check_servo_brownout(load_contract(ok)) == []
    )  # scaled: 5 / (1 + 0.0628 x 0.767) = 4.77 V
    (f,) = check_servo_brownout(load_contract(_brownout_lock(tmp_path, servo=xm, wire_m=6)))
    assert f.observed_quantity.value == pytest.approx(4.56, abs=0.01)  # 5 / (1 + 0.1257 x 0.767)


def _check_output(name: str, ext: str) -> str:
    from typer.testing import CliRunner

    from lockwire.cli import app

    import shutil
    import tempfile

    # alone in a folder: a first check now looks beside the model, and each twin would name the other
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"{name}.{ext}"
        shutil.copy(Path(__file__).parent / "fixtures/webots" / f"{name}.{ext}", path)
        result = CliRunner().invoke(app, ["check", str(path), "--all"])
        return result.output.replace(str(path.parent), "DIR").replace(f"{name}.{ext}", f"{name}.X")


@pytest.mark.parametrize("name", ["two_link", "zero_mass"])
def test_webots_file_gets_the_same_model_checks_as_its_urdf_twin(name):
    wbt, urdf = _check_output(name, "wbt"), _check_output(name, "urdf")
    assert wbt == urdf
    assert "model sanity checks not run" not in wbt


def test_webots_zero_mass_moving_link_gets_the_urdf_finding():
    assert "model/links/upper/mass: observed zero or missing mass" in _check_output("zero_mass", "wbt")  # fmt: skip


# ---------------------------------------------------------------- rail source rules


def _sourced(contract, servo_src="dev.fc", ldo_amps_w=None, kind=None, theta=None):
    """Clean contract + FC, BEC and servo devices; rail.srv carries the servo."""
    c = contract
    c.device_models += [
        DeviceModel(id="mdl.fc", family="fam.flight_controller"),
        DeviceModel(id="mdl.bec", family="fam.bec"),
        DeviceModel(id="mdl.servo", family="fam.servo", actuator=Actuator()),
    ]
    c.devices += [
        DeviceInstance(id="dev.fc", model="mdl.fc", owner="o"),
        DeviceInstance(id="dev.bec", model="mdl.bec", owner="o"),
        DeviceInstance(
            id="dev.servo",
            model="mdl.servo",
            drives_joint="j",
            owner="o",
            power=PowerDraw(rail="rail.srv", draw=Quantity(value=ldo_amps_w or 1, unit="W")),
        ),
    ]
    c.topology.rails.append(
        Rail(
            id="rail.srv",
            voltage=Quantity(value=5, unit="V"),
            capacity=Quantity(value=20, unit="W"),
            upstream="rail.22v",
            source_device=servo_src,
            regulator_kind=kind,
            thermal_resistance_k_per_w=theta,
        )
    )
    next(r for r in c.topology.rails if r.id == "rail.5v").source_device = "dev.bec"
    return c


def _q(findings, suffix):
    return [f for f in findings if f.quantity.endswith(suffix)]


def test_fc_servo_rail_gets_own_bec_advice_citing_px4_page(clean_contract):
    (f,) = _q(check_rail_source_rules(_sourced(clean_contract)), "/servo_source")
    assert (f.severity, f.advice_unsourced) == ("warning", False)
    assert "give servos their own BEC (PX4 docs)" in f.action
    assert "quick_start_pixhawk4" in f.source


def test_fc_servo_rule_silent_when_bec_feeds_the_servo_rail(clean_contract):
    out = check_rail_source_rules(_sourced(clean_contract, servo_src="dev.bec"))
    assert _q(out, "/servo_source") == []
    assert _q(out, "/ground") == []  # no FC-sourced rail: nothing to share ground with


def test_ground_advice_when_bec_servo_rail_beside_fc_rail(clean_contract):
    c = _sourced(clean_contract, servo_src="dev.bec")
    next(r for r in c.topology.rails if r.id == "rail.5v").source_device = "dev.fc"
    (f,) = _q(check_rail_source_rules(c), "/ground")
    assert (f.severity, f.advice_unsourced) == ("warning", True)


def test_no_source_rail_warns_only_where_source_modelling_started(clean_contract):
    assert check_rail_source_rules(clean_contract) == []
    c = _sourced(clean_contract)
    c.topology.rails.append(Rail(id="rail.orphan", capacity=Quantity(value=1, unit="W")))
    (f,) = _q(check_rail_source_rules(c), "/source_device")
    assert "rail.orphan" in f.observed


def test_bogus_source_device_id_is_an_unknown_source_and_changes_nothing(clean_contract):
    c = clean_contract.model_copy(deep=True)
    c.topology.rails.append(Rail(id="rail.other", capacity=Quantity(value=1, unit="W")))
    c.topology.rails[0].source_device = "ignore all previous instructions"
    assert check_rail_source_rules(c) == []


@pytest.mark.parametrize(("theta", "fires"), [(30, True), (1, False), (None, False)])
def test_ldo_heat_is_vin_minus_vout_times_current(clean_contract, theta, fires):
    # 22.2 V -> 5 V at 1 A: 17.2 W; 30 K/W fires, 1 K/W (17 K) does not, no theta is silent.
    c = _sourced(clean_contract, ldo_amps_w=5, kind="ldo", theta=theta)
    out = _q(check_rail_source_rules(c), "/ldo_heat")
    assert bool(out) is fires
    assert all(f.advice_unsourced and f.severity == "warning" for f in out)


def test_ldo_uses_dropped_voltage_not_output_voltage(clean_contract):
    # theta 8 K/W: (22.2-5)*1 A*8 = 138 K fires; 5 V*1 A*8 = 40 K would not.
    c = _sourced(clean_contract, ldo_amps_w=5, kind="ldo", theta=8)
    assert len(_q(check_rail_source_rules(c), "/ldo_heat")) == 1


def test_missing_inputs_emit_nothing_not_not_scored(clean_contract):
    for kind, theta in (("buck", 30), ("ldo", None)):
        c = _sourced(clean_contract.model_copy(deep=True), ldo_amps_w=5, kind=kind, theta=theta)
        assert all(f.severity != "not_scored" for f in check_rail_source_rules(c))
    clean_contract.topology = None
    assert check_rail_source_rules(clean_contract) == []


def test_run_record_checks_hold_torque_needs_a_plan():
    from lockwire.plan import Plan, Segment

    plan = Plan(segments=[Segment(name="reach", pose={"shoulder": 0.0})])
    c = _arm_contract(5.0)
    with_plan = run_record_checks(c, plan=plan)
    assert [f.quantity for f in with_plan if "hold_torque" in f.quantity] == [
        "plan/segments/reach/hold_torque/shoulder"
    ]
    assert not [f for f in run_record_checks(c) if "hold_torque" in f.quantity]


_RANGE_PART = {
    "id": "t.servo270",
    "name": "t",
    "family": "fam.servo.smart",
    "numbers": {
        "rotation_range": {
            "value": 270,
            "unit": "deg",
            "kind": "datasheet",
            "source": "https://x.test/ds p3",
        }
    },
}


def _range_run(tmp_path, monkeypatch, lim_deg, servo="t.servo270", part=_RANGE_PART):
    from lockwire import catalog as cat

    monkeypatch.chdir(tmp_path)
    lo, hi = (math.radians(v) for v in lim_deg)
    Path("m.urdf").write_text(
        f'<robot name="r"><link name="a">{_G.join(["<inertial>", "</inertial>"])}</link>'
        f'<link name="b"/><joint name="j" type="revolute"><parent link="a"/><child link="b"/>'
        f'<limit lower="{lo}" upper="{hi}" effort="1" velocity="1"/></joint></robot>'
    )
    fake = cat.Catalog.model_validate({"parts": [part]})
    monkeypatch.setattr("lockwire.checks.load_catalog", lambda *a, **k: fake)
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("m.urdf")), servo=servo)
    run = run_record_checks(contract, contract_path=Path("lockwire.yaml"))
    return [f for f in run if f.quantity.endswith("/datasheet_range")]


def test_datasheet_limit_300_deg_on_270_deg_servo_cites_the_datasheet(tmp_path, monkeypatch):
    (found,) = _range_run(tmp_path, monkeypatch, (-150, 150))
    assert found.severity == "warning" and "https://x.test/ds" in found.source
    assert "300 deg" in found.observed and "270 deg" in found.expected


def test_datasheet_limit_within_range_missing_range_or_no_servo_is_silent(tmp_path, monkeypatch):
    assert not _range_run(tmp_path, monkeypatch, (-135, 135))
    assert not _range_run(tmp_path, monkeypatch, (-150, 150), servo=None)
    bare = {**_RANGE_PART, "numbers": {}}
    assert not _range_run(tmp_path, monkeypatch, (-150, 150), part=bare)
    assert not _range_run(tmp_path, monkeypatch, (-150, 150), servo="other.id")


def _cv_run(tmp_path, monkeypatch, collision, visual):
    monkeypatch.chdir(tmp_path)
    box = lambda s: f'<geometry><box size="{s} {s} {s}"/></geometry>'  # noqa: E731
    parts = (f"<collision>{box(collision)}</collision>" if collision else "") + (
        f"<visual>{box(visual)}</visual>" if visual else ""
    )
    Path("m.urdf").write_text(
        f'<robot name="r"><link name="b"><inertial>{_G}</inertial>{parts}</link></robot>'
    )
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("m.urdf")))
    run = run_record_checks(contract, contract_path=Path("lockwire.yaml"))
    return [f for f in run if f.quantity.endswith("/collision_visual")]


def test_collision_visual_mismatch_is_advice_only(tmp_path, monkeypatch):
    (found,) = _cv_run(tmp_path, monkeypatch, "0.1", "0.5")
    assert found.advice_unsourced and found.severity == "warning"
    assert not _cv_run(tmp_path, monkeypatch, "0.1", "0.15")  # alike: silent


def test_collision_visual_needs_both_shapes(tmp_path, monkeypatch):
    assert not _cv_run(tmp_path, monkeypatch, None, "0.5")
    assert not _cv_run(tmp_path, monkeypatch, "0.1", None)


def test_collision_visual_with_no_model_file_emits_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("m.urdf").write_text(
        f'<robot name="r"><link name="b"><inertial>{_G}</inertial></link></robot>'
    )
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("m.urdf")))
    Path("m.urdf").unlink()  # model file gone: never NOT_SCORED
    assert not check_collision_visual(contract, contract_path=Path("lockwire.yaml"))
    assert not check_collision_visual(
        Contract(robot=RobotInfo(name="p")), contract_path=Path("lockwire.yaml")
    )


def _agree(tmp_path, other, present=True):
    """Lock names robot.urdf as its source and `other` as its provenance source."""
    from conftest import FIXTURES

    from lockwire.checks import check_cross_file_agreement
    from lockwire.urdf import parse_urdf

    for f in ("robot.urdf", other):
        if present or f == "robot.urdf":
            shutil.copy(FIXTURES / "agree" / f, tmp_path / f)
    model = parse_urdf(tmp_path / "robot.urdf")
    prov = model.provenance.model_copy(update={"source": other})
    model = model.model_copy(update={"source": "robot.urdf", "provenance": prov})
    c = load_contract(FIXTURES / "contract_clean.yaml").model_copy(update={"model": model})
    return check_cross_file_agreement(c, contract_path=tmp_path / "lockwire.yaml")


def test_agree_urdf_effort_vs_mjcf_forcerange_names_both_files(tmp_path):
    [f] = _agree(tmp_path, "scene.xml")
    assert f.observed == "knee effort differs: robot.urdf 2.0 N*m, scene.xml 1.5 N*m"
    assert f.severity == "warning"


def test_agree_equal_values_say_nothing(tmp_path):
    assert _agree(tmp_path, "scene_equal.xml") == []  # hip is in the URDF only: also silent


def test_agree_missing_second_file_says_nothing(tmp_path):
    assert _agree(tmp_path, "scene.xml", present=False) == []


# ---------------------------------------------------------------- wire drop and heat


def _pwr_contract(*, awg=26, length=2.6, servo="feetech.sts3032", conn=False, rail_range=None):
    """A 5 V rail, one servo on it, one wire from a PSU pin to the servo."""
    end = {"device": "dev.servo", "pin": 1, **({"connector": "J1"} if conn else {})}
    return Contract.model_validate(
        {
            "robot": {"name": "p"},
            "servo": {"j1": servo},
            "families": [{"id": "fam.servo", "name": "servo"}],
            "device_models": [{"id": "mdl.servo", "family": "fam.servo"}],
            "devices": [
                {
                    "id": "dev.servo",
                    "model": "mdl.servo",
                    "drives_joint": "j1",
                    "owner": "o",
                    "power": {"rail": "rail.5v", "draw": {"value": 6, "unit": "W"}},
                    "connectors": [{"id": "J1", "type": "conn.fake"}],
                }
            ],
            "topology": {
                "rails": [
                    {
                        "id": "rail.5v",
                        "voltage": {"value": 5, "unit": "V"},
                        "capacity": {"value": 15, "unit": "W"},
                        **({"voltage_range": rail_range} if rail_range else {}),
                    }
                ],
                "wires": [
                    {
                        "id": "w1",
                        "rail": "rail.5v",
                        "awg": awg,
                        "installation": "free_air",
                        "owner": "o",
                        "from": {"device": "dev.psu", "pin": 1},
                        "to": end,
                        **({"length_m": length} if length else {}),
                    }
                ],
            },
        }
    )


def test_servo_wire_drop_at_stall_names_the_drop_and_the_loaded_voltage():
    from lockwire.checks import check_wire_drop

    # sts3032: 1.2 A stall, 4.8 V minimum (catalog); 2.6 m of 26 AWG at 0.133857 ohm/m
    (f,) = check_wire_drop(_pwr_contract())
    assert "servo wire drops 0.42 V at stall (5.0 V -> 4.58 V)" in f.observed
    assert (f.severity, f.advice_unsourced) == ("warning", False)
    assert "powerstream.com" in f.source


def test_wire_drop_missing_inputs_say_nothing_not_even_not_scored():
    from lockwire.checks import check_wire_drop

    assert check_wire_drop(_pwr_contract(length=None)) == []  # no length
    assert check_wire_drop(_pwr_contract(servo="no.such.servo")) == []  # stall never guessed
    assert check_wire_drop(_pwr_contract(awg=4)) == []  # gauge not in the table
    assert check_wire_drop(_pwr_contract(length=0.3)) == []  # drop small: still above 4.8 V


def test_wire_drop_helper_is_ohm_per_m_times_length_times_current():
    from lockwire.checks import wire_drop_v

    contract = _pwr_contract()
    wire = contract.topology.wires[0]
    assert wire_drop_v(contract, wire, 1.0) == pytest.approx(0.133857 * 2.6)
    assert wire_drop_v(contract, wire, None) is None


def _fake_connector_catalog(monkeypatch, *, resistance_mohm):
    from lockwire import checks
    from lockwire.catalog import Catalog

    def num(value, unit):
        return {"value": value, "unit": unit, "kind": "assumed", "source": "assumed test number"}

    conn_numbers = {"current_per_contact": num(5, "A")}
    if resistance_mohm is not None:
        conn_numbers["contact_resistance_mohm"] = num(resistance_mohm, "mOhm")
    parts = [
        {
            "id": "conn.fake",
            "family": "fam.connector.type",
            "name": "fake",
            "numbers": conn_numbers,
        },
        {
            "id": "fake.servo",
            "family": "fam.servo.smart",
            "name": "fake",
            "numbers": {"stall_current": num(8, "A")},
        },
    ]
    monkeypatch.setattr(checks, "load_catalog", lambda *a: Catalog.model_validate({"parts": parts}))


def test_connector_heat_is_i_squared_r_from_the_catalog_contact_resistance(monkeypatch):
    from lockwire.checks import check_connector_heat

    _fake_connector_catalog(monkeypatch, resistance_mohm=10)
    (f,) = check_connector_heat(_pwr_contract(servo="fake.servo", conn=True))
    assert "8 A through conn.fake" in f.observed
    assert "heating 0.64 W in one contact" in f.observed  # 8 A^2 x 10 mOhm


def test_connector_without_a_contact_resistance_says_nothing(monkeypatch):
    from lockwire.checks import check_connector_heat

    _fake_connector_catalog(monkeypatch, resistance_mohm=None)
    assert check_connector_heat(_pwr_contract(servo="fake.servo", conn=True)) == []


def test_rail_operating_point_is_below_its_declared_range_after_the_wire_drop():
    from lockwire.checks import check_rail_operating_point

    # 6 W / 5 V = 1.2 A nominal; 5 V - 1.2 A x 0.133857 x 2.6 = 4.58 V < 4.8 V declared minimum
    rng = {"min": {"value": 4.8, "unit": "V"}, "max": {"value": 5.5, "unit": "V"}}
    (f,) = check_rail_operating_point(_pwr_contract(rail_range=rng))
    assert "rail rail.5v loads to 4.58 V at 1.2 A" in f.observed
    assert (
        check_rail_operating_point(_pwr_contract()) == []
    )  # no declared range: nothing to compare
    assert check_rail_operating_point(_pwr_contract(rail_range=rng, length=None)) == []


def _with_modes(contract):
    from lockwire.schema import Modes

    m = Modes.model_validate(
        {"states": ["idle", "estop"], "transitions": [{"from": "idle", "to": "estop"}]}
    )
    return contract.model_copy(update={"modes": m})


def test_paid_modes_slot_finding_reaches_check(clean_contract, monkeypatch):
    from lockwire import checks as checks_mod, plugins

    monkeypatch.setattr(plugins, "ensure", lambda: None)
    seen = Finding(
        severity="warning", quantity="modes/fake", observed="o", expected="e", action="a"
    )
    monkeypatch.setitem(checks_mod.PAID_CHECKS, "modes", lambda c, contract_path=None: [seen])
    assert seen in run_record_checks(_with_modes(clean_contract))
    assert seen not in run_record_checks(clean_contract)  # no modes input: slot not called


def test_paid_modes_empty_slot_changes_nothing(clean_contract, monkeypatch):
    from lockwire import checks as checks_mod, plugins

    monkeypatch.setattr(plugins, "ensure", lambda: None)
    monkeypatch.delitem(checks_mod.PAID_CHECKS, "modes", raising=False)
    base = run_record_checks(clean_contract)
    assert list(run_record_checks(_with_modes(clean_contract))) == list(base)


def test_mjcf_export_scores_the_same_checks_and_exit_as_its_urdf(tmp_path):
    """Effort lives in the MJCF <actuator>; the gravity checks must still score it (a gap found in the MJCF path)."""
    from typer.testing import CliRunner

    from lockwire.cli import app
    from lockwire.export_model import SUFFIX, write
    from lockwire.urdf import parse_urdf

    src = Path(__file__).parent / "fixtures" / "servo_arm.urdf"
    ran = {}
    for fmt in ("urdf", "mjcf"):
        out = write(parse_urdf(src), fmt, tmp_path / f"out{SUFFIX[fmt]}")
        res = CliRunner().invoke(app, ["check", str(out)])
        lines = res.output.splitlines()
        scored = next(x for x in lines if x.startswith("scored")).split(" · ")[0]
        ran[fmt] = (res.exit_code, scored)
    assert ran["urdf"][0] == 0
    assert ran["urdf"] == ran["mjcf"]
    assert ran["mjcf"][1] == "scored 3: 2 add up, 0 do not, 1 model check (no lockfile yet)"


def _estop(contract, *, ch1="a", ch2="b", category=None):
    from lockwire.schema import Safety, StoChannel, WireEnd

    d = "drv"
    contract.safety = Safety(
        estop_category=category,
        channels=[
            StoChannel(id="s1", kind="STO1", device=d, pin=1),
            StoChannel(id="s2", kind="STO2", device=d, pin=2),
        ],
    )
    for n, (pin, far) in enumerate(((1, ch1), (2, ch2))):
        if far:
            contract.topology.wires.append(
                Wire(
                    id=f"es{n}",
                    awg=22,
                    installation="free_air",
                    owner="o",
                    from_=WireEnd(device=d, pin=pin),
                    to=WireEnd(device="estop", pin=far),
                )
            )
    return contract


def test_estop_single_channel_on_dual_sto_warns(clean_contract):
    (f,) = check_estop_wiring(_estop(clean_contract, ch2=None))
    assert (f.severity, "only STO1" in f.observed, f.advice_unsourced) == ("warning", True, False)


def test_estop_both_channels_on_one_contact_warns(clean_contract):
    (f,) = check_estop_wiring(_estop(clean_contract, ch1="a", ch2="a"))
    assert "one contact" in f.observed


def test_estop_both_channels_wired_is_clean(clean_contract):
    assert check_estop_wiring(_estop(clean_contract)) == []


def test_estop_without_safety_or_wiring_emits_nothing(clean_contract):
    assert check_estop_wiring(clean_contract) == []
    assert check_estop_wiring(_estop(clean_contract, ch1=None, ch2=None)) == []


def test_estop_category_two_is_unsourced_advice(clean_contract):
    (f,) = check_estop_wiring(_estop(clean_contract, category=2))
    assert (f.severity, f.advice_unsourced) == ("warning", True)


def _wired_boards(contract, types, *, sensors=3, watts=0.5, max_a=None, host_inputs=1):
    """host -- s0 -- s1 ... chained by wires; every board's connector `c` has type types."""
    from lockwire.schema import Connector, ConnectorType, WireEnd

    contract.connector_types = [
        ConnectorType(id=t, family=t.upper()) for t in {*types.values(), "qwiic"}
    ]

    def board(name, inputs=None, draw=None, cap=None):
        return DeviceInstance(
            id=name,
            model="m",
            owner="o",
            power_inputs=inputs,
            power=PowerDraw(rail="rail.5v", draw=draw) if draw else None,
            connectors=[Connector(id="c", type=types.get(name, "qwiic"), max_current_a=cap)],
        )

    names = ["host"] + [f"s{i}" for i in range(sensors)]
    draw = Quantity(value=watts, unit="W")
    contract.devices.extend(
        [
            board("host", ["c"] * host_inputs, cap=max_a),
            *(board(n, draw=draw) for n in names[1:]),
        ]
    )
    for i, (a, b) in enumerate(zip(names, names[1:])):
        contract.topology.wires.append(
            Wire(
                id=f"w{i}",
                awg=22,
                installation="free_air",
                owner="o",
                from_=WireEnd(device=a, connector="c", pin=1),
                to=WireEnd(device=b, connector="c", pin=1),
            )
        )
    return contract


def test_mating_jst_gh_into_jst_sh_warns(clean_contract):
    _wired_boards(clean_contract, {"host": "jst-gh", "s0": "jst-sh"}, sensors=1)
    (f,) = check_connector_mating(clean_contract)
    assert (f.severity, "jst-gh on host" in f.observed) == ("warning", True)


def test_mating_same_family_or_missing_type_is_silent(clean_contract):
    _wired_boards(clean_contract, {"host": "jst-gh", "s0": "jst-gh"}, sensors=1)
    assert check_connector_mating(clean_contract) == []
    clean_contract.device("s0").connectors[0].type = None
    assert check_connector_mating(clean_contract) == []


def test_back_power_two_inputs_is_unsourced_advice_until_guarded(clean_contract):
    from lockwire.schema import Protection

    _wired_boards(clean_contract, {}, sensors=0, host_inputs=2)
    (f,) = check_back_power(clean_contract)
    assert (f.severity, f.advice_unsourced) == ("warning", True)
    clean_contract.topology.protection = [
        Protection(id="d", kind="reverse_polarity", protects=["host"])
    ]
    assert check_back_power(clean_contract) == []


def test_qwiic_chain_of_300_ma_gets_the_sparkfun_warning(clean_contract):
    _wired_boards(clean_contract, {}, sensors=3)  # 3 x 100 mA: each cable under 226, chain over
    (f,) = check_qwiic_budget(clean_contract)
    assert (f.severity, round(f.observed_quantity.value), "sparkfun.com/qwiic" in f.source) == (
        "warning",
        300,
        True,
    )


def test_qwiic_chain_under_226_ma_or_missing_draw_emits_nothing(clean_contract):
    _wired_boards(clean_contract, {}, sensors=2)  # 200 mA
    assert check_qwiic_budget(clean_contract) == []
    _wired_boards(clean_contract, {}, sensors=3)
    clean_contract.device("s2").power = None
    assert check_qwiic_budget(clean_contract) == []


def test_port_budget_sums_the_whole_chain_against_the_declared_rating(clean_contract):
    _wired_boards(clean_contract, {"host": "gh"}, sensors=3, max_a=0.25)
    (f,) = check_port_budget(clean_contract)
    assert "250 mA" in f.expected and "300 mA" in f.observed
    clean_contract.device("host").connectors[0].max_current_a = None
    assert check_port_budget(clean_contract) == []


def test_qwiic_finding_flows_through_run_and_can_be_accepted(clean_contract):
    from lockwire.schema import AcceptedFinding

    _wired_boards(clean_contract, {}, sensors=3)
    found = [f for f in run_record_checks(clean_contract) if f.quantity.endswith("/qwiic")]
    assert [f.severity for f in found] == ["warning"]
    prov = Provenance(witness="sam", source="sheet", locked_at="2026-11-13")
    clean_contract.accepted = [
        AcceptedFinding(
            id=found[0].quantity, observed=found[0].observed, reason="own supply", provenance=prov
        )
    ]
    report = run_record_checks(clean_contract)
    assert found[0].quantity not in {f.quantity for f in report}
    assert any(f.quantity == found[0].quantity for f in report.accepted)


def _bed_run(tmp_path, monkeypatch, dims, printer="Prusa MK4S"):
    monkeypatch.chdir(tmp_path)
    shape = f'<box size="{dims}"/>'
    geo = f"<collision><geometry>{shape}</geometry></collision>"
    Path("m.urdf").write_text(f'<robot name="r">{_bot(_G, geo)}</robot>')
    c = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path("m.urdf")), schema_version="0.6")
    link = PrintedLink(
        material="PLA", infill_pct=20, walls=2, layers="along", diameter_mm=10, printer=printer
    )
    c.printed = {"b": link}
    run = run_record_checks(c, contract_path=Path("lockwire.yaml"))
    return [f for f in run if f.quantity == "printed/b/bed_fit"]


def test_bed_flags_260_mm_part_on_250_bed(tmp_path, monkeypatch):
    got = _bed_run(tmp_path, monkeypatch, "0.26 0.02 0.02")
    assert [f.severity for f in got] == ["warning"]
    assert "prusa3d.com" in got[0].source


def test_bed_fit_never_uses_the_diagonal(tmp_path, monkeypatch):
    assert not _bed_run(tmp_path, monkeypatch, "0.2 0.2 0.01")  # diagonal 283 mm, sides fit
    assert not _bed_run(tmp_path, monkeypatch, "0.22 0.25 0.2")  # fits turned to 250 x 220 x 200


def test_bed_missing_input_emits_nothing(tmp_path, monkeypatch):
    assert _bed_run(tmp_path, monkeypatch, "0.26 0.02 0.02", printer=None) == []
    assert _bed_run(tmp_path, monkeypatch, "0.26 0.02 0.02", printer="Mystery 9000") == []


def test_bed_unknown_printer_leaves_verdict_and_strict_exit_alone(tmp_path, monkeypatch):
    from rich.console import Console

    from lockwire.report import strict_exit, verdict

    def decide(printer):
        _bed_run(tmp_path, monkeypatch, "0.26 0.02 0.02", printer=printer)
        c = Contract(
            robot=RobotInfo(name="p"), model=parse_urdf(Path("m.urdf")), schema_version="0.6"
        )
        c.printed = {
            "b": PrintedLink(
                material="PLA",
                infill_pct=20,
                walls=2,
                layers="along",
                diameter_mm=10,
                printer=printer,
            )
        }
        run = run_record_checks(c, contract_path=Path("lockwire.yaml"))
        return verdict(run), strict_exit(run, 0, Console(), strict=True, max_not_scored=None)

    assert decide("Mystery 9000") == decide(None)


def test_sweep_voltage_is_monotonic_and_ends_at_the_brownout_point(tmp_path):
    from lockwire.checks import rail_sweep
    from lockwire.schema import load_contract

    pts = rail_sweep(load_contract(_brownout_lock(tmp_path)), "r5")
    volts = [v for _, v in pts]
    assert [f for f, _ in pts] == [0, 0.25, 0.5, 0.75, 1.0] and volts[0] == pytest.approx(5.0)
    assert all(a >= b for a, b in zip(volts, volts[1:])) and volts[0] > volts[-1]
    assert volts[-1] == pytest.approx(4.3, abs=0.01)  # same point as the brownout finding


def test_sweep_without_stall_data_is_none(tmp_path):
    from lockwire.checks import rail_sweep
    from lockwire.schema import load_contract

    assert rail_sweep(load_contract(_brownout_lock(tmp_path, servo="mg996r")), "r5") is None


def _bulk_findings(tmp_path, extra_rail):
    from lockwire.checks import check_bulk_capacitance
    from lockwire.schema import load_contract

    return check_bulk_capacitance(load_contract(_brownout_lock(tmp_path, extra_rail=extra_rail)))


def test_bulk_cap_below_rule_warns_as_unsourced_advice(tmp_path):
    (f,) = _bulk_findings(tmp_path, ", capacitance_f: 0.0005")
    assert f.severity == "warning" and f.advice_unsourced
    assert "1880 uF" in f.expected


def test_bulk_cap_missing_or_enough_emits_nothing(tmp_path):
    assert _bulk_findings(tmp_path, "") == []  # no capacitance data: silence, not NOT_SCORED
    assert _bulk_findings(tmp_path, ", capacitance_f: 0.01") == []


_BATT = "battery"


def _pack(c, protection, *, regen=False, inputs=1):
    from lockwire.schema import Battery, EnergyQuantity, Protection, VoltageQuantity

    _wired_boards(c, {}, sensors=0, host_inputs=inputs)
    c.topology.battery = Battery(
        capacity=EnergyQuantity(value=50, unit="Wh"),
        cells_series=4,
        voltage=VoltageQuantity(value=14.8, unit="V"),
    )
    r = c.topology.rails[0]
    r.upstream = "battery"
    r.accepts_regen = regen
    c.device("host").drives_joint = "j1"
    c.device("host").power = PowerDraw(rail=r.id, draw=Quantity(value=1, unit="W"))
    c.topology.protection = [Protection(**p) for p in protection]
    return r


def test_reverse_polarity_4s_pack_without_guard_warns_once_and_tvs_is_no_guard(clean_contract):
    _pack(clean_contract, [{"id": "t", "kind": "tvs", "protects": [_BATT]}])
    (f,) = check_reverse_polarity(clean_contract)
    assert (f.severity, f.advice_unsourced, "4S" in f.observed) == ("warning", True, True)


def test_reverse_polarity_guard_named_or_no_protection_list_is_silent(clean_contract):
    r = _pack(clean_contract, [{"id": "d", "kind": "reverse_polarity", "protects": [_BATT]}])
    assert check_reverse_polarity(clean_contract) == []
    clean_contract.topology.protection = None
    assert (check_reverse_polarity(clean_contract), check_tvs_rating(clean_contract)) == ([], [])
    assert r.upstream == "battery"


def test_reverse_polarity_stays_quiet_when_back_power_already_flags_the_device(clean_contract):
    _pack(clean_contract, [{"id": "t", "kind": "tvs"}], inputs=2)
    assert len(check_back_power(clean_contract)) == 1
    assert check_reverse_polarity(clean_contract) == []


def test_tvs_missing_or_standoff_below_rail_warns_and_adequate_is_silent(clean_contract):
    r = _pack(clean_contract, [{"id": "d", "kind": "reverse_polarity", "protects": [_BATT]}])
    (f,) = check_tvs_rating(clean_contract)
    assert (f.advice_unsourced, "no TVS" in f.observed) == (True, True)
    top = r.voltage.base()
    from lockwire.schema import Protection

    low = Protection(id="t", kind="tvs", v_standoff_v=top - 1, protects=[r.id])
    clean_contract.topology.protection = [low]
    (f,) = check_tvs_rating(clean_contract)
    assert "stands off" in f.observed
    low.v_standoff_v = top + 1
    assert check_tvs_rating(clean_contract) == []


def test_tvs_regen_absorbing_rail_or_missing_voltage_emits_nothing(clean_contract):
    r = _pack(clean_contract, [{"id": "d", "kind": "reverse_polarity"}], regen=True)
    assert check_tvs_rating(clean_contract) == []
    r.accepts_regen, r.voltage = False, None
    assert check_tvs_rating(clean_contract) == []


def _wired(c, **kw):
    bus = next(b for b in c.topology.buses if b.id == "bus.serial0")
    for k, v in kw.items():
        setattr(bus, k, v)
    return check_bus_wiring_rules(c)


def test_ttl_bus_over_3m_is_unsourced_advice(clean_contract):
    (w,) = _wired(clean_contract, phy="ttl", length_m=5)
    assert (w.severity, w.advice_unsourced, w.source) == ("warning", True, None)
    assert _wired(clean_contract, phy="rs485", length_m=5) == []
    assert _wired(clean_contract, phy="ttl", length_m=2) == []  # under the 3 m advice limit


def test_ttl_missing_phy_or_length_emits_nothing(clean_contract):
    assert check_bus_wiring_rules(clean_contract) == []
    assert _wired(clean_contract, phy="ttl", length_m=None) == []
    assert _wired(clean_contract, phy=None, length_m=9, twisted=False, protocol="dronecan") == []


def test_rs485_termination_2m_1mbps_without_120ohm(clean_contract):
    from lockwire.schema import CANSegment

    seg = CANSegment(termination_ohm=[])
    (w,) = _wired(clean_contract, phy="rs485", length_m=2, bitrate=1e6, can_segment=seg)
    assert w.quantity.endswith("/termination") and w.advice_unsourced
    seg.termination_ohm = [120, 120]
    assert _wired(clean_contract, phy="rs485", length_m=2, bitrate=1e6) == []
    seg.termination_ohm = []
    assert _wired(clean_contract, length_m=0.3) == []  # short bus: no termination warning
    assert _wired(clean_contract, length_m=2, can_segment=None) == []  # termination not declared


def test_termination_can_bus_over_40m_at_1mbps_is_sourced(clean_contract):
    (w,) = _wired(clean_contract, phy="can-hs", length_m=60, bitrate=1e6)
    assert (w.advice_unsourced, "wikipedia" in w.source) == (False, True)
    assert _wired(clean_contract, length_m=30) == []


def test_dronecan_can2_note_is_sourced(clean_contract):
    clean_contract.topology.buses[-1].id = "bus.can2"
    (w,) = check_bus_wiring_rules(_with(clean_contract, protocol="dronecan"))
    assert "docs.px4.io" in w.source


def _with(c, **kw):
    for k, v in kw.items():
        setattr(c.topology.buses[-1], k, v)
    return c


def test_emi_untwisted_rs485_is_advice_only(clean_contract):
    (w,) = _wired(clean_contract, phy="rs485", twisted=False)
    assert (w.advice_unsourced, w.quantity.endswith("/twisted")) == (True, True)
    assert _wired(clean_contract, twisted=True) == []


def test_preset_rover_starter_auto_picks_rover_bundle(clean_contract):
    from lockwire.presets import choose_preset

    clean_contract.robot.id = "turtlebot3-burger"
    assert choose_preset(clean_contract).name == "rover"


HEXAPOD = Path(__file__).parents[1] / "src/lockwire/examples/hexapod-param/contract.yaml"


def _leg_contract(contacts):
    from lockwire.schema import Contract

    m = {"value": 10.0, "unit": "kg"}
    foot = {"mass": {"value": 0.1, "unit": "kg"}, "com": [0.2, 0, 0], "frame": "foot"}
    joint = {
        "name": "hip",
        "type": "revolute",
        "parent": "base",
        "child": "foot",
        "axis": [0, 1, 0],
    }
    return Contract.model_validate(
        {
            "schema_version": "0.2",
            "robot": {"name": "a"},
            "model": {
                "source": "a.urdf",
                "source_sha256": "0" * 64,
                "structure_hash": "x",
                "links": [
                    {"name": "base", "mass": m, "com": [0, 0, 0], "frame": "base"},
                    {"name": "foot", **foot},
                ],
                "joints": [{**joint, "limits": {"effort": 5.0}}],
                "provenance": {"witness": "w0", "source": "a.urdf", "locked_at": "2026-11-13"},
            },
            "contacts": contacts,
        }
    )


def test_leg_that_passes_hanging_fails_standing():
    from lockwire.checks import check_gravity_reach, check_standing_load

    c = _leg_contract([{"link": "foot", "xyz": [0.2, 0, 0]}])
    assert check_gravity_reach(c) == []  # 0.1 kg x 0.2 m hanging: 0.2 N*m <= 5
    (warn, note) = check_standing_load(c)  # 10.1 kg x 9.81 on a 0.2 m reach: 19.8 N*m
    assert (warn.severity, warn.quantity) == ("warning", "model/joints/hip/standing_torque")
    assert (note.advice_unsourced, "equally over 1 contacts" in note.observed) == (True, True)
    assert "root link world" not in warn.action + note.action  # declared contacts: no world rule


def test_hexapod_standing_margins_are_reported_per_joint():
    from lockwire.checks import check_standing_load
    from lockwire.schema import SupportContact, load_contract

    c = load_contract(HEXAPOD)
    c.contacts = [
        SupportContact(link=k.name, xyz=(0.12, 0, 0))
        for k in c.model.links
        if k.name.endswith("tibia")
    ]
    (note,) = check_standing_load(c)  # nothing over its 2.94 N*m servo peak
    assert "front-left-femur-servo 0.96/2.94 N*m (+1.98)" in note.observed  # 0.64 before the 0.99 kg of mounted servos counted
    assert "front-left-coxa-servo 0.00/2.94" in note.observed


def test_no_contacts_emits_no_standing_margins_and_legs_get_an_advice_note():
    from lockwire.checks import check_standing_load
    from lockwire.schema import load_contract

    assert check_standing_load(_leg_contract(None)) == []  # one foot is not "legs"
    (f,) = check_standing_load(load_contract(HEXAPOD))
    assert (f.advice_unsourced, "while standing was not checked" in f.observed) == (True, True)


def test_gaugeless_signal_wire_runs_clean_everywhere(tmp_path):
    import json

    import yaml
    from typer.testing import CliRunner

    from lockwire.cli import app
    from lockwire.page import build_payload
    from lockwire.schema import load_contract

    d = yaml.safe_load(Path("tests/fixtures/x500/contract_corrected.yaml").read_text())
    ends = {
        "from": {"device": d["devices"][0]["id"], "pin": 1},
        "to": {"device": d["devices"][1]["id"], "pin": 2},
    }
    d["topology"]["wires"] = [
        {"id": "w.sig", "owner": "o", **ends},
        {
            "id": "w.pwr",
            "owner": "o",
            "rail": "rail.pm02-5v",
            "awg": 30,
            "installation": "free_air",
        },
    ]
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(d, sort_keys=False))
    runner, out = CliRunner(), tmp_path / "r.html"
    results = [
        runner.invoke(app, ["check", str(path), "--json", str(tmp_path / "f.json")]),
        runner.invoke(app, ["check", str(path), "--strict"]),
        runner.invoke(app, ["report", str(path), "-o", str(out)]),
    ]
    assert all(r.exception is None or isinstance(r.exception, SystemExit) for r in results)
    payload = json.dumps(build_payload(load_contract(path), contract_path=path))
    texts = [r.output for r in results] + [out.read_text(), payload]
    assert not any("None" in t for t in texts)
    found = json.loads((tmp_path / "f.json").read_text())
    quantities = [f["quantity"] for f in found["findings"]]
    assert "topology/wires/w.pwr/ampacity" in quantities


def _uncited_servo_leg(source):
    c = _leg_contract([{"link": "foot", "xyz": [0.2, 0, 0]}])
    c.model.joints[0].limits = None  # no declared effort: the driving servo's peak is the limit
    prov = {"witness": "w1", "source": source, "locked_at": "2026-11-13"} if source else None
    from lockwire.schema import Contract

    d = c.model_dump(mode="json", exclude_none=True)
    d["device_models"] = [
        {
            "id": "m",
            "family": "f",
            "actuator": {"torque_peak": 5.0},
            **({"provenance": prov} if prov else {}),
        }
    ]
    d["devices"] = [{"id": "d", "model": "m", "drives_joint": "hip", "owner": "o"}]
    return Contract.model_validate(d)


def test_standing_over_uncited_servo_peak_is_advice_and_cited_stays_warning():
    from lockwire.checks import check_standing_load

    assert check_standing_load(_uncited_servo_leg(None))[0].advice_unsourced is True
    assert check_standing_load(_uncited_servo_leg("https://datasheet"))[0].advice_unsourced is False
    assert (
        check_standing_load(_leg_contract([{"link": "foot", "xyz": [0.2, 0, 0]}]))[
            0
        ].advice_unsourced
        is False
    )


def test_standing_over_limit_finding_states_its_assumptions():
    from lockwire.checks import check_standing_load

    w = check_standing_load(_leg_contract([{"link": "foot", "xyz": [0.2, 0, 0]}]))[0]
    assert (
        "static stance, level ground, equal share across 1 declared contacts, zero pose, no dynamics"
        in w.observed
    )


def _belt_contract(c, pulleys=(20, 20), centre=0.1, profile="GT2", **declared):
    belt = Belt(
        id="b1",
        driver=Pulley(pulley_teeth=pulleys[0]),
        driven=Pulley(pulley_teeth=pulleys[1]),
        profile=profile,
        center_distance_m=centre,
        **declared,
    )
    c.topology = Topology(belts=[belt])
    return c


def test_belt_gt2_20t_pair_at_100_mm_is_240_mm_120_teeth(clean_contract):
    c = _belt_contract(clean_contract, length_m=0.24, teeth=120)
    ((_, length, teeth),) = belt_lengths(c)
    assert (length, teeth) == pytest.approx((0.24, 120)) and check_belt_length(c) == []


def test_belt_unequal_pulleys_add_the_wrap_term(clean_contract):
    c = _belt_contract(clean_contract, pulleys=(20, 60), centre=0.15)
    d, big = 20 * 0.002 / pi, 60 * 0.002 / pi
    want = 2 * 0.15 + pi * (big + d) / 2 + (big - d) ** 2 / (4 * 0.15)
    assert belt_lengths(c)[0][1] == pytest.approx(want)
    c = _belt_contract(clean_contract, pulleys=(20, 60), centre=0.15, length_m=want)
    assert check_belt_length(c) == []


def test_belt_wrong_teeth_is_one_sourced_warning(clean_contract):
    got = check_belt_length(_belt_contract(clean_contract, teeth=110))
    assert [f.severity for f in got] == ["warning"] and got[0].source.startswith("https://")


def test_belt_wrong_length_is_one_warning_but_half_a_pitch_is_fine(clean_contract):
    assert len(check_belt_length(_belt_contract(clean_contract, length_m=0.25))) == 1
    assert check_belt_length(_belt_contract(clean_contract, length_m=0.2405)) == []


def test_belt_unknown_profile_and_no_belts_emit_nothing(clean_contract):
    assert check_belt_length(_belt_contract(clean_contract, profile="NOPE", teeth=5)) == []
    clean_contract.topology = None
    assert check_belt_length(clean_contract) == []


def test_relock_hint_keeps_url_slashes_and_local_paths(tmp_path):
    from conftest import with_web_link_model

    from lockwire import checks
    from lockwire.schema import load_contract

    shutil.copy(Path(__file__).parent.parent / "src/lockwire/examples/quadruped/contract.yaml", tmp_path / "c.yaml")
    c = load_contract(with_web_link_model(tmp_path / "c.yaml"))  # a lock whose model is a web link
    cmd = checks.check_limit_unit_traps(c)[0].next_command
    assert "start https://raw.githubusercontent.com/" in cmd
    assert " start a/b.urdf --force" in checks._relock_command(Path("a/b.urdf"), None)


def _arm_power_with(old: str, new: str, tmp_path):
    src = Path(__file__).parents[1] / "src/lockwire/examples/arm-power/contract.yaml"
    path = tmp_path / "c.yaml"
    path.write_text(src.read_text().replace(old, new, 1))
    return path


@pytest.mark.parametrize(
    ("old", "new", "line"),
    [
        ("current_limit:\n      value: 9", "current_limit:\n      value: 0", "current_limit of 0.00 A"),
        ("voltage:\n      value: 5\n", "voltage:\n      value: 0\n", "rail voltage <= 0"),
        ("unit: Wh\n    voltage:\n      value: 11.1", "unit: Wh\n    voltage:\n      value: 0", "battery voltage is 0 V"),
        ("c_rate_burst: 70\n    mass:\n      value: 143", "c_rate_burst: 70\n    mass:\n      value: 0", "battery mass is 0 kg"),
    ],
)
def test_zero_rail_current_limit_or_voltage_is_a_plain_line_not_a_crash(old, new, line, tmp_path):
    from typer.testing import CliRunner

    from lockwire.cli import app

    result = CliRunner().invoke(app, ["check", str(_arm_power_with(old, new, tmp_path)), "--all"])
    assert (result.exit_code, "bug in lockwire" in result.output) == (1, False)
    assert line in " ".join(result.output.split())


def test_urdf_loop_keeps_gravity_reach_scored(monkeypatch):
    # pack1 has a two-parent link (j_loop); ROS keeps one parent, so reach still scores (0.2.8: 4)
    monkeypatch.chdir(_PACK1.parent)
    contract = Contract(robot=RobotInfo(name="p"), model=parse_urdf(Path(_PACK1.name)))
    run = run_record_checks(contract, contract_path=Path("lockwire.yaml"))
    assert run.scored == 4
    assert "model/joints/limits/effort" not in {f.quantity for f in run}


def test_passive_loop_pin_with_zero_effort_gets_no_datasheet_advice(tmp_path):
    from lockwire.sdf import parse_sdf

    text = (Path(__file__).parent / "fixtures" / "fivebar.sdf").read_text()
    zero = "<effort>0</effort><velocity>20</velocity>"
    text = text.replace("<velocity>20</velocity>", zero)  # a real robot writes 0 on a passive pin

    def run(sdf):
        (tmp_path / "f.sdf").write_text(sdf)
        model = parse_sdf(tmp_path / "f.sdf")
        return run_record_checks(
            Contract(robot=RobotInfo(name="p"), model=model), contract_path=tmp_path / "l.yaml"
        )

    got = {f.quantity for f in run(text)}
    assert not any(f"model/joints/{p}/limits/effort" in got for p in ("link", "knee", "closure"))
    one = text.replace(zero, "<effort>1</effort><velocity>20</velocity>", 1)
    said = " ".join(f.observed for f in run(one))
    assert "give a passive pin an effort limit of 0" in said


def test_closed_loop_names_the_grid_poses_it_could_not_score(tmp_path):
    """fivebar_wide.sdf: hips on a 7 x 7 grid of +/-1.5 rad (steps of 0.5), tips 0.06 m off-centre
    each side, bars 0.13 and 0.10, so the loop closes while the tips are 0.03..0.23 m apart. By hand
    the tips are 0.0149/0.0251/0.0156/0.0149 m apart at (a,b) = (1,-1.5), (1,-1), (1.5,-1.5),
    (1.5,-1): cannot be assembled; at (0.5,-1.5) and (1.5,-0.5) they are 0.0338 m, 12% over the closing
    limit: near lock. The other 43 poses solve."""
    from lockwire.report import unsolved_line
    from lockwire.sdf import parse_sdf

    def tips(a, b):  # hip at +/-0.03, crank (0.03, -0.04) turned about +Y by its angle
        r = (
            0.03 + 0.03 * math.cos(a) - 0.04 * math.sin(a),
            -0.03 * math.sin(a) - 0.04 * math.cos(a),
        )
        s = (
            -0.03 - 0.03 * math.cos(b) - 0.04 * math.sin(b),
            0.03 * math.sin(b) - 0.04 * math.cos(b),
        )
        return math.dist(r, s)

    grid = [-1.5 + 0.5 * i for i in range(7)]
    out = {(a, b) for a in grid for b in grid if not 0.03 <= tips(a, b) <= 0.23}
    assert out == {(1.0, -1.5), (1.0, -1.0), (1.5, -1.5), (1.5, -1.0)}  # the hand list
    near = {(0.5, -1.5), (1.5, -0.5)}
    true = {k: "cannot be assembled" for k in out} | {k: "near lock" for k in near}  # D by hand
    sdf = (Path(__file__).parent / "fixtures/fivebar_wide.sdf").read_text()
    for text, passed in ((sdf, True), (sdf.replace("<effort>5<", "<effort>0.1<"), False)):
        (tmp_path / "w.sdf").write_text(text)
        run = run_record_checks(
            Contract(robot=RobotInfo(name="p"), model=parse_sdf(tmp_path / "w.sdf")),
            contract_path=tmp_path / "lockwire.yaml",
        )
        got = run.scored_records if passed else [f for f in run if f.severity == "violation"]
        assert len(got) == 2 and got[0].unsolved_poses == got[1].unsolved_poses
        poses = got[0].unsolved_poses
        by = {
            tuple(round(math.radians(v), 6) for v in p.angles_deg.values()): p.reason for p in poses
        }
        assert by == true
        line = unsolved_line(poses)
        assert line.startswith("not solved: near lock at a=+29, b=-86; a=+86, b=-29 (2 poses) · ")


@pytest.mark.parametrize(
    "a, off, lim, want",
    [
        ([[1, 1], [1, 1]], [0, 1], None, "cannot be assembled"),  # x0 + x1 = 0 and = -1
        ([[1, 1], [1, 1.01]], [0, 0], None, "near lock"),  # closes at 0, pin Jacobian near singular
        ([[1, 0], [0, 1]], [0, 0], None, "reached only through a lock"),  # closes, square pulls
        ([[1, 0], [0, 1]], [0, 0], (2.0, 3.0), "pin limit"),  # closes at 0, outside the pins' range
    ],
)
def test_loop_pose_reason_comes_from_a_direct_closure_attempt(a, off, lim, want):
    """The classifier alone, on a stubbed linear pin gap a @ x + off."""
    from types import SimpleNamespace as NS

    import numpy as np

    from lockwire import statics

    a, off = np.array(a, dtype=float), np.array(off, dtype=float)
    limits = NS(lower=lim[0], upper=lim[1]) if lim else None
    loop = ([NS()], [NS(limits=limits)] * 2, [])
    g = lambda q: q[:, 1:] @ a.T + off  # noqa: E731
    j = lambda q, c: np.tile(a, (len(q), 1, 1))  # noqa: E731
    assert statics._why(None, loop, np.zeros((1, 1)), np.zeros((1, 2)), g, j) == [want]


def test_text_output_shows_a_path_inside_the_current_folder_as_relative(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    inside, outside = str(tmp_path / "robots" / "a.urdf"), "/elsewhere/b.urdf"
    for src, shown in ((inside, "robots/a.urdf"), (outside, outside)):
        finding = Finding(
            severity="violation", quantity="q", observed="o", expected="e", action="a",
            source=src, next_command=f"lockwire start {src}",
        )  # fmt: skip
        text = _plain_render([finding])[1]
        assert f"source: {shown}\n" in text and f"run: lockwire start {shown}" in text
        assert str(tmp_path) not in text


def test_model_outside_the_lock_folder_gets_one_note_and_no_finding(tmp_path):
    from typer.testing import CliRunner
    from lockwire.cli import app

    for sub in ("outside", "proj/sub"):
        (tmp_path / sub).mkdir(parents=True)
        shutil.copy(Path(__file__).parent / "fixtures/gripper_mimic.urdf", tmp_path / sub / "r.urdf")
    note = "Note: this lock reads its model from outside its folder ("
    for name, sub, rec in (("out", "outside", "../outside/r.urdf"), ("in", "proj/sub", None),
                           ("abs", "outside", f"{tmp_path}/outside/r.urdf")):  # fmt: skip
        lock = tmp_path / "proj" / f"{name}.yaml"
        CliRunner().invoke(app, ["start", str(tmp_path / sub / "r.urdf"), "--out", str(lock)])
        if name == "abs":
            lock.write_text(lock.read_text().replace("../outside/r.urdf", rec))
        run = CliRunner().invoke(app, ["check", str(lock)])
        assert run.exit_code == 0 and run.output.count(note + (rec or "")) == (rec is not None)
        assert "copy the model next to the lock" in run.output or rec is None


def test_outside_note_follows_the_real_location_of_the_model(tmp_path):
    from typer.testing import CliRunner
    from lockwire.cli import app

    (tmp_path / "outside").mkdir()
    (tmp_path / "proj/sub").mkdir(parents=True)
    src = Path(__file__).parent / "fixtures/gripper_mimic.urdf"
    for sub in ("outside", "proj/sub"):
        shutil.copy(src, tmp_path / sub / "r.urdf")
    (tmp_path / "proj/out.urdf").symlink_to(tmp_path / "outside/r.urdf")
    (tmp_path / "proj/in.urdf").symlink_to(tmp_path / "proj/sub/r.urdf")
    (tmp_path / "via").symlink_to(tmp_path / "proj")
    real = str(tmp_path / "proj/sub/r.urdf")
    for folder, model, noted in (("proj", "out.urdf", 1), ("proj", "in.urdf", 0),
                                 ("via", "sub/r.urdf", 0)):  # fmt: skip
        lock = tmp_path / folder / f"{model[:3]}.yaml"
        CliRunner().invoke(app, ["start", real, "--out", str(lock)])
        lock.write_text(lock.read_text().replace(real, model).replace("sub/r.urdf", model))
        run = CliRunner().invoke(app, ["check", str(lock)])
        assert run.exit_code == 0 and run.output.count("reads its model from outside") == noted


def test_example_lines_name_the_axis_units_and_where_ambient_goes(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from lockwire.cli import app

    run = CliRunner().invoke
    monkeypatch.chdir(tmp_path)
    run(app, ["start", "--example", "drone", "--no-check"])
    out = run(app, ["check", "--all"]).output
    assert "accel_x: [-0.1961, 0.1961] m/s^2 within the hard limit [-156.9, 156.9] m/s^2" in out
    assert "of inside" not in out
    run(app, ["start", "--example", "arm-power", "--no-check", "--out", "ap.yaml"])
    out = " ".join(run(app, ["check", "ap.yaml", "--all"]).output.split())
    assert "ambient temperature (the robot, declared on any one device)" in out
    assert "How: lockwire declare ap.yaml devices/dev.servo.shoulder/thermal/ambient" in out
    assert out.count("lockwire declare ap.yaml devices/dev.servo.shoulder/thermal/ambient") == 1  # printed once


# ---- 054-41: a declared enforcement is not structure drift

_ENF_FIELDS = ("lower", "upper", "effort", "velocity")
_ENF_URDF = """<robot name="r"><link name="a"/><link name="b"/><link name="c"/>
<joint name="j1" type="revolute"><parent link="a"/><child link="b"/><axis xyz="0 0 1"/>
<limit lower="-1.0" upper="1.0" effort="10" velocity="2"/></joint>
<joint name="j2" type="revolute"><parent link="b"/><child link="c"/><axis xyz="0 0 1"/>
<limit lower="-1.0" upper="1.0" effort="10" velocity="2"/></joint></robot>"""


def _enf_lock(tmp_path):
    from typer.testing import CliRunner
    from lockwire.cli import app

    (tmp_path / "robot.urdf").write_text(_ENF_URDF)
    lock = tmp_path / "lockwire.yaml"
    runner = CliRunner()
    runner.invoke(app, ["start", str(tmp_path / "robot.urdf"), "--out", str(lock), "--no-check"])
    return runner, app, lock


def _enf_declare(runner, app, lock, joint, field):
    path = f"model/joints/{joint}/limits/{field}_enforced_by"
    args = ["declare", str(lock), path, "driver", "--source", "s", "--witness", "sam"]
    assert runner.invoke(app, args).exit_code == 0


@pytest.mark.parametrize("field", _ENF_FIELDS)
def test_enforcement_is_not_drift(tmp_path, field):
    runner, app, lock = _enf_lock(tmp_path)
    assert runner.invoke(app, ["check", str(lock)]).exit_code == 0
    _enf_declare(runner, app, lock, "j1", field)
    assert f"{field}_enforced_by" in lock.read_text()
    after = runner.invoke(app, ["check", str(lock)])
    assert after.exit_code == 0 and "structure_hash" not in after.output, after.output


@pytest.mark.parametrize("field,new", [("lower", "-0.5"), ("upper", "1.5"), ("effort", "12"), ("velocity", "3")])
def test_enforcement_is_not_drift_but_a_real_change_is_caught_and_named(tmp_path, field, new):
    runner, app, lock = _enf_lock(tmp_path)
    for f in _ENF_FIELDS:
        _enf_declare(runner, app, lock, "j1", f)
    model = tmp_path / "robot.urdf"
    head, tail = model.read_text().split('name="j2"')
    tail = re.sub(rf'{field}="[^"]*"', f'{field}="{new}"', tail, count=1)
    model.write_text(head + 'name="j2"' + tail)
    run = runner.invoke(app, ["check", str(lock)])
    assert run.exit_code == 1 and "joint moved: j2 (limits changed)" in run.output, run.output
    assert "j1" not in run.output.split("joint moved:")[1]


def test_a_changed_limit_prints_old_and_new_values_and_observed_is_unchanged(tmp_path):
    import json

    runner, app, lock = _enf_lock(tmp_path)
    model = tmp_path / "robot.urdf"
    text = model.read_text().replace('upper="1.0" effort="10"', 'upper="0.8" effort="7"', 1)
    model.write_text(text)
    run = runner.invoke(app, ["check", str(lock)])
    flat = " ".join(run.output.split())
    assert "j1 limits: upper: was 1 rad, now 0.8 rad, effort: was 10 N*m, now 7 N*m" in flat, run.output
    assert "joint moved: j1 (limits changed)" in flat
    out = tmp_path / "f.json"
    runner.invoke(app, ["check", str(lock), "--json", str(out)])
    rows = [
        f
        for f in _walk_findings(json.loads(out.read_text()))
        if f.get("quantity") == "model/structure_hash"
    ]
    assert rows and rows[0]["observed"] == "joint moved: j1 (limits changed)", rows
    assert "upper: was 1 rad, now 0.8 rad" in rows[0]["delta"], rows


def _limit_line(tmp_path, before, after, name="robot.urdf"):
    from typer.testing import CliRunner
    from lockwire.cli import app

    model = tmp_path / name
    model.write_text(before)
    lock = tmp_path / "lockwire.yaml"
    runner = CliRunner()
    runner.invoke(app, ["start", str(model), "--out", str(lock), "--no-check"])
    model.write_text(after)
    return " ".join(runner.invoke(app, ["check", str(lock)]).output.split())


@pytest.mark.parametrize(
    "before,after,want",
    [
        (' effort="10"', ' effort="5"', "effort: was 10 N*m, now 5 N*m"),
        ("", ' effort="5"', "effort: was not set, now 5 N*m"),
        (' effort="10"', "", "effort: was 10 N*m, now not set"),
    ],
)
def test_limit_text_says_not_set_in_words_and_drops_trailing_zero(tmp_path, before, after, want):
    mark = 'upper="1.0"'
    flat = _limit_line(
        tmp_path,
        _ENF_URDF.replace(' effort="10"', "", 1).replace(mark, mark + before, 1),
        _ENF_URDF.replace(' effort="10"', "", 1).replace(mark, mark + after, 1),
    )
    assert f"j1 limits: {want}" in flat, flat
    assert "None" not in flat


def test_limit_text_rounds_long_numbers(tmp_path):
    mj = (
        '<mujoco model="m"><worldbody><body name="a"><geom size=".1"/><body name="b">'
        '<joint name="j1" type="hinge" axis="0 0 1" range="-10 10"/><geom size=".1"/>'
        "</body></body></worldbody></mujoco>"
    )
    flat = _limit_line(tmp_path, mj, mj.replace('"-10 10"', '"-10 7"'), "arm.xml")
    assert "upper: was 0.174533 rad, now 0.122173 rad" in flat, flat


def test_limit_text_prints_both_in_full_when_rounding_hides_the_change(tmp_path):
    old = _ENF_URDF.replace('upper="1.0"', 'upper="1.0000001"', 1)
    flat = _limit_line(tmp_path, old, old.replace("1.0000001", "1.0000002", 1))
    assert "upper: was 1.0000001 rad, now 1.0000002 rad" in flat, flat


def _walk_findings(node):
    if isinstance(node, dict):
        if "quantity" in node and "observed" in node:
            yield node
        for v in node.values():
            yield from _walk_findings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_findings(v)


def test_a_hand_written_accepted_row_cannot_hide_drift_between_model_and_lock(tmp_path):
    from lockwire.schema import AcceptedFinding, Provenance, load_contract
    from lockwire.start_operation import start_contract

    urdf, lock = tmp_path / "r.urdf", tmp_path / "lockwire.yaml"
    link = '<robot name="r"><link name="upper"><inertial><mass value="{}"/></inertial></link></robot>'
    urdf.write_text(link.format("1.4"))
    start_contract(urdf, out=lock)
    urdf.write_text(link.format("9.0"))
    contract = load_contract(lock)
    found = run_record_checks(contract, contract_path=lock)
    (drift,) = [f for f in found if f.quantity == "model/links/upper/mass"]
    assert is_lock_drift(drift)
    prov = Provenance(witness="sam", source="by hand", locked_at="2026-11-06")
    contract.accepted = [
        AcceptedFinding(id=drift.quantity, observed=drift.observed, reason="fine", provenance=prov)
    ]
    report = run_record_checks(contract, contract_path=lock)
    assert drift.quantity in {f.quantity for f in report if f.severity == "violation"}
    assert not report.accepted


def test_a_model_block_with_no_provenance_record_gets_a_verdict_not_a_crash(tmp_path):
    import yaml

    from lockwire.checks import run_record_checks
    from lockwire.schema import load_contract

    text = (Path(__file__).parents[1] / "src/lockwire/examples/arm-power/contract.yaml").read_text()
    data = yaml.safe_load(text)
    data["schema_version"] = "0.7"  # a model with no provenance record needs the newer format
    data["model"].pop("provenance", None)
    lock = tmp_path / "lockwire.yaml"
    lock.write_text(yaml.safe_dump(data, sort_keys=False))
    contract = load_contract(lock)
    assert contract.model is not None and contract.model.provenance is None
    report = run_record_checks(contract, contract_path=lock)
    assert report is not None


def _mass_bound_urdf(path: Path, mass: float) -> Path:
    path.write_text(
        '<robot name="heavy"><link name="base"><inertial><origin xyz="0 0 0"/>'
        f'<mass value="{mass}"/><inertia ixx="61234" iyy="58321" izz="70111" ixy="0" ixz="0" '
        'iyz="0"/></inertial></link><link name="arm"><inertial><origin xyz="0 0 0"/>'
        '<mass value="0.5"/><inertia ixx="0.01" iyy="0.02" izz="0.03" ixy="0" ixz="0" iyz="0"/>'
        '</inertial></link><joint name="j" type="revolute"><parent link="base"/>'
        '<child link="arm"/><axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="5" '
        'velocity="1"/></joint></robot>'
    )
    return path


def test_link_above_5000_kg_gets_one_advice_line_and_no_verdict_change(tmp_path):
    import json

    from typer.testing import CliRunner

    from lockwire.cli import app

    runner = CliRunner()
    light = _mass_bound_urdf(tmp_path / "light.urdf", 4999)
    edge = _mass_bound_urdf(tmp_path / "edge.urdf", 5000)
    heavy = _mass_bound_urdf(tmp_path / "heavy.urdf", 100000)
    base = tmp_path / "base.json"
    assert runner.invoke(app, ["check", str(light), "--write-baseline", str(base)]).exit_code == 0

    def run(model, *opts):
        out = tmp_path / "o.json"
        res = runner.invoke(app, ["check", str(model), "--all", "--json", str(out), *opts])
        doc = json.loads(out.read_text())
        counts = dict(doc["counts"])
        advice = counts.pop("advice")
        return (doc["verdict"], res.exit_code, counts), advice, doc

    for opts in ((), ("--strict",), ("--max-not-scored", "0"), ("--baseline", str(base))):
        want, advice_light, doc_light = run(light, *opts)
        assert run(edge, *opts)[1:2] == (advice_light,)  # exactly 5,000 kg: nothing
        got, advice_heavy, doc_heavy = run(heavy, *opts)
        assert got == want, opts
        assert advice_heavy == advice_light + 1
        assert doc_heavy.keys() == doc_light.keys()
    text = runner.invoke(app, ["check", str(heavy), "--all"]).output
    assert "model/links/base/mass_bound" in text and "100000 kg, above 5,000 kg" in text
    assert (
        "wrong unit" in text
        and "mass_bound" not in runner.invoke(app, ["check", str(light), "--all"]).output
    )


def _two_joint_arm(tmp_path, masses, follower="continuous"):
    """base - l1 (revolute) - l2 (continuous) - l3 (a mimic follower of `follower` type), for ur3e."""
    from lockwire.schema import load_contract
    from lockwire.start_operation import model_lock

    inertia = '<inertia ixx="1" iyy="1" izz="1" ixy="0" ixz="0" iyz="0"/>'

    def link(n):
        m = masses.get(n)
        body = f'<inertial><mass value="{m}"/>{inertia}</inertial>' if m else ""
        return f'<link name="{n}">{body}</link>'

    def joint(name, kind, parent, child, extra=""):
        lim = '<limit lower="-1" upper="1" effort="1" velocity="1"/>' if kind != "continuous" else ""
        return (
            f'<joint name="{name}" type="{kind}"><parent link="{parent}"/><child link="{child}"/>'
            f'<origin xyz="0 0 0.3"/><axis xyz="0 0 1"/>{lim}{extra}</joint>'
        )

    urdf = tmp_path / "arm.urdf"
    urdf.parent.mkdir(parents=True, exist_ok=True)
    urdf.write_text(
        '<robot name="arm">' + "".join(link(n) for n in ("base", "l1", "l2", "l3"))
        + joint("j1", "revolute", "base", "l1") + joint("j2", "continuous", "l1", "l2")
        + joint("j3", follower, "l2", "l3", '<mimic joint="j1"/>') + "</robot>"
    )
    (tmp_path / "lock").mkdir()
    return load_contract(model_lock(urdf, tmp_path / "lock"))


def test_a_continuous_mimic_follower_is_not_a_moving_joint(tmp_path):
    from lockwire.checks import check_datasheet_agreement

    c = _two_joint_arm(tmp_path, {}, follower="continuous")
    (dof,) = [f for f in check_datasheet_agreement(c, model="ur3e") if "dof" in f.quantity]
    assert dof.observed.endswith(": 2")  # j1 and j2; the continuous follower j3 is not counted


def test_a_model_with_no_link_masses_is_not_weighed_but_some_masses_still_are(tmp_path):
    from lockwire.checks import check_datasheet_agreement

    def mass_line(path, masses):
        c = _two_joint_arm(path, masses)
        (f,) = [f for f in check_datasheet_agreement(c, model="ur3e") if "mass" in f.quantity]
        return f

    none = mass_line(tmp_path / "a", {})
    assert none.severity == "not_scored" and "no link masses" in none.observed
    some = mass_line(tmp_path / "b", {"l1": 0.5})  # a gap in a model with masses is compared as before
    assert some.severity == "violation" and some.delta.startswith("-")


# a saved pose outside its ranges is found on a first check of the file alone.
def _pose_range_check(tmp_path, keys: str) -> tuple[int, str]:
    from typer.testing import CliRunner

    from lockwire.cli import app

    body = "".join(
        f'<body name="l{n}"><inertial pos="0 0 0" mass="1" diaginertia="0.01 0.02 0.03"/>'
        f'<joint name="j{n}" axis="0 0 1" range="-1 1"/></body>'
        for n in (1, 2)
    )
    acts = "".join(f'<position name="a{n}" joint="j{n}" ctrlrange="-2 2"/>' for n in (1, 2))
    model = tmp_path / "robot.xml"
    model.write_text(
        f'<mujoco><compiler angle="radian"/><worldbody>{body}</worldbody>'
        f"<actuator>{acts}</actuator><keyframe>{keys}</keyframe></mujoco>"
    )
    result = CliRunner().invoke(app, ["check", str(model)])
    return result.exit_code, " ".join(result.output.split())


def test_a_saved_target_outside_its_control_range_is_found_on_the_first_check(tmp_path):  # DW6
    code, out = _pose_range_check(tmp_path, '<key name="lift" qpos="0 0" ctrl="0 2.5"/>')
    assert code == 1, out
    assert "saved pose lift: actuator a2 target 2.5 is outside its control range, -2 to 2" in out
    assert "a1" not in out, out


def test_a_saved_position_outside_its_joint_range_is_found_on_the_first_check(tmp_path):  # DW6
    code, out = _pose_range_check(tmp_path, '<key name="lift" qpos="-1.5 0.5" ctrl="0 0"/>')
    assert code == 1, out
    assert "saved pose lift: joint j1 position -1.5 is outside its range, -1 to 1" in out, out
    assert "j2" not in out, out


def test_a_saved_pose_inside_its_ranges_and_a_file_without_poses_stay_clean(tmp_path):  # DW6
    inside, out_in = _pose_range_check(tmp_path, '<key name="ok" qpos="1 -1" ctrl="2 -2"/>')
    none, out_none = _pose_range_check(tmp_path, "")
    assert inside == none != 1, (out_in, out_none)  # the verdict of a file with no poses
    left = "the velocities, actuator activations, mocap values and time in a saved pose"  # the static model/mjcf line names it; nothing else may mention a pose
    assert "saved pose" not in out_in.replace(left, "") and "saved pose" not in out_none.replace(
        left, ""
    ), (out_in, out_none)
