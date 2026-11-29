"""The payload **union** - one typed member per document lockwire's doors emit.

A union is the easiest place in a codebase to grow a second implementation, so
the rule here is absolute: **every member describes a dict an
existing producer already builds.** Nothing in this file computes a document,
re-walks a contract, or re-derives a verdict. The producers, measured
2026-09-08 on `wt-lockwire-review`:

| member | producer | discriminator |
|---|---|---|
| `CheckPayload` | `api.check` -> `api.check_document` -> `api.verdict_document(..., CHECK_ARTIFACT_TYPE)` plus `headline` | `lockwire-check-report` |
| `PlanPayload` | `api.plan` -> the same `api.verdict_document`, `PLAN_ARTIFACT_TYPE` | `lockwire-plan-report` |
| `DescribePayload` | `api.describe` -> `describe.describe_all` behind `report_json.envelope` | `lockwire-describe` |
| `EditPayload` | `api.declare` -> `edit.apply_changes` behind `report_json.envelope` | `lockwire-edit-result` |
| `PagePayload` | `gui.build_payload` | *(none - see the seams)* |
| `DiffPayload` | `api.diff` -> `factdiff.FactDiff.as_json` | *(none - see the seams)* |
| `LogPayload` | `api.log` -> git-backed history rows | *(none - see the seams)* |

`CheckPayload` and `PlanPayload` are one shape, because they are one function:
they share `_VerdictDocument` and differ only in the `artifact_type` literal
that discriminates them. Two independent copies of those fields would be the
second implementation this file exists to prevent.

The findings and outcomes inside a member are **not re-modelled**: they are
`report.Finding` and `plan.AssertionOutcome`, imported. Both already carry
`extra="forbid"`.

`extra="forbid"` is on every model here. That is the drift test's teeth: the
day a producer grows a key this file does not know about,
`model_validate(...)` fails here rather than the app, the sidecar or the
generated TypeScript silently reading whatever happens to be there. It has
already earned its keep once - `gui.build_payload` grew `health_words` after
the first version of this file was written, and the test went red.

Number kinds - every number carries its kind
--------------------------------------------
The rule, verbatim: *"Every number on screen is declared, measured, or derived by
a named check; a catalog or projected figure is shown only with its own visual
mark and word (\"catalog\", \"projected\"), never in the same style as a
measured one."*

`NUMBER_KINDS` below is that table: one row per numeric field reachable from
any union member, keyed `Model.field`. It is a **declaration**, not a second
computation - a numeric field's kind is a property of which producer filled it
in, and this file is where the union says so.
`test_every_number_in_the_union_carries_its_kind` walks every member, finds
every numeric field, and fails on any the table does not cover; `export_openapi`
ships the table inside the schema document so the app and the TypeScript
emitter render the mark rather than re-deriving it.

Open seams - named, not silently picked (this file is a freeze point)
---------------------------------------------------------------------
1. **The page member has no discriminator.** `gui.build_payload` predates
   `report_json.envelope` and emits no `artifact_type`, so
   `MEMBERS` (keyed by `artifact_type`) discriminates the enveloped members and `PagePayload`
   is validated by name beside them. Giving the page dict an envelope is a
   `gui.py` change and `gui.py` is the GUI lane's, not this file's.
2. **`scan` has no member and cannot have one yet.** The brief asks for one;
   measured, `cli.scan` dumps YAML straight to stdout (`cli.py:1167`) and has
   no `api` twin and no document producer. A member here would mean *writing*
   that producer, which is the re-implementation this module forbids. It needs an
   `api.scan` first.
3. **MCP's three tool-only shapes are not members.** `describe_device`,
   `describe_system` and `list_devices` (`mcp_server.py`) return bare dicts
   with no envelope and no `api` twin. They are transport shapes, not
   documents; when they route through `api`, they join the union.
4. **`catalog` has no producer today; `projected` does, and it is marked.**
   Measured: `uv run python -c "from lockwire import api; ..."` against
   `tests/fixtures/x500/contract.yaml` - `api.check` returns two
   `kind='projected'` alternatives (`advice.build_rail_alternatives`, reached
   through `checks.check_budgets`), both carrying `mark='projected'`.
   `advice.Alternative` is self-kinded (`SELF_KINDED`, in tests/payload_sweep.py), so this file's
   `_build_kind_declaration`/`_assert_marked_kind_has_mark` never sees it; the enforcement lives on
   `Alternative` itself, next to `Figure`'s copy of the same guard (a projected figure reaching a door
   carries its mark and its word, not a corrected sentence saying it is
   unenforced). `catalog` genuinely has no producer yet; this file does not
   invent the catalog (that is a separate piece of work).
   **The standing rule this seam earns: any `Measured:` claim in shipped
   source names the command that measured it.** A measurement claim with no
   command behind it is the same defect class as a test that asserts a
   document against itself.
5. **The accessibility strings are NOT in this union.** Nothing settles yet
   whether screen-reader words live in the payload, and
   inventing their shape at the freeze point is worse than leaving the seam
   open. `EXTENSION_POINTS` names the empty slot; nothing is modelled.
6. **No `STOP` vocabulary.** The verdict words here are exactly
   `report.verdict_word`'s (`GO`, `GO_WITH_NOTES`, `NO-GO`, `NOT_SCORED`,
   `REFUSED`). `PagePayload.state`'s `"stop"` is `gui._headline`'s existing
   CSS-state key, not a word on screen; this file does not add one.
7. **`cli_line` is optional on every machine member** because
   `mcp_server._with_cli_line` adds it to `api`'s document in place. Without
   that field `extra="forbid"` would reject the MCP door's own output, which is
   the same document - so the union covers both doors, and
   `test_mcp_documents_validate_as_the_same_union_members` holds it.
8. **`diff` has no envelope either.** `api.diff` returns
   `FactDiff.as_json()` straight, with no `artifact_type`, so `DiffPayload` is
   keyed by name beside the page in `UNENVELOPED`. Enveloping it is a change to
   `factdiff`/`api.diff`, which is a separate piece of work (*"the library leg of diff is
   anchored by nothing"*), not this file's.
9. **`log` is a top-level list.** `api.log` returns history rows directly, so
   `LogPayload` is a named root-list member beside `diff` in `UNENVELOPED`.
   The caller names the member because a list has no discriminator field.
10. **Not every preformatted number could become a `Figure`.** Measured:
   `scripts/pytest_slot.sh uv run pytest -q tests/test_api_payload.py -k
   test_no_door_emits_a_preformatted_number_outside_the_named_exemptions`
   (2026-09-08, `1 passed`) - the figures this door owns and holds typed
   data for are typed (`SceneLabel`, `DesignFacePart.draw`). The rest are
   assembled with words inside `checks.py`, `report.py` and `report_html.py` -
   typing them means rewriting a producer, which is the re-implementation this
   module forbids here. Each is named in `STRING_FIGURE_EXEMPTIONS` with its reason
   rather than left silent, and the exemption list is pinned both ways.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

from lockwire import __version__, plugins
from lockwire.advice import Alternative
from lockwire.plan import AssertionOutcome
from lockwire.plan_payload import (
    Instead,
    PlanPayload,
    Target,
    VerdictWord,
    _Document,
    _Strict,
    _VerdictDocument,
)
from lockwire.report import Finding, ScoredRecord, UnsolvedPose
from lockwire.report_json import (
    CHECK_ARTIFACT_TYPE,
    PLAN_ARTIFACT_TYPE,
)
from lockwire.schema import Provenance

DESCRIBE_ARTIFACT_TYPE = "lockwire-describe"
EDIT_ARTIFACT_TYPE = "lockwire-edit-result"


# --------------------------------------------------------------------- number kinds


#: the five kinds. ``derived`` names its check in the table's second column.
NumberKind = Literal["declared", "measured", "derived", "catalog", "projected"]

#: The two kinds the number-kind rule says may never be rendered in the measured style. A row
#: with one of these must carry the word to render beside the figure.
MARKED_KINDS = ("catalog", "projected")


def _assert_marked_kind_has_mark(kind: str, mark: str | None) -> None:
    """Asserts marked kinds carry their required word. This checks that catalog
    and projected figures declare their mark; it does NOT check that the kind is
    true of the value, because NUMBER_KINDS is keyed on field name and cannot
    distinguish which producer filled it when multiple producers write the same
    field. One function for both the static table (``_build_kind_declaration``)
    and runtime records (``Figure``) prevents drift between two implementations
    of the number-kind rule."""
    if kind in MARKED_KINDS and not mark:
        raise ValueError(f"a {kind!r} number must carry its own word, e.g. mark={kind!r}")


def _build_kind_declaration(kind: NumberKind, by: str, mark: str | None = None) -> dict[str, str]:
    """Builds one ``NUMBER_KINDS`` row, asserting marked kinds carry required marks.

    This declares that a numeric field has a kind from the allowed vocabulary
    (declared, measured, derived, catalog, projected) and that marked kinds carry
    their required word. It does NOT validate that the kind is true of the value -
    the table is keyed on field name and cannot see which producer filled it.
    When multiple producers write the same field, this table asserts only the
    first producer's kind; resolving which producer is correct requires runtime
    context the table cannot have.

    The guard is here rather than in a test because this file is what six other
    boxes add rows to: a box that adds the product's first ``catalog`` figure
    without the word gets an ImportError, not a review comment.
    """
    _assert_marked_kind_has_mark(kind, mark)
    row = {"kind": kind, "by": by}
    if mark:
        row["mark"] = mark
    return row


class Figure(_Strict):
    """**One number on screen, typed** - the shape every figure a door renders
    as a number takes, so the number kind is a property of the value rather than of a
    lookup table someone forgot to extend.

    ``NUMBER_KINDS`` (below) covers numeric-*typed* fields. It cannot cover a
    number a producer has already formatted into a ``str``: measured on the
    x500 fixture, ``SceneLabel.figure`` read ``"35.20 W vs <= 15.60 W"`` - two
    numbers on screen, the exact words, carrying no kind, with nothing to
    notice. *A number stopped being a number, for that guard, the moment
    someone formatted it.* **The number kind is a claim about
    numbers on screen, so a preformatted string figure defeats it.**

    A ``Figure`` carries its own kind, so a field typed as one needs no
    ``NUMBER_KINDS`` row - ``numeric_fields()`` skips it deliberately.
    **The renderer formats it** (``value:.2f`` + unit, ``report.format_magnitude``'s
    one rule, one line of JS in ``gui``/``scene_js``); no producer here emits a
    preformatted numeric string, and
    ``test_no_door_emits_a_preformatted_number_outside_the_named_exemptions``
    holds that against every document the doors actually emit.
    """

    value: float
    unit: str
    kind: NumberKind
    #: The producer that filled it in - ``derived``'s "named check" in the number-kind rule.
    by: str
    #: the word for a ``catalog``/``projected`` figure. Required for those.
    mark: str | None = None

    @model_validator(mode="after")
    def _carries_its_word(self) -> Figure:
        _assert_marked_kind_has_mark(self.kind, self.mark)
        return self


#: ``Model.field`` -> its number-kind and the producer that fills it in. Every
#: numeric field reachable from a union member has a row; the walker below
#: enumerates them from the models, so this table cannot quietly fall behind.
#:
#: Foreign models (``report.Finding``, ``plan.AssertionOutcome``,
#: ``schema.Quantity``) get their rows here too - their fields live in
#: ``report.py``/``plan.py``/``schema.py``, which this change may not touch
#: (``schema.py`` is frozen), so the union declares their kinds rather
#: than annotating them at the source. When those modules carry kinds
#: themselves, these rows move there.
NUMBER_KINDS: dict[str, dict[str, str]] = {
    # --- the verdict documents: every count is report.verdict's arithmetic
    "_VerdictDocument.exit_code": _build_kind_declaration("derived", "report.verdict"),
    "_VerdictDocument.scored": _build_kind_declaration("derived", "report.verdict"),
    "Counts.violation": _build_kind_declaration("derived", "report.verdict"),
    "Counts.warning": _build_kind_declaration("derived", "report.verdict"),
    "Counts.not_scored": _build_kind_declaration("derived", "report.verdict"),
    "Counts.advice": _build_kind_declaration("derived", "api.verdict_document"),
    "MeshGap.missing": _build_kind_declaration("derived", "start_operation._find_meshes"),
    "MeshGap.total": _build_kind_declaration("derived", "start_operation._find_meshes"),
    # --- Part Swap (the app's swap-preview): catalog servo figures, gravity loads and ratios
    "SwapCandidate.stall_nm": _build_kind_declaration("catalog", "swap.preview", mark="catalog"),
    "SwapCandidate.mass_g": _build_kind_declaration("catalog", "swap.preview", mark="catalog"),
    "SwapCandidate.ratio": _build_kind_declaration("derived", "swap.status"),
    "SwapKnockOn.before_nm": _build_kind_declaration("derived", "checks.gravity_loads"),
    "SwapKnockOn.after_nm": _build_kind_declaration("derived", "checks.gravity_loads"),
    "SwapKnockOn.ratio": _build_kind_declaration("derived", "swap.status"),
    "SwapPreviewPayload.load_nm": _build_kind_declaration("derived", "swap.preview"),
    "SwapPreviewPayload.delta_g": _build_kind_declaration("derived", "swap.preview"),
    # --- the Add part picker: a catalog number; its own `kind` field says datasheet or assumed
    "AddPartNumber.value": _build_kind_declaration(
        "catalog", "catalog.SourcedNumber", mark="catalog"
    ),
    # --- Live wiring check: a pin's level as the lockfile or its pinout card states it, and the limit the pin rules apply
    "WiringPinFact.level_v": _build_kind_declaration("declared", "page._wiring_live"),
    "WiringPinFact.limit_v": _build_kind_declaration("derived", "pins.check_voltage"),
    # --- Plan motion preview: sampled from the declared limits by page.motion_preview
    "MotionPreview.time_s": _build_kind_declaration("derived", "page.motion_preview"),
    "MotionJoint.velocity": _build_kind_declaration("derived", "page.motion_preview"),
    "MotionJoint.acceleration": _build_kind_declaration("derived", "page.motion_preview"),
    "MotionJoint.torque": _build_kind_declaration("derived", "page.motion_preview"),
    "MotionJoint.velocity_limit": _build_kind_declaration("declared", "schema.Contract"),
    "MotionJoint.acceleration_limit": _build_kind_declaration("declared", "schema.Contract"),
    "MotionJoint.torque_limit": _build_kind_declaration("declared", "schema.Contract"),
    # --- one finding's numbers
    "Finding.stage": _build_kind_declaration("declared", "schema.Contract (contract section 3.2)"),
    "JointTorqueRow.peak": _build_kind_declaration("derived", "checks.check_gravity_reach"),
    "JointTorqueRow.limit": _build_kind_declaration("declared", "schema.Contract"),
    "JointTorqueRow.headroom": _build_kind_declaration("derived", "checks.check_gravity_reach"),
    "JointTorqueRow.pose_deg": _build_kind_declaration("derived", "checks.check_gravity_reach"),
    "StandingRow.foot_force_n": _build_kind_declaration("derived", "standing.split_forces"),
    "StandingRow.at_file_nm": _build_kind_declaration("derived", "checks.check_standing_sweep"),
    "StandingRow.peak_nm": _build_kind_declaration("derived", "checks.check_standing_sweep"),
    "StandingRow.peak_pose_deg": _build_kind_declaration("derived", "checks.check_standing_sweep"),
    "StandingRow.limit_nm": _build_kind_declaration("declared", "schema.Contract"),
    "StandingRow.share": _build_kind_declaration("derived", "checks.check_standing_sweep"),
    "StanceCase.forces": _build_kind_declaration("derived", "standing.split_forces"),
    "StanceFoot.position_m": _build_kind_declaration("derived", "standing.lowest_point"),
    "StanceFoot.height_range_m": _build_kind_declaration("derived", "standing.analyse"),
    "StanceFoot.fore_aft_travel_m": _build_kind_declaration("derived", "standing.analyse"),
    "StanceRecord.com_m": _build_kind_declaration("derived", "standing.analyse"),
    "StanceRecord.weight_n": _build_kind_declaration("derived", "standing.analyse"),
    "StanceRecord.balance_margin_m": _build_kind_declaration("derived", "standing.load_cases"),
    "LoopTorque.lowest": _build_kind_declaration("derived", "checks._loop_worst"),
    "LoopTorque.lowest_pose_deg": _build_kind_declaration("derived", "checks._loop_worst"),
    "LoopTorque.at_file_pose": _build_kind_declaration("derived", "checks._loop_worst"),
    "LoopTorque.solved": _build_kind_declaration("derived", "checks._loop_worst"),
    "LoopTorque.total": _build_kind_declaration("derived", "checks._loop_worst"),
    "UnsolvedPose.angles_deg": _build_kind_declaration("derived", "checks._loop_worst"),
    "Quantity.value": _build_kind_declaration("declared", "schema.Contract"),
    "MaterialOption.density_kg_m3": _build_kind_declaration(
        "catalog", "catalog.materials", mark="catalog"
    ),
    "MaterialCompareRow.density_kg_m3": _build_kind_declaration(
        "catalog", "catalog.materials", mark="catalog"
    ),
    "MaterialCompareRow.link_mass_kg": _build_kind_declaration("derived", "material_compare.compare_materials"),
    "MaterialCompareRow.total_mass_kg": _build_kind_declaration("derived", "material_compare.compare_materials"),
    "MaterialCompareRow.worst_margin_nm": _build_kind_declaration("derived", "material_compare.compare_materials"),
    "MaterialCompareRow.delta_mass_kg": _build_kind_declaration("derived", "page._material_compare"),
    "MaterialCompareRow.delta_margin_nm": _build_kind_declaration("derived", "page._material_compare"),
    # --- the robot view: model frames composed up the parent chain; limits as declared
    "WiringWire.awg": _build_kind_declaration("declared", "schema.Wire"),
    "PowerStage.depth": _build_kind_declaration("derived", "page._power_stages"),
    "PowerStage.volts_in": _build_kind_declaration("declared", "schema.Rail"),
    "PowerStage.volts_out": _build_kind_declaration("declared", "schema.Rail"),
    "PowerStage.amps_out": _build_kind_declaration("derived", "page._power_stages"),
    "PowerStage.efficiency": _build_kind_declaration("declared", "schema.Rail"),
    "PowerStage.watts_out": _build_kind_declaration("derived", "checks.power_rollup"),
    "PowerStage.watts_in": _build_kind_declaration("derived", "checks.power_rollup"),
    "PowerStage.watts_lost": _build_kind_declaration("derived", "checks.power_rollup"),
    "PowerStage.capacity_w": _build_kind_declaration("declared", "schema.Rail"),
    "PowerStage.unknown_loads": _build_kind_declaration("derived", "checks.power_rollup"),
    "PowerColumn.light_w": _build_kind_declaration("derived", "power_budget.rail_columns"),
    "PowerColumn.typical_w": _build_kind_declaration("derived", "power_budget.rail_columns"),
    "PowerColumn.max_w": _build_kind_declaration("derived", "power_budget.rail_columns"),
    "PowerStress.value": _build_kind_declaration("derived", "stress.stress_list"),
    "PowerStress.rating": _build_kind_declaration("catalog", "stress.stress_list", mark="catalog"),
    "PowerStress.pct": _build_kind_declaration("derived", "stress.stress_list"),
    "PowerPack.voltage_v": _build_kind_declaration("declared", "schema.Battery"),
    "PowerPack.capacity_wh": _build_kind_declaration("declared", "schema.Battery"),
    "PowerPack.reserve_pct": _build_kind_declaration("declared", "schema.Battery"),
    "PowerPack.usable_wh": _build_kind_declaration("derived", "page._power_pack"),
    "PowerPack.plan_need_wh": _build_kind_declaration("derived", "battery.plan_energy_wh"),
    "ControlsFact.value": _build_kind_declaration("derived", "page._controls_joints"),
    "ControlsMotor.torque_nm": _build_kind_declaration("derived", "page._motor_curves"),
    "ControlsMotor.speed_rad_s": _build_kind_declaration("derived", "page._motor_curves"),
    "ControlsMotor.efficiency_pct": _build_kind_declaration("derived", "page._motor_curves"),
    "ControlsJoint.t_s": _build_kind_declaration("derived", "controls.joint_step"),
    "ControlsJoint.position": _build_kind_declaration("derived", "controls.joint_step"),
    "PowerLoad.watts": _build_kind_declaration("declared", "schema.Device"),
    "RobotJoint.position": _build_kind_declaration("derived", "gui._robot_model"),
    "RobotJoint.axis": _build_kind_declaration("derived", "gui._robot_model"),
    "RobotJoint.rpy": _build_kind_declaration("declared", "schema.Joint"),
    "RobotJoint.origin_mm": _build_kind_declaration("declared", "schema.Joint"),
    "ReferenceFaceDevice.mount_mm": _build_kind_declaration("declared", "schema.Physical"),
    "RobotJoint.lower": _build_kind_declaration("declared", "schema.Joint"),
    "RobotJoint.upper": _build_kind_declaration("declared", "schema.Joint"),
    "RobotJoint.effort": _build_kind_declaration("declared", "schema.Joint"),
    "JointHeadroom.needed_nm": _build_kind_declaration("derived", "page._headroom"),
    "JointHeadroom.available_nm": _build_kind_declaration("derived", "page._headroom"),
    "JointHeadroom.ratio": _build_kind_declaration("derived", "page._headroom"),
    "TipReadout.xyz": _build_kind_declaration("derived", "page._tip_readout"),
    "TipReadout.per_unit": _build_kind_declaration("derived", "page._tip_readout"),
    "SupportPolygon.z": _build_kind_declaration("derived", "page._support_polygon"),
    "SupportPolygon.points": _build_kind_declaration("derived", "page._support_polygon"),
    "RobotLink.position": _build_kind_declaration("derived", "gui._robot_model"),
    "RobotLink.com": _build_kind_declaration("derived", "page._robot_model"),
    "RobotLink.rotation": _build_kind_declaration("derived", "page._robot_model"),
    "LinkSolid.size": _build_kind_declaration("declared", "schema.Shape"),
    "LinkSolid.radius": _build_kind_declaration("declared", "schema.Shape"),
    "LinkSolid.length": _build_kind_declaration("declared", "schema.Shape"),
    "LinkSolid.position": _build_kind_declaration("derived", "gui._robot_model"),
    "LinkSolid.rotation": _build_kind_declaration("derived", "gui._robot_model"),
    "RobotParam.value": _build_kind_declaration("declared", "schema.Param"),
    # --- the page dict
    "PagePayload.accepted_scored": _build_kind_declaration("derived", "report.accepted_scored"),
    "PagePayload.scored":_build_kind_declaration("derived", "checks.run_record_checks"),
    "PagePayload.violations": _build_kind_declaration("derived", "report.verdict"),
    "PagePayload.warnings": _build_kind_declaration("derived", "report.verdict"),
    "PagePayload.unchecked": _build_kind_declaration("derived", "report.verdict"),
    "Card.count": _build_kind_declaration("derived", "gui._cards"),
    "BudgetRow.value": _build_kind_declaration("derived", "gui._budget_rows"),
    "GraphNode.value": _build_kind_declaration("derived", "report_html._graph"),
    "GraphNode.limit": _build_kind_declaration("declared", "schema.Contract"),
    "GraphNode.nominal_v": _build_kind_declaration("declared", "schema.Rail"),
    "RailSweepPoint.load": _build_kind_declaration("derived", "checks.rail_sweep"),
    "RailSweepPoint.volts": _build_kind_declaration("derived", "checks.rail_sweep"),
    "BudgetRow.limit": _build_kind_declaration("declared", "schema.Contract"),
    "Constraint.used": _build_kind_declaration("derived", "constraints.constraint_rows"),
    "Constraint.limit": _build_kind_declaration("declared", "constraints.constraint_rows"),
    "Constraint.margin_pct": _build_kind_declaration("derived", "constraints.constraint_rows"),
    # --- the 3D scene: measured off the model file, not off the contract
    "PackedVectors.scale": _build_kind_declaration("measured", "scene.load_scene"),
    "PackedVectors.offset": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePart.color": _build_kind_declaration("derived", "gui._scene_payload"),
    "ScenePart.translation": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePayload.bounds": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePayload.triangles": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePayload.vertices": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePayload.display_triangles": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePayload.triangles_original": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePayload.triangles_shown": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePart.triangles_original": _build_kind_declaration("measured", "scene.load_scene"),
    "ScenePart.triangles_shown": _build_kind_declaration("measured", "scene.load_scene"),
    # --- the declare form: every row is, by definition, a fact the
    # contract itself would hold - the own example row.
    "DeclareRow.value": _build_kind_declaration("declared", "schema.Contract"),
    # `Provenance.conditions` reaches the union for the first time through
    # `DeclareRow.provenance` - an env channel reading recorded at lock time,
    # not typed anywhere until now.
    "Provenance.conditions": _build_kind_declaration(
        "measured", "schema.Provenance (env channel at lock time)"
    ),
    "ForceFigure.value": _build_kind_declaration("derived", "forces.force_document"),
    "ForceFigure.reaction_n": _build_kind_declaration("derived", "forces.force_document"),
    "ForceFigure.moment_nm": _build_kind_declaration("derived", "forces.force_document"),
}

#: Named, empty. O33 (screen-reader words) has no decided wording and no default;
#: the slot is named so six downstream boxes do not each invent one.
EXTENSION_POINTS: tuple[str, ...] = ("accessibility_strings",)


# ---------------------------------------------------------------- envelope


class WhatIfFact(_Strict):
    quantity: str
    kind: Literal["finding", "passed_comparison"]
    severity: str | None
    source: str | None
    witness: str | None
    provenance_state: Literal["recorded", "missing_evidence"]


class RecordComparison(_VerdictDocument):
    artifact_type: Literal["lockwire-record-comparison"]
    facts: list[WhatIfFact]
    comparisons: list[ScoredRecord]


class WhatIfPayload(_Document):
    artifact_type: Literal["lockwire-what-if-report"]
    current: RecordComparison
    proposed: RecordComparison
    diff: str


class ForceFigure(_Strict):
    """One self-described number from ``forces.force_document``."""

    value: float | list[float] | None
    unit: str
    kind: str
    not_scored_because: str | None = None
    id: str | None = None
    quantity: str | None = None
    complete: bool | None = None
    limitation: str | None = None
    frame: str | None = None
    note: str | None = None
    reaction_n: float | None = None
    moment_nm: float | None = None
    span_axis: str | None = None
    mass_kind: str | None = None  # a mass row only: measured, calculated or estimated
    material: str | None = None  # a link mass row only: the declared material's name
    mass_note: str | None = None  # a derived link mass row only: the plain marker


class ForceMountShape(_Strict):
    """One mount shape read from ``Physical`` by the force document."""

    id: str
    kind: Literal["plate", "bracket", "tube", "custom-mesh"]
    dimensions: ForceFigure
    fastener_pattern: str | None
    mesh_path: str | None


class LoopTorque(_Strict):
    """A solved closed loop's side of one ``JointTorqueRow`` (checks._loop_worst)."""

    lowest: float  # lowest holding torque over the solved grid poses
    lowest_pose_deg: dict[str, float]
    at_file_pose: float | None  # at the model file's own angles; None when that pose is not solved
    solved: int
    total: int
    refined: Literal["yes", "no", "capped"]  # peak found by refining the coarse grid, not, or cut at the cap
    unsolved_poses: list[UnsolvedPose]


class JointTorqueRow(_Strict):
    """One scored joint's holding torque, passing or not (checks.check_gravity_reach)."""

    joint: str
    peak: float  # worst holding torque, in ``unit`` (N*m, or N for a prismatic joint)
    unit: str
    limit: float  # the joint effort limit it was compared with
    headroom: float  # limit - peak; negative means the joint cannot hold the pose
    pose_deg: dict[str, float]  # joint name -> degrees at the peak
    passed: bool
    loop: LoopTorque | None = None  # only for a joint of a solved closed loop


class StandingRow(_Strict):
    """One joint's torque in one standing load case (checks.check_standing_sweep)."""

    joint: str
    case: str  # all_feet, diag_fl_hr, diag_fr_hl or one_leg
    feet: list[str]  # the feet the case puts the weight on
    leg: str  # the foot of this joint's leg
    foot_force_n: float  # vertical force under that foot in this case
    at_file_nm: float | None  # at the model file's own pose; None when that pose is not solved
    peak_nm: float  # the largest over the leg's swept poses, and the file's own
    peak_pose_deg: dict[str, float]  # the leg's joints, degrees, at the peak
    limit_nm: float
    share: float  # peak / limit
    passed: bool


class StanceCase(_Strict):
    case: str
    label: str
    feet: list[str]
    forces: list[float] | None  # N under each foot, in ``feet`` order; None when it tips
    note: str


class StanceFoot(_Strict):
    name: str
    link: str
    shape: str
    position_m: list[float]  # the contact point at the file's pose, root frame
    height_range_m: list[float] | None  # lowest and highest over the sweep
    fore_aft_travel_m: float | None
    swept: str  # how the leg was swept


class StanceRecord(_Strict):
    """The robot's stance at the model file's pose: feet, centre of mass, forces per case."""

    feet: list[StanceFoot]
    com_m: list[float] | None
    weight_n: float | None
    cases: list[StanceCase]
    balance_margin_m: float | None  # centre of mass to the nearest support-polygon edge, all feet
    reason: str | None  # why there is no stance (no collision named foot, say)


class ForceDocument(_Strict):
    """The force lane carried by the check document."""

    gravity: ForceFigure
    mass_total: ForceFigure
    cg: ForceFigure
    inertia: ForceFigure | None = None  # optional so older payloads still read
    masses: list[ForceFigure]
    mounts: list[ForceFigure]
    mount_shapes: list[ForceMountShape]
    not_scored: list[ForceFigure]
    joint_torques: list[JointTorqueRow] = []  # optional so older payloads still read
    standing: list[StandingRow] = []
    stance: StanceRecord | None = None


class MissingInput(_Strict):
    """One absent input (``missing.missing_inputs``): what, what it covers, what it lets Lockwire check, how to add it."""

    key: str
    name: str
    covers: str  # the robot's own terms: "3 links: base, arm and tip", "the battery", "bus can0"
    unlocks: str  # what Lockwire can then check, no counts promised
    how: str  # a complete command, or the file edit, or a plain "no command adds it yet"
    lines: list[str]  # the units the check named, at most 12


class NotDeclared(_Strict):
    """What the robot declares none of, and the commands that start a battery and a rail."""

    names: list[str]
    start: list[str]  # [add battery, add rail], placeholders in angle brackets
    first: str | None  # a bare model file needs `lockwire start <file>` first


class MissingInputs(_Strict):
    items: list[MissingInput]  # fixed order of usefulness
    not_declared: NotDeclared | None = None


class CheckFinding(Finding):
    """A finding as the served ``check`` door sends it: the stored finding plus ``observed_shown``,
    its ``observed`` as printed (a datasheet figure with its unit), present only when that differs.
    ``exclude=True``: declared so the app accepts it, never written by a dump, so ``check --json``
    and the MCP tool keep exactly the stored keys."""

    observed_shown: str | None = Field(None, exclude=True)


class CheckPayload(_VerdictDocument):
    """``api.check`` / ``lockwire check --json``.

    ``scene`` is a sidecar-only addition (not a CLI field - scene discovery keeps
    ``lockwire check`` scene-free by design, ``cli.py:454``): present only on
    the ``/v1/run`` reply, and only when a scene sits beside the contract.
    ``None`` when there is no scene to offer; ``SceneUnchanged`` when the
    caller's ``scene.have`` already matches the current hash.

    ``headline`` is the plain-words sentence for the verdict --
    ``api.check``'s own field, not shared with ``PlanPayload``
    (its door does not fill it), computed once by ``report.verdict_headline``
    and reused, never re-derived by a consumer.

    ``graph`` rides beside ``scene`` for the same reason and on the same
    condition: the app's Design tab needs the lens bar's words
    (``GraphLens.label``/``.caption``) next to the scene it labels, and
    ``report_html._graph`` already computes exactly this dict for the page
    payload (``gui.py:1019``) - this is the same call, not a second one.
    ``None`` when there is no contract to derive it from (a refusal never
    reaches this far) or no scene sits beside the contract, matching
    ``scene``'s own condition so the two never disagree about whether a
    Design tab has anything to show.
    """

    artifact_type: Literal["lockwire-check-report"]
    findings: list[CheckFinding]
    scene: ScenePayload | SceneUnchanged | None = None
    #: Why there is no 3D scene when one was found beside the lockfile but refused (the sidecar sets it).
    scene_note: str | None = None
    headline: Annotated[str, Field(min_length=1, pattern=r"\S")]
    graph: Graph | None = None
    forces: ForceDocument
    revision: str | None = None
    #: What a bare file lacks; absent when nothing is missing. The app and site read this.
    missing_inputs: MissingInputs | None = None
    #: Plain lines `lockwire check` prints after the verdict (never a finding, never counted); absent when none.
    notes: list[str] = []


class DescribePayload(_Document):
    """``api.describe`` - filename -> Markdown. The member that carries prose,
    not the page dict: ``files`` is ``describe.describe_all``'s output."""

    artifact_type: Literal["lockwire-describe"]
    robot: str
    files: dict[str, str]


class EditPayload(_Document):
    """``api.declare`` - the write door's document. This is the member that
    carries a diff; ``written`` is False under ``--dry-run``.

    ``contract_sha`` is ``None`` with ``contract_sha_error`` set (same
    shape as the fix on ``api.add``) when the write landed but the
    post-write disk re-read that names its sha then faulted - ``written``
    still reports what the writer did, never the re-read's outcome."""

    artifact_type: Literal["lockwire-edit-result"]
    contract_sha: str | None
    revision: str | None = None
    contract_sha_error: str | None = None
    written: bool
    diff: str
    lines: list[str]


# --------------------------------------------------------------------------- cards


class JointHeadroom(_Strict):
    """Torque to spare at one joint, the engine's own numbers (``page._headroom``)."""

    needed_nm: float  # static gravity torque at the worst pose
    available_nm: float  # the weaker of the effort limit and the named servo's stall torque
    ratio: float  # available / needed; under 1 it cannot hold the pose


class TipReadout(_Strict):
    """Where the tool tip is at the zero pose and how this joint moves it (``page._tip_readout``)."""

    xyz: list[float]  # tip position in the robot frame, metres
    per_unit: list[float]  # tip velocity per radian (rotary) or per metre (prismatic), metres


class SupportPolygon(_Strict):
    """The tip-over check's support polygon at the zero pose, robot frame (``page._support_polygon``)."""

    z: float  # ground height of the contacts, metres
    points: list[list[float]]  # hull corners as [x, y] metres, counter-clockwise


class RobotJoint(_Strict):
    """A model joint with its frame in the single robot frame (parent chain composed)."""

    name: str
    type: Literal["fixed", "revolute", "continuous", "prismatic", "floating", "planar", "ball"]
    parent: str
    child: str
    parent_name: str  # copy.human_name of parent / child: what the app calls the two links
    child_name: str
    position: list[float]  # metres, robot frame
    axis: list[float]  # joint axis in the robot frame
    rpy: list[
        float
    ] = []  # the joint's own placement in its parent link, radians (URDF fixed-axis xyz)
    #: Where the joint sits in its parent link, mm: the number `move` on the child link sets.
    origin_mm: list[float] = []
    lower: float | None
    upper: float | None
    effort: float | None
    headroom: JointHeadroom | None = None
    tip: TipReadout | None = None


class LinkSolid(_Strict):
    """One box, cylinder or sphere on a link, sizes in metres with named dimensions
    already resolved, for the overlap check. Meshes are not listed."""

    kind: Literal["box", "cylinder", "sphere"]
    size: list[float] | None = None  # box x, y, z
    radius: float | None = None  # cylinder, sphere
    length: float | None = None  # cylinder, along the shape's own z
    position: list[float]  # shape origin, metres, robot frame
    rotation: list[float]  # shape frame as a row-major 3x3, robot frame


class CollisionPairRow(_Strict):
    """Two links the owner told Lockwire not to check against each other, and why."""

    link1: str
    link2: str
    reason: str


class RobotParam(_Strict):
    """A named design number (`schema.Param`) a link shape can be sized by."""

    name: str
    value: float
    unit: str | None = None  # "mm", "cm" or "m"; none means metres


class RobotLink(_Strict):
    name: str
    position: list[float]  # link origin, metres, robot frame
    #: the link frame's rotation to the robot frame, row-major 3x3 (the form LinkSolid.rotation uses);
    #: a point p in the link's own axes sits at position + rotation * p. Absent in older replies (read as identity).
    rotation: list[float] | None = None
    solids: list[LinkSolid] = []  # collision primitives, else visual ones
    #: the link's centre of mass (its inertial origin), metres, robot frame; none when the file gives none.
    #: Lets a link with no drawable shape (missing mesh files) show a bone past its joint.
    com: list[float] | None = None
    #: set when the link's mass was worked out from its shapes ("derived") or says why it
    #: could not be (the line `lockwire describe` prints); none when the mass is declared.
    mass_note: str | None = None


class MaterialOption(_Strict):
    """One cited catalog material the Mass and balance picker offers."""

    name: str
    density_kg_m3: float
    #: the catalog's whole source text, written into the lockfile as is when this material is picked
    source: str
    source_label: str  # who published the number, in plain words
    source_url: str | None = None
    #: the source's own caveat (a plastic's solid filament density versus its infill); none for metals
    caveat: str | None = None


class MaterialCompareRow(_Strict):
    """CADN-matpanel: one link in one catalog material (`material_compare.compare_materials`)."""

    material: str
    density_kg_m3: float
    link_mass_kg: float
    total_mass_kg: float
    worst_margin_nm: float | None = None
    worst_joint: str | None = None
    #: change from the current material's row (none when the current material is not in the catalog)
    delta_mass_kg: float | None = None
    delta_margin_nm: float | None = None
    current: bool
    printed: bool


class MaterialCompare(_Strict):
    """One link's Compare materials table; no rows (and a note) when its mass is declared."""

    link: str
    rows: list[MaterialCompareRow]
    note: str | None = None


class Card(_Strict):
    severity: Literal["violation", "warning", "not_scored"]
    tag: str
    title: str
    body: str
    fix: str
    raw: str
    hits: list[str]
    faults: list[str]
    affected: list[str]
    targets: list[Target]
    whole: bool = False
    count: int
    count_figure: Figure
    observed: Figure | None
    expected: Figure | None
    alternatives: list[Alternative]
    figure_note: str | None
    shape: str
    #: 1-3 word name of the check (gui.finding_label), for grouped rows.
    label: str
    #: Row title for N repeats of this card, "{n}" standing for the count ("{n} drives unmapped").
    group_title: str
    #: The alternatives as short rows (the full ones stay in ``alternatives``).
    instead: list[Instead]
    also_in_run: bool
    consumer: list[str] | None = None
    #: The first finding's quantity path, so a number or fix can open its Declare row.
    quantity: str | None = None
    #: The first finding's owner, so an owner pill can select that owner's card.
    owner: str | None = None
    #: The physical thing this card shares with others (a rail): the app shows them as one row.
    cluster_root: str | None = None
    #: the `robot_graph` node ids this card is about (the relevance `involved` list); empty when nothing is known.
    involves: list[str] = []
    #: The first finding's own next step as the command line prints it (``lockwire start <urdf>``
    #: for a model file not re-checked): a row whose step is not a declare offers this, not Declare it.
    next_command: str | None = None


class AddsUpRow(_Strict):
    name: str
    text: str
    margin: str
    raw: str
    # The standing mark when this pass is a budget cleared by
    # raising its limit - the only card a raised-then-passing budget reaches.
    mark: str | None


class SetupGap(_Strict):
    title: str
    why: str
    snippet: str


class BudgetRow(_Strict):
    id: str
    kind: str
    value: float | None
    limit: float
    unit: str
    direction: str
    state: str
    note: str | None
    # Landed since this model's first version: a limit carries the same
    # provenance trio the findings do, read off `budget.provenance`.
    source: str | None
    witness: str | None
    locked_at: str | None
    # The standing mark when this limit was raised to clear a
    # violation. Rendered, never scored - no verdict or exit code moves.
    limit_raised: str | None


class Constraint(_Strict):
    """one constraint instance the engine evaluates, for badges and margin bars
    (``constraints.constraint_rows``). ``domain`` maps the graph lenses: mechanical ->
    mechanical, power -> electrical, data -> data, health -> health, plus thermal (no lens).
    ``used``/``limit`` are null when the engine has no number (status "unset"); each carries
    its number-kind in ``used_kind``/``limit_kind`` (per row; NUMBER_KINDS is per field)."""

    id: str
    label: str
    domain: Literal["mechanical", "electrical", "data", "thermal", "health"]
    used: float | None
    limit: float | None
    unit: str
    margin_pct: float | None
    status: Literal["ok", "warn", "bad", "unset"]
    used_kind: NumberKind | None
    limit_kind: NumberKind | None
    #: Scene part ids (contract ids that have geometry) / every contract id involved.
    parts: list[str]
    components: list[str]


# --------------------------------------------------------------------------- graph


class RailSweepPoint(_Strict):
    """One point of `checks.rail_sweep`: the volts at the servos at a share of stall load."""

    #: 0 (no load) to 1 (every servo stalled), a fraction.
    load: float
    volts: float


class GraphNode(_Strict):
    id: str
    label: str
    sub: str
    kind: Literal["link", "device", "rail", "source", "host", "bus"]
    #: The number ``sub`` words, in base units: W (power: device draw, rail load),
    #: bit/s (bus), kg (mechanical). None when undeclared or not summable.
    value: float | None = None
    #: A rail's capacity in W; ``value > limit`` is an overloaded rail.
    limit: float | None = None
    #: A rail's declared volts, and `checks.rail_sweep` for it; None when the
    #: rail has no servo with catalog stall data. The app colours by it and never computes sag.
    nominal_v: float | None = None
    sweep: list[RailSweepPoint] | None = None


class GraphEdge(_Strict):
    from_: str = Field(alias="from")
    to: str
    label: str

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


#: The full lens namespace - every place a lens is drawn, colored or
#: joined against a scene part uses this set. the words that go with
#: each member (``GraphLens.label``/``.caption``) are the payload's, never
#: composed in the app/GUI JS.
LensId = Literal["off", "mechanical", "power", "data", "health"]


class GraphLens(_Strict):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    #: Button text ("Power") - payload-owned so the face never derives it
    #: from the key.
    label: str
    #: The one-line hint under the lens bar ("What feeds what, and how many
    #: watts down each wire").
    caption: str


class Graph(_Strict):
    off: GraphLens
    mechanical: GraphLens
    power: GraphLens
    data: GraphLens
    health: GraphLens


# --------------------------------------------------------------------------- scene
# scene.py/scene_view.py pack positions/normals/indices as base64 dicts - modelled
# as they are, not decoded.


class PackedVectors(_Strict):
    type: Literal["i16"]
    data: str
    scale: float | None = None
    offset: list[float] | None = None


class PackedIndices(_Strict):
    type: Literal["u16", "u32"]
    data: str


class SceneGroup(_Strict):
    """the component drop-down a part is listed under (id, 1-3 word label, kind)."""

    id: str
    label: str
    kind: Literal["device", "rail", "bus", "link", "other"]


class ScenePart(_Strict):
    id: str | None
    node: str
    #: Plain name for the row (copy.human_name of node); node stays the tooltip.
    name: str
    state: Literal["fault", "warn", "affected", "ok", "unchecked", "plain"]
    positions: PackedVectors
    normals: PackedVectors | None
    indices: PackedIndices
    color: list[float]
    translation: list[float]
    #: Every lens this part belongs to - computed from the
    #: contract join (`scene_view.part_lenses`), never guessed by the face.
    #: `off` and `health` are whole-scene overlays so every part carries
    #: them; `mechanical`/`power`/`data` are earned by the part's contract
    #: role, same join `report_html._graph` uses for the wiring diagram.
    lenses: list[LensId]
    group: SceneGroup
    #: A device part's declared physical.mount_frame; a drop on it places the dragged part there.
    mount_frame: str | None = None
    #: Triangles in the model file vs drawn after display simplification.
    triangles_original: int = 0
    triangles_shown: int = 0


class SceneLabel(_Strict):
    """The pinned label the 3D scene draws on a faulty part.

    ``figure: str`` until 2026-09-08 - ``"35.20 W vs <= 15.60 W"``, the very
    string that showed a formatted number defeats ``NUMBER_KINDS``. Now the two
    numbers are typed and the callout in ``scene_js`` formats them.
    Numeric findings carry typed magnitudes. Structural findings can carry
    text operands without numeric quantities, so either figure remains
    ``| None``; the renderer omits an absent figure instead of inventing one.
    """

    part: str
    severity: str
    title: str
    observed: Figure | None
    #: How ``expected`` bounds ``observed`` - ``"<="``, ``">="``, or ``""``.
    #: A comparator is a symbol, not a number, so it stays a string.
    comparator: str
    expected: Figure | None


class ScenePayload(_Strict):
    asset_path: str | None = None
    asset_sha256: str | None = None
    expected_asset_sha256: str | None = None
    source: str
    #: sha256 of the source geometry (``scene_view.scene_hash``) - same scene,
    #: same hash, regardless of display decimation. What a caller's next
    #: ``scene.have`` is compared against.
    hash: str
    parts: list[ScenePart]
    labels: list[SceneLabel]
    scene_only: list[str]
    contract_only: list[str]
    bounds: list[list[float]]
    triangles: int
    vertices: int
    display_triangles: int
    #: Whole-model counts, original vs drawn; ``simplified`` is the one flag the view's notice reads.
    triangles_original: int = 0
    triangles_shown: int = 0
    simplified: bool = False
    honesty: str


class SceneUnchanged(_Strict):
    """The sidecar's reply when a caller's ``scene.have`` already matches -
    ships no geometry. ``unchanged`` is always ``True``; the shape
    exists so ``{"unchanged": true}`` is a typed member, not a bare dict."""

    unchanged: Literal[True]
    asset_path: str | None = None
    asset_sha256: str | None = None
    expected_asset_sha256: str | None = None


# --------------------------------------------------------------------------- faces


class DesignFacePart(_Strict):
    id: str
    rail: str
    #: ``"0.40 W"`` until 2026-09-08; a declared draw is a number on screen, so
    #: it is typed. ``None`` when the device declares no power at all - the
    #: renderer draws the em dash it used to be handed.
    draw: Figure | None


class DesignFace(_Strict):
    title: str
    parts: list[DesignFacePart]
    cli: str


class DeclareFace(_Strict):
    title: str
    lines: list[str]


class PlanFace(_Strict):
    title: str
    cli: str
    # `gui._plan_face` emits `{"path", "status"}` per outcome, which is
    # `plan.AssertionOutcome` field for field - the same model the plan
    # document uses, not a second copy of it.
    outcomes: list[AssertionOutcome] | None


class ReferenceFaceDevice(_Strict):
    id: str
    name: str  # copy.human_name of the id; the id stays the jump target
    text: str
    #: The device's declared physical.mount_xyz in mm (what `move` sets), none when it has none.
    mount_mm: list[float] | None = None


class ReferenceDrawer(_Strict):
    """One of the Reference face's four drawers - a thing the
    CLI already produces (``describe``/``report``/``baseline``/``scan``),
    named with its content, its provenance and the exact CLI line that
    reproduces it in a terminal. Nothing here is computed twice: ``content``
    is always a producer's own output (``describe_all`` for the describe
    drawer; a fixed description for the other three, which need inputs the
    page does not have - a recording, this machine)."""

    title: str
    content: str
    provenance: str
    cli_line: str


class ReferenceFace(_Strict):
    title: str
    devices: list[ReferenceFaceDevice]
    drawers: list[ReferenceDrawer]
    #: The rail roll-up rendered as a power tree (source ->
    #: converter -> rail -> loads), plain pre-formatted text - not a number-kind
    #: number, the same treatment `ReferenceDrawer.cli_line` above gets.
    #: `None` when the contract has no rails to draw (`describe.render_power_tree`
    #: returns `[]`).
    power_tree: str | None


class Faces(_Strict):
    design: DesignFace
    declare: DeclareFace
    plan: PlanFace
    reference: ReferenceFace


# --------------------------------------------------------------------- declare form


class DeclareRow(_Strict):
    """One quantity ``lockwire declare`` could write, present or not.

    Walked from ``schema.Contract``'s own models (nothing here re-derives
    a value or invents a path) - ``path`` is the exact ``/``-separated string
    ``declare``'s own ``path`` argument takes. ``kind`` is always ``"declared"``:
    every one of these is, by definition, a fact the contract itself would
    hold (the own example row is ``Quantity.value`` -> ``declared``). Scoped
    to ``schema.Quantity``-typed fields only - a bare unitless number
    (``efficiency``, ``gear_ratio``) is not a "quantity" in the sense and is
    out of this change's charter.

    ``value``/``unit`` are ``None`` when the fact has never been declared;
    ``provenance`` is the nearest ancestor block's own ``provenance`` (schema's
    per-block provenance, same rule ``edit.provenance_owner_path`` already
    encodes), ``None`` when nothing has stamped one yet.
    """

    path: str
    label: str
    #: The part/device the quantity belongs to ("Base") and what it is ("mass"):
    #: the short pair the Declare list shows, so the app never trims `label`.
    group: str
    short: str
    unit: str | None
    kind: NumberKind
    value: float | list[float] | None
    provenance: Provenance | None
    #: The drawn part to light when the row's own link has no geometry (inertial-only).
    part: str | None = None


class DeclareWitnessBox(_Strict):
    """The declare form's witness field, pre-filled exactly as a submit with no
    ``--witness`` would resolve it (``edit.resolve_witness``) - a config
    default arrives already marked ``"(default)"``; no default is `""`, which
    still refuses on submit exactly like the CLI (O8's refusal side)."""

    prefill: str


class AddPartNumber(_Strict):
    """One sourced catalog number, pre-filled in the Add part form with its badge."""

    key: str
    value: float
    unit: str
    kind: Literal["datasheet", "source_file", "assumed"]
    source: str


class AddPartOption(_Strict):
    """A catalog part the Add part form can pick, and the contract rails its voltage fits."""

    id: str
    name: str
    numbers: list[AddPartNumber]
    #: ids of the contract's rails inside the part's input voltage range; empty = none, never a guess.
    fits: list[str]
    #: ids of the part's catalog mounting frames; empty = none on record, never a guess.
    frames: list[str] = []


class StockOption(_Strict):
    """One stock shape the Structure tab can size by typing its dimensions (typed in mm, the engine takes metres)."""

    id: str
    name: str
    #: dimension names in the order the engine takes them (e.g. length, width, thickness).
    dimensions: list[str]
    #: derived = mass comes from the picked material; maker = the maker's mass per metre (T-slot, no material).
    mass_from: Literal["material", "mass_per_length"]
    #: drawn as its outer box only (hollow shapes and T-slot profiles).
    outline_only: bool


class KitOption(_Strict):
    """One kit structure part (channel, plate, standoff) the Structure tab can attach."""

    id: str
    name: str
    #: the catalog gives it a body (outline) to draw.
    outline_only: bool


class AddPartPayload(_Strict):
    rails: list[str]
    parts: list[AddPartOption]
    stock: list[StockOption] = []
    kit: list[KitOption] = []


class DeclareFormPayload(_Strict):
    """``gui.build_declare_form`` - every declarable quantity plus the witness
    box. Unenveloped like the page (seam 1): this form's face render is
    the app's own, not this door's, so there is no ``artifact_type`` to
    discriminate on yet."""

    rows: list[DeclareRow]
    witness: DeclareWitnessBox
    revision: str | None = None
    add_part: AddPartPayload = Field(default_factory=lambda: AddPartPayload(rails=[], parts=[]))


# --------------------------------------------------------------------- the page


class MeshGap(_Strict):
    """Mesh files `start` could not find inside the robot's package folder."""

    missing: int
    total: int
    example: str


class StartPayload(_Strict):
    path: str
    revision: str
    written: bool
    note: str | None = None
    mesh_gap: MeshGap | None = None


class Starter(_Strict):
    """A bundled "New robot" starter: its folder name, the archetype title, and the real robot it is based on."""

    name: str
    title: str
    based_on: str


class StartersPayload(_Strict):
    starters: list[Starter]


SwapStatus = Literal["fit", "tight", "too weak"]


class SwapCandidate(_Strict):
    """One catalog servo ranked for a joint; ``ratio`` is stall/load, capped at 100."""

    id: str
    name: str
    label: Literal["cited", "unverified"]
    status: SwapStatus
    stall_nm: float
    ratio: float
    mass_g: float
    flags: list[str]


class SwapKnockOn(_Strict):
    """One joint above the swapped one: load before -> after; no status when its servo
    has no stall torque, no loads when the gravity walk did not score it."""

    joint: str
    before_nm: float | None
    after_nm: float | None
    status: SwapStatus | None
    was: SwapStatus | None
    ratio: float | None
    dropped: bool


class SwapPreviewPayload(_Strict):
    """The sidecar's ``swap-preview``: ``swap.preview`` for one joint, the knock-on for ``chosen``.
    ``load_basis`` is None for the in-air gravity load, else it names the standing load used."""

    joint: str
    current: str | None
    load_nm: float
    load_basis: str | None
    chosen: str | None
    delta_g: float
    candidates: list[SwapCandidate]
    knock_on: list[SwapKnockOn]
    notes: list[str]


class AcceptedRow(_Strict):
    """A finding the lockfile accepted on record: the Check panel's muted Accepted rows."""

    title: str
    observed: str
    reason: str
    #: Who signed the acceptance (its provenance witness).
    witness: str
    date: str


class PowerLoad(_Strict):
    id: str
    #: Nominal draw in W; ``None`` when the part declares no draw.
    watts: float | None


class PowerStage(_Strict):
    """One rail seen as a stage of the power chain (``checks.power_rollup`` values).
    Volts are V, amps A, watts W; ``efficiency`` is a 0..1 fraction."""

    rail: str
    label: str
    depth: int
    fed_by: str | None
    volts_in: float | None
    volts_out: float | None
    amps_out: float | None
    efficiency: float
    watts_out: float
    watts_in: float
    watts_lost: float
    capacity_w: float
    unknown_loads: int
    loads: list[PowerLoad]


class PowerColumn(_Strict):
    """One rail's load in W at three operating points (``power_budget.rail_columns``)."""

    rail: str
    label: str
    light_w: float
    typical_w: float
    max_w: float
    #: True when Typical is the plan's duty-weighted draw rather than the declared one.
    typical_from_plan: bool


class PowerStress(_Strict):
    """One part against one rating (``stress.stress_list``). ``pct`` is percent of the rating;
    ``over_advice`` is set above the unsourced 80 percent convention (advice, not a verdict)."""

    part: str
    quantity: str
    value: float
    rating: float
    unit: str
    pct: float
    source: str
    over_advice: bool


class PowerPack(_Strict):
    """The declared battery pack and the energy left after its reserve (Wh)."""

    voltage_v: float | None
    capacity_wh: float
    reserve_pct: float | None
    usable_wh: float
    #: Wh the timed plan draws; ``None`` with no plan or any missing input.
    plan_need_wh: float | None


class WiringPin(_Strict):
    key: str  # "device|connector|pin": one pin of the whole robot
    label: str


class CardPin(_Strict):
    """One declared pin as the lockfile states it, for a device's pin card."""

    number: str  # the connector's own number or label ("8", "A3"): the physical pin
    name: str | None = None
    functions: list[str] = []  # alternate functions
    aliases: list[str] = []  # other names, e.g. "BCM14"
    capabilities: list[str] = []
    os_device: str | None = None  # e.g. "/dev/ttyAMA0"


class WiringConnector(_Strict):
    name: str
    pins: list[WiringPin]
    card: list[CardPin] = []  # every declared pin in declared order, wired or not
    type: str | None = None


class WiringDevice(_Strict):
    id: str
    name: str
    connectors: list[WiringConnector]


class WiringWire(_Strict):
    """One pin-to-pin wire. ``rail`` is set only for a power wire; a signal wire has none."""

    id: str
    name: str
    from_pin: str
    to_pin: str
    rail: str | None
    rail_label: str | None
    net: str | None
    awg: int | None = None  # the declared gauge, so the Pro what-if starts where the robot is


class WiringPinFact(_Strict):
    """One pin's electrical facts as the pin rules read them, so the panel can flag a short before saving."""

    key: str
    level_v: float | None = None  # the voltage the pin sits at or drives
    limit_v: float | None = (
        None  # the most a receiver on this pin takes (card number, else level plus slack)
    )
    drives: bool = False
    receives: bool = False


class WiringFinding(_Strict):
    """One finding from the engine's pin rules (voltage, output clash, current, special pins)."""

    wire: str
    wire_name: str
    problem: str
    limit: str


class ControlsFact(_Strict):
    """One labelled number on a Controls card, in the unit it names (a Figure-like readout)."""

    label: str
    value: float
    unit: str


class ControlsMotor(_Strict):
    """One motor card plus its modelled curves; the lists run in step, torque in N*m on x."""

    id: str
    label: str
    facts: list[ControlsFact]
    torque_nm: list[float]
    speed_rad_s: list[float]
    efficiency_pct: list[float]
    #: Findings on the card, each already worded; unsourced advice says so.
    advice: list[str]


class ControlsJoint(_Strict):
    """One joint's closed-loop step (position as a fraction of the step, against time in s)."""

    joint: str
    label: str
    facts: list[ControlsFact]
    t_s: list[float]
    position: list[float]
    advice: list[str]


class RequirementRow(_Strict):
    id: str
    text: str
    check: str
    #: proven | unproven | failing (Pro only; empty in the free app)
    status: Literal["proven", "unproven", "failing"]
    why: str


class RobotGraphNode(_Strict):
    #: "<kind>:<name>" (the battery is just "battery"); link and joint names are the scene part ids.
    id: str
    kind: Literal["link", "joint", "device", "connector", "host", "bus", "rail", "battery", "wire", "code"]
    label: str


class RobotGraphEdge(_Strict):
    from_: str = Field(alias="from")
    to: str
    kind: Literal["structure", "drives", "mounts", "power", "signal", "depends"]

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RobotGraph(_Strict):
    """What is connected to what (`robot_graph`), drawn by the graph view."""

    nodes: list[RobotGraphNode]
    edges: list[RobotGraphEdge]


class PagePayload(_Strict):
    """``gui.build_payload``'s dict, field for field - the union's largest
    member, and the only one with no envelope (seam 1 in the module docstring).
    """

    robot: str
    revision: str | None = None
    contract_id: str
    #: `gui._headline`'s CSS state key, not a word on screen. The word STOP is
    #: reserved for a future change; nothing here spells it.
    state: Literal["stop", "warn", "neutral", "go"]
    headline: str
    qualifier: str
    scored: int | None
    violations: int
    warnings: int
    unchecked: int
    adds_up: list[AddsUpRow]
    cards: list[Card]
    accepted: list[AcceptedRow] = []
    #: How many of ``accepted`` the command line counts as "accepted" (the rest: "other accepted"); ``None`` when it prints no split.
    accepted_scored: int | None = None
    #: The plain lines `lockwire check` prints after its verdict (never a finding, never counted).
    notes: list[str] = []
    #: Files the model includes (xacro, MJCF, SDF), absolute and resolved, which the app watches beside
    #: the model. Absent when the model includes none.
    included_files: list[str] = []
    #: The model file no longer matches its lock (`checks.is_lock_drift`): only re-locking clears it.
    model_changed: bool = False
    joints: list[RobotJoint]
    #: Joints that close a loop (a five-bar's pin): their child is already placed by a joint in
    #: ``joints``. The 3D view draws them; nothing else reads them. Absent on an open chain.
    closing_joints: list[RobotJoint] = []
    links: list[RobotLink]
    #: pairs declared as not to be checked for overlap (`collision_pairs`).
    collision_pairs: list[CollisionPairRow] = []
    #: the named dimensions link shapes use; resolved by the app on every payload.
    params: list[RobotParam] = []
    #: The Design panel's mass, centre of mass and inertia (the same document Check carries).
    forces: ForceDocument | None = None
    #: the cited material densities (`lockwire.catalog.materials()`) the mass picker offers.
    materials: list[MaterialOption] = []
    #: CADN-matpanel: per link, its mass and torque margin in each catalog material.
    material_compare: list[MaterialCompare] = []
    #: Set only when the engine has a support polygon (three or more ground contacts).
    support_polygon: SupportPolygon | None = None
    graph: Graph
    #: The connections graph (the `graph` name above is the lens graph): empty until it is wired.
    robot_graph: RobotGraph | None = None
    budgets: list[BudgetRow]
    power_stages: list[PowerStage] = []
    power_columns: list[PowerColumn] = []
    power_stress: list[PowerStress] = []
    power_pack: PowerPack | None = None
    #: The Wiring panel: devices with their connectors and the pin-to-pin wires. Empty when no device has a connector with pins.
    wiring_devices: list[WiringDevice] = []
    wiring_wires: list[WiringWire] = []
    wiring_pins: list[WiringPinFact] = []
    wiring_findings: list[WiringFinding] = []
    controls_motors: list[ControlsMotor] = []
    controls_joints: list[ControlsJoint] = []
    constraints: list[Constraint]
    setup: list[SetupGap]
    #: Pro: each plan requirement and the check that proves it. Always empty in the free app.
    requirements: list[RequirementRow] = []
    scene: ScenePayload | None
    modes: list[str]
    mode_labels: dict[str, str]
    command_modes: dict[str, str]
    faces: Faces
    cli_line: str | None
    #: `report_html.document_identity` - contract path, commit/hash,
    #: lockwire version, generated timestamp, the same footer `report` renders.
    document_identity: str


# ---------------------------------------------------------------------- diff
# `api.diff` (merged after this file's first version) returns
# `factdiff.FactDiff.as_json()` - a document with no `report_json.envelope`, so
# like the page it is keyed by name rather than discriminated. Seam 8 below.


class FieldChangeRow(_Strict):
    path: str
    #: A declared value of whatever type the contract field holds - a float, a
    #: string, a list. `None` when the field was not declared on that side.
    old: Any
    new: Any
    witness: str | None
    source: str | None
    limit_raised: bool


class EntityChangeRow(_Strict):
    kind: str
    id: str


class FindingRefRow(_Strict):
    severity: str
    quantity: str


class DiffPayload(_Strict):
    """`api.diff` / `lockwire diff --json` - what changed in the facts."""

    changed: bool
    changes: list[FieldChangeRow]
    added: list[EntityChangeRow]
    removed: list[EntityChangeRow]
    findings_new: list[FindingRefRow]
    findings_gone: list[FindingRefRow]


class LogEntry(_Strict):
    """One git-backed contract-history row from ``api.log``."""

    sha: str
    author: str
    date: str
    message: str
    verdict: VerdictWord
    fact_diff: DiffPayload | None


class LogPayload(RootModel[list[LogEntry]]):
    """``api.log`` / ``lockwire log --json`` history, newest first."""


class BlameRow(_Strict):
    """One unchanged declared fact row from the public blame producer."""

    path: str
    value: dict[str, Any]
    source: str
    witness: str
    locked_at: str
    compared_from: str | None = None
    last_changing_commit: str | None = None


class BlamePayload(RootModel[list[BlameRow]]):
    """``lockwire blame --json`` rows; api.blame retains its tuple ABI."""


# ------------------------------------------------------------------ the union

#: ``artifact_type`` -> the member that describes that document. The six
#: enveloped members; the page dict is keyed separately because it has none.
MEMBERS: dict[str, type[_Document]] = {
    "lockwire-what-if-report": WhatIfPayload,
    CHECK_ARTIFACT_TYPE: CheckPayload,
    PLAN_ARTIFACT_TYPE: PlanPayload,
    DESCRIBE_ARTIFACT_TYPE: DescribePayload,
    EDIT_ARTIFACT_TYPE: EditPayload,
}

#: Every member, enveloped and un-enveloped, in one tuple - what the sweep and
#: the export walk.
ALL_MEMBERS: tuple[type[BaseModel], ...] = (
    *MEMBERS.values(),
    PagePayload,
    DiffPayload,
    LogPayload,
    BlamePayload,
    DeclareFormPayload,
    StartPayload,
    StartersPayload,
    SwapPreviewPayload,
)


# --------------------------------------------------------------------- export


def openapi_document(
    all_members: tuple[type[BaseModel], ...],
    members: dict[str, type[_Document]],
    number_kinds: dict[str, dict[str, str]],
) -> dict[str, Any]:
    schemas: dict[str, Any] = {}
    for model in all_members:
        schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        schemas.update(schema.pop("$defs", {}))
        schemas[model.__name__] = schema
    return {
        "openapi": "3.1.0",
        "info": {"title": "lockwire", "version": __version__},
        "paths": {},
        "components": {"schemas": schemas},
        "x-lockwire-members": {kind: model.__name__ for kind, model in members.items()},
        "x-lockwire-number-kinds": number_kinds,
        "x-lockwire-extension-points": list(EXTENSION_POINTS),
    }


def _write_document(path: Path | str, document: dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")


def export_openapi(path: Path | str) -> None:
    """Write the whole union as one OpenAPI-shaped schema document.

    Not a served OpenAPI document - there are no paths here; it is the schema
    map ``openapi-typescript`` reads (``packaging/generate-types.md``) to emit
    ``app/src/shared/api.gen.ts``. Every member is named, so a member
    added without a discriminator entry cannot silently generate a missing TS
    type, and ``x-lockwire-number-kinds`` ships the table so the app renders
    a catalog or projected figure's mark rather than re-deriving it.

    Members a plugin registers (``plugins.PAYLOAD_*``) go to a sibling
    ``pro/<name>``; the free document never carries them.
    """
    _write_document(path, openapi_document(ALL_MEMBERS, MEMBERS, NUMBER_KINDS))
    plugins.ensure()
    if plugins.PAYLOAD_MEMBERS or plugins.PAYLOAD_EXTRA:
        out = Path(path).parent / "pro" / Path(path).name
        out.parent.mkdir(exist_ok=True)
        _write_document(
            out,
            openapi_document(
                (*plugins.PAYLOAD_MEMBERS.values(), *plugins.PAYLOAD_EXTRA),
                plugins.PAYLOAD_MEMBERS,
                plugins.PAYLOAD_NUMBER_KINDS,
            ),
        )
