"""`lockwire describe` — a per-device reference file, generated from the contract.

Every rendered line comes from a schema field; there is no inference here. The
golden-file test pins the exact rendering for one fixture device so a
regression in wording or field order is caught even when no other assertion
would notice.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import lockfile_only
from typer.testing import CliRunner

from lockwire import api
from lockwire.copy import human_name
from lockwire.cli import app
from lockwire.describe import (
    describe_all,
    describe_device,
    describe_system,
    render_power_tree,
)
from lockwire.schema import (
    Actuator,
    Contract,
    DependencyEdge,
    DeviceInstance,
    DeviceModel,
    Driver,
    Joint,
    Link,
    JointLimits,
    ModelRecord,
    Provenance,
    Quantity,
    RobotInfo,
    SignalSource,
    Tolerance,
    Wire,
    load_contract,
)

runner = CliRunner()
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def x500_contract():
    return load_contract(FIXTURES / "x500" / "contract.yaml")


def test_jetson_orin_nano_render(x500_contract):
    device = x500_contract.device("dev.companion.jetson-orin-nano")
    rendered = describe_device(x500_contract, device)

    assert "## Role" in rendered
    assert "component" in rendered
    assert "mode 7W: 7.00 W" in rendered
    assert "mode 15W: 15.00 W" in rendered
    assert "mode 25W: 25.00 W" in rendered
    assert "capacity: 15.60 W" in rendered
    assert "NVIDIA module datasheet" in rendered


def test_no_driver_signals_renders_literal_line(x500_contract):
    device = x500_contract.device("dev.companion.jetson-orin-nano")
    rendered = describe_device(x500_contract, device)
    assert "## Measures\n\nNothing declared." in rendered


def test_imu_hard_limit_band():
    """model.hard_limits renders as a plain Band, no envelope/context — dev.imu's
    mdl.imu.bmi088 carries one (accel_z), the same code path a device-agnostic
    hard limit anywhere in the schema takes."""
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    device = contract.device("dev.imu")
    assert device is not None
    rendered = describe_device(contract, device)
    assert "accel_z: [-235.4, 235.4] m/s^2" in rendered


def test_public_description_keeps_measured_envelope_bag_identity():
    page = api.describe(FIXTURES / "contract_clean.yaml")["files"]["dev.imu.md"]
    measured = next(
        line
        for line in page.splitlines()
        if "observed envelope [nominal-op] signal accel_x:" in line
    )
    assert "witness: live" in measured
    assert "source: tests/fixtures/bags/clean" in measured
    assert (
        "bag_sha256: 9b7a30c9e2ea678acfb35c2d4ae7b5cf00593b0d37e6d723b749176ac4524865" in measured
    )

    authored = next(
        line
        for line in page.splitlines()
        if "observed envelope [nominal-op] signal accel_z:" in line
    )
    assert "witness: a person, not named" in authored
    assert "bag_sha256:" not in authored


def test_out_writes_one_file_per_device_plus_system(x500_contract, tmp_path):
    files = describe_all(x500_contract)
    assert "SYSTEM.md" in files
    for device in x500_contract.devices:
        assert f"{device.id}.md" in files
    assert len(files) == len(x500_contract.devices) + 1

    result = runner.invoke(
        app, ["describe", str(FIXTURES / "x500" / "contract.yaml"), "--out", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    written = {p.name for p in tmp_path.iterdir()}
    assert written == set(files)


def test_invalid_contract_path_exits_2():
    result = runner.invoke(app, ["describe", "no/such/contract.yaml"])
    assert result.exit_code == 2


def test_system_render_counts(x500_contract):
    rendered = describe_system(x500_contract)
    assert "## Rails" in rendered
    assert "rail.pm02-5v" in rendered
    n = len(x500_contract.devices)
    assert f"{n} device(s):" in rendered


def test_edges_render_as_a_matrix_on_a_real_fixture():
    """The Reference face's Edges table on tests/fixtures/contract_clean.yaml —
    the only checked-in fixture with edges (both use rel_pct)."""
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    rendered = describe_system(contract)
    assert "## Edges" in rendered
    assert "| quantity | tolerance | files | owner |" in rendered
    assert "| devices/dev.imu/physical/mass | 5% | src/estimation/ekf.cpp | avery |" in rendered
    assert (
        "| model/joints/imu_mount/limits/effort | 5% | src/control/mount.cpp | avery |"
        in rendered
    )


def test_edges_table_notes_tolerance_is_scored_against_a_supplied_reading():
    """The column doesn't just declare a tolerance, `check_edge_tolerance` scores it — but only when a caller supplies a current
    reading, which the `check` command does not do today. The note says
    that precisely rather than either overclaiming scoring or asserting the
    stale "not scored by any check" line a real check now falsifies."""
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    rendered = describe_system(contract)
    assert "scored against a supplied current reading" in rendered
    assert "`check` command supplies none today" in rendered


def test_abs_tolerance_edge_renders_its_value_not_a_guessed_percent():
    """An edge whose tolerance is `abs` (not `rel_pct`) must render the actual
    abs magnitude. The forbidden defect — defaulting the absent `rel_pct` to 0
    and printing "0%" — would pass on every checked-in fixture, since none of
    them declare an abs-tolerance edge."""
    contract = Contract(
        robot=RobotInfo(name="testbot"),
        edges=[
            DependencyEdge(
                quantity="devices/dev.imu/physical/mass",
                tolerance=Tolerance(abs=Quantity(value=0.02, unit="kg")),
                code=["src/estimation/ekf.cpp"],
                owner="avery",
            )
        ],
    )
    rendered = describe_system(contract)
    assert "0.02 kg" in rendered
    assert "0%" not in rendered


def test_role_adjusts_from_actuator_and_drives_joint():
    """Role must render 'adjusts' from actuator and drives_joint pairing."""
    model = DeviceModel(
        id="mdl.motor.test",
        family="fam.motor",
        actuator=Actuator(torque_constant=0.1),
    )
    joint = Joint(
        name="joint_a",
        type="revolute",
        parent="link1",
        child="link2",
        limits=JointLimits(effort=5.0),
    )
    model_record = ModelRecord(
        source="test.urdf",
        source_sha256="abc123",
        structure_hash="def456",
        links=[Link(name="link1"), Link(name="link2")],
        joints=[joint],
        provenance=Provenance(witness="test", source="test.urdf", locked_at="2026-01-01"),
    )
    contract = Contract(
        robot=RobotInfo(name="testbot"),
        model=model_record,
        device_models=[model],
    )
    instance = DeviceInstance(id="dev.motor", model=model.id, drives_joint="joint_a", owner="test")
    contract.devices = [instance]

    rendered = describe_device(contract, instance)

    # Verify Role line contains "adjusts"
    assert "## Role" in rendered
    lines = rendered.split("\n")
    role_idx = next(i for i, line in enumerate(lines) if line == "## Role")
    role_value = lines[role_idx + 2].strip()
    assert role_value == "adjusts", f"Expected 'adjusts', got '{role_value}'"

    # Verify Adjusts section has the joint name and effort limit
    assert "joint joint_a (revolute):" in rendered
    assert "effort limit: 5 N*m" in rendered


def test_role_measures_from_driver_signals():
    """Role must render 'measures' from driver.signals; Measures table must not be empty."""
    model = DeviceModel(id="mdl.sensor.test", family="fam.sensor")
    contract = Contract(
        robot=RobotInfo(name="testbot"),
        model=None,
        device_models=[model],
    )
    instance = DeviceInstance(
        id="dev.sensor",
        model=model.id,
        owner="test",
        driver=Driver(
            topic="/test/topic",
            msg_type="sensor_msgs/msg/Imu",
            nominal_rate_hz=100.0,
            payload_bytes=48,
            signals={
                "accel_x": SignalSource(field="linear_acceleration.x", unit="m/s^2"),
                "accel_y": SignalSource(field="linear_acceleration.y", unit="m/s^2"),
            },
        ),
    )
    contract.devices = [instance]

    rendered = describe_device(contract, instance)

    # Verify Role line contains "measures"
    assert "## Role" in rendered
    lines = rendered.split("\n")
    role_idx = next(i for i, line in enumerate(lines) if line == "## Role")
    role_value = lines[role_idx + 2].strip()
    assert role_value == "measures", f"Expected 'measures', got '{role_value}'"

    # Verify Measures table has signal entries and NOT the fallback message
    assert "accel_x" in rendered
    assert "linear_acceleration.x" in rendered
    assert "m/s^2" in rendered
    assert "## Measures\n\nNothing declared." not in rendered


def test_role_component_when_nothing_declared():
    """Role must render 'component' when no actuator, drives_joint, or signals."""
    model = DeviceModel(id="mdl.passive.test", family="fam.passive")
    contract = Contract(
        robot=RobotInfo(name="testbot"),
        model=None,
        device_models=[model],
    )
    instance = DeviceInstance(id="dev.passive", model=model.id, owner="test")
    contract.devices = [instance]

    rendered = describe_device(contract, instance)

    # Verify Role line contains "component"
    assert "## Role" in rendered
    lines = rendered.split("\n")
    role_idx = next(i for i, line in enumerate(lines) if line == "## Role")
    role_value = lines[role_idx + 2].strip()
    assert role_value == "component", f"Expected 'component', got '{role_value}'"

    # Verify both fallback messages are present
    assert "## Measures\n\nNothing declared." in rendered
    assert "## Adjusts\n\nNothing declared." in rendered


def test_golden_jetson_orin_nano(x500_contract):
    device = x500_contract.device("dev.companion.jetson-orin-nano")
    rendered = describe_device(x500_contract, device)
    golden = (FIXTURES / "describe" / "x500_jetson.md").read_text(encoding="utf-8")
    assert rendered == golden


# --- `why` and `max_rate` on a Band ----------------------------------
# The `why` (<=512 chars) and `max_rate` (units/s) fields on a Band are part of
# the reference sheet and must stay there.


def _imu_with(**band_kwargs):
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    device = contract.device("dev.imu")
    model = contract.device_model(device.model)
    limit = model.hard_limits["accel_z"]
    model.hard_limits["accel_z"] = limit.model_copy(update=band_kwargs)
    return contract, device


def test_describe_prints_why_on_reference_sheet_when_present():
    contract, device = _imu_with(why="the die desolders past this")
    assert "(why: the die desolders past this)" in describe_device(contract, device)


def test_describe_renders_max_rate_when_present():
    contract, device = _imu_with(max_rate=12.5)
    assert "max rate 12.5 m/s^2/s" in describe_device(contract, device)


def test_describe_labels_ratings_envelopes_and_optional_enforcement():
    contract, device = _imu_with(enforced_by="firmware")
    device.envelopes[0].signals["accel_z"].band = (
        contract.device_model(device.model)
        .hard_limits["accel_z"]
        .model_copy(update={"enforced_by": "driver"})
    )
    device.power.choices = ["nominal"]

    rendered = describe_device(contract, device)

    assert "declared datasheet/model rating accel_z:" in rendered
    assert "observed envelope [bench-idle] signal accel_z:" in rendered
    assert "enforced by firmware, as declared" in rendered
    assert "enforced by driver, as declared" in rendered
    assert "allowed modes: nominal" in rendered


def test_describe_explains_limit_enforcement_metadata_without_physical_claim():
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    rail = contract.rail("rail.5v")
    assert rail is not None
    rail.capacity_enforced_by = "fuse"
    rendered = describe_system(contract)
    assert "enforced by fuse, as declared; Lockwire cannot see that it is fitted" in rendered


def test_describe_quotes_why_on_crossed_bound():
    """The reference sheet a crossed bound sends the engineer to carries the
    reason verbatim, beside the band it belongs to."""
    contract, device = _imu_with(lo=-1.0, hi=1.0, why="the die desolders past this")
    rendered = describe_device(contract, device)
    assert "accel_z: [-1, 1] m/s^2 (why: the die desolders past this)" in rendered


# ------------------------------------------------------------- power tree


def _rail(contract, rail_id):
    return next(r for r in contract.topology.rails if r.id == rail_id)


def _with_rail(contract, rail_id, **update):
    rails = [r.model_copy(update=update) if r.id == rail_id else r for r in contract.topology.rails]
    topology = contract.topology.model_copy(update={"rails": rails})
    return contract.model_copy(update={"topology": topology})


def test_power_tree_draws_a_converter_node_distinct_from_the_rail():
    """The converter is its own node, never the net standing in
    for the output rail — a lossy edge (efficiency != 1.0) must render a
    ``converter`` line that is neither rail's name."""
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    tree = "\n".join(render_power_tree(contract))
    assert "converter (efficiency: 0.85)" in tree
    assert "rail rail." not in tree  # the id already says rail (round 3)
    assert "- rail.22v:" in tree
    assert "- rail.5v:" in tree
    # the converter line names neither rail
    converter_line = next(line for line in tree.splitlines() if "converter" in line)
    assert "rail.22v" not in converter_line
    assert "rail.5v" not in converter_line


def test_power_tree_rail_without_voltage_renders_unknown():
    """The decisive check: a rail with no declared voltage must
    paint "unknown" in the tree, never a number (guessed or defaulted)."""
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    mutated = _with_rail(contract, "rail.22v", voltage=None)
    tree = "\n".join(render_power_tree(mutated))
    assert "- rail.22v: unknown, capacity 20.00 W" in tree
    # the number that used to sit there must be gone from that rail's line
    unknown_line = next(line for line in tree.splitlines() if "- rail.22v:" in line)
    assert "22.20" not in unknown_line


def test_power_tree_discloses_the_converter_ceiling_as_a_legend():
    """The tree only draws a converter node where the contract declares an
    efficiency below 1 — a real converter declared with a different
    efficiency signal is not shown. That ceiling must be visible to a reader
    of the rendered output, not only to a maintainer of the code, so any rail
    with ``upstream`` set must carry a plain-words legend line saying so."""
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    tree = "\n".join(render_power_tree(contract))
    assert any(rail.upstream is not None for rail in contract.topology.rails)
    assert (
        "converters are drawn where the lockfile declares an upstream and an efficiency below 1; "
        "a converter declared any other way is not shown"
    ) in tree


def test_describe_prints_the_same_force_numbers_the_payload_carries(tmp_path):
    """The reference file and the check document must not disagree.

    Anchored outside both: the two-mass fixture's CG is the hand-computed
    ``(2*0.0 + 6*1.0) / 8 = 0.75 m`` literal, so the two faces agreeing on a
    wrong number would still fail here.
    """
    contract_path = lockfile_only(FIXTURES / "twomass" / "lockwire.yaml", tmp_path)
    rendered = describe_system(load_contract(contract_path))
    forces = api.check(contract_path)["forces"]

    assert "## Forces" in rendered
    assert (
        "- centre of gravity: (0.750, 0.000, 0.000) m (kind: derived-by-compute_system_cg)"
        in rendered
    )
    assert "- total mass: 8 kg (kind: derived-by-compute_system_cg)" in rendered
    assert (
        "- reaction at mount base: 78.48 N (kind: derived-by-statics.support_reactions), "
        "moment 58.86 N*m" in rendered
    )

    # Every figure the payload carries names its kind on the page too: no number
    # reaches the reader stripped of its provenance.
    for row in forces["masses"] + forces["mounts"]:
        assert row["id"] in rendered
        if row["kind"] == "not_scored":
            assert row["not_scored_because"] in rendered
        else:
            assert f"(kind: {row['kind']})" in rendered


def test_describe_renders_the_concrete_catalog_part_for_a_copied_mass():
    contract = Contract(
        robot=RobotInfo(name="copied-catalog-mass"),
        devices=[
            DeviceInstance(
                id="dev.flight-controller",
                model="mdl.flight-controller",
                owner="test",
                physical={"mass": {"value": 50, "unit": "g"}},
                provenance=Provenance(
                    witness="human",
                    source="catalog comparison witness",
                    locked_at="2026-09-27",
                    compared_from="x500.flight-controller.pixhawk-6c",
                ),
            )
        ],
    )
    device = contract.device("dev.flight-controller")
    assert device is not None
    assert "compared_from: x500.flight-controller.pixhawk-6c" in describe_device(contract, device)


def test_zero_effort_limit_described_as_unset():
    from lockwire.describe import _joint_limit_lines

    joint = Joint(name="j", type="revolute", parent="a", child="b", limits=JointLimits(effort=0.0))
    assert "  - effort limit: unset (0)" in _joint_limit_lines(joint)


def test_human_power_tree_has_no_ids():
    contract = load_contract(FIXTURES / "contract_clean.yaml")
    tree = "\n".join(render_power_tree(contract, human=True))
    assert "dev." not in tree and "rail." not in tree and "efficiency" not in tree
    assert (
        "- converter" not in tree and " converter" in tree
    )  # labelled, never a bare lowercase row


def test_human_system_sheet_is_plain(x500_contract):
    text = describe_system(x500_contract, human=True)
    assert "CAN (DroneCAN) | CAN | 8 Mbit/s" in text and "e+06" not in text
    assert "| Endurance |" in text and "bud." not in text
    assert "\nBattery · " in text and "\n  - " in text
    assert "- Total mass: 665.6 g\n" in text  # joints move the CG, not the total
    assert "kind:" not in text and "device(s)" not in text
    assert "device(s)" in describe_system(x500_contract)


def test_human_sheet_plain_joints_battery_and_mass_reason(x500_contract):
    text = describe_system(x500_contract, human=True)
    assert "## Battery" not in text  # the battery's figures ride on the power-tree root
    assert "rail (" not in text and "capacity:" not in text
    assert human_name("END-EFFECTOR") == "end effector" and human_name("base_link") == "base"
    from lockwire.describe import _forces_plain

    doc = {
        "mass_total": {
            "kind": "not_scored",
            "not_scored_because": "no mass_total budget is declared",
        },
        "cg": {"kind": "not_scored"},
        "gravity": {"kind": "declared", "value": 9.81, "unit": "m/s^2"},
    }
    assert "- Total mass: NOT SCORED: no total-mass budget declared" in _forces_plain(doc)


def test_describe_refuses_a_device_id_that_leaves_the_out_folder(tmp_path):
    """device id `../../escaped` wrote `out/../../escaped.md`."""
    from fastapi.testclient import TestClient

    from lockwire.serve import create_app

    text = (FIXTURES / "contract_clean.yaml").read_text(encoding="utf-8")
    contract = tmp_path / "a" / "lockwire.yaml"
    contract.parent.mkdir()
    contract.write_text(text.replace("  - id: dev.esc.busless", "  - id: ../../escaped"))
    out = tmp_path / "a" / "b" / "out"
    result = runner.invoke(app, ["describe", str(contract), "--out", str(out)])
    assert result.exit_code == 2 and "refusing to write outside" in result.output
    body = {"command": "describe", "args": {"contract": str(contract), "out": str(out)}}
    client = TestClient(create_app("t"), base_url="http://127.0.0.1")
    reply = client.post("/v1/run", headers={"X-Lockwire-Token": "t"}, json=body).json()
    assert reply["exit_code"] == 2 and reply["refusal"].startswith("refusing to write outside")
    assert not (tmp_path / "a" / "escaped.md").exists()


def test_describe_signal_wire_shows_ends_not_none(x500_contract):
    end = {"device": "imu", "pin": 1}
    wire = {"id": "w.sig", "awg": 26, "installation": "enclosed", "owner": "w1"}
    wire |= {"from": end, "to": {**end, "device": "fc"}}
    wires = [Wire.model_validate(wire)]
    contract = x500_contract.model_copy(
        update={"topology": x500_contract.topology.model_copy(update={"wires": wires})}
    )
    rendered = describe_system(contract)
    # the ends sit in their own column, never in "rail" (round 3)
    assert "| wire | AWG | run | rail | between |" in rendered
    assert "| w.sig | 26 | enclosed |  | imu to fc |" in rendered


def test_describe_gaugeless_signal_wire_prints_blanks_not_none(x500_contract):
    end = {"device": "imu", "pin": 1}
    wire = {"id": "w.sig", "owner": "w1", "from": end, "to": {**end, "device": "fc"}}
    topology = x500_contract.topology.model_copy(update={"wires": [Wire.model_validate(wire)]})
    rendered = describe_system(x500_contract.model_copy(update={"topology": topology}))
    assert "| w.sig |  |  |  | imu to fc |" in rendered


def test_device_section_lists_connector_pins(x500_contract):
    from lockwire.schema import Connector, Pin

    device = x500_contract.device("dev.gnss.here3-plus")
    pins = [Pin(number=1, name="GND"), Pin(number=2, name="3V3")]
    device.connectors = [Connector(id="j1", type="qwiic", pins=pins)]
    assert "- connector j1 (qwiic): 1: GND, 2: 3V3" in describe_device(x500_contract, device)


def test_describe_marks_the_total_when_a_middle_link_has_no_mass(clean_contract):
    from lockwire.schema import Joint, Link
    from tests.test_statics import chain1

    def total(mid_kg, tip):
        kg, c = {"value": 1, "unit": "kg"}, clean_contract
        links = [Link(name="base", mass=kg, com=(0, 0, 0), frame="base"), Link(name="mid", mass=mid_kg)]
        joints = [Joint(name="j", type="revolute", parent="base", child="mid", axis=(0, 1, 0))]
        if tip:
            links.append(Link(name="tip", mass=kg, com=(0, 0, 0), frame="tip"))
            joints.append(Joint(name="j2", type="revolute", parent="mid", child="tip", axis=(0, 1, 0)))
        c.model, c.budgets = chain1(), []
        c.model.__dict__.update(links=links, joints=joints)
        return next(x for x in describe_system(c).splitlines() if "- total mass" in x)

    assert "INCOMPLETE: link 'mid' has no mass" in total(None, True)  # bites a silent total
    assert "INCOMPLETE" not in total({"value": 1, "unit": "kg"}, True)
    assert "INCOMPLETE" not in total(None, False)  # a leaf frame is normal


def test_describe_shows_a_mass_tolerance_beside_the_mass():
    link = Link(name="a", mass=Quantity(value=1.2, unit="kg"), mass_tolerance=Tolerance(rel_pct=2))
    prov = Provenance(witness="t", source="x", locked_at="2026-01-01")
    model = ModelRecord(
        source="x", source_sha256="x", structure_hash="x", links=[link], provenance=prov
    )
    c = Contract(robot=RobotInfo(name="r"), model=model)
    assert "- mass model/links/a/mass: 1.2 kg (kind: declared) (\u00b1 2 %)" in describe_system(c)
    link.mass_tolerance = None
    assert "(\u00b1" not in describe_system(c)


def test_describe_names_a_family_and_says_when_no_source_is_recorded(x500_contract):
    device = x500_contract.device("dev.companion.jetson-orin-nano")
    device.provenance.source = ""
    rendered = describe_device(x500_contract, device)
    assert "- family: Companion computer (fam.companion.sbc)" in rendered
    assert "  - source: no source recorded" in rendered and "source: \n" not in rendered


def test_describe_at_80_columns_leaves_no_source_line_bare(monkeypatch):
    from rich.console import Console

    from lockwire import cli
    from lockwire.start_operation import EXAMPLES

    monkeypatch.setattr(cli, "console", Console(width=80))
    out = CliRunner().invoke(app, ["describe", str(EXAMPLES / "quadruped" / "contract.yaml")]).output
    assert "source:" in out and [ln for ln in out.splitlines() if ln.rstrip().endswith("source:")] == []


def test_describe_headings_power_tree_and_wires_name_each_id():
    from lockwire.start_operation import EXAMPLES

    out = CliRunner().invoke(app, ["describe", str(EXAMPLES / "arm-power" / "contract.yaml")]).output
    assert "- family: Smart servo (fam.servo.smart)" in out and "# dev.servo.shoulder\n" in out  # no made-up names
    assert "- load dev.jetson: 11.25 W" in out and "Jetson (dev.jetson)" not in out
    assert "| w.pack | 22 | in free air | rail.battery |" in out and "free_air" not in out


def test_describe_name_heads_the_part_and_its_model_line_with_the_recorded_name(tmp_path):
    from conftest import lock_with_picked_part, without_names

    path, device = lock_with_picked_part(tmp_path)
    named = load_contract(path)
    sheet = describe_device(named, named.device(device), human=True)
    assert sheet.splitlines()[0] == "# Raspberry Pi 5" and "- model: Raspberry Pi 5" in sheet.splitlines()
    plain = without_names(load_contract(path))
    old = describe_device(plain, plain.device(device), human=True)
    assert old.splitlines()[0] != "# Raspberry Pi 5" and "Raspberry Pi 5" not in "\n".join(old.splitlines()[:2])
    # the engineer face keeps ids, named lock or not
    assert describe_device(named, named.device(device)) == describe_device(plain, plain.device(device))
    assert "Raspberry Pi 5 · " in describe_system(named, human=True)  # the power tree row


def test_describe_name_two_devices_on_one_named_model_stay_apart(tmp_path):
    from conftest import lock_with_picked_part

    path, device = lock_with_picked_part(tmp_path, second_device=True)
    contract = load_contract(path)
    first, spare = (describe_device(contract, contract.device(d), human=True) for d in (device, "dev.pi-spare"))
    assert first.splitlines()[0] != spare.splitlines()[0]  # told apart by their own names
    assert "Raspberry Pi 5" not in first.splitlines()[0] + spare.splitlines()[0]
    assert "- model: Raspberry Pi 5" in first and "- model: Raspberry Pi 5" in spare  # the model is named where it is named
