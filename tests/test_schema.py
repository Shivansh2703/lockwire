import datetime as dt
import importlib.util
import json
import re
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from pydantic import ValidationError
from ruamel.yaml import YAML

from lockwire.checks import check_reference_integrity
from lockwire.schema import (
    MAX_CONTRACT_BYTES,
    REJECT_YAML_ANCHORS_ALIASES,
    Actuator,
    PrintedLink,
    Band,
    ContractError,
    Battery,
    Budget,
    Bus,
    ContextEnvelope,
    Contract,
    DependencyEdge,
    DeviceFamily,
    DeviceIdentity,
    DeviceInstance,
    DeviceModel,
    Driver,
    FittedBandAllocation,
    FittedBandEvidence,
    Host,
    InputVoltageRange,
    Joint,
    JointLimits,
    Link,
    LinkBudget,
    ModelRecord,
    Physical,
    PowerDraw,
    PowerMode,
    Provenance,
    Quantity,
    Rail,
    ReviewNote,
    RobotInfo,
    SignalEnvelope,
    ThermalLimit,
    Tolerance,
    Wire,
    load_contract,
    load_contract_bytes,
    save_contract,
    tolerance_corners,
    upgrade_contract_document,
    upgrade_contract_text,
)


def _clean_data() -> dict:
    """Load the checked-in fixture, which is natively v0.2.

    This previously migrated a v0.1 fixture in memory. The file itself is now migrated, so the in-memory
    migration became a double-migration and raised KeyError('bus').
    """
    path = Path(__file__).parent / "fixtures" / "contract_clean.yaml"
    with open(path) as f:
        return YAML().load(f)


def test_dds_deadline_must_be_an_integral_nanosecond_count():
    """DDS Duration cannot represent a fractional nanosecond honestly."""
    assert Driver(dds_deadline_s=3e-9).dds_deadline_s == 3e-9
    with pytest.raises(ValidationError, match="integral number of nanoseconds"):
        Driver(dds_deadline_s=1.5e-9)


@pytest.fixture
def clean_contract() -> Contract:
    return Contract.model_validate(_clean_data())


def _rich_contract() -> Contract:
    return Contract.model_validate(
        {
            "schema_version": "0.2",
            "robot": {"name": "richbot"},
            "model": {
                "source": "robot.urdf",
                "source_sha256": "a" * 64,
                "structure_hash": "derived-not-authored",
                "links": [
                    {"name": "base_link", "mass": {"value": 4.0, "unit": "kg"}},
                    {"name": "wheel_link", "mass": {"value": 0.5, "unit": "kg"}},
                ],
                "joints": [
                    {
                        "name": "wheel_joint",
                        "type": "revolute",
                        "parent": "base_link",
                        "child": "wheel_link",
                        "origin": {"xyz": [0.2, 0.0, 0.0], "rpy": [0.0, 0.0, 0.0]},
                        "axis": [0.0, 1.0, 0.0],
                        "limits": {
                            "lower": -3.14,
                            "upper": 3.14,
                            "effort": 8.0,
                            "velocity": 20.0,
                        },
                    }
                ],
                "provenance": {
                    "witness": "w2",
                    "source": "robot.urdf",
                    "locked_at": "2026-07-25",
                },
            },
            "families": [{"id": "fam.motor", "name": "Drive motor"}],
            "device_models": [
                {
                    "id": "mdl.motor",
                    "family": "fam.motor",
                    "actuator": {
                        "gear_ratio": 6.0,
                        "torque_constant": 0.08,
                        "torque_continuous": 1.2,
                        "torque_peak": 2.4,
                        "encoder_cpr": 2048,
                    },
                }
            ],
            "devices": [
                {
                    "id": "dev.motor.left",
                    "model": "mdl.motor",
                    "drives_joint": "wheel_joint",
                    "identity": {
                        "bus_ref": "bus.can0",
                        "host": "computer",
                        "can_id": "42",
                    },
                    "driver": {
                        "node": "/drive",
                        "nominal_rate_hz": 100.0,
                        "payload_bytes": 16,
                    },
                    "physical": {
                        "mass": {"value": 300, "unit": "g"},
                        "mount_frame": "base_link",
                    },
                    "power": {
                        "rail": "rail.5v",
                        "draw": {"value": 10, "unit": "W"},
                    },
                    "envelopes": [
                        {
                            "context": "nominal-op",
                            "rate_hz": {"lo": 95, "hi": 105, "unit": "Hz"},
                            "n": 200,
                            "n_eff": 140,
                            "coverage": 0.95,
                            "confidence": 0.95,
                            "signals": {
                                "speed": {
                                    "band": {"lo": -20, "hi": 20, "unit": "rad/s"},
                                    "variance_floor": 0.001,
                                    "n": 200,
                                    "n_eff": 140,
                                    "coverage": 0.95,
                                    "confidence": 0.95,
                                }
                            },
                            "provenance": {
                                "witness": "live",
                                "source": "bag-001",
                                "locked_at": "2026-07-25",
                            },
                        }
                    ],
                    "owner": "robotics",
                }
            ],
            "topology": {
                "hosts": [{"id": "computer"}],
                "buses": [
                    {
                        "id": "bus.can0",
                        "kind": "can",
                        "host": "computer",
                        "bitrate": 1_000_000,
                    }
                ],
                "rails": [
                    {
                        "id": "rail.12v",
                        "voltage": {"value": 12, "unit": "V"},
                        "capacity": {"value": 120, "unit": "W"},
                        "upstream": "battery",
                    },
                    {
                        "id": "rail.5v",
                        "voltage": {"value": 5, "unit": "V"},
                        "capacity": {"value": 30, "unit": "W"},
                        "upstream": "rail.12v",
                        "efficiency": 0.85,
                    },
                ],
                "wires": [
                    {
                        "id": "wire.rail.5v",
                        "awg": 16,
                        "installation": "enclosed",
                        "rail": "rail.5v",
                        "owner": "robotics",
                    }
                ],
                "battery": {
                    "capacity": {"value": 100, "unit": "Wh"},
                    "voltage": {"value": 22.2, "unit": "V"},
                },
            },
            "budgets": [
                {
                    "id": "bud.rail.5v",
                    "kind": "rail_power",
                    "limit": {"value": 25, "unit": "W"},
                    "rail": "rail.5v",
                    "owner": "robotics",
                }
            ],
        }
    )


def test_fixture_loads_and_round_trips(clean_contract, tmp_path):
    out = tmp_path / "roundtrip.yaml"
    save_contract(clean_contract, out)
    # MUTATION-BITE: catches save/load dropping or changing existing contract fields.
    assert load_contract(out) == clean_contract.model_copy(update={"schema_version": "0.9"})  # a save moves it up


def test_printed_link_printer_round_trips_and_is_none_when_absent(clean_contract, tmp_path):
    kw = dict(material="PLA", infill_pct=20, walls=2, layers="along", diameter_mm=10)
    assert PrintedLink(**kw).printer is None
    clean_contract.schema_version = "0.6"
    clean_contract.printed = {"arm": PrintedLink(printer="Prusa MK4", **kw)}
    out = tmp_path / "p.yaml"
    save_contract(clean_contract, out)
    assert load_contract(out).printed["arm"].printer == "Prusa MK4"


def test_device_input_voltage_range_is_optional(clean_contract):
    assert all(
        model.input_voltage_range is None for model in clean_contract.device_models
    )  # Standing question: fails if the additive field makes old contracts declare a range.


@pytest.mark.parametrize("field", ["min", "max"])
def test_device_input_voltage_range_requires_voltage_quantities(field):
    values = {
        "min": Quantity(value=7, unit="V"),
        "max": Quantity(value=20, unit="V"),
    }
    values[field] = Quantity(value=7, unit="W")

    with pytest.raises(ValidationError, match="requires dimension 'voltage'"):
        InputVoltageRange(**values)
    # Standing question: fails if either range endpoint stops enforcing the voltage role.


def test_device_input_voltage_range_must_be_ordered():
    with pytest.raises(ValidationError, match="input voltage range min"):
        DeviceModel(
            id="mdl.sensor",
            family="fam.sensor",
            input_voltage_range=InputVoltageRange(
                min=Quantity(value=20, unit="V"),
                max=Quantity(value=7, unit="V"),
            ),
        )
    # Standing question: fails if an inverted declared range is accepted as meaningful.


def test_rail_voltage_range_and_current_limit_are_optional(clean_contract):
    assert all(
        rail.voltage_range is None and rail.current_limit is None
        for rail in (clean_contract.topology.rails if clean_contract.topology else [])
    )  # absent -> not scored, never zero; fails if the additive fields self-populate.


def test_rail_voltage_range_must_be_ordered():
    with pytest.raises(ValidationError, match="input voltage range min"):
        Rail(
            id="rail.new",
            capacity=Quantity(value=10, unit="W"),
            voltage_range=InputVoltageRange(
                min=Quantity(value=50, unit="V"),
                max=Quantity(value=30, unit="V"),
            ),
        )


def test_rail_voltage_outside_voltage_range_refused():
    with pytest.raises(ValidationError, match="outside declared voltage_range"):
        Rail(
            id="rail.new",
            capacity=Quantity(value=10, unit="W"),
            voltage=Quantity(value=60, unit="V"),
            voltage_range=InputVoltageRange(
                min=Quantity(value=30, unit="V"),
                max=Quantity(value=50, unit="V"),
            ),
        )


def test_rail_with_only_voltage_range_loads():
    rail = Rail(
        id="rail.new",
        capacity=Quantity(value=10, unit="W"),
        voltage_range=InputVoltageRange(
            min=Quantity(value=30.4, unit="V"),
            max=Quantity(value=50.4, unit="V"),
        ),
        current_limit=Quantity(value=3, unit="A"),
    )
    assert rail.voltage is None
    assert rail.voltage_range.min.value == 30.4
    assert rail.current_limit.base() == 3.0


def test_rail_current_limit_requires_current_dimension():
    with pytest.raises(ValidationError, match="requires dimension 'current'"):
        Rail(
            id="rail.new",
            capacity=Quantity(value=10, unit="W"),
            current_limit=Quantity(value=3, unit="V"),
        )


def _contract_files() -> list[Path]:
    """Every checked-in *contract* yaml — not bag manifests or recording
    baselines, which share the .yaml extension but aren't Contract documents."""
    fixtures_dir = Path(__file__).parent / "fixtures"
    examples_dir = (Path(__file__).parent / ".." / "examples").resolve()
    candidates = sorted((fixtures_dir).glob("*.yaml")) + sorted(
        (fixtures_dir / "x500").glob("*.yaml")
    )
    for path in sorted(examples_dir.glob("**/*.yaml")):
        if (
            "bags" in path.parts
            or path.name == "manifest.yaml"
            or path.name.startswith("baseline_")
        ):
            continue
        candidates.append(path)
    return candidates


@pytest.mark.parametrize(
    "path", _contract_files(), ids=lambda p: str(p.relative_to(Path(__file__).parent.parent))
)
def test_every_checked_in_fixture_and_example_still_loads(path):
    # MUTATION-BITE-adjacent: catches Rail.voltage_range/current_limit breaking a
    # checked-in contract that never declares either field.
    load_contract(path)


def test_v02_round_trip_preserves_every_new_field(tmp_path):
    contract = _rich_contract()
    out = tmp_path / "rich-roundtrip.yaml"
    save_contract(contract, out)
    # MUTATION-BITE: catches any new field omitted by serialization or validation.
    assert load_contract(out) == contract.model_copy(update={"schema_version": "0.9"})  # a save moves it up


def _datasheet_provenance() -> dict:
    return {
        "witness": "w0",
        "source": "vendor-datasheet.pdf",
        "locked_at": "2026-07-26",
    }


@pytest.mark.parametrize(
    "entity",
    [
        DeviceFamily(
            id="fam.motor",
            name="Motor",
            min_capture_window_s=30,
            provenance=_datasheet_provenance(),
        ),
        Host(
            id="flight-controller",
            provenance=_datasheet_provenance(),
        ),
        Bus(
            id="bus.can0",
            kind="can",
            host="flight-controller",
            bitrate=1_000_000,
            provenance=_datasheet_provenance(),
        ),
        Rail(
            id="rail.5v",
            voltage=Quantity(value=5, unit="V"),
            capacity=Quantity(value=15, unit="W"),
            provenance=_datasheet_provenance(),
        ),
        Wire(
            id="wire.rail.5v",
            awg=16,
            installation="free_air",
            rail="rail.5v",
            owner="power",
            provenance=_datasheet_provenance(),
        ),
        Budget(
            id="bud.rail.5v",
            kind="rail_power",
            limit=Quantity(value=15, unit="W"),
            rail="rail.5v",
            owner="power",
            provenance=_datasheet_provenance(),
        ),
    ],
    ids=["family", "host", "bus", "rail", "wire", "budget"],
)
def test_provenance_attaches_to_engineering_entities(entity):
    # MUTATION-BITE: each row fails if that entity drops or rejects its provenance block.
    assert entity.provenance == Provenance.model_validate(_datasheet_provenance())


def test_engineering_entities_without_provenance_still_validate():
    contract = _rich_contract()
    # MUTATION-BITE: catches making any newly provenance-capable entity require the field.
    assert contract.families[0].provenance is None
    assert contract.topology.hosts[0].provenance is None
    assert contract.topology.buses[0].provenance is None
    assert contract.topology.rails[0].provenance is None
    assert contract.budgets[0].provenance is None


def _review_note(**overrides) -> dict:
    data = {
        "state": "questioned",
        "witness": "Maya Chen",
        "at": "2026-09-08",
        "note": "the datasheet page does not say 20.8 W",
    }
    data.update(overrides)
    return data


def test_review_state_is_only_approved_or_questioned():
    ReviewNote.model_validate(_review_note(state="approved", note=None))
    ReviewNote.model_validate(_review_note(state="questioned"))
    # MUTATION-BITE: accepting any other string breaks this refusal.
    with pytest.raises(ValidationError):
        ReviewNote.model_validate(_review_note(state="maybe"))


@pytest.mark.parametrize("bad_witness", ["", "   ", "you", "You", "claude", "assistant"])
def test_review_note_refuses_a_blank_or_you_witness(bad_witness):
    # MUTATION-BITE: skipping validate_witness on this field breaks every case here.
    with pytest.raises(ValidationError):
        ReviewNote.model_validate(_review_note(witness=bad_witness))


def test_a_questioned_review_requires_a_note():
    ReviewNote.model_validate(_review_note(state="approved", note=None))
    # MUTATION-BITE: making note optional for "questioned" breaks this refusal.
    with pytest.raises(ValidationError):
        ReviewNote.model_validate(_review_note(state="questioned", note=None))


def test_a_contract_with_review_notes_round_trips(tmp_path):
    # Anchored on the checked-in fixture's literal text, not
    # on a model also dumped.
    fixture = Path(__file__).parent / "fixtures" / "review_notes.yaml"
    contract = load_contract(fixture)
    review = contract.topology.rails[0].provenance.reviews[0]
    assert (review.state, review.witness, review.note) == (
        "questioned",
        "Maya Chen",
        "the datasheet page does not say 20.8 W",
    )
    out = tmp_path / "review-roundtrip.yaml"
    save_contract(contract, out)
    assert load_contract(out) == contract.model_copy(update={"schema_version": "0.9"})  # a save moves it up


def test_a_contract_with_no_reviews_key_writes_back_with_no_reviews_key(tmp_path):
    # reviews is optional; absent must stay absent. A contract that never
    # mentions reviews must not gain `reviews: []` in every provenance block
    # (contract_clean.yaml carries several) the first time anything writes it
    # -- that's a silent migration of every checked-in lockfile arriving as a
    # side effect. Byte-diff, not object-equality: an object round-trip would
    # still pass while the file text quietly grew the key.
    #
    # The "original" is this change's own first save, not the checked-in fixture
    # text verbatim -- save_contract's dumper normalises quoting/comments
    # regardless of reviews, so a diff against the hand-written fixture would
    # fail on that noise. Comparing a save to a save isolates exactly the
    # question this test asks: does loading a no-reviews contract and saving
    # it again change the bytes.
    fixture = Path(__file__).parent / "fixtures" / "contract_clean.yaml"
    original = tmp_path / "original.yaml"
    save_contract(load_contract(fixture), original)
    assert "reviews" not in original.read_text()

    resaved = tmp_path / "resaved.yaml"
    save_contract(load_contract(original), resaved)
    # MUTATION-BITE: `reviews: list[ReviewNote] = []` (no `| None`) reintroduces
    # `reviews: []` in every provenance block on this second save and the
    # diff goes non-empty.
    assert resaved.read_text() == original.read_text()


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (DeviceFamily, {"id": "fam.motor", "name": "Motor"}),
        (Host, {"id": "computer"}),
        (Bus, {"id": "bus.can0", "kind": "can", "host": "computer"}),
        (
            Rail,
            {
                "id": "rail.5v",
                "voltage": {"value": 5, "unit": "V"},
                "capacity": {"value": 15, "unit": "W"},
            },
        ),
        (
            Wire,
            {
                "id": "wire.rail.5v",
                "awg": 16,
                "installation": "free_air",
                "rail": "rail.5v",
                "owner": "power",
            },
        ),
        (
            Budget,
            {
                "id": "bud.rail.5v",
                "kind": "rail_power",
                "limit": {"value": 15, "unit": "W"},
                "rail": "rail.5v",
                "owner": "power",
            },
        ),
    ],
    ids=["family", "host", "bus", "rail", "wire", "budget"],
)
def test_malformed_provenance_fails_loudly(model, data):
    # MUTATION-BITE: catches a loose scalar provenance shape being silently accepted.
    with pytest.raises(ValidationError, match="provenance"):
        model.model_validate({**data, "provenance": "vendor-datasheet.pdf"})


def test_unknown_key_rejected():
    # MUTATION-BITE: catches weakening the closed-world extra="forbid" contract.
    with pytest.raises(ValidationError):
        Contract.model_validate({"robot": {"name": "x"}, "budgetts": []})


def test_unknown_unit_rejected():
    # MUTATION-BITE: catches Quantity accepting units the conversion table cannot handle.
    with pytest.raises(ValidationError):
        Quantity(value=1.0, unit="furlong")


def test_bag_units_validate_with_deliberate_conversion_semantics():
    pressure_pa = Band(lo=101_300, hi=101_400, unit="Pa")
    pressure_hpa = Band(lo=1013, hi=1014, unit="hPa")
    temperature_bag = Band(lo=20, hi=25, unit="degC")
    temperature_contract = Band(lo=20, hi=25, unit="C")

    # MUTATION-BITE: catches Pa being silently aliased to hPa despite the 100x magnitude.
    assert pressure_hpa.contains(pressure_pa)
    # MUTATION-BITE: catches degC diverging from the existing C spelling.
    assert temperature_contract.contains(temperature_bag)


def test_gnss_degree_units_validate():
    envelope = ContextEnvelope(
        context="nominal-op",
        signals={
            "latitude_deg": SignalEnvelope(band=Band(lo=43.6, hi=43.7, unit="deg")),
            "longitude_deg": SignalEnvelope(band=Band(lo=-79.4, hi=-79.3, unit="deg")),
        },
        provenance=Provenance(
            witness="live",
            source="clean-bag",
            locked_at="2026-07-26",
        ),
    )

    # MUTATION-BITE: catches the bag's scalar angle vocabulary being rejected or rewritten.
    assert envelope.signals["latitude_deg"].band.unit == "deg"
    assert envelope.signals["longitude_deg"].band.unit == "deg"


def test_oneshot_variance_min_is_independent_of_variance_floor():
    """Stage-3 field coexists with CUSUM reference; neither aliases the other."""
    signal = SignalEnvelope(
        band=Band(lo=-10.5, hi=-9.0, unit="m/s^2"),
        variance_floor=1.0e-4,
        oneshot_variance_min=5.8e-5,
    )
    assert signal.variance_floor == 1.0e-4
    assert signal.oneshot_variance_min == 5.8e-5
    # Extra key rejection still holds (typo must not silently become a floor).
    with pytest.raises(ValidationError):
        SignalEnvelope(
            band=Band(lo=-10.5, hi=-9.0, unit="m/s^2"),
            variance_min=0.001,  # type: ignore[call-arg]
        )


def test_clean_contract_declares_oneshot_variance_min_on_imu_accel_z():
    contract = load_contract(Path(__file__).parent / "fixtures" / "contract_clean.yaml")
    imu = next(d for d in contract.devices if d.id == "dev.imu")
    # A device may declare several envelopes per context: the shape law
    # forbids mixed provenance inside one envelope.
    nominal = next(e for e in imu.envelopes if e.context == "nominal-op" and "accel_z" in e.signals)
    assert "accel_z" in nominal.signals
    floor = nominal.signals["accel_z"].oneshot_variance_min
    assert floor is not None and floor > 0.0
    # CUSUM reference on bench-idle must remain untouched as its own field.
    bench = next(e for e in imu.envelopes if e.context == "bench-idle")
    assert bench.signals["accel_z"].variance_floor == 1.0e-4
    assert bench.signals["accel_z"].oneshot_variance_min == floor


def test_invalid_unit_rejected_on_assignment():
    quantity = Quantity(value=2.0, unit="W")
    # MUTATION-BITE: catches programmatic mutation bypassing the known-unit validator.
    with pytest.raises(ValidationError, match="unknown unit 'banana'"):
        quantity.unit = "banana"


def test_power_draw_dimension_rejected_on_assignment():
    power = PowerDraw(rail="rail.5v", draw=Quantity(value=2.0, unit="W"))
    # MUTATION-BITE: catches assignment bypassing the dimension guard for a power-role field.
    with pytest.raises(ValidationError, match="requires dimension 'power'.*'current'"):
        power.draw = Quantity(value=2.0, unit="A")


def test_in_place_list_mutation_requires_explicit_revalidation(clean_contract):
    original_count = len(clean_contract.devices)
    clean_contract.devices.append(clean_contract.devices[0].model_copy(deep=True))
    # MUTATION-BITE: documents that list append is not pydantic field assignment.
    assert len(clean_contract.devices) == original_count + 1
    # MUTATION-BITE: catches explicit revalidation missing duplicate ids added in place.
    with pytest.raises(ValidationError, match=r"duplicate id\(s\) in devices"):
        clean_contract.revalidate()


def test_power_draw_rejects_current_dimension():
    # MUTATION-BITE: catches the live wrong-GO bug where a power draw in amps is summed as watts.
    with pytest.raises(ValidationError, match="requires dimension 'power'.*'current'"):
        PowerDraw(rail="rail.5v", draw=Quantity(value=2.0, unit="A"))


def test_power_draw_is_optional():
    """A device on a rail with no declared draw loads cleanly — an
    unknown consumer, never a 0 W one."""
    power = PowerDraw(rail="rail.5v")
    assert power.draw is None


def test_power_modes_require_a_fallback_draw():
    """Modes need a nominal draw to fall back to — a device with modes
    but no nominal draw is refused, not silently unscoreable per mode."""
    with pytest.raises(ValidationError, match="modes require a nominal 'draw'"):
        PowerDraw(
            rail="rail.5v",
            modes=[PowerMode(name="peak", draw=Quantity(value=3.0, unit="W"))],
        )  # bites modes surviving with no fallback draw


def test_power_choices_are_optional_declared_unique_mode_names():
    modes = [PowerMode(name="low", draw=Quantity(value=3.0, unit="W"))]
    power = PowerDraw(
        rail="rail.5v",
        draw=Quantity(value=5.0, unit="W"),
        modes=modes,
        choices=["nominal", "low"],
    )
    assert power.choices == ["nominal", "low"]
    assert PowerDraw(rail="rail.5v", draw=Quantity(value=5.0, unit="W")).choices is None

    for choices in ([], [""], ["   "], ["low", "low"], ["missing"]):
        with pytest.raises(ValidationError):
            PowerDraw(
                rail="rail.5v",
                draw=Quantity(value=5.0, unit="W"),
                modes=modes,
                choices=choices,
            )


def test_rail_voltage_is_optional_capacity_still_required():
    """A rail with no declared voltage loads cleanly; capacity is still
    required — it's the one thing power budgets need regardless of voltage."""
    rail = Rail(id="rail.new", capacity=Quantity(value=10, unit="W"))
    assert rail.voltage is None

    with pytest.raises(ValidationError, match="capacity"):
        Rail.model_validate({"id": "rail.new", "voltage": {"value": 5, "unit": "V"}})


def test_draw_mode_rejects_non_power_quantity():
    # MUTATION-BITE: catches named mode draws bypassing the power-role guard.
    with pytest.raises(ValidationError, match="requires dimension 'power'.*'current'"):
        PowerMode(name="peak", draw=Quantity(value=3.0, unit="A"))


def test_mount_xyz_is_optional_and_requires_length_quantities():
    legacy = Physical(mass=Quantity(value=1, unit="kg"), mount_frame="base")
    assert legacy.mount_xyz is None  # bites making the additive field required

    with pytest.raises(ValidationError, match="requires dimension 'length'.*'time'"):
        Physical(
            mass=Quantity(value=1, unit="kg"),
            mount_frame="base",
            mount_xyz=(
                Quantity(value=0, unit="m"),
                Quantity(value=0, unit="m"),
                Quantity(value=1, unit="s"),
            ),
        )


def test_physical_mass_is_optional_mount_frame_still_required():
    """A physical block with a frame (and optionally an offset) but no mass
    loads cleanly — a missing mass is a coverage gap, not a validation error."""
    placed_only = Physical(mount_frame="base")
    assert placed_only.mass is None


def test_physical_mount_frame_is_optional_too():
    """Mount_frame becomes optional as well — a bare mass with no frame
    loads cleanly (excluded from CG, disclosed, never a validation error)."""
    weighed_only = Physical.model_validate({})
    assert weighed_only.mass is None
    assert weighed_only.mount_frame is None


def test_mount_xyz_still_requires_mount_frame():
    """Mount_frame becoming optional must not let mount_xyz float free of
    a frame — the offset means nothing without one."""
    with pytest.raises(ValidationError, match="mount_xyz requires mount_frame"):
        Physical(
            mount_xyz=(
                Quantity(value=0, unit="m"),
                Quantity(value=0, unit="m"),
                Quantity(value=0, unit="m"),
            )
        )  # bites mount_xyz surviving with no mount_frame


@pytest.mark.parametrize(
    ("factory", "match"),
    [
        (
            lambda: Physical(
                mass=Quantity(value=1, unit="W"),
                mount_frame="base",
            ),
            "requires dimension 'mass'",
        ),
        (
            lambda: Rail(
                id="rail",
                voltage=Quantity(value=5, unit="W"),
                capacity=Quantity(value=5, unit="W"),
            ),
            "requires dimension 'voltage'",
        ),
        (
            lambda: Rail(
                id="rail",
                voltage=Quantity(value=5, unit="V"),
                capacity=Quantity(value=2, unit="A"),
            ),
            "requires dimension 'power'",
        ),
        (
            lambda: Battery(capacity=Quantity(value=5, unit="W")),
            "requires dimension 'energy'",
        ),
        (
            lambda: Battery(
                capacity=Quantity(value=5, unit="Wh"),
                voltage=Quantity(value=5, unit="W"),
            ),
            "requires dimension 'voltage'",
        ),
        (
            lambda: Budget(
                id="bud",
                kind="endurance",
                limit=Quantity(value=30, unit="W"),
                owner="robotics",
            ),
            "requires dimension 'time'",
        ),
        (
            lambda: Budget(
                id="bud",
                kind="mass_total",
                limit=Quantity(value=30, unit="min"),
                owner="robotics",
            ),
            "requires dimension 'mass'",
        ),
        (
            lambda: Budget(
                id="bud",
                kind="rail_power",
                limit=Quantity(value=2, unit="A"),
                rail="rail",
                owner="robotics",
            ),
            "requires dimension 'power'",
        ),
    ],
)
def test_every_quantity_role_rejects_the_wrong_dimension(factory, match):
    # MUTATION-BITE: each row kills removal or miswiring of one role-specific dimension guard.
    with pytest.raises(ValidationError, match=match):
        factory()


def test_band_ordering_enforced():
    # MUTATION-BITE: catches inverted envelope bounds reaching comparison code.
    with pytest.raises(ValidationError):
        Band(lo=10, hi=-10, unit="Hz")


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_non_finite_numbers_refused(bad):
    # a NaN/inf band must never load (NaN compares False, so it would pass the gate).
    with pytest.raises(ValidationError, match="finite"):
        Band(lo=bad, hi=bad, unit="Hz")


def test_tolerance_exactly_one():
    # MUTATION-BITE: catches ambiguous tolerances carrying both relative and absolute values.
    with pytest.raises(ValidationError):
        Tolerance(rel_pct=5, abs=Quantity(value=1, unit="g"))
    # MUTATION-BITE: catches empty tolerances reaching dependency checks.
    with pytest.raises(ValidationError):
        Tolerance()


def test_unknown_context_rejected(clean_contract):
    dumped = clean_contract.model_dump(mode="json")
    dumped["devices"][0]["envelopes"][0]["context"] = "orbit"
    # MUTATION-BITE: catches context proliferation outside the locked context set.
    with pytest.raises(ValidationError):
        Contract.model_validate(dumped)


def test_resolve_paths(clean_contract):
    mass = clean_contract.resolve("devices/dev.imu/physical/mass")
    # MUTATION-BITE: catches list resolution selecting the wrong device row.
    assert mass["value"] == 12
    # MUTATION-BITE: catches resolve losing the full Quantity representation.
    assert mass["unit"] == "g"
    # MUTATION-BITE: catches missing paths silently resolving to another row.
    with pytest.raises(KeyError):
        clean_contract.resolve("devices/dev.nope/physical/mass")


def test_minimal_contract_valid():
    contract = Contract(robot=RobotInfo(name="bare"))
    # MUTATION-BITE: catches failure to advance the authored contract default to v0.8.
    assert contract.schema_version == "0.9"


def test_v04_upgrade_is_pure_and_legacy_documents_remain_legacy():
    legacy = {"schema_version": "0.2", "robot": {"name": "legacy"}}
    proposal = upgrade_contract_document(legacy)
    assert legacy["schema_version"] == "0.2"
    assert proposal["schema_version"] == "0.9" and list(proposal)[-1] == "lockfile_end"
    assert Contract.model_validate(legacy).schema_version == "0.2"
    assert "schema_version: '0.9'" in upgrade_contract_text(
        'schema_version: "0.3"\nrobot:\n  name: legacy\n'
    )


def test_v04_upgrade_refuses_actuator_cases_hidden_in_legacy_version():
    fixture = Path(__file__).parent / "fixtures" / "actuator_review_e2e" / "contract.yaml"
    legacy = json.loads(fixture.read_text())
    legacy["schema_version"] = "0.3"
    legacy.pop("structural")
    legacy.pop("simulation")
    assert legacy["actuator_cases"]
    with pytest.raises(ValidationError, match="actuator_cases require schema_version '0.4'"):
        Contract.model_validate(legacy)
    assert Contract.model_validate(legacy | {"schema_version": "0.5"}).actuator_cases

    with pytest.raises(ValueError, match="legacy lockfile must not contain actuator_cases"):
        upgrade_contract_document(legacy)
    assert legacy["schema_version"] == "0.3"
    empty = {"schema_version": "0.2", "robot": {"name": "old"}, "actuator_cases": []}
    assert upgrade_contract_document(empty)["actuator_cases"] == []


def _fitted_contract() -> Contract:
    path = "devices/dev.sensor/envelopes/nominal-op/rate_hz"
    return Contract(
        robot=RobotInfo(name="fitted"),
        devices=[
            DeviceInstance(
                id="dev.sensor",
                model="mdl.sensor",
                owner="test",
                envelopes=[
                    ContextEnvelope(
                        context="nominal-op",
                        rate_hz=Band(lo=9.0, hi=11.0, unit="Hz"),
                        fitted_bands={
                            "rate_hz": FittedBandEvidence(
                                rank=1,
                                n_eff=100,
                                alpha=0.005,
                            )
                        },
                        provenance=Provenance(
                            witness="live",
                            source="known-good",
                            locked_at="2026-07-29",
                            bag_sha256="a" * 64,
                        ),
                    )
                ],
            )
        ],
        fitted_band_allocations=[
            FittedBandAllocation(
                context="nominal-op",
                channels=["rate/dev.sensor"],
                fitted_bands=[path],
                denominator=1,
            )
        ],
    )


def test_fitted_band_schema_and_allocation_ledger_validate_together():
    contract = _fitted_contract()
    evidence = contract.devices[0].envelopes[0].fitted_bands["rate_hz"]
    assert evidence.rank == 1
    assert evidence.n_eff == 100
    assert evidence.alpha == 0.005
    assert contract.fitted_band_allocations[0].denominator == 1
    legacy_v03 = contract.model_dump(mode="python")
    legacy_v03["schema_version"] = "0.3"
    assert Contract.model_validate(legacy_v03).schema_version == "0.3"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rank", True),
        ("rank", 0),
        ("n_eff", 1.5),
        ("n_eff", -1),
        ("alpha", float("nan")),
        ("alpha", 0.0),
    ],
)
def test_fitted_band_evidence_rejects_invalid_operands(field, value):
    data = {"rank": 1, "n_eff": 10, "alpha": 0.005}
    data[field] = value
    with pytest.raises(ValidationError):
        FittedBandEvidence.model_validate(data)


def test_fitted_band_evidence_rejects_rank_beyond_effective_count():
    with pytest.raises(ValidationError, match="cannot exceed"):
        FittedBandEvidence(rank=11, n_eff=10, alpha=0.005)


def test_fitted_band_requires_declared_path_and_live_hashed_witness():
    with pytest.raises(ValidationError, match="undeclared"):
        ContextEnvelope(
            context="nominal-op",
            fitted_bands={"rate_hz": FittedBandEvidence(rank=1, n_eff=10, alpha=0.005)},
            provenance=Provenance(
                witness="live",
                source="known-good",
                locked_at="2026-07-29",
                bag_sha256="a" * 64,
            ),
        )
    with pytest.raises(ValidationError, match="witness 'live'"):
        ContextEnvelope(
            context="nominal-op",
            rate_hz=Band(lo=9.0, hi=11.0, unit="Hz"),
            fitted_bands={"rate_hz": FittedBandEvidence(rank=1, n_eff=10, alpha=0.005)},
            provenance=Provenance(
                witness="human",
                source="asserted",
                locked_at="2026-07-29",
            ),
        )


def test_fitted_band_ledger_rejects_stale_alpha_inventory_and_denominator():
    contract = _fitted_contract()
    dumped = contract.model_dump(mode="python")
    dumped["devices"][0]["envelopes"][0]["fitted_bands"]["rate_hz"]["alpha"] = 0.004
    with pytest.raises(ValidationError, match="does not match allocation"):
        Contract.model_validate(dumped)

    dumped = contract.model_dump(mode="python")
    dumped["fitted_band_allocations"][0]["fitted_bands"] = []
    with pytest.raises(ValidationError, match="inventory mismatch"):
        Contract.model_validate(dumped)

    dumped = contract.model_dump(mode="python")
    dumped["fitted_band_allocations"][0]["denominator"] = 2
    with pytest.raises(ValidationError, match="does not match"):
        Contract.model_validate(dumped)


def test_schema_v02_remains_read_compatible_but_cannot_carry_fitted_data():
    old = Contract.model_validate({"schema_version": "0.2", "robot": {"name": "old"}})
    assert old.schema_version == "0.2"

    dumped = _fitted_contract().model_dump(mode="python")
    dumped["schema_version"] = "0.2"
    with pytest.raises(ValidationError, match="require schema_version '0.3' or later"):
        Contract.model_validate(dumped)


def test_load_rejects_unsupported_schema_version(tmp_path):
    contract_path = tmp_path / "future.yaml"
    contract_path.write_text('schema_version: "99.7"\nrobot:\n  name: futurebot\n')
    # MUTATION-BITE: catches the live bug where an arbitrary future version loads and reports GO.
    with pytest.raises(ValueError, match=r"99\.7.*0\.2"):
        load_contract(contract_path)


def test_old_bus_key_fails_loudly():
    data = {
        "schema_version": "0.2",
        "robot": {"name": "old-format"},
        "devices": [
            {
                "id": "dev.old",
                "model": "mdl.old",
                "identity": {"bus": "usb", "host": "computer"},
                "owner": "robotics",
            }
        ],
    }
    # MUTATION-BITE: catches accepting v0.1 `bus` as a silent non-reference in v0.2.
    with pytest.raises(ValidationError) as exc:
        Contract.model_validate(data)
    message = str(exc.value)
    # MUTATION-BITE: requires the migration error to name the replacement field.
    assert "bus_ref" in message
    # MUTATION-BITE: requires the migration error to identify the rejected old key.
    assert "bus" in message


def _model_with_joint(*, axis=(0.0, 0.0, 1.0), effort=8.0) -> ModelRecord:
    return ModelRecord(
        source="robot.urdf",
        source_sha256="a" * 64,
        structure_hash="same-stale-hash",
        links=[Link(name="base"), Link(name="tool")],
        joints=[
            Joint(
                name="tool_joint",
                type="revolute",
                parent="base",
                child="tool",
                axis=axis,
                limits=JointLimits(effort=effort, velocity=2.0),
            )
        ],
        provenance=Provenance(
            witness="w2",
            source="robot.urdf",
            locked_at="2026-07-25",
        ),
    )


def test_joint_names_must_be_unique():
    # MUTATION-BITE: a duplicate joint name shadows a torque budget lookup silently
    # (checks.py builds {joint.name: joint}); this must fail to load instead.
    with pytest.raises(
        ValidationError, match=r"duplicate.*joint.*tool_joint|tool_joint.*duplicate"
    ):
        ModelRecord(
            source="robot.urdf",
            source_sha256="a" * 64,
            structure_hash="stale",
            links=[Link(name="base"), Link(name="tool")],
            joints=[
                Joint(name="tool_joint", type="revolute", parent="base", child="tool"),
                Joint(name="tool_joint", type="revolute", parent="base", child="tool"),
            ],
            provenance=Provenance(witness="w2", source="robot.urdf", locked_at="2026-07-25"),
        )


def test_link_names_must_be_unique():
    with pytest.raises(ValidationError, match=r"duplicate.*link.*base|base.*duplicate"):
        ModelRecord(
            source="robot.urdf",
            source_sha256="a" * 64,
            structure_hash="stale",
            links=[Link(name="base"), Link(name="base")],
            joints=[],
            provenance=Provenance(witness="w2", source="robot.urdf", locked_at="2026-07-25"),
        )


def test_actuator_torque_peak_below_continuous_rejected():
    # MUTATION-BITE: a peak below continuous is a datasheet-transcription error
    # that would silently under-budget the torque check.
    with pytest.raises(ValidationError, match="torque_peak"):
        Actuator(torque_continuous=5.0, torque_peak=4.0)


def test_actuator_torque_peak_equal_continuous_accepted():
    actuator = Actuator(torque_continuous=5.0, torque_peak=5.0)
    assert actuator.torque_peak == actuator.torque_continuous


def test_actuator_torque_peak_only_accepted():
    Actuator(torque_peak=5.0)


def test_actuator_torque_continuous_only_accepted():
    Actuator(torque_continuous=5.0)


def test_structure_hash_is_derived_from_complete_joint_record():
    original = _model_with_joint()
    changed_axis = _model_with_joint(axis=(1.0, 0.0, 0.0))
    changed_limit = _model_with_joint(effort=800.0)
    # MUTATION-BITE: catches trusting the stale authored hash instead of deriving it.
    assert original.structure_hash != "same-stale-hash"
    # MUTATION-BITE: catches the v0.1 hash omission of joint axis.
    assert changed_axis.structure_hash != original.structure_hash
    # MUTATION-BITE: catches the v0.1 hash omission of joint limits.
    assert changed_limit.structure_hash != original.structure_hash


def test_identity_strength_derivation():
    serial = DeviceIdentity(
        bus_ref="bus.serial0",
        host="h",
        serial_number="RFD900X-1234",
    )
    # MUTATION-BITE: catches serial-number identities being weakened from instance identity.
    assert serial.effective_strength() == "instance"

    usb = DeviceIdentity(bus_ref="bus.usb0", host="h", vid_pid="108c:0088")
    # MUTATION-BITE: catches part-level USB descriptors being treated as per-unit identity.
    assert usb.effective_strength() == "model"

    can = DeviceIdentity(bus_ref="bus.can0", host="h", can_id="42")
    # MUTATION-BITE: catches a CAN node id being treated as globally unique instance identity.
    assert can.effective_strength() == "model"

    i2c_strap = DeviceIdentity(bus_ref="bus.i2c0", host="h", address="0x68")
    # MUTATION-BITE: catches wiring-position identity being promoted beyond positional.
    assert i2c_strap.effective_strength() == "positional"

    clone = DeviceIdentity(
        bus_ref="bus.usb0",
        host="h",
        serial_number="00000001",
        strength="model",
    )
    # MUTATION-BITE: catches explicit cloned-serial demotion being ignored.
    assert clone.effective_strength() == "model"


def test_device_without_bus_identity_validates():
    esc = DeviceInstance(id="dev.esc.front-left", model="mdl.esc", owner="flight-controls")
    # MUTATION-BITE: catches restoring the required identity shape for non-bus devices.
    assert esc.identity is None


def _barometer_contract(*, bus_ref: str = "bus.i2c0") -> Contract:
    return Contract.model_validate(
        {
            "robot": {"name": "flight-controller"},
            "families": [{"id": "fam.barometer", "name": "Barometer"}],
            "device_models": [{"id": "mdl.barometer.ms5611", "family": "fam.barometer"}],
            "devices": [
                {
                    "id": "dev.barometer.ms5611",
                    "model": "mdl.barometer.ms5611",
                    "identity": {
                        "bus_ref": bus_ref,
                        "host": "flight-controller",
                        "address": "0x77",
                    },
                    "owner": "flight-controls",
                }
            ],
            "topology": {
                "hosts": [{"id": "flight-controller"}],
                "buses": [
                    {
                        "id": "bus.i2c0",
                        "kind": "i2c",
                        "host": "flight-controller",
                    }
                ],
            },
        }
    )


def test_i2c_barometer_bus_reference_resolves():
    # MUTATION-BITE: rejects removing I2C support or breaking declared-bus reference resolution.
    assert check_reference_integrity(_barometer_contract()) == []


def test_spi_bus_kind_validates():
    bus = Bus(id="bus.spi0", kind="spi", host="flight-controller")
    # MUTATION-BITE: catches removing SPI from the closed bus-kind set.
    assert bus.kind == "spi"


def test_nonexistent_bus_reference_still_rejected():
    findings = check_reference_integrity(_barometer_contract(bus_ref="bus.missing"))
    # MUTATION-BITE: catches optional identity bypassing integrity for identities that are present.
    assert [finding.quantity for finding in findings] == [
        "devices/dev.barometer.ms5611/identity/bus_ref"
    ]


def test_capacity_derating_factor_validated():
    from lockwire.schema import CapacityDerating

    # MUTATION-BITE: catches physically impossible capacity gains from derating.
    with pytest.raises(ValidationError):
        CapacityDerating(below_c=0, capacity_factor=1.5)
    # MUTATION-BITE: catches zero usable capacity being represented as a multiplier.
    with pytest.raises(ValidationError):
        CapacityDerating(below_c=0, capacity_factor=0)


@pytest.mark.parametrize(
    ("section", "row"),
    [
        (
            "devices",
            {"id": "dup", "model": "m", "identity": {"bus_ref": "b", "host": "h"}, "owner": "o"},
        ),
        ("device_models", {"id": "dup", "family": "f"}),
        ("families", {"id": "dup", "name": "family"}),
        (
            "rails",
            {
                "id": "dup",
                "voltage": {"value": 5, "unit": "V"},
                "capacity": {"value": 5, "unit": "W"},
            },
        ),
        ("buses", {"id": "dup", "kind": "can", "host": "h"}),
        (
            "wires",
            {
                "id": "dup",
                "awg": 16,
                "installation": "free_air",
                "rail": "rail.5v",
                "owner": "o",
            },
        ),
        (
            "budgets",
            {
                "id": "dup",
                "kind": "mass_total",
                "limit": {"value": 1, "unit": "kg"},
                "owner": "o",
            },
        ),
        (
            "assumptions",
            {
                "id": "dup",
                "statement": "declared",
                "owner": "o",
                "last_reviewed": "2026-07-25",
            },
        ),
    ],
)
def test_duplicate_ids_rejected_per_list(section, row):
    data = {"schema_version": "0.2", "robot": {"name": "duplicates"}}
    if section in {"rails", "buses", "wires"}:
        data["topology"] = {section: [row, row]}
    else:
        data[section] = [row, row]
    # MUTATION-BITE: each row catches first-match lookup silently shadowing a duplicate id.
    with pytest.raises(ValidationError, match=rf"duplicate id\(s\) in {section}: dup"):
        Contract.model_validate(data)


def test_wire_requires_installation_enum():
    """A gauged wire without installation must fail validation — no silent default."""
    base = {
        "id": "wire.batt",
        "awg": 16,
        "rail": "rail.5v",
        "owner": "power",
    }
    # MUTATION-BITE: catches making installation optional or defaulting to free_air.
    with pytest.raises(ValidationError, match="installation"):
        Wire.model_validate(base)
    with pytest.raises(ValidationError):
        Wire.model_validate({**base, "installation": "chassis"})
    wire = Wire.model_validate({**base, "installation": "enclosed"})
    assert wire.installation == "enclosed"
    assert wire.awg == 16


def test_wire_rejects_non_positive_awg():
    with pytest.raises(ValidationError, match="awg"):
        Wire(
            id="wire.bad",
            awg=0,
            installation="free_air",
            rail="rail.5v",
            owner="power",
        )


def test_signal_wire_explicit_null_gauge_equals_absent_key(tmp_path):
    absent, null = _f1c_data(), _f1c_data()
    for d, extra in ((absent, {}), (null, {"awg": None, "installation": None})):
        wire = d["topology"]["wires"][1]
        wire.pop("awg", None), wire.pop("installation", None)
        wire.update(extra)
    a = load_contract_bytes(json.dumps(absent).encode())
    n = load_contract_bytes(json.dumps(null).encode())
    assert n == a and n.topology.wires[1].awg is None
    for name, c in (("a", a), ("n", n)):
        save_contract(c, tmp_path / f"{name}.yaml")
        assert "awg" not in (tmp_path / f"{name}.yaml").read_text().split("wire.tx")[1]
        assert "null" not in (tmp_path / f"{name}.yaml").read_text()


@pytest.mark.parametrize("bad", [0, -2])
def test_wire_non_positive_gauge_refused_in_one_plain_line(bad):
    with pytest.raises(ValidationError, match="awg must be a positive gauge number") as e:
        Wire(id="w", awg=bad, installation="free_air", rail="rail.5v", owner="p")
    assert len(str(e.value).splitlines()) <= 4


def test_rail_wire_with_null_gauge_refused_naming_awg():
    with pytest.raises(ValidationError, match="names a rail, so it needs awg"):
        Wire(id="w", awg=None, installation="free_air", rail="rail.5v", owner="p")


# ---------------------------------------------------------------------------
# load guards (declarative data must be cheap to reject)
# ---------------------------------------------------------------------------

# Classic YAML billion-laughs: small on disk, exponential via aliases. Without
# the post-load tree walk this hangs inside ValidationError / CommentedSeq.__repr__.
_BILLION_LAUGHS_YAML = """\
schema_version: "0.2"
robot:
  name: bomb
payload: &a ["lol","lol","lol","lol","lol","lol","lol","lol","lol","lol"]
b: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a,*a]
c: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b,*b]
d: &d [*c,*c,*c,*c,*c,*c,*c,*c,*c,*c]
e: &e [*d,*d,*d,*d,*d,*d,*d,*d,*d,*d]
f: &f [*e,*e,*e,*e,*e,*e,*e,*e,*e,*e]
g: &g [*f,*f,*f,*f,*f,*f,*f,*f,*f,*f]
h: &h [*g,*g,*g,*g,*g,*g,*g,*g,*g,*g]
i: &i [*h,*h,*h,*h,*h,*h,*h,*h,*h,*h]
j: &j [*i,*i,*i,*i,*i,*i,*i,*i,*i,*i]
"""


def _defeat_geometry_yaml(
    *,
    levels: int = 6,
    fanout: int = 4,
    base_n: int = 10,
    name_prefix: str = "a",
) -> str:
    """Deep alias fan-out under the byte cap.

    6 alias levels × fan-out 4 → shared-ref / anchor structure the composed-tree
    walk must catch. Base list is intentionally small: with grammar-complete
    anchor detection a single anchor is enough, and a giant base only made
    ruamel's flow parse dominate the sub-second refusal budget.
    ``name_prefix`` selects ASCII (``a`` / ``l1``) or non-ASCII (``café`` /
    ``l1é``) anchor names; the latter defeats any ``[A-Za-z_]`` byte regex.
    """
    leaf = ",".join(["0"] * base_n)
    base_name = name_prefix
    lines = [
        'schema_version: "0.2"',
        "robot:",
        "  name: bomb",
        f"payload: &{base_name} [{leaf}]",
    ]
    prev = base_name
    for index in range(1, levels + 1):
        name = f"l{index}" if name_prefix == "a" else f"l{index}é"
        aliases = ",".join([f"*{prev}"] * fanout)
        lines.append(f"{name}: &{name} [{aliases}]")
        prev = name
    return "\n".join(lines) + "\n"


def _no_anchor_flow_list_yaml(*, approx_bytes: int) -> str:
    """Build a no-anchor flow-list document sized near ``approx_bytes``."""
    header = 'schema_version: "0.2"\nrobot:\n  name: flow\nx: ['
    trailer = "]\n"
    # Each "1," is 2 bytes; leave room for header/trailer and a final "1".
    filler_budget = max(approx_bytes - len(header) - len(trailer) - 1, 0)
    n_commas = filler_budget // 2
    return header + ("1," * n_commas) + "1" + trailer


# OS-level kill budget for unguarded bite subprocesses. Must cover cold
# import of lockwire/pydantic/ruamel plus payload open, yet stay well under
# the suite's overall timeout. SIGALRM cannot interrupt ruamel's C scanner;
# subprocess.TimeoutExpired (SIGKILL) can. Board range: 2–3s.
_UNGUARDED_LOAD_TIMEOUT_S = 3.0


def _assert_unguarded_load_times_out(
    path: Path,
    *,
    disable_attr: str,
    disable_value: object,
    stringify_exc: bool = False,
    timeout_s: float = _UNGUARDED_LOAD_TIMEOUT_S,
) -> None:
    """Prove removing ``disable_attr`` makes ``load_contract`` hang past ``timeout_s``.

    The unguarded load runs in a child process so the OS can SIGKILL C-level
    ruamel work that in-process ``signal.SIGALRM`` cannot interrupt.
    ``subprocess.TimeoutExpired`` is the success condition; a timely return
    means the bite failed (guard was not load-bearing).
    """
    if stringify_exc:
        # Landed hang: ValidationError stringification recurses
        # CommentedSeq.__repr__ over the aliased structure.
        load_lines = textwrap.dedent(
            """\
            try:
                load_contract(path)
            except Exception as exc:
                str(exc)
                raise
            """
        )
    else:
        load_lines = "load_contract(path)\n"
    script = (
        textwrap.dedent(
            f"""\
            from pathlib import Path
            from lockwire import schema as schema_mod
            from lockwire.schema import load_contract

            schema_mod.{disable_attr} = {disable_value!r}
            path = Path({str(path)!r})
            """
        )
        + load_lines
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", script],
            timeout=timeout_s,
            capture_output=True,
            text=True,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return  # hang reproduced — bite holds
    pytest.fail(
        f"unguarded load returned in <{timeout_s}s "
        f"(exit {completed.returncode}) after disabling {disable_attr}; "
        f"expected OS-level hang. stderr:\n{completed.stderr}"
    )


def test_load_rejects_anchor_bomb_subsecond(tmp_path):
    path = tmp_path / "bomb.yaml"
    path.write_text(_BILLION_LAUGHS_YAML)
    started = time.perf_counter()
    # MUTATION-BITE: catches missing anchor/alias composed-tree guard.
    with pytest.raises(ValueError, match=r"anchors/aliases are not permitted"):
        load_contract(path)
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0, f"anchor-bomb refusal took {elapsed:.3f}s (want <2s)"


def test_load_rejects_defeat_geometry_alias_bomb_subsecond(tmp_path):
    """ASCII deep-alias defeat: fan-out 4 × 6 levels, small base list."""
    text = _defeat_geometry_yaml()
    path = tmp_path / "defeat.yaml"
    path.write_text(text)
    assert path.stat().st_size < MAX_CONTRACT_BYTES
    started = time.perf_counter()
    # MUTATION-BITE: catches missing tree-walk refusal of shared-ref bombs.
    with pytest.raises(ValueError, match=r"anchors/aliases are not permitted"):
        load_contract(path)
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, f"defeat-geometry refusal took {elapsed:.3f}s (want <1s)"


def test_load_rejects_non_ascii_defeat_geometry_subsecond(tmp_path):
    """Round-2 defeat: non-ASCII anchor names (``&café``) that beat ``[A-Za-z_]``."""
    text = _defeat_geometry_yaml(name_prefix="café")
    path = tmp_path / "defeat-unicode.yaml"
    path.write_text(text, encoding="utf-8")
    assert path.stat().st_size < MAX_CONTRACT_BYTES
    started = time.perf_counter()
    # MUTATION-BITE: catches a byte-regex guard that never sees non-ASCII names.
    with pytest.raises(ValueError, match=r"anchors/aliases are not permitted"):
        load_contract(path)
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, f"non-ASCII defeat refusal took {elapsed:.3f}s (want <1s)"


def test_load_rejects_oversized_contract_subsecond(tmp_path):
    path = tmp_path / "giant.yaml"
    # Just over the byte ceiling — enough to trip the stat guard, not enough
    # to stress the filesystem. A quoted scalar of this size hangs ruamel
    # without the guard (see mutation bite below).
    oversized = MAX_CONTRACT_BYTES + 1
    path.write_bytes(b'"' + (b"x" * (oversized - 2)) + b'"')
    started = time.perf_counter()
    # MUTATION-BITE: catches missing byte-size pre-parse guard.
    with pytest.raises(ValueError, match=r"size limit"):
        load_contract(path)
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0, f"oversized refusal took {elapsed:.3f}s (want <2s)"


def test_load_rejects_oversized_flow_list_subsecond(tmp_path):
    """No-anchor flow list over the byte cap is refused by Path.stat before parse.

    Board: ~200 KiB flow list → ~4s ruamel parse; ~1.8 MiB hangs. The 256 KiB
    cap must refuse oversized flow YAML in bounded time (stat is instant).
    """
    text = _no_anchor_flow_list_yaml(approx_bytes=MAX_CONTRACT_BYTES + 1024)
    path = tmp_path / "flow-over.yaml"
    path.write_text(text)
    assert path.stat().st_size > MAX_CONTRACT_BYTES
    started = time.perf_counter()
    # MUTATION-BITE: catches a cap high enough that flow-list parse still hangs.
    with pytest.raises(ValueError, match=r"size limit"):
        load_contract(path)
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, f"oversized flow-list refusal took {elapsed:.3f}s (want <1s)"


def test_load_rejects_deep_nesting_no_traceback(tmp_path):
    """6 KB of `[` blows ruamel's recursive descent before the anchor guard runs."""
    path = tmp_path / "deep.yaml"
    path.write_text("[" * 6000 + "]" * 6000)
    assert path.stat().st_size < MAX_CONTRACT_BYTES
    # MUTATION-BITE: catches a bare RecursionError reaching the caller instead
    # of the tool's refusal shape.
    with pytest.raises(ValueError, match=r"nesting too deep"):
        load_contract(path)


def test_under_cap_flow_list_reaches_validation_bounded(tmp_path):
    """~200 KiB no-anchor flow list under the cap reaches schema validation.

    Bound is WORK, not wall-clock: fixture bytes sit under ``MAX_CONTRACT_BYTES``
    and ``load_contract`` reaches pydantic (extra key ``x`` → ValidationError)
    rather than a size-guard refusal. A multi-minute ceiling is hang-sanity only.
    """
    text = _no_anchor_flow_list_yaml(approx_bytes=200 * 1024)
    path = tmp_path / "flow-under.yaml"
    path.write_text(text)
    size = path.stat().st_size
    # Work bound: under the byte cap, yet large enough to stress flow-list parse.
    assert size < MAX_CONTRACT_BYTES, f"under-cap fixture is {size} bytes"
    assert size > 150 * 1024, f"under-cap fixture too small ({size} bytes)"
    started = time.perf_counter()
    # A too-tight size guard raises its own ValueError (not ValidationError), which
    # fails the test; a loader that accepts the extra key fails "DID NOT RAISE".
    with pytest.raises(ContractError):
        load_contract(path)
    elapsed = time.perf_counter() - started
    # Secondary sanity only — not a load-sensitive gate (minutes, not seconds).
    assert elapsed < 300.0, f"under-cap flow list hung ({elapsed:.1f}s)"


def _time_admitted_under_cap_parse(path: Path) -> float:
    """Time one ``load_contract`` that must reach pydantic ValidationError.

    Same ValidationError-not-ValueError discipline as the under-cap test:
    admission past the size guard is the property under test; schema rejection
    of the extra top-level key ``x`` proves validation ran.
    """
    started = time.perf_counter()
    with pytest.raises(ContractError):
        load_contract(path)
    elapsed = time.perf_counter() - started
    # Hang backstop only (same 300 s ceiling) — not a speed gate.
    assert elapsed < 300.0, f"under-cap flow list hung ({elapsed:.1f}s)"
    return elapsed


def test_admitted_parse_growth_bounded_16x_spread(tmp_path):
    """Admitted parse growth is bounded: t(16S) <= 3 * 16 * t(S) (= 48×).

    Absolute timing was removed of legitimate ADMITTED parses (flaky under load).
    This pins the complementary half of the bounded-parse property — bounded to admit —
    with a COMPARATIVE instrument: measure growth ratio, not wall-clock speed.
    Best-of-5 damps scheduler noise on the now-sub-second S sample.
    """
    # Geometry: S and 16S, both under MAX_CONTRACT_BYTES (256 KiB).
    # Target S≈14 KiB, 16S≈224 KiB — same shape, scaled counts.
    size_s = 14 * 1024
    size_16s = 14 * 16 * 1024
    path_s = tmp_path / "flow-s.yaml"
    path_16s = tmp_path / "flow-16s.yaml"
    path_s.write_text(_no_anchor_flow_list_yaml(approx_bytes=size_s))
    path_16s.write_text(_no_anchor_flow_list_yaml(approx_bytes=size_16s))
    bytes_s = path_s.stat().st_size
    bytes_16s = path_16s.stat().st_size
    assert bytes_s < MAX_CONTRACT_BYTES, f"S fixture is {bytes_s} bytes"
    assert bytes_16s < MAX_CONTRACT_BYTES, f"16S fixture is {bytes_16s} bytes"
    # Confirm the intended ~16× size relationship before comparing times.
    size_ratio = bytes_16s / bytes_s
    assert 14.0 <= size_ratio <= 18.0, f"size ratio {size_ratio:.2f} not ~16×"

    # Best-of-5 (minimum elapsed) per size — t(S) is ~0.25–0.35 s, so
    # per-sample scheduler noise is proportionally large; five samples cost little.
    t_s = min(_time_admitted_under_cap_parse(path_s) for _ in range(5))
    t_16s = min(_time_admitted_under_cap_parse(path_16s) for _ in range(5))
    # Why 16× spread (not 4×): with sizes S and kS, pure linear reads ~k and
    # pure quadratic asymptotes to k². Bound is c·k with generous c=3.
    # At k=4: linear≈4, quadratic≈16, bound=12 → detection window only 33%,
    # while measured wall-clock noise here is 30–48%. Diluted O(n²) injections
    # landed ratios 6.4–11.4 and passed. Structurally (4a+16b)/(a+b) ≤ 16
    # always, so a 12× line cannot separate quadratic share from noise.
    # At k=16: linear≈16, quadratic≈256, bound=48. Even a heavily diluted
    # quadratic (quad share ≥25% at S) reads ≥ ~70 — gap to 48 sits far
    # outside any plausible noise band.
    # MUTATION-BITE: quadratic walk in the admitted loader → ratio ≫ 48.
    growth_slack = 3.0
    spread = 16.0
    bound = growth_slack * spread
    ratio = t_16s / t_s
    assert t_16s <= bound * t_s, (
        f"parse growth unbounded: t(S)={t_s:.4f}s t(16S)={t_16s:.4f}s "
        f"ratio={ratio:.2f} (want <= {bound:.0f}×)"
    )


def test_anchor_bomb_guard_is_load_bearing(tmp_path):
    """Disable the tree walk — the hang must return."""
    path = tmp_path / "bomb.yaml"
    path.write_text(_BILLION_LAUGHS_YAML)
    # MUTATION-BITE: without the alias forbid, ValidationError stringification
    # hangs on CommentedSeq.__repr__ over the aliased structure. Subprocess
    # SIGKILL is required — in-process SIGALRM cannot cut deep recursion reliably.
    _assert_unguarded_load_times_out(
        path,
        disable_attr="REJECT_YAML_ANCHORS_ALIASES",
        disable_value=False,
        stringify_exc=True,
    )


def test_defeat_geometry_guard_is_load_bearing(tmp_path, monkeypatch):
    """ASCII defeat: with guard → named refusal; without → reaches validation."""
    path = tmp_path / "defeat.yaml"
    path.write_text(_defeat_geometry_yaml())
    # WITH guard: named refusal (small base — no hang to wait for).
    with pytest.raises(ValueError, match=r"anchors/aliases are not permitted"):
        load_contract(path)
    # WITHOUT guard: anchors accepted; schema validation sees the extra keys.
    # MUTATION-BITE: asymmetry proves the walk is load-bearing (not a timeout).
    monkeypatch.setattr("lockwire.schema.REJECT_YAML_ANCHORS_ALIASES", False)
    with pytest.raises(ContractError):
        load_contract(path)


def test_non_ascii_defeat_geometry_guard_is_load_bearing(tmp_path, monkeypatch):
    """Non-ASCII defeat: with guard → named refusal; without → reaches validation."""
    path = tmp_path / "defeat-unicode.yaml"
    path.write_text(_defeat_geometry_yaml(name_prefix="café"), encoding="utf-8")
    with pytest.raises(ValueError, match=r"anchors/aliases are not permitted"):
        load_contract(path)
    # MUTATION-BITE: asymmetry proves Unicode anchors still need the tree walk.
    monkeypatch.setattr("lockwire.schema.REJECT_YAML_ANCHORS_ALIASES", False)
    with pytest.raises(ContractError):
        load_contract(path)


def test_size_guard_is_load_bearing(tmp_path):
    """Remove only the byte cap — the scanner hang must return under timeout."""
    path = tmp_path / "giant.yaml"
    # Multi-MB quoted scalar: large enough that unguarded ruamel scanning
    # hangs in C (original red-team payload was ~50MB / 20s). Do not shrink —
    # a decorative small payload would let SIGALRM "work" without proving the
    # real hang.
    n = 32 * 1024 * 1024
    path.write_bytes(b'"' + (b"x" * n) + b'"')
    # MUTATION-BITE: without the size bound, load_contract hangs in the scanner.
    _assert_unguarded_load_times_out(
        path,
        disable_attr="MAX_CONTRACT_BYTES",
        disable_value=10**12,
    )


def test_quoted_ampersand_and_asterisk_still_load(tmp_path):
    """False-positive control: ``&`` / ``*`` inside quoted scalars are data."""
    path = tmp_path / "quoted.yaml"
    path.write_text(
        textwrap.dedent(
            """\
            schema_version: "0.2"
            robot:
              name: "A*B & co"
            assumptions:
              - id: note.amp
                statement: "see https://example.com/a&b and &anchor_name or *alias_name"
                owner: robotics
                last_reviewed: "2026-07-26"
            """
        )
    )
    # Tree walk only sees composed anchors/aliases — quoted content is inert.
    # MUTATION-BITE: catches a naive [&*] scan rejecting legitimate quoted content.
    contract = load_contract(path)
    assert contract.robot.name == "A*B & co"
    assert "&anchor_name" in contract.assumptions[0].statement
    assert "*alias_name" in contract.assumptions[0].statement


def test_block_scalar_ampersand_still_loads(tmp_path):
    """False-positive control: ``&`` inside a ``|`` block scalar is inert to ruamel."""
    path = tmp_path / "block.yaml"
    path.write_text(
        textwrap.dedent(
            """\
            schema_version: "0.2"
            robot:
              name: blockbot
            assumptions:
              - id: note.block
                statement: |
                  payload looks like &anchor_name and *alias_name
                  but lives inside a block scalar
                owner: robotics
                last_reviewed: "2026-07-26"
            """
        )
    )
    # MUTATION-BITE: catches a byte scanner treating block-scalar & as structural.
    contract = load_contract(path)
    assert "&anchor_name" in contract.assumptions[0].statement
    assert "*alias_name" in contract.assumptions[0].statement


def test_existing_fixtures_still_load():
    """Negative control: the guard must not reject legitimate lockfiles."""
    fixtures = Path(__file__).parent / "fixtures"
    for rel, expected_version in (
        ("contract_clean.yaml", "0.3"),
        ("x500/contract.yaml", "0.2"),
        ("x500/contract_corrected.yaml", "0.2"),
    ):
        contract = load_contract(fixtures / rel)
        # MUTATION-BITE: catches a guard threshold low enough to reject real fixtures.
        assert contract.robot.name
        assert contract.schema_version == expected_version


def test_anchor_reject_flag_defaults_on():
    # MUTATION-BITE: catches disabling the composed-tree walk by default.
    assert REJECT_YAML_ANCHORS_ALIASES is True


# --- `why` and `max_rate` on Band ------------------------------------
# The `why` (<=512 chars) and `max_rate` (units/s) fields on a Band are part of
# the schema and must stay there.


def test_band_why_field_optional_defaults_none():
    band = Band(lo=0.0, hi=1.0, unit="V")
    assert band.why is None
    assert str(band) == "[0, 1] V"

    said = Band(lo=0.0, hi=1.0, unit="V", why="the regulator lets go above 1V")
    assert said.why == "the regulator lets go above 1V"
    assert str(said) == "[0, 1] V (why: the regulator lets go above 1V)"

    with pytest.raises(ValidationError):
        Band(lo=0.0, hi=1.0, unit="V", why="x" * 513)


def test_band_max_rate_field_optional_defaults_none():
    band = Band(lo=0.0, hi=1.0, unit="V")
    assert band.max_rate is None
    assert Band(lo=0.0, hi=1.0, unit="V", max_rate=0.5).max_rate == 0.5
    # units/s is a rate of change, so it is strictly positive.
    with pytest.raises(ValidationError):
        Band(lo=0.0, hi=1.0, unit="V", max_rate=0.0)


def test_band_enforced_by_is_optional_and_closed():
    assert Band(lo=0.0, hi=1.0, unit="V").enforced_by is None
    for value in ("fuse", "firmware", "driver", "this file"):
        assert Band(lo=0.0, hi=1.0, unit="V", enforced_by=value).enforced_by == value
    with pytest.raises(ValidationError):
        Band(lo=0.0, hi=1.0, unit="V", enforced_by="operator")


def test_existing_limits_accept_optional_closed_enforcement_metadata():
    provenance = Provenance(witness="w", source="spec", locked_at=dt.date(2026, 1, 1))
    limits = JointLimits(
        lower=-1,
        upper=1,
        effort=2,
        velocity=3,
        lower_enforced_by="fuse",
        upper_enforced_by="firmware",
        effort_enforced_by="driver",
        velocity_enforced_by="this file",
    )
    assert limits.effort_enforced_by == "driver"
    voltage = InputVoltageRange(
        min=Quantity(value=4, unit="V"),
        max=Quantity(value=6, unit="V"),
        min_enforced_by="fuse",
        max_enforced_by="driver",
    )
    assert voltage.max_enforced_by == "driver"
    thermal = ThermalLimit(
        temperature=Quantity(value=90, unit="C"),
        kind="throttle",
        provenance=provenance,
        temperature_enforced_by="firmware",
    )
    assert thermal.temperature_enforced_by == "firmware"
    # The RF range is an FSPL input, not an enforcement threshold.  The fade
    # margin is the checked limit and is the only LinkBudget field that admits
    # this metadata.
    link = LinkBudget(
        required_range=Quantity(value=1, unit="m"),
        fade_margin_required=Quantity(value=1, unit="dB"),
        installation_loss=Quantity(value=1, unit="dB"),
        fade_margin_required_enforced_by="driver",
    )
    assert link.fade_margin_required_enforced_by == "driver"
    rail = Rail(id="rail", capacity=Quantity(value=1, unit="W"), capacity_enforced_by="fuse")
    assert rail.capacity_enforced_by == "fuse"
    budget = Budget(
        id="budget",
        kind="mass_total",
        limit=Quantity(value=1, unit="kg"),
        owner="owner",
        limit_enforced_by="firmware",
    )
    assert budget.limit_enforced_by == "firmware"
    with pytest.raises(ValidationError, match="current_limit_enforced_by requires current_limit"):
        Rail(id="rail", capacity=Quantity(value=1, unit="W"), current_limit_enforced_by="fuse")
    with pytest.raises(ValidationError, match="lower_enforced_by requires lower"):
        JointLimits(lower_enforced_by="fuse")
    with pytest.raises(ValidationError):
        DeviceFamily(
            id="fam",
            name="Family",
            min_capture_window_s=1,
            min_capture_window_s_enforced_by="firmware",
        )
    with pytest.raises(ValidationError):
        LinkBudget(
            required_range=Quantity(value=1, unit="m"),
            fade_margin_required=Quantity(value=1, unit="dB"),
            installation_loss=Quantity(value=1, unit="dB"),
            required_range_enforced_by="this file",
        )


def test_hard_limits_band_accepts_why():
    """`hard_limits` values are typed `Band`, so the field arrives there too."""
    model = DeviceModel(
        id="mdl.x",
        family="sensor",
        provenance=Provenance(witness="w0", source="datasheet", locked_at=dt.date(2026, 1, 1)),
        hard_limits={
            "rail": Band(lo=4.5, hi=6.0, unit="V", why="above 6V the LDO cooks", max_rate=2.0)
        },
    )
    assert model.hard_limits["rail"].why == "above 6V the LDO cooks"
    assert model.hard_limits["rail"].max_rate == 2.0
    assert "why: above 6V the LDO cooks" in str(model.hard_limits["rail"])


@pytest.mark.parametrize(
    "fixture",
    sorted(p.name for p in (Path(__file__).parent / "fixtures").glob("contract_*.yaml"))
    + ["x500/contract.yaml", "x500/contract_corrected.yaml"],
)
def test_all_fixtures_still_load_after_why_max_rate(fixture):
    """The misapplication check: a fixture that stops loading, or a
    schema version bump."""
    from lockwire.schema import SCHEMA_VERSION

    assert SCHEMA_VERSION == "0.9"
    contract = load_contract(Path(__file__).parent / "fixtures" / fixture)
    for model in contract.device_models:
        for band in model.hard_limits.values():
            assert band.why is None
            assert band.max_rate is None
            assert band.enforced_by is None


def _contract_at_version(tmp_path: Path, version: str) -> Path:
    """A copy of the clean fixture whose declared ``schema_version`` is ``version``."""
    source = (Path(__file__).parent / "fixtures" / "contract_clean.yaml").read_text()
    lines = [
        f'schema_version: "{version}"' if line.startswith("schema_version") else line
        for line in source.splitlines()
    ]
    path = tmp_path / "lockwire.yaml"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_driver_procedure_requires_a_declared_signal_and_discrete_code():
    from lockwire.schema import Driver, DriverProcedure, SignalSource

    Driver(
        msg_type="std_msgs/msg/UInt8",
        signals={"watchdog_code": SignalSource(field="data", unit="1")},
        procedures=[
            DriverProcedure(id="watchdog-kick-v1", kind="watchdog", signal="watchdog_code", code=7)
        ],
    )
    with pytest.raises(ValidationError, match="undeclared signals"):
        Driver(
            msg_type="std_msgs/msg/UInt8",
            signals={"watchdog_code": SignalSource(field="data", unit="1")},
            procedures=[
                DriverProcedure(id="watchdog-kick-v1", kind="watchdog", signal="other", code=7)
            ],
        )
    with pytest.raises(ValidationError, match="nonnegative integer"):
        DriverProcedure(id="bad", kind="watchdog", signal="watchdog_code", code=-1)
    with pytest.raises(ValidationError):
        DriverProcedure(id="bad", kind="watchdog", signal="watchdog_code", code=True)


def test_unsupported_schema_version_raises_typed(tmp_path):
    """A contract from a newer (or older) lockwire is a named refusal, not a bare
    ValueError — every library caller (``lockwire.api.load``, ``edit``, the MCP
    server) can tell this one failure from a parse error. A *supported* version
    still loads."""
    from lockwire.schema import SUPPORTED_SCHEMA_VERSIONS, UnsupportedSchemaVersion

    for version in ("0.1", "1.0"):
        with pytest.raises(UnsupportedSchemaVersion) as caught:
            load_contract(_contract_at_version(tmp_path, version))
        assert caught.value.found == version
        assert caught.value.supported == ", ".join(sorted(SUPPORTED_SCHEMA_VERSIONS))
        assert version in str(caught.value)
        # Still a ValueError, so no existing `except ValueError` caller changes.
        assert isinstance(caught.value, ValueError)

    # 0.2 is supported (SUPPORTED_SCHEMA_VERSIONS) — it must clear the version
    # guard. It still fails validation here because the clean fixture declares
    # 0.3-only fields, which is a different refusal and the point of the test.
    try:
        load_contract(_contract_at_version(tmp_path, "0.2"))
    except UnsupportedSchemaVersion:  # pragma: no cover
        pytest.fail("0.2 is in SUPPORTED_SCHEMA_VERSIONS and must not be refused")
    except ValueError:
        pass


def test_tolerance_is_scored_by_checks() -> None:
    """`DependencyEdge.tolerance` was validated for shape
    but honoured by no check — that has changed: `checks.py::check_edge_tolerance`
    now reads `.tolerance` and is joined into `run_record_checks`, so an observed
    value IS compared against this band. This guard used to assert the opposite (no
    check reads `.tolerance`) and went red exactly as designed the night that
    landed — its own docstring predicted that as "the correct trigger for this
    test, not a reason to weaken it." The record moves with the fact: this guard is
    turned around and now fails if scoring disappears from `checks.py` OR if the
    SCORED note in schema.py reverts to claiming tolerance is unscored.

    CEILING: this guards the SCORING path only — `checks.py`,
    which is the whole of what `run_record_checks` reaches (every `check_*`
    function it calls is defined in that one file). It deliberately does NOT guard
    rendering, describing or printing a tolerance value elsewhere (e.g.
    `describe.py`'s edge-matrix table, which prints `.tolerance` for a human to
    read — printing a value is not scoring it).
    """
    schema_path = Path(__file__).parent.parent / "src" / "lockwire" / "schema.py"
    text = schema_path.read_text()
    assert "SCORED: shape is validated" in text, (
        "marker comment 'SCORED: shape is validated' is missing or reworded in schema.py; the note must say tolerance is scored — restore or update it next to the tolerance field in DependencyEdge"
    )
    assert "DECLARED-FOR-FUTURE" not in text, (
        "schema.py's tolerance note still claims DECLARED-FOR-FUTURE (unscored), but checks.py scores it now — update the note, don't just add a new one"
    )

    checks_path = Path(__file__).parent.parent / "src" / "lockwire" / "checks.py"
    hits = subprocess.run(
        ["grep", "-n", r"\.tolerance", str(checks_path)],
        capture_output=True,
        text=True,
    )
    # grep exit 0 == at least one match. schema.py's own field/attribute
    # declarations (`tolerance: Tolerance`, the docstring lines) are not
    # `.tolerance` reads in checks.py, and neither is a non-scoring module
    # (describe.py, report*.py, gui.py, ...) printing the value — only
    # checks.py scores.
    assert hits.returncode == 0, (
        "checks.py no longer reads .tolerance — scoring disappeared; if that is intentional, revert the SCORED note in schema.py back to DECLARED-FOR-FUTURE in the same commit"
    )


def test_compared_from_is_optional_and_round_trips_without_changing_legacy_provenance():
    legacy = Provenance(witness="w0", source="datasheet", locked_at="2026-09-27")
    copied = Provenance(
        witness="w0",
        source="datasheet",
        locked_at="2026-09-27",
        compared_from="x500.flight-controller.pixhawk-6c",
    )
    assert legacy.compared_from is None
    assert "compared_from" not in legacy.model_dump(exclude_none=True)
    assert copied.model_dump()["compared_from"] == "x500.flight-controller.pixhawk-6c"


def test_rail_output_tolerance_optional_and_bounded():
    rail = dict(id="r", capacity={"value": 1, "unit": "W"})
    assert Rail(**rail).output_tolerance_pct is None
    assert Rail(**rail, output_tolerance_pct=4).output_tolerance_pct == 4
    with pytest.raises(ValueError):
        Rail(**rail, output_tolerance_pct=-1)


# ---- batch 2 schema-store ----


def test_save_contract_is_a_fresh_dump_and_atomic(tmp_path, monkeypatch):
    """Save is a fresh dump; a failed write leaves the original."""
    src = Path(__file__).parent / "fixtures" / "contract_live.yaml"
    path = tmp_path / "c.yaml"
    path.write_bytes(src.read_bytes())
    save_contract(load_contract(path), path)
    assert load_contract(path) == load_contract(src).model_copy(update={"schema_version": "0.9"})  # a save moves it up

    original = path.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr("lockwire.schema.os.replace", boom)
    with pytest.raises(OSError):
        save_contract(Contract(robot=RobotInfo(name="other")), path)
    assert path.read_bytes() == original
    assert [p.name for p in tmp_path.iterdir()] == ["c.yaml"]


def test_init_force_over_commented_file_still_loads(tmp_path):
    """`init --force` over a commented lockfile writes a loadable file."""
    from typer.testing import CliRunner

    from lockwire.cli import app

    fixtures = Path(__file__).parent / "fixtures"
    out = tmp_path / "x.yaml"
    out.write_bytes((fixtures / "contract_clean.yaml").read_bytes())
    result = CliRunner().invoke(
        app, ["init", str(fixtures / "testbot.urdf"), "--out", str(out), "--force"]
    )
    assert result.exit_code == 0, result.output
    load_contract(out)


def test_save_after_emptying_a_commented_list_still_loads(tmp_path):
    """Dropping the first device of a commented lockfile saves a loadable file."""
    path = tmp_path / "c.yaml"
    path.write_bytes((Path(__file__).parent / "fixtures" / "contract_demo.yaml").read_bytes())
    contract = load_contract(path)
    del contract.devices[0]
    save_contract(contract, path)
    assert len(load_contract(path).devices) == len(contract.devices)


def test_missing_schema_version_is_one_default_for_load_and_upgrade():
    """a keyless document means the latest version in load and in upgrade."""
    text = "robot:\n  name: r\nstructural: {}\n"
    doc = YAML().load(text)
    assert upgrade_contract_document(dict(doc))["schema_version"] == "0.9"
    assert "schema_version" in upgrade_contract_text("robot:\n  name: r\n")


def _joint(**kw):
    return {"name": "j", "type": "revolute", "parent": "a", "child": "b", **kw}


def test_joint_parent_and_child_must_be_links():
    """a ghost parent or child link is refused, naming joint and link."""
    from lockwire.schema import ModelRecord

    base = {
        "source": "x.urdf",
        "source_sha256": "0" * 64,
        "structure_hash": "x",
        "provenance": {"witness": "human", "source": "x", "locked_at": "2026-01-01"},
    }
    links = [{"name": "a"}, {"name": "b"}]
    ModelRecord.model_validate({**base, "links": links, "joints": [_joint()]})
    with pytest.raises(ValidationError, match="joint 'j'.*ghost_link"):
        ModelRecord.model_validate(
            {**base, "links": links, "joints": [_joint(parent="ghost_link")]}
        )
    with pytest.raises(ValidationError, match="joint 'j'.*ghost_link"):
        ModelRecord.model_validate({**base, "links": links, "joints": [_joint(child="ghost_link")]})


@pytest.mark.parametrize(
    "limits",
    [{"lower": 1.0, "upper": 1.0}, {"lower": 3.0, "upper": -3.0}, {"velocity": -3.0}],
)
def test_joint_limits_bounded(limits):
    """lower >= upper on a moving joint and negative velocity are refused, field named;
    a fixed joint's 0/0 limits load (Kinova's gen3_lite.urdf ships them)."""
    from lockwire.schema import Joint

    with pytest.raises(ValidationError, match="lower|upper|velocity"):
        Joint.model_validate(_joint(limits=limits))
    Joint.model_validate(
        _joint(limits={"lower": -1.0, "upper": 1.0, "velocity": 0.0, "effort": -1.0})
    )
    Joint.model_validate(_joint(type="fixed", limits={"lower": 0.0, "upper": 0.0}))
    Joint.model_validate(_joint(type="continuous", limits={"lower": 0.0, "upper": 0.0}))


@pytest.mark.parametrize("pct", [1e9, -5, 100.5])
def test_tolerance_rel_pct_bounded(pct):
    """rel_pct outside 0-100 is refused, field named."""
    from lockwire.schema import Tolerance

    with pytest.raises(ValidationError, match="rel_pct"):
        Tolerance(rel_pct=pct)
    Tolerance(rel_pct=0)
    Tolerance(rel_pct=100)


def test_unquoted_float_schema_version_is_accepted():
    """`schema_version: 0.3` (a YAML float) loads as the version it spells."""
    from lockwire.schema import load_contract_bytes

    c = load_contract_bytes(b"schema_version: 0.3\nrobot:\n  name: r\n")
    assert c.schema_version == "0.3"


def test_numeric_field_refuses_string():
    """`output_tolerance_pct: "5"` is refused rather than coerced."""
    with pytest.raises(ValidationError, match="output_tolerance_pct"):
        Rail.model_validate(
            {"id": "r", "capacity": {"value": 5, "unit": "W"}, "output_tolerance_pct": "5"}
        )


def test_budget_nominal_must_be_positive():
    """A 0 kg nominal would divide by zero in the mass check; it is refused."""
    from lockwire.schema import Budget

    base = {"id": "b", "kind": "mass_total", "limit": {"value": 2, "unit": "kg"}, "owner": "o"}
    with pytest.raises(ValidationError, match="nominal must be positive"):
        Budget.model_validate({**base, "nominal": {"value": 0, "unit": "kg"}})
    Budget.model_validate({**base, "nominal": {"value": 1, "unit": "kg"}})


def test_old_lock_loads_without_battery_chemistry():
    c = load_contract(Path(__file__).parent / "fixtures" / "contract_clean.yaml")
    assert c.schema_version == "0.3"  # bites an additive field forcing a version bump
    assert c.topology.battery.chemistry is None  # bites a default that invents a chemistry
    ok = {"capacity": {"value": 1, "unit": "Wh"}, "chemistry": "lipo"}
    assert type(c.topology.battery).model_validate(ok).chemistry == "lipo"
    with pytest.raises(ValidationError):  # bites an unchecked chemistry string
        type(c.topology.battery).model_validate({**ok, "chemistry": "alkaline"})


@pytest.mark.parametrize("was", ["0.5", "0.6"])
def test_v05_upgrade_changes_only_the_version_line(was):
    import difflib

    for eol in ("\n", "\r\n"):  # a CRLF checkout keeps its line endings
        old = f'schema_version: "{was}"\nrobot:\n    name: r  # four-space\nlinks:\n- a\n-   b\n'
        old = old.replace("\n", eol)
        new = upgrade_contract_text(old).splitlines(True)
        changed = [d for d in difflib.ndiff(old.splitlines(True), new) if d[0] in "+-"]
        assert changed == [
            f'- schema_version: "{was}"{eol}',
            f'+ schema_version: "0.9"{eol}',
            f"+ lockfile_end: complete{eol}",  # the end line, added last
        ]


# ---------------------------------------------------------------- electrical optional group

FIXTURES = Path(__file__).parent / "fixtures"

_F1A = {
    "wire": {"length_m": 0.4, "net_class": "power"},
    "rail": {
        "source_device": "dev.pm02",
        "regulator_kind": "buck",
        "dropout_v": 0.3,
        "min_input_v": 6.0,
        "capacitance_f": 0.00047,
        "accepts_regen": False,
        "thermal_resistance_k_per_w": 40.0,
    },
    "battery": {
        "cells_parallel": 2,
        "reserve_pct": 20.0,
        "ocv_curve": [{"soc_pct": 0.0, "voltage_v": 13.2}, {"soc_pct": 100.0, "voltage_v": 16.8}],
        "r1_mohm": 12.0,
        "c1_f": 1500.0,
        "regen_current_max_a": 5.0,
    },
    "bus": {"phy": "can-hs", "length_m": 1.2, "protocol": "dronecan", "twisted": True},
    "protection": {
        "id": "fuse.main",
        "kind": "fuse",
        "rating_a": 30.0,
        "curve": "slow",
        "i2t_a2s": 400.0,
        "v_standoff_v": 24.0,
        "v_clamp_v": 38.0,
        "protects": ["rail.pm02-5v"],
    },
}


def _f1a_data() -> dict:
    data = json.loads(
        json.dumps(
            load_contract(FIXTURES / "x500" / "contract.yaml").model_dump(
                mode="json", exclude_none=True
            )
        )
    )
    top = data["topology"]
    top["rails"][0].update(_F1A["rail"])
    top["buses"][0].update(_F1A["bus"])
    top["battery"].update(_F1A["battery"])
    top["protection"] = [_F1A["protection"]]
    wire = {
        "id": "wire.main",
        "awg": 12,
        "installation": "free_air",
        "rail": top["rails"][0]["id"],
        "draw_mode": "nominal",
        "owner": "power",
    }
    top["wires"] = [{**wire, **_F1A["wire"]}]
    return json.loads(json.dumps(data))  # a copy: tests below edit it, _F1A must stay clean


def test_f1a_every_field_round_trips_through_save_contract(tmp_path):
    data = _f1a_data()
    out = tmp_path / "f1a.yaml"
    save_contract(Contract.model_validate(data), out)
    reloaded = load_contract(out).model_dump(mode="json", exclude_none=True)
    assert reloaded == {**data, "schema_version": "0.9"}  # a save moves it up
    top = reloaded["topology"]
    assert top["wires"][0]["length_m"] == 0.4 and top["protection"][0]["protects"] == [
        "rail.pm02-5v"
    ]


@pytest.mark.parametrize(
    "where, key, bad",
    [
        ("protection", "rating_a", -1.0),
        pytest.param("battery", "reserve_pct", 100.0),
        ("wire", "length_m", 0.0),
    ],
)
def test_f1a_physically_impossible_values_are_refused(where, key, bad):
    data = _f1a_data()
    top = data["topology"]
    target = {
        "protection": top["protection"][0],
        "battery": top["battery"],
        "wire": top["wires"][0],
    }[where]
    target[key] = bad
    with pytest.raises(ValidationError, match=key):
        Contract.model_validate(data)


def test_f1a_reader_refuses_a_key_it_does_not_know_and_names_it():
    """An older reader meets a newer file through extra="forbid": the plain error names the key."""
    data = _f1a_data()
    data["topology"]["protection"][0]["melt_curve_id"] = "x"
    with pytest.raises(ContractError, match=r"topology/protection/fuse.main/melt_curve_id: unknown key"):
        load_contract_bytes(json.dumps(data).encode(), name="lockfile")


# ---------------------------------------------------------------- actuator optional group

_F1B_ACTUATOR = {
    "terminal_resistance_ohm": 0.4,
    "inductance_h": 0.0002,
    "kv_rpm_per_v": 100.0,
    "kt_convention": "sine",
    "rotor_inertia_kgm2": 3.3e-6,
    "viscous_friction": 0.0001,
    "coulomb_friction": 0.0,
    "no_load_speed_rad_s": 250.0,
    "no_load_current_a": 0.3,
    "stall_current_a": 20.0,
    "peak_current_a": 15.0,
    "continuous_current_a": 4.0,
    "winding_thermal_resistance_k_per_w": 2.5,
    "thermal_time_constant_s": 30.0,
    "winding_temp_limit_c": 120.0,
    "encoder_max_rate_hz": 1000000.0,
}
_F1B_TOP = {
    "controllers": [
        {"joint": "elbow", "kp": 8.0, "ki": 0.0, "kd": 0.2, "loop_rate_hz": 500.0}
        | {"velocity_loop_hz": 2000.0, "current_loop_hz": 20000.0}
    ],
    "base": {"wheel_radius_m": 0.05, "track_width_m": 0.3}
    | {"tyre_friction_mu": 0.8, "rolling_resistance": 0.02},
    "contacts": [{"link": "arm", "xyz": [0.1, 0.0, -0.02]}],
}


def _f1b_data() -> dict:
    data = load_contract(FIXTURES / "actuator_review_e2e" / "contract.yaml").model_dump(
        mode="json", exclude_none=True
    )
    data["device_models"][0]["actuator"].update(_F1B_ACTUATOR)
    data["model"]["joints"][0]["limits"]["acceleration"] = 12.0
    data["gearboxes"] = [
        {"id": "gb.elbow", "ratio": 50.0, "input_joint": "elbow", "output_joint": "elbow"}
        | {"efficiency": 0.85}
    ]
    return data | json.loads(json.dumps(_F1B_TOP))


def test_f1b_every_field_round_trips_through_save_contract(tmp_path):
    data = _f1b_data()
    out = tmp_path / "f1b.yaml"
    save_contract(Contract.model_validate(data), out)
    assert load_contract(out).model_dump(mode="json", exclude_none=True) == {**data, "schema_version": "0.9"}


@pytest.mark.parametrize(
    "where, key, bad",
    [
        ("controller", "kp", -0.1),
        ("controller", "current_loop_hz", 0.0),
        ("actuator", "stall_current_a", 0.0),
        ("actuator", "coulomb_friction", -0.01),
        ("actuator", "kt_convention", "square"),
        ("gearbox", "efficiency", 1.01),
        ("base", "tyre_friction_mu", -0.1),
        ("limits", "acceleration", 0.0),
    ],
)
def test_f1b_physically_impossible_values_are_refused(where, key, bad):
    data = _f1b_data()
    target = {
        "controller": data["controllers"][0],
        "actuator": data["device_models"][0]["actuator"],
        "gearbox": data["gearboxes"][0],
        "base": data["base"],
        "limits": data["model"]["joints"][0]["limits"],
    }[where]
    target[key] = bad
    with pytest.raises(ValidationError, match=key):
        Contract.model_validate(data)


def test_f1b_reader_refuses_a_key_it_does_not_know_and_names_it():
    data = _f1b_data()
    data["controllers"][0]["feedforward"] = 1.0
    with pytest.raises(ContractError, match=r"controllers/0/feedforward: unknown key"):
        load_contract_bytes(json.dumps(data).encode(), name="lockfile")


def test_f1b_declared_joint_acceleration_is_not_structure_drift():
    data = load_contract(FIXTURES / "actuator_review_e2e" / "contract.yaml").model_dump(mode="json")
    before = Contract.model_validate(data).model.structure_hash
    data["model"]["joints"][0]["limits"]["acceleration"] = 12.0
    assert Contract.model_validate(data).model.structure_hash == before


# ---------------------------------------------------------------- tolerance optional group

_F1E_TOP = {
    "assertions": [
        {"id": "a.vbus", "instance": "motor.elbow", "channel": "vbus", "window_s": 2.0}
        | {"band": {"lo": 11.0, "hi": 13.0, "unit": "V"}}
    ],
    "modes": {
        "states": ["idle", "run", "estop"],
        "transitions": [{"from": "idle", "to": "run"}, {"from": "run", "to": "estop"}],
        "safe": ["estop"],
    },
}


def _f1e_data() -> dict:
    data = load_contract(FIXTURES / "actuator_review_e2e" / "contract.yaml").model_dump(
        mode="json", exclude_none=True
    )
    act = data["device_models"][0]["actuator"]
    act["torque_peak"] = 2.0
    act["tolerances"] = {"torque_peak": {"rel_pct": 10}, "gear_ratio": {"min": 0.9, "max": 1.1}}
    data["model"]["links"][1] |= {
        "mass_kind": "measured",
        "mass_override": {"value": 0.3, "unit": "kg"},
    }
    data["model"]["links"][1]["material"] = {"name": "6061-T6", "density_kg_m3": 2700.0} | {
        "source": "ASM handbook"
    }
    data["devices"][0]["physical"] = {"mass_kind": "calculated"} | {
        "mass_override": {"value": 120.0, "unit": "g"}
    }
    return data | json.loads(json.dumps(_F1E_TOP))


def test_f1e_every_field_round_trips_through_save_contract(tmp_path):
    data = _f1e_data()
    out = tmp_path / "f1e.yaml"
    save_contract(Contract.model_validate(data), out)
    assert load_contract(out).model_dump(mode="json", exclude_none=True, by_alias=True) == {
        **data,
        "schema_version": "0.9",  # a save moves it up
    }
    assert "from: idle" in out.read_text()


@pytest.mark.parametrize(
    "field, corners", [("torque_peak", (1.8, 2.2)), ("gear_ratio", (0.9, 1.1))]
)
def test_f1e_tolerance_reports_low_then_high_corner(field, corners):
    act = load_contract_bytes(json.dumps(_f1e_data()).encode()).device_models[0].actuator
    assert tolerance_corners(getattr(act, field), act.tolerances[field]) == pytest.approx(corners)


def test_f1e_mass_kind_reads_estimated_when_absent_and_is_never_written(tmp_path):
    c = load_contract(FIXTURES / "actuator_review_e2e" / "contract.yaml")
    assert c.model.links[1].effective_mass_kind == Physical().effective_mass_kind == "estimated"
    save_contract(c, tmp_path / "out.yaml")
    assert "mass_kind" not in (tmp_path / "out.yaml").read_text()


def _drop_channel(d):
    del d["assertions"][0]["channel"]


@pytest.mark.parametrize(
    "edit, match",
    [
        (_drop_channel, r"assertions/a.vbus/channel"),
        (lambda d: d["assertions"][0].update(window_s=0.0), "window_s"),
        (lambda d: d["model"]["links"][1]["material"].update(density_kg_m3=0.0), "density"),
        (lambda d: d["modes"]["transitions"].append({"from": "run", "to": "fly"}), "fly"),
        (
            lambda d: d["device_models"][0]["actuator"]["tolerances"].update(
                encoder_cpr={"rel_pct": 1}
            ),
            "encoder_cpr",
        ),
        (
            lambda d: d["device_models"][0]["actuator"]["tolerances"].update(
                torque_peak={"min": 3, "max": 1}
            ),
            "min <= typ",
        ),
        (lambda d: d["devices"][0]["physical"].update(mass_kind="guessed"), "mass_kind"),
    ],
)
def test_f1e_invalid_values_are_refused(edit, match):
    data = _f1e_data()
    edit(data)
    with pytest.raises(ContractError, match=match):
        load_contract_bytes(json.dumps(data).encode())


def test_f1e_edge_refuses_a_band_tolerance_it_cannot_score():
    with pytest.raises(ValidationError, match="edge tolerance needs rel_pct or abs"):
        DependencyEdge(quantity="q", tolerance={"min": 1.0, "max": 2.0}, code=["a.py"], owner="o")


def test_f1e_reader_refuses_a_key_it_does_not_know_and_names_it():
    data = _f1e_data()
    data["modes"]["transitions"][0]["guard"] = "armed"
    with pytest.raises(ContractError, match=r"modes/transitions/0/guard: unknown key"):
        load_contract_bytes(json.dumps(data).encode(), name="lockfile")


# ---------------------------------------------------------------- connectors, pins, signal wires

_F1C_PIN = {
    "number": 1,
    "name": "TX",
    "functions": ["UART1_TX", "GPIO14"],
    "type": "output",
    "direction": "out",
    "voltage_v": 3.3,
    "vih": 2.0,
    "vil": 0.8,
    "voh": 2.9,
    "vol": 0.4,
    "max_current_ma": 8.0,
    "capabilities": ["pwm"],
    "reserved": True,
    "reason": "console",
    "net": "uart1.tx",
    "aliases": ["P8"],
    "os_device": "/dev/ttyAMA0",
}
_F1C_RANGE = {"min": {"value": 4.5, "unit": "V"}, "max": {"value": 5.5, "unit": "V"}}


def _f1c_data() -> dict:
    data = _f1a_data()
    dev = data["devices"][0]
    pins = [_F1C_PIN, {"number": "A2", "type": "power_in", "voltage_range": _F1C_RANGE}]
    dev["connectors"] = [
        {"id": "j1", "type": "jst-gh-4", "placement": "left edge", "max_current_a": 1.0}
        | {"shared_budget_group": "gpio", "pins": pins}
    ]
    dev |= {"gpio_total_ma": 50.0, "power_inputs": ["j1"], "radio_on": False}
    dev["kicad_project"] = "hw/board.kicad_pro"
    end = {"device": dev["id"], "connector": "j1", "pin": 1}
    signal = {k: v for k, v in data["topology"]["wires"][0].items() if k != "rail"}
    signal |= {"id": "wire.tx", "from": end, "to": end | {"pin": "A2"}, "net": "uart1.tx"}
    signal |= {"cable": "harness.a", "colour": "yellow", "shielded": True}
    data["topology"]["wires"].append(signal)
    data["connector_types"] = [
        {"id": "jst-gh-4", "family": "JST-GH", "gender": "female", "pitch_mm": 1.25}
        | {"pin_count": 4, "rated_current_a": 1.0, "contact_resistance_mohm": 20.0}
        | {"pin_labels": ["TX", "RX", "5V", "GND"], "colours": ["yellow", "green"]}
    ]
    data["safety"] = {"estop_category": 1, "channels": [{"id": "sto1", "kind": "STO1"}]}
    data["safety"]["channels"][0]["device"] = dev["id"]
    return json.loads(json.dumps(data))  # the shared _F1A/_F1C dicts stay unmutated


def test_f1c_every_field_round_trips_and_writes_from(tmp_path):
    data = _f1c_data()
    out = tmp_path / "f1c.yaml"
    save_contract(load_contract_bytes(json.dumps(data).encode()), out)
    assert load_contract(out).model_dump(mode="json", exclude_none=True, by_alias=True) == {
        **data,
        "schema_version": "0.9",  # a save moves it up
    }
    assert "from:" in out.read_text() and "from_" not in out.read_text()


def test_f1c_pin_to_pin_signal_wire_without_rail_loads():
    wire = load_contract_bytes(json.dumps(_f1c_data()).encode()).topology.wires[1]
    assert wire.rail is None and (wire.from_.pin, wire.to.pin) == (1, "A2")


@pytest.mark.parametrize(
    "edit, match",
    [
        (lambda d: d["topology"]["wires"][1].pop("to"), "needs both from and to"),
        (lambda d: d["devices"][0]["connectors"][0]["pins"][0].pop("reason"), "say why"),
        (
            lambda d: d["devices"][0]["connectors"][0]["pins"][0].update(voltage_range=_F1C_RANGE),
            "not both",
        ),
        (lambda d: d["devices"][0]["connectors"][0]["pins"][0].update(type="in"), "type"),
        (lambda d: d["connector_types"][0].update(pin_count=0), "pin_count"),
        (lambda d: d["safety"].update(estop_category=3), "estop_category"),
        (lambda d: d["safety"]["channels"][0].update(kind="STO3"), "kind"),
    ],
)
def test_f1c_invalid_values_are_refused(edit, match):
    data = _f1c_data()
    edit(data)
    with pytest.raises(ContractError, match=match):
        load_contract_bytes(json.dumps(data).encode())


def test_f1c_wire_with_neither_rail_nor_ends_makes_check_exit_2_with_one_line(tmp_path):
    from typer.testing import CliRunner

    from lockwire.cli import app

    data = _f1c_data()
    for key in ("from", "to"):
        del data["topology"]["wires"][1][key]
    lock = tmp_path / "lock.yaml"
    lock.write_text(json.dumps(data))
    result = CliRunner().invoke(app, ["check", str(lock)])
    assert result.exit_code == 2 and result.output.strip().splitlines() == [
        "lock.yaml: topology/wires/wire.tx: wire 'wire.tx' has no rail and no from/to pins: give it one"
    ]


def _gaugeless_signal_data() -> dict:
    data = _f1c_data()
    for key in ("awg", "installation"):
        del data["topology"]["wires"][1][key]
    return data


def test_signal_wire_without_gauge_loads_and_round_trips(tmp_path):
    data, out = _gaugeless_signal_data(), tmp_path / "sig.yaml"
    save_contract(load_contract_bytes(json.dumps(data).encode()), out)
    assert load_contract(out).model_dump(mode="json", exclude_none=True, by_alias=True) == {
        **data,
        "schema_version": "0.9",  # a save moves it up
    }
    assert "awg" not in out.read_text().split("wire.tx")[1]


@pytest.mark.parametrize("missing", ["awg", "installation"])
def test_rail_wire_missing_gauge_field_is_refused_naming_it(missing):
    data = _f1c_data()
    del data["topology"]["wires"][0][missing]
    with pytest.raises(ContractError, match=rf"wire .* names a rail, so it needs {missing}"):
        load_contract_bytes(json.dumps(data).encode())


def test_check_is_clean_on_power_wire_plus_gaugeless_signal_wire(tmp_path):
    from typer.testing import CliRunner

    from lockwire.cli import app

    lock = tmp_path / "lock.yaml"
    lock.write_text(json.dumps(_gaugeless_signal_data()))
    result = CliRunner().invoke(app, ["check", str(lock)])
    assert result.exit_code != 2 and "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "wire.tx" not in result.output


def test_f1c_reader_refuses_a_key_it_does_not_know_and_names_it():
    data = _f1c_data()
    data["devices"][0]["connectors"][0]["pins"][0]["drive_strength"] = "high"
    with pytest.raises(ContractError, match=r"connectors/j1/pins/0/drive_strength: unknown key"):
        load_contract_bytes(json.dumps(data).encode(), name="lockfile")


# ---------------------------------------------------------------- shapes, params, mimic

_F1DS_ORIGIN = {"xyz": [0.0, 0.0, 0.1], "rpy": [0.0, 1.5708, 0.0]}


def _f1ds_data() -> dict:
    data = load_contract(FIXTURES / "actuator_review_e2e" / "contract.yaml").model_dump(
        mode="json", exclude_none=True
    )
    data["params"] = [
        {"name": "arm_len", "value": 0.3, "unit": "m", "min": 0.1, "max": 0.5, "step": 0.01}
    ]
    arm = data["model"]["links"][1]
    arm["geometry"] = [
        {"kind": "box", "size": [0.04, 0.04, "arm_len"], "origin": _F1DS_ORIGIN},
        {"kind": "cylinder", "radius": 0.02, "length": "arm_len"},
        {"kind": "sphere", "radius": 0.03},
    ]
    arm["collision"] = [{"kind": "mesh", "mesh": "meshes/arm.stl"}]
    data["model"] |= {"source": "lockfile"}
    data["model"]["links"].append({"name": "tip"})
    tip = {"name": "tip_joint", "type": "continuous", "parent": "arm", "child": "tip"}
    data["model"]["joints"].append(tip | {"mimic": {"joint": "elbow", "multiplier": -1.0}})
    data["model"]["joints"][1]["mimic"]["offset"] = 0.2
    data["collision_pairs"] = [{"link1": "base", "link2": "arm", "reason": "adjacent"}]
    data["devices"][0]["physical"] = {"mount_frame": "base", "mount_rpy": [0.0, 0.0, 1.5708]}
    end = {"device": "motor.elbow", "connector": "j1", "pin": 2}
    data["safety"] = {"channels": [{"id": "sto1", "kind": "STO1"} | end]}
    return json.loads(json.dumps(data))


def test_f1ds_every_field_round_trips_through_save_contract(tmp_path):
    first = load_contract_bytes(json.dumps(_f1ds_data()).encode())
    out = tmp_path / "f1ds.yaml"
    save_contract(first, out)
    dump = {"mode": "json", "exclude_none": True}
    again = load_contract(out).to_file_data(**dump)  # memory is resolved, the file is not
    assert again == {**first.to_file_data(**dump), "schema_version": "0.9"}  # a save moves it up
    assert again["model"]["links"][1]["geometry"][0]["size"][2] == "arm_len"


def test_f1ds_mimic_is_structure_and_shapes_are_not():
    data = _f1ds_data()
    full = load_contract_bytes(json.dumps(data).encode()).model.structure_hash
    for key in ("geometry", "collision"):
        del data["model"]["links"][1][key]
    assert load_contract_bytes(json.dumps(data).encode()).model.structure_hash == full
    del data["model"]["joints"][1]["mimic"]
    assert load_contract_bytes(json.dumps(data).encode()).model.structure_hash != full


@pytest.mark.parametrize(
    "edit, match",
    [
        (lambda d: d["params"][0].update(value=0.6), "min <= value <= max"),
        (lambda d: d["params"][0].update(step=0), "step"),
        (lambda d: d["params"].append(dict(d["params"][0])), "duplicate param name"),
        (lambda d: d["model"]["links"][1]["geometry"][1].pop("length"), "needs length"),
        (lambda d: d["model"]["links"][1]["collision"][0].pop("mesh"), "needs mesh"),
        (lambda d: d["collision_pairs"][0].pop("reason"), "reason"),
        (
            lambda d: d["model"]["links"][1]["collision"].append({"kind": "sphere", "radius": "r"}),
            "link 'arm' uses param 'r', which params does not declare",
        ),
    ],
)
def test_f1ds_invalid_values_are_refused(edit, match):
    data = _f1ds_data()
    edit(data)
    with pytest.raises(ContractError, match=match):
        load_contract_bytes(json.dumps(data).encode())


def test_f1ds_reader_refuses_a_key_it_does_not_know_and_names_it():
    data = _f1ds_data()
    data["model"]["links"][1]["geometry"][0]["fillet"] = 0.002
    with pytest.raises(ContractError, match=r"geometry/0/fillet: unknown key"):
        load_contract_bytes(json.dumps(data).encode(), name="lockfile")


# ---------------------------------------------------------------- format 0.7


def test_version_a_new_file_writes_08_and_a_06_file_loads_and_stays_06_until_written(tmp_path):
    out = tmp_path / "new.yaml"
    save_contract(Contract(robot=RobotInfo(name="fresh")), out)
    assert 'schema_version: "0.9"' in out.read_text() or "schema_version: '0.9'" in out.read_text()
    assert out.read_text().endswith("lockfile_end: complete\n")
    old = _contract_at_version(tmp_path, "0.6")
    assert load_contract(old).schema_version == "0.6"


def test_version_upgrade_of_a_06_file_changes_only_the_version_line_and_adds_the_end_line():
    text = 'schema_version: "0.6"  # keep me\nrobot:\n  name: r\n'
    new = upgrade_contract_text(text)
    assert new.splitlines()[0] == 'schema_version: "0.9"  # keep me'
    assert new.splitlines()[1:] == [*text.splitlines()[1:], "lockfile_end: complete"]


def test_version_07_file_with_an_unknown_field_is_refused_naming_it():
    data = _f1ds_data() | {"schema_version": "0.7", "future_rail": {"v": 5}}
    with pytest.raises(ContractError, match=r"future_rail: unknown key"):
        load_contract_bytes(json.dumps(data).encode(), name="lockfile")


def test_a_file_without_mimic_loads_with_mimic_none():
    contract = load_contract(FIXTURES / "so101" / "lockwire.yaml")
    assert contract.model.joints[0].mimic is None


def test_param_provenance_round_trips_through_save_contract(tmp_path):
    from lockwire.schema import Param, Provenance, save_contract

    prov = Provenance(source="s", witness="w1", locked_at=dt.date(2026, 11, 13))
    path = tmp_path / "lockwire.yaml"
    path.write_text('schema_version: "0.6"\nrobot:\n  name: r\n')
    contract = load_contract(path)
    contract.params = [Param(name="a", value=1.0, provenance=prov)]
    save_contract(contract, path)
    assert load_contract(path).params[0].provenance == prov


def test_cad04_pattern_round_trips_and_unknown_key_is_refused(tmp_path):
    data = _f1ds_data()
    data["patterns"] = [
        {
            "id": "p",
            "kind": "circular",
            "of": "arm",
            "count": 4,
            "axis": [0, 0, 1],
            "angle_deg": 90,
            "pitch_m": 0.1,
            "joint_type": "fixed",
        }
    ]
    first = load_contract_bytes(json.dumps(data).encode())
    out = tmp_path / "p.yaml"
    save_contract(first, out)
    dump = {"mode": "json", "exclude_none": True}
    assert load_contract(out).to_file_data(**dump)["patterns"] == data["patterns"]
    data["patterns"][0]["spacing"] = 1
    with pytest.raises(ContractError, match=r"patterns/p/spacing: unknown key"):
        load_contract_bytes(json.dumps(data).encode())


def _belt(**over):
    belt = {
        "id": "b1",
        "driver": {"pulley_teeth": 20, "joint": "elbow"},
        "driven": {"pulley_teeth": 40, "link": "arm"},
        "profile": "GT2",
        "center_distance_m": 0.15,
        "length_m": 0.4,
        "teeth": 200,
        "provenance": {"witness": "w1", "source": "s", "locked_at": "2026-11-13"},
    }
    return belt | over


def _belt_data(belt, params=None):
    data = {"schema_version": "0.6", "robot": {"name": "r"}, "topology": {"belts": [belt]}}
    return data | ({"params": params} if params else {})


def test_belt_with_every_field_round_trips_through_save_contract(tmp_path):
    first = load_contract_bytes(json.dumps(_belt_data(_belt())).encode())
    out = tmp_path / "b.yaml"
    save_contract(first, out)
    dump = {"mode": "json", "exclude_none": True}
    assert load_contract(out).to_file_data(**dump)["topology"]["belts"] == [_belt()]


def test_belt_param_centre_distance_resolves_and_saves_back_raw(tmp_path):
    params = [{"name": "span", "value": 0.2}]
    for raw, number in (("span", 0.2), ("-span", -0.2)):
        data = _belt_data(_belt(center_distance_m=raw), params)
        if number < 0:
            with pytest.raises(ContractError, match="center_distance_m must be positive"):
                load_contract_bytes(json.dumps(data).encode())
            continue
        contract = load_contract_bytes(json.dumps(data).encode())
        assert contract.topology.belts[0].center_distance_m == number
        out = tmp_path / "b.yaml"
        save_contract(contract, out)
        assert YAML(typ="safe").load(out.read_text())["topology"]["belts"][0]["center_distance_m"] == raw


@pytest.mark.parametrize(
    ("belt", "params", "message"),
    [
        (_belt(driver={"pulley_teeth": 20, "link": "a", "joint": "j"}), None, "not both"),
        (_belt(driver={"pulley_teeth": 0}), None, "greater than 0"),
        (_belt(teeth=0), None, "greater than 0"),
        (_belt(length_m=0), None, "greater than 0"),
        (_belt(profile=""), None, "at least 1 character"),
        (_belt(center_distance_m=0), None, "must be positive"),
        (_belt(center_distance_m="ghost"), None, "'ghost', which params does not declare"),
        (_belt(driver={"pulley_teeth": 20, "tooth": 1}), None, "driver.tooth: unknown key"),
    ],
)
def test_belt_refusals(belt, params, message):
    with pytest.raises(ContractError, match=message):
        load_contract_bytes(json.dumps(_belt_data(belt, params)).encode())


def test_duplicate_belt_ids_are_refused():
    data = _belt_data(_belt())
    data["topology"]["belts"].append(_belt())
    with pytest.raises(ContractError, match="duplicate belt id"):
        load_contract_bytes(json.dumps(data).encode())


def test_a_provenance_may_omit_its_witness_but_a_review_may_not():
    from lockwire.schema import Provenance, ReviewNote

    assert Provenance(source="s", locked_at="2026-01-01").witness is None
    with pytest.raises(ValueError, match="witness"):
        ReviewNote(state="approved", at="2026-01-01")


def test_a_missing_field_is_named_by_its_slash_path_as_edits_name_it():
    import io

    from ruamel.yaml import YAML

    from lockwire.schema import load_contract_bytes
    from lockwire.start_operation import EXAMPLES

    yaml = YAML()
    data = yaml.load((EXAMPLES / "drone" / "contract.yaml").read_text())
    del data["devices"][0]["id"]
    text = io.StringIO()
    yaml.dump(data, text)
    with pytest.raises(ContractError) as error:
        load_contract_bytes(text.getvalue().encode(), name="lock.yaml")
    assert "lock.yaml: devices/0/id is missing" in error.value.lines, error.value.lines


def test_enforcement_is_not_drift_hash_without_declared_facts_is_unchanged():
    # The literal was computed on main before 054-41 (no enforced_by, no acceleration).
    from lockwire.schema import Joint, Link, _model_structure_hash

    base = {"name": "j", "type": "revolute", "parent": "a", "child": "b", "axis": [0, 0, 1]}
    lim = {"lower": -1.0, "upper": 1.0, "effort": 10.0, "velocity": 2.0}
    links = [Link(name="a"), Link(name="b")]
    pinned = "7bd3b14f2e40094a0027d9abadd6d628067590f7eb91394a997a950450f66e14"
    assert _model_structure_hash(links, [Joint.model_validate(base | {"limits": lim})]) == pinned
    declared = lim | {f"{f}_enforced_by": "driver" for f in ("lower", "upper", "effort", "velocity")}
    declared["acceleration"] = 5.0
    assert _model_structure_hash(links, [Joint.model_validate(base | {"limits": declared})]) == pinned


def _drone_lines(edit):
    import io

    from lockwire.schema import load_contract_bytes
    from lockwire.start_operation import EXAMPLES

    yaml = YAML()
    data = yaml.load((EXAMPLES / "drone" / "contract.yaml").read_text())
    edit(data)
    text = io.StringIO()
    yaml.dump(data, text)
    with pytest.raises(ContractError) as error:
        load_contract_bytes(text.getvalue().encode(), name="lock.yaml")
    return error.value.lines


def test_load_error_names_a_device_and_a_rail_by_id_not_position():
    ids = {}

    def edit(data):
        ids["device"], ids["rail"] = data["devices"][1]["id"], data["topology"]["rails"][0]["id"]
        data["devices"][1]["bogus"] = 1
        data["topology"]["rails"][0]["bogus"] = 1

    lines = _drone_lines(edit)
    assert any(ln.startswith(f"lock.yaml: devices/{ids['device']}/bogus") for ln in lines), lines
    assert any(ln.startswith(f"lock.yaml: topology/rails/{ids['rail']}/bogus") for ln in lines), lines
    assert not any("devices/1/" in ln or "rails/0/" in ln for ln in lines), lines


def test_load_error_keeps_position_for_a_list_without_ids_and_when_the_id_is_the_problem():
    def edit(data):
        data["model"]["links"][0]["bogus"] = 1
        del data["devices"][0]["id"]
        data["devices"][1]["id"] = "a/b"
        data["devices"][1]["bogus"] = 1

    lines = _drone_lines(edit)
    assert any(ln.startswith("lock.yaml: model/links/0/bogus") for ln in lines), lines
    assert "lock.yaml: devices/0/id is missing" in lines, lines
    assert any(ln.startswith("lock.yaml: devices/1/bogus") for ln in lines), lines  # a "/" in an id stays a position


def test_load_error_on_a_malformed_list_item_keeps_todays_message():
    def edit(data):
        data["devices"][0] = "not a mapping"
        data["devices"][1]["id"] = 7

    lines = _drone_lines(edit)
    assert any(ln.startswith("lock.yaml: devices/0") for ln in lines), lines
    assert any(ln.startswith("lock.yaml: devices/1/id") for ln in lines), lines


# ---- S10: lock format 0.8 ends with `lockfile_end: complete`; a cut-short lock is refused.

END_LINE = "lockfile_end: complete\n"


def _arm_power_08(tmp_path):
    from lockwire.start_operation import write_example

    path = tmp_path / "lock.yaml"
    write_example("arm-power", path)
    return path, path.read_bytes()


def _refusal_of(raw: bytes) -> str:
    from lockwire.schema import LockfileCutShort, load_contract_bytes

    with pytest.raises(LockfileCutShort) as caught:
        load_contract_bytes(raw, name="lock.yaml")
    return str(caught.value)


def test_lockfile_end_whole_08_lock_loads_and_ends_with_the_line(tmp_path):
    from lockwire.schema import SCHEMA_VERSION, load_contract_bytes

    _, raw = _arm_power_08(tmp_path)
    assert SCHEMA_VERSION == "0.9" and raw.decode().endswith(END_LINE)
    assert load_contract_bytes(raw).schema_version == "0.9"


def test_lockfile_end_missing_is_refused_as_cut_short(tmp_path):
    _, raw = _arm_power_08(tmp_path)
    cut = raw.decode().removesuffix(END_LINE)
    assert _refusal_of(cut.encode()) == (
        "lock.yaml looks cut short: its last line, lockfile_end: complete, is missing. "
        "Restore it from git. If you removed that line yourself, put it back as the last line."
    )


def test_lockfile_end_cut_inside_the_line_is_refused(tmp_path):
    _, raw = _arm_power_08(tmp_path)
    assert "looks cut short" in _refusal_of(raw[: -len("lete\n")])  # lockfile_end: comp


def test_lockfile_end_with_a_section_typed_after_it_is_refused(tmp_path):
    _, raw = _arm_power_08(tmp_path)
    assert _refusal_of(raw + b"assertions: []\n") == (
        "lock.yaml: something comes after lockfile_end: complete. "
        "Move `lockfile_end: complete` to the end of the file."
    )


def test_lockfile_end_in_an_older_file_is_refused(tmp_path):
    _, raw = _arm_power_08(tmp_path)
    older = raw.decode().replace("schema_version: '0.9'", "schema_version: '0.7'", 1)
    older = older.replace('schema_version: "0.9"', 'schema_version: "0.7"', 1)
    assert "schema_version: '0.7'" in older or 'schema_version: "0.7"' in older
    assert "belongs to lockfile format 0.8 and later (this file says 0.7)" in _refusal_of(older.encode())


def test_lockfile_end_refusal_reaches_the_cli_as_one_line_with_no_verdict(tmp_path):
    from typer.testing import CliRunner

    from lockwire.cli import app

    path, raw = _arm_power_08(tmp_path)
    path.write_bytes(raw.decode().removesuffix(END_LINE).encode())
    result = CliRunner().invoke(app, ["check", str(path)])
    assert result.exit_code == 2
    assert result.output.count("\n") <= 2 and "looks cut short" in " ".join(result.output.split())
    assert "NO-GO" not in result.output and "Passed" not in result.output


def test_old_locks_unchanged_every_example_and_fixture_loads_without_the_end_line():
    """DW2: a lock with no end line (0.2 to 0.7, or no version line) is never refused as cut
    short, and reading it does not touch the file. The verdicts are pinned in test_format_compat."""
    from lockwire.schema import LockfileCutShort, load_contract_bytes

    root = Path(__file__).parents[1]
    names = json.loads((root / "tests/fixtures/format_compat_verdicts.json").read_text())
    seen = 0
    for rel in names:
        path = root / rel
        if not path.exists():
            continue
        before = path.read_bytes()
        try:
            load_contract_bytes(before, name=path.name)
        except LockfileCutShort:
            pytest.fail(f"{rel} was refused as cut short")
        except Exception:  # noqa: BLE001 - a fixture that is bad for another reason
            pass
        assert path.read_bytes() == before
        seen += 1
    assert seen > 20


def test_lockfile_end_cut_points_none_of_every_7th_byte_or_line_end_loads(tmp_path):
    """DW4: the whole file loads; no cut of it does."""
    from lockwire.schema import load_contract_bytes

    _, raw = _arm_power_08(tmp_path)
    load_contract_bytes(raw)
    cuts = set(range(0, len(raw), 7)) | {i + 1 for i, byte in enumerate(raw) if byte == 10}
    cuts.discard(len(raw))
    cuts.discard(len(raw) - 1)  # only the last newline lost: the end line is whole, so this is not a cut
    assert raw.endswith(END_LINE.encode()) and _loads(raw[:-1])
    loaded = [n for n in sorted(cuts) if _loads(raw[:n])]
    assert len(cuts) > 300 and loaded == []


def _loads(raw: bytes) -> bool:
    from lockwire.schema import load_contract_bytes

    try:
        load_contract_bytes(raw)
    except Exception:  # noqa: BLE001 - any refusal is the right answer
        return False
    return True


def test_lockfile_end_upgrade_of_a_flow_style_lock_still_ends_with_the_line():
    """A lock written as one {...} mapping cannot take a line after it: the upgrade dumps instead."""
    from lockwire.schema import load_contract_bytes, upgrade_contract_text

    text = '{"schema_version": "0.7", "robot": {"name": "x"}}\n'
    out = upgrade_contract_text(text)
    assert load_contract_bytes(out.encode()).schema_version == "0.9"
    assert "lockfile_end: complete" in out and "0.9" in out  # a flow mapping: the end line is its last key


def test_lockfile_end_twice_and_a_second_document_are_refused_in_plain_words(tmp_path):
    _, raw = _arm_power_08(tmp_path)
    assert _refusal_of(raw + b"lockfile_end: complete\n") == (
        "lock.yaml: lockfile_end appears more than once. Keep one `lockfile_end: complete` line, as the last line of the file."
    )
    assert _refusal_of(raw + b"---\nrobot: {name: x}\n") == (
        "lock.yaml: the file holds a second document after a `---` line, and a lock is one document. "
        "Remove the `---` line and what follows it (or move that text into the lock above `lockfile_end: complete`)."
    )


def test_lockfile_end_twice_through_the_cli_is_one_plain_line_with_exit_2(tmp_path):
    from typer.testing import CliRunner

    from lockwire.cli import app

    path, raw = _arm_power_08(tmp_path)
    path.write_bytes(raw + b"lockfile_end: complete\n")
    result = CliRunner().invoke(app, ["check", str(path)])
    said = " ".join(result.output.split())
    assert result.exit_code == 2 and "lockfile_end appears more than once" in said and "duplicate key" not in said
    argv = ["add", "param", str(path), "--name", "p", "--value", "1", "--source", "s", "--witness", "Pat"]
    edit_result = CliRunner().invoke(app, argv)
    assert edit_result.exit_code == 2 and "lockfile_end appears more than once" in " ".join(edit_result.output.split())


# ---- a model's own name (device_models[].name), lock format 0.8 -------------------------


def _arm_power_with_name(tmp_path, name="Raspberry Pi 5", version="0.9"):
    """The arm-power example with its first model named, as text; the version line says ``version``."""
    path, raw = _arm_power_08(tmp_path)
    text = raw.decode()
    first = re.search(r"^device_models:\n- id: (\S+)\n", text, re.MULTILINE)
    assert first, "arm-power starts its models with an id line"
    text = text[: first.end()] + f"  name: {name}\n" + text[first.end() :]
    if version != "0.9":
        text = re.sub(r"schema_version: (['\"])0\.9\1", f"schema_version: {version!r}", text, count=1)
        text = text.removesuffix(END_LINE)
    return text, first[1]


def test_model_name_is_read_from_a_08_lock(tmp_path):
    from lockwire.schema import load_contract_bytes

    text, model_id = _arm_power_with_name(tmp_path, "  Raspberry Pi 5 ")
    contract = load_contract_bytes(text.encode(), name="lock.yaml")
    assert contract.device_model(model_id).name == "Raspberry Pi 5"  # trimmed
    assert all(m.name is None for m in contract.device_models if m.id != model_id)


def test_model_name_in_an_older_lock_is_refused_with_the_upgrade_line(tmp_path):
    from lockwire.schema import load_contract_bytes

    text, _ = _arm_power_with_name(tmp_path, version="0.7")
    with pytest.raises(Exception) as caught:
        load_contract_bytes(text.encode(), name="lock.yaml")
    said = " ".join(str(caught.value).split())
    assert "device_models name needs lockfile format 0.8" in said and "lockwire upgrade" in said


@pytest.mark.parametrize("bad", ["''", '"a\\nb"', '"a\\u0007b"', "x" * 81])
def test_model_name_must_be_plain_short_text(tmp_path, bad):
    from lockwire.schema import load_contract_bytes

    text, _ = _arm_power_with_name(tmp_path, bad)
    with pytest.raises(Exception, match="model name"):
        load_contract_bytes(text.encode(), name="lock.yaml")


def _alike(rel, tmp_path, *, named):
    """The fixture ``rel`` sealed to 0.8 in a scratch folder next to symlinks of its siblings;
    ``named``: every device model gets a name. None when the fixture has no models or cannot move up."""
    from lockwire.schema import _yaml, seal_document

    src = Path(__file__).parents[1] / rel
    # the public snapshot removes some fixtures the verdict list names (name built indirectly so its
    # drop pass keeps this file); only the public tree (Pro package absent) may skip a missing one
    if not src.exists() and importlib.util.find_spec("lockwire" + "_pro") is None:
        return None
    doc = _yaml().load(src.read_text())
    if not isinstance(doc, dict) or not doc.get("device_models"):
        return None
    try:
        seal_document(doc)
    except ValueError:
        return None
    folder = tmp_path / ("named" if named else "plain") / rel.replace("/", "_") / src.parent.name
    folder.mkdir(parents=True)
    for sibling in src.parent.iterdir():
        if sibling != src:
            (folder / sibling.name).symlink_to(sibling)
    if named:
        for model in doc["device_models"]:
            model["name"] = f"Part {model['id']}"
    with (folder / src.name).open("w") as handle:
        _yaml().dump(doc, handle)
    return folder / src.name


def test_name_changes_no_verdict(tmp_path):
    """DW3: every bundled example and fixture checks the same, exit code, verdict and findings,
    with names on its models as without (both sealed to 0.8, so only the name differs)."""
    from typer.testing import CliRunner

    from lockwire.cli import app

    names = json.loads((Path(__file__).parent / "fixtures/format_compat_verdicts.json").read_text())
    compared = 0
    for rel in names:
        plain, named = _alike(rel, tmp_path, named=False), _alike(rel, tmp_path, named=True)
        if plain is None or named is None:
            continue
        runs = []
        for path in (plain, named):
            out = path.with_suffix(".json")
            result = CliRunner().invoke(app, ["check", str(path), "--json", str(out)])
            doc = json.loads(out.read_text()) if out.exists() else {}
            findings = json.dumps(doc.get("findings"), sort_keys=True)  # the scratch folder's path is not a finding
            for root in (path.parent.parent, path.parent.parent.resolve()):
                findings = findings.replace(str(root), "")
            runs.append((result.exit_code, doc.get("verdict"), findings))
        assert runs[0] == runs[1], rel
        compared += 1
    paid = importlib.util.find_spec("lockwire" + "_pro") is not None  # the public copy has four fewer fixtures
    assert compared > 20 if paid else compared >= 20
