"""lockwire's sidecar: the same core served over local HTTP.

**Private to the app, verbatim:** *"Token-bound, localhost
only, undocumented, may change with every release. The Python library and MCP are
the public doors. Can be opened later without breaking anyone."* Nothing
here carries a compatibility promise; a caller outside the app uses
``lockwire.api``, the CLI's ``--json``, or MCP.

Two addresses, always: ``GET /v1/hello`` (are you alive, what can you do) and
``POST /v1/run`` (everything else - one discriminated-union body naming the
command). The free commands are ``start``, ``check``, ``page``, ``declare-form``,
``declare``, ``add``, ``review``, ``commit``, ``undo``, ``place``, ``move``,
``rotate``, ``reparent``, ``mount-shape``, ``describe``, ``what-if``, ``plan``,
``diff``, ``log``, ``report``, ``swap-preview`` and ``swap-apply``. A plugin adds its own through
``plugins.SERVE_COMMANDS``; this module names none of them, and a command it does
not know is a 422, refused by the discriminated union before any lockwire code runs.
Robot mode serves an allowlist of read commands; every other command is refused by name.

**The sidecar computes nothing of its own.** Each handler calls the
matching ``lockwire.api`` function and wraps the document it returns. ``report``
and ``page``'s scene lookup is ``api.load_scene``; ``page`` has no CLI
command (``api.page`` is not in ``FUNCTIONS`` - see its docstring), so it is not
one of the CLI-named twins either; it wraps ``api.page``, which wraps
``page.build_payload``, unchanged.

The reply is always ``{version, cli_line, exit_code, verdict, payload,
refusal}``: a refusal (bad path, parse error, the CLI's own refusal) comes back
as HTTP 200 with ``exit_code``/``refusal`` set, never a traceback.

``fastapi`` and ``uvicorn`` (the ``serve`` extra) are imported when the app is built, so
this module's request models import without them.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import errno
import hmac
import json
import logging
import logging.handlers
import os
import secrets
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Callable, Literal, Union

from pydantic import BaseModel, ConfigDict, Field
from ruamel.yaml import YAMLError

from lockwire import __version__, api, plugins, vcs
from lockwire import fixes as _fixes
from lockwire.checks import CheckCrashed, ModelFileRefusal, refuse_unreadable_model
from lockwire.cli_line import cli_line as _build_cli_line
from lockwire.confine import confine, without_values
from lockwire.edit import Change, contract_revision
from lockwire.plan import load_plan, validate_plan
from lockwire.report_html import render_html, write_html_report
from lockwire.report_html import _graph as _graph_view
from lockwire.scene import SceneRefusal
from lockwire.scene_urdf import load_scene_any
from lockwire.scene_view import scene_hash as _scene_hash
from lockwire.scene_view import scene_payload as _scene_payload
from lockwire.schema import ArtifactRef, load_contract

if TYPE_CHECKING:
    import uvicorn
    from fastapi import FastAPI

# ---------------------------------------------------------------------------
# The reply shape (the plan's reply contract): always this, whichever command ran.


class RunReply(BaseModel):
    version: str
    cli_line: str
    exit_code: int
    verdict: str | None = None
    payload: Any = None
    refusal: str | None = None


class CommandInfo(BaseModel):
    name: str
    args_schema: dict[str, Any]


class HelloReply(BaseModel):
    version: str
    commands: list[CommandInfo]


def _ok(cli_line: str, *, exit_code: int, verdict: str | None, payload: Any) -> RunReply:
    return RunReply(
        version=__version__,
        cli_line=cli_line,
        exit_code=exit_code,
        verdict=verdict,
        payload=payload,
        refusal=None,
    )


def _refusal(cli_line: str, exit_code: int, message: str) -> RunReply:
    return RunReply(
        version=__version__,
        cli_line=cli_line,
        exit_code=exit_code,
        verdict=None,
        payload=None,
        refusal=without_values(message),  # the reply reaches a model
    )


def _document_reply(cli_line: str, document: dict[str, Any]) -> RunReply:
    """Wrap a ``lockwire.api`` document. The verdict and the exit code are the
    library's, read out of the document - the sidecar never decides either."""
    return _ok(
        cli_line,
        exit_code=document["exit_code"],
        verdict=document["verdict"],
        payload=document,
    )


def _named(error: Exception | str, *files: str, reading: bool = False) -> str:
    """A refusal in the command line's plain words, each file by its name only: the app and a
    recording must never show this computer's folders."""
    if isinstance(error, OSError) and error.filename is not None:
        from lockwire.cli import plain_os_error  # noqa: PLC0415 - the CLI's one wording

        name = Path(str(error.filename)).name
        error = plain_os_error(type(error)(error.errno, error.strerror, name), reading=reading)
    text = str(error)
    for file in files:
        folders = {Path(file).absolute().parent}
        try:
            folders.add(Path(file).resolve().parent)  # /tmp and /private/tmp on a Mac
        except (OSError, ValueError):  # a name no file can have: the folder as given is enough
            pass
        for folder in folders:
            text = text.replace(f"{folder}{os.sep}", "")
    return text


def _no_contract(path: Path) -> str | None:
    """The CLI's own words for a missing contract, so a refusal reads the same
    through every door. ``None`` when the file is there and the failure is real."""
    return None if path.exists() else f"no lockfile at {path}"


# ---------------------------------------------------------------------------
# The command union. Each member's ``args`` fields mirror the matching typer
# command's arguments/options (names, defaults) from cli.py; a flag that only
# matters for a terminal session (``--open/--no-open``) is left off - the
# sidecar is headless and never opens a browser.


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CheckArgs(_StrictArgs):
    contract: str = "lockwire.yaml"


class FindingsExportArgs(_StrictArgs):
    contract: str = "lockwire.yaml"
    format: Literal["csv", "tsv"] = "csv"


class ExportArgs(_StrictArgs):
    contract: str = "lockwire.yaml"
    format: str
    out: str | None = None
    units: Literal["m", "mm"] | None = None
    segments: int | None = None
    force: bool = False


class SceneRequest(_StrictArgs):
    """The caller's half of the geometry-behind-a-hash negotiation:
    the sha256 (``scene_view.scene_hash``) of the geometry it already has."""

    have: str | None = None


class PlanArgs(_StrictArgs):
    contract: str
    plan: str


class PlanStartArgs(_StrictArgs):
    contract: str


class UpgradeArgs(_StrictArgs):
    contract: str
    out: str
    expected_revision: str


class DescribeArgs(_StrictArgs):
    contract: str = "lockwire.yaml"
    out: str | None = None


class DeclareFormArgs(_StrictArgs):
    contract: str = "lockwire.yaml"


class ReportArgs(_StrictArgs):
    contract: str = "lockwire.yaml"
    scene: str | None = None
    package_root: list[str] = Field(default_factory=list)
    out: str | None = None  # None: the report comes back in the reply and nothing is written


class PageArgs(_StrictArgs):
    """Same shape as the page's own arguments minus out: the page has nowhere to write to
    here, it comes back in the reply's payload."""

    contract: str = "lockwire.yaml"
    scene: str | None = None
    package_root: list[str] = Field(default_factory=list)
    plan: str | None = None
    section: str | None = Field(None, description="One top-level section of the page (for example joints, budgets or cards): only that section comes back.")  # fmt: skip


class LogArgs(_StrictArgs):
    contract: str = "lockwire.yaml"
    revision_range: str | None = None


class DiffArgs(_StrictArgs):
    contract: str = "lockwire.yaml"
    a: str = "HEAD"
    b: str | None = None
    revisions_only: bool = False  # true: a and b are git refs only, never a file on disk


class ContractAtArgs(_StrictArgs):
    contract: str = "lockwire.yaml"
    ref: str


class DeclareArgs(_StrictArgs):
    contract: str
    path: str
    value: Any
    source: str
    witness: str | None = None  # omit or null: anonymous, no name recorded (a quick edit)
    formal: bool = False  # the Declare form: a name is required, enforced here, not in the app
    note: str | None = None
    locked_at: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class BatchChangeArgs(_StrictArgs):
    """One batch item. op picks the shape: declare (default), add, place, move."""

    op: Literal["declare", "add", "place", "move"] = "declare"
    source: str
    witness: str | None = None  # omit or null: anonymous, no name recorded
    note: str | None = None
    locked_at: str | None = None
    unit: str | None = None
    path: str | None = None  # declare
    value: Any = None  # declare
    kind: str | None = None  # add
    fields: dict[str, Any] = Field(default_factory=dict)  # add
    target: str | None = None  # place, move
    on: str | None = None  # place
    offset: tuple[float, float, float] | None = None  # place, move


class BatchEditArgs(_StrictArgs):
    contract: str
    changes: list[BatchChangeArgs]
    journal: bool = True
    dry_run: bool = False
    expected_revision: str | None = None


class BatchEditCommand(BaseModel):
    command: Literal["batch-edit"] = "batch-edit"
    args: BatchEditArgs


class AddArgs(_StrictArgs):
    contract: str
    kind: str
    id: str | None = None
    fields: dict[str, Any] = Field(default_factory=dict)
    source: str
    witness: str | None = None  # omit or null: anonymous, nothing is stamped
    note: str | None = None
    locked_at: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class DeleteArgs(_StrictArgs):
    contract: str
    kind: Literal["link", "joint", "device", "shape", "group"]
    name: str
    index: int | None = None
    source: str
    witness: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class RenameArgs(_StrictArgs):
    contract: str
    kind: Literal["link", "joint", "device", "rail", "wire", "param", "group"]
    old: str
    new: str
    source: str
    witness: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class ReviewArgs(_StrictArgs):
    contract: str
    path: str
    state: Literal["approved", "questioned"]
    witness: str
    note: str | None = None
    locked_at: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class CommitArgs(_StrictArgs):
    contract: str
    message: str
    paths: list[str]
    dry_run: bool = False
    expected_revision: str | None = None


class UndoArgs(_StrictArgs):
    contract: str
    source: str = "HEAD"
    #: "last": undo the last change (today's behaviour). "version": put the lock back as it was at `source`.
    mode: Literal["last", "version"] = "last"
    apply: bool = False
    expected_revision: str | None = None


class StepArgs(_StrictArgs):
    contract: str


class UndoEditCommand(BaseModel):
    command: Literal["undo-edit"] = "undo-edit"
    args: StepArgs


class RedoEditCommand(BaseModel):
    command: Literal["redo-edit"] = "redo-edit"
    args: StepArgs


class PlaceArgs(_StrictArgs):
    contract: str
    target: str
    on: str
    offset: tuple[float, float, float]
    unit: str
    source: str
    witness: str | None = None  # omit or null: anonymous, nothing is stamped
    note: str | None = None
    locked_at: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class MoveArgs(_StrictArgs):
    contract: str
    target: str
    offset: tuple[float, float, float]
    unit: str
    source: str
    witness: str | None = None  # omit or null: anonymous, nothing is stamped
    note: str | None = None
    locked_at: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class RotateArgs(_StrictArgs):
    contract: str
    target: str
    rpy: tuple[float, float, float]
    unit: str
    source: str
    witness: str | None = None  # omit or null: anonymous, nothing is stamped
    note: str | None = None
    locked_at: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class ReparentArgs(_StrictArgs):
    contract: str
    target: str
    to: str
    source: str
    witness: str | None = None  # omit or null: anonymous, nothing is stamped
    note: str | None = None
    locked_at: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class MountShape(_StrictArgs):
    kind: Literal["plate", "bracket", "tube", "custom-mesh"]
    dimensions_mm: tuple[float, float, float]
    fastener_pattern: str | None = None
    mesh_path: str | None = None


class MountShapeArgs(_StrictArgs):
    contract: str
    target: str
    shape: MountShape
    source: str
    witness: str | None = None  # omit or null: anonymous, nothing is stamped
    note: str | None = None
    locked_at: str | None = None
    dry_run: bool = False
    expected_revision: str | None = None


class StartArgs(_StrictArgs):
    model_config = ConfigDict(extra="forbid", strict=True)

    urdf: str | None = None
    overwrite: bool = False
    expected_revision: str | None = None
    #: A bundled example (e.g. "servo-bench") written to ``out`` instead of starting from ``urdf``.
    example: str | None = None
    #: A contract holding only the robot's name, written to ``out``.
    blank: bool = False
    out: str | None = None


class StartersArgs(_StrictArgs):
    pass


class StartersCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["starters"] = "starters"
    args: StartersArgs = Field(default_factory=StartersArgs)


class StartCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["start"] = "start"
    args: StartArgs


class CheckCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["check"] = "check"
    args: CheckArgs = Field(default_factory=CheckArgs)
    #: Sibling of ``args``, not nested in it: the scene negotiation is a
    #: transport concern, not a `check` argument the CLI shares.
    scene: SceneRequest | None = None
    actuator_evidence: dict[str, ArtifactRef] | None = None
    evidence_root: str | None = None
    expected_revision: str | None = None


class WhatIfChange(_StrictArgs):
    model_config = ConfigDict(extra="forbid", strict=True)

    path: str
    value: str
    source: str
    witness: str


class WhatIfArgs(_StrictArgs):
    model_config = ConfigDict(extra="forbid", strict=True)

    contract: str
    expected_revision: str
    change: WhatIfChange


class WhatIfCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["what-if"] = "what-if"
    args: WhatIfArgs


class SwapPreviewArgs(_StrictArgs):
    contract: str
    joint: str
    part_id: str | None = None


class SwapPreviewCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["swap-preview"] = "swap-preview"
    args: SwapPreviewArgs


class CatalogPartsArgs(_StrictArgs):
    query: str | None = Field(None, description="Words the part id, name or family must all hold (any case).")
    family: str | None = Field(None, description="Keep only parts whose family holds this text; stock shapes are left out.")
    limit: int = Field(50, ge=1, le=200, description="The most rows to return.")


class CatalogPartsCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["catalog-parts"] = "catalog-parts"
    args: CatalogPartsArgs = Field(default_factory=CatalogPartsArgs)


class CatalogRobotsArgs(_StrictArgs):
    """No arguments: the catalog robots are the same for every contract."""


class CatalogRobotsCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["catalog-robots"] = "catalog-robots"
    args: CatalogRobotsArgs = Field(default_factory=CatalogRobotsArgs)


class PartsMatchArgs(_StrictArgs):
    parts: str = Field(description="The parts list as text, one part per line.")


class PartsMatchCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["parts-match"] = "parts-match"
    args: PartsMatchArgs


class DescribeSystemArgs(_StrictArgs):
    contract: str = Field(description="The lockfile to describe.")


class DescribeSystemCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["describe-system"] = "describe-system"
    args: DescribeSystemArgs


class DescribeDeviceArgs(_StrictArgs):
    contract: str = Field(description="The lockfile holding the device.")
    device_id: str = Field(description="A device id from the lockfile.")


class DescribeDeviceCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["describe-device"] = "describe-device"
    args: DescribeDeviceArgs


class CheckSimArgs(_StrictArgs):
    contract: str = Field(description="The lockfile to compare with.")
    sim: str = Field(description="The sim file: a MuJoCo .xml (MJCF) or .sdf path.")


class CheckSimCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["check-sim"] = "check-sim"
    args: CheckSimArgs


class SwapApplyArgs(_StrictArgs):
    contract: str
    joint: str
    part_id: str
    expected_revision: str | None = None
    dry_run: bool = False


class SwapApplyCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["swap-apply"] = "swap-apply"
    args: SwapApplyArgs


class PlanCommand(BaseModel):
    command: Literal["plan"] = "plan"
    args: PlanArgs


class PlanStartCommand(BaseModel):
    command: Literal["plan-start"] = "plan-start"
    args: PlanStartArgs


class UpgradeCommand(BaseModel):
    command: Literal["upgrade"] = "upgrade"
    args: UpgradeArgs


class DescribeCommand(BaseModel):
    command: Literal["describe"] = "describe"
    args: DescribeArgs = Field(default_factory=DescribeArgs)


class DeclareFormCommand(BaseModel):
    command: Literal["declare-form"] = "declare-form"
    args: DeclareFormArgs = Field(default_factory=DeclareFormArgs)


class ReportCommand(BaseModel):
    command: Literal["report"] = "report"
    args: ReportArgs


class PageCommand(BaseModel):
    command: Literal["page"] = "page"
    args: PageArgs = Field(default_factory=PageArgs)


class LogCommand(BaseModel):
    command: Literal["log"] = "log"
    args: LogArgs = Field(default_factory=LogArgs)


class DiffCommand(BaseModel):
    command: Literal["diff"] = "diff"
    args: DiffArgs = Field(default_factory=DiffArgs)


class ContractAtCommand(BaseModel):
    command: Literal["contract-at"] = "contract-at"
    args: ContractAtArgs


class DeclareCommand(BaseModel):
    command: Literal["declare"] = "declare"
    args: DeclareArgs


class AddCommand(BaseModel):
    command: Literal["add"] = "add"
    args: AddArgs


class DeleteCommand(BaseModel):
    command: Literal["delete"] = "delete"
    args: DeleteArgs


class RenameCommand(BaseModel):
    command: Literal["rename"] = "rename"
    args: RenameArgs


class ReviewCommand(BaseModel):
    command: Literal["review"] = "review"
    args: ReviewArgs


class SetWitnessArgs(_StrictArgs):
    name: str


class SetWitnessCommand(BaseModel):
    command: Literal["set-witness"] = "set-witness"
    args: SetWitnessArgs


class CommitCommand(BaseModel):
    command: Literal["commit"] = "commit"
    args: CommitArgs


class FindingsExportCommand(BaseModel):
    command: Literal["findings-export"] = "findings-export"
    args: FindingsExportArgs


class ExportCommand(BaseModel):
    command: Literal["export"] = "export"
    args: ExportArgs


class UndoCommand(BaseModel):
    command: Literal["undo"] = "undo"
    args: UndoArgs


class PlaceCommand(BaseModel):
    command: Literal["place"] = "place"
    args: PlaceArgs


class MoveCommand(BaseModel):
    command: Literal["move"] = "move"
    args: MoveArgs


class RotateCommand(BaseModel):
    command: Literal["rotate"] = "rotate"
    args: RotateArgs


class ReparentCommand(BaseModel):
    command: Literal["reparent"] = "reparent"
    args: ReparentArgs


class MountShapeCommand(BaseModel):
    command: Literal["mount-shape"] = "mount-shape"
    args: MountShapeArgs


_LOAD_ERRORS = (FileNotFoundError, KeyError, OSError, TypeError, ValueError, YAMLError)

#: The parsed-scene cache: keyed by ``(path, root-file digest)`` so a scene
#: edited on disk is re-parsed and a re-request for the same file is not.
#: Single-process, in-memory, unbounded - the sidecar serves one robot's
#: contract tree per run, so the key space is small by construction.
#: ponytail: no eviction; add an LRU cap if a session ever loads many scenes.
_SCENE_CACHE: dict[tuple[str, str], Any] = {}


def _cached_scene(contract_path: Path) -> tuple[Any, str | None]:
    """Discover the scene beside ``contract_path`` (scene discovery - ``check`` takes no
    ``--scene`` flag, `cli.py:454`) and load it, caching the parse by
    ``(path, root-file digest)``. Discovery and the actual parse (``load_scene_any``)
    are the same calls ``api.load_scene`` makes - this wraps them with a
    cache in front, which ``api.load_scene`` cannot do itself since it never
    exposes the scene's path/stat to key on.
    """
    from lockwire.cli import _find_scene  # noqa: PLC0415 - cli's tail loads plugins

    scene_path, _discovered = _find_scene(contract_path, None)
    if scene_path is None:
        return None, None
    loaded_contract = load_contract(contract_path)
    external_assets = api._selected_external_meshes(loaded_contract, contract_path, scene_path)
    from hashlib import sha256

    digest = sha256(scene_path.read_bytes()).hexdigest()
    key = (str(scene_path.resolve()), digest)
    # An external mesh can change without changing the selected root's digest.
    # Reparse every selected model: `{}` means its root is selected but it
    # declares no mesh identities, which must still refuse an external mesh.
    # `None` alone means this scene is unselected and can use the root cache.
    cached = None if external_assets is not None else _SCENE_CACHE.get(key)
    if cached is None:
        cached = load_scene_any(
            scene_path,
            external_assets=external_assets,
            xacro_args=api._selected_xacro_args(loaded_contract, contract_path, scene_path),
        )
        # Raw bytes on both sides: `asset_sha256` hashes the xacro-expanded bytes.
        if sha256(scene_path.read_bytes()).hexdigest() != digest:
            raise SceneRefusal(f"{scene_path}: selected asset changed while loading.")
        if external_assets is None:
            _SCENE_CACHE[key] = cached
    return cached, f"{scene_path.name} (found beside the lockfile)"


# ---------------------------------------------------------------------------
# Handlers. Each reuses the same functions cli.py's matching command calls.


def _show_observed(document: dict[str, Any]) -> None:
    """Served door only: a finding whose printed ``observed`` carries a unit the stored text lacks
    also carries that printed text as ``observed_shown`` (``observed_text``, the one rule).
    The stored ``observed`` is untouched; ``check --json`` never has the field."""
    from lockwire.report import Finding, observed_text  # noqa: PLC0415

    for row in document.get("findings", []):
        shown = observed_text(Finding.model_construct(quantity=row["quantity"], observed=row["observed"]))
        if shown != row["observed"]:
            row["observed_shown"] = shown


def _handle_check(command: CheckCommand) -> RunReply:
    args, scene_request = command.args, command.scene
    line: list[object] = ["lockwire", "check", args.contract]
    if command.actuator_evidence is not None:
        for case_id in sorted(command.actuator_evidence):
            ref = command.actuator_evidence[case_id]
            line += ["--actuator-evidence", f"{case_id}={ref.path}@{ref.sha256}"]
    if command.evidence_root is not None:
        line += ["--evidence-root", command.evidence_root]
    if command.expected_revision is not None:
        line += ["--expected-revision", command.expected_revision]
    cli_line = _build_cli_line(*line)
    try:
        document = api.check(
            args.contract,
            actuator_evidence=command.actuator_evidence,
            evidence_root=command.evidence_root,
            expected_revision=command.expected_revision,
        )
        loaded_contract = load_contract(Path(args.contract))
        from lockwire.scene_view import scene_asset_identity

        try:
            scene, scene_source = _cached_scene(Path(args.contract))
            identity = (
                scene_asset_identity(loaded_contract, scene, Path(args.contract))
                if scene is not None
                else {}
            )
        except SceneRefusal as error:  # a discovered scene refused: the verdict stands, no 3D
            scene, scene_source, identity = None, None, {}
            document["scene_note"] = api.scene_fallback_note(error, args.contract)
    except ModelFileRefusal as error:  # refused, not a load failure: exit 2 as at every door
        return _refusal(cli_line, 2, str(error))
    except (*_LOAD_ERRORS, SceneRefusal) as error:
        return _refusal(cli_line, 2, _no_contract(Path(args.contract)) or str(error))
    _show_observed(document)
    if scene is not None:
        current_hash = _scene_hash(scene)
        if scene_request is not None and scene_request.have == current_hash:
            document["scene"] = {"unchanged": True, **identity}
        else:
            document["scene"] = _scene_payload(
                loaded_contract,
                scene,
                source=scene_source,
                contract_path=Path(args.contract),
                cards=[],
                scored_records=[],
                labels=[],
                decimate=False,
            )
        # The lens bar's words ride beside the scene they label, on the same
        # condition as `scene` above - `_graph_view` is `report_html._graph`, the one
        # function the page payload already uses for this (`page.py`), not a second
        # computation of it.
        document["graph"] = _graph_view(loaded_contract)
    return _document_reply(cli_line, document)


def _handle_what_if(args: WhatIfArgs) -> RunReply:
    """Compare one observed proposal through the existing non-mutating API door."""
    cli_line = _build_cli_line(
        "lockwire",
        "what-if",
        args.contract,
        "--change",
        f"{args.change.path}={args.change.value}",
        "--source",
        args.change.source,
        "--witness",
        args.change.witness,
    )
    try:
        if (
            len(args.expected_revision) != 64
            or args.expected_revision != args.expected_revision.lower()
            or any(character not in "0123456789abcdef" for character in args.expected_revision)
        ):
            raise ValueError("expected_revision must be the full lowercase raw lockfile sha256")
        if contract_revision(args.contract) != args.expected_revision:
            raise ValueError("lockfile changed since it was opened; reload before comparing")
        document = plugins.pick("what_if", api.what_if)(
            args.contract,
            [
                Change(
                    path=args.change.path,
                    value=args.change.value,
                    source=args.change.source,
                    witness=args.change.witness,
                )
            ],
        )
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, _no_contract(Path(args.contract)) or str(error))
    return _ok(cli_line, exit_code=0, verdict=None, payload=document)


class ExplainFindingArgs(_StrictArgs):
    contract: str = Field(description="The lockfile the finding belongs to.")
    finding: str = Field(
        description="A finding's quantity path from a check result, such as topology/wires/w.pack/fuse, or a check's name, such as fuse_wire."
    )


class ExplainFindingCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["explain-finding"] = "explain-finding"
    args: ExplainFindingArgs


def _handle_explain_finding(args: ExplainFindingArgs) -> RunReply:
    """``explain.explain``: the check's own rule text and the finding as ``check`` reported it. Reads only."""
    from lockwire.explain import explain  # noqa: PLC0415

    cli_line = _build_cli_line("lockwire", "check", args.contract, "--all")
    try:
        payload = explain(args.contract, args.finding)
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, _no_contract(Path(args.contract)) or str(error))
    return _ok(cli_line, exit_code=0, verdict=None, payload=payload)


def _handle_swap_preview(args: SwapPreviewArgs) -> RunReply:
    """``swap.preview`` for one joint: the ranked candidates and the knock-on for ``part_id``
    (default: the top one). Reads only."""
    from lockwire.swap import preview, shown_ratio  # noqa: PLC0415

    cli_line = _build_cli_line("lockwire", "swap", args.contract, args.joint)
    try:
        pv = preview(
            load_contract(Path(args.contract)), args.joint, args.part_id, contract_path=Path(args.contract)
        )
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, _no_contract(Path(args.contract)) or str(error))

    def capped(r: float | None) -> float | None:
        return None if r is None else shown_ratio(r)  # capped at 100 (ample), rounded down

    def nm(x: float | None) -> float | None:
        return None if x is None else round(x, 2)  # the CLI prints .2f: one rounding for both

    payload = {
        "joint": pv.joint,
        "current": pv.current,
        "load_nm": round(pv.load, 3),
        "load_basis": pv.basis,
        "chosen": pv.chosen.id if pv.chosen else None,
        "delta_g": round(pv.delta_g, 3),
        "candidates": [
            {"id": x.id, "name": x.name, "label": x.label, "status": x.status}
            | {"stall_nm": x.stall, "ratio": capped(x.ratio), "mass_g": round(x.mass_g, 3)}
            | {"flags": x.flags}
            for x in pv.candidates
        ],
        "knock_on": [
            {"joint": k.joint, "before_nm": nm(k.before), "after_nm": nm(k.after)}
            | {"status": k.status, "was": k.was, "ratio": capped(k.ratio), "dropped": k.dropped}
            for k in pv.knock_on
        ],
        "notes": pv.standing + pv.notes,
    }
    return _ok(cli_line, exit_code=0, verdict=None, payload=payload)


def _handle_catalog_parts(args: CatalogPartsArgs) -> RunReply:
    from lockwire.catalog import listing  # noqa: PLC0415

    rows = listing((args.query or "").lower().split(), args.family)
    payload = {"parts": rows[: args.limit], "total": len(rows)}
    return _ok(_build_cli_line("lockwire", "catalog", "parts", *(args.query or "").split()), exit_code=0, verdict=None, payload=payload)  # fmt: skip


def _handle_catalog_robots(args: CatalogRobotsArgs) -> RunReply:
    from lockwire.catalog import load_robots  # noqa: PLC0415

    robots = [{"id": r.id, "name": r.name} for r in load_robots()]
    return _ok(_build_cli_line("lockwire", "catalog", "robots"), exit_code=0, verdict=None, payload={"robots": robots})  # fmt: skip


def _handle_parts_match(args: PartsMatchArgs) -> RunReply:
    """``api.from_parts`` without ``out``: matches, misses and disagreeing numbers; writes nothing."""
    cli_line = _build_cli_line("lockwire", "from-parts", "<parts.txt>")
    try:
        document = api.from_parts(args.parts)
    except (OSError, ValueError, YAMLError) as error:
        return _refusal(cli_line, 2, str(error))
    return _ok(cli_line, exit_code=0, verdict=None, payload=document)


def _handle_describe_system(args: DescribeSystemArgs) -> RunReply:
    from lockwire.describe import describe_system  # noqa: PLC0415

    cli_line = _build_cli_line("lockwire", "describe", args.contract)
    try:
        markdown = describe_system(load_contract(Path(args.contract)))
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, _no_contract(Path(args.contract)) or str(error))
    return _ok(cli_line, exit_code=0, verdict=None, payload={"markdown": markdown})


def _handle_describe_device(args: DescribeDeviceArgs) -> RunReply:
    from lockwire.describe import describe_device  # noqa: PLC0415

    cli_line = _build_cli_line("lockwire", "describe", args.contract)
    try:
        loaded = load_contract(Path(args.contract))
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, _no_contract(Path(args.contract)) or str(error))
    device = next((d for d in loaded.devices if d.id == args.device_id), None)
    if device is None:
        return _refusal(cli_line, 2, f"no device {args.device_id!r} in {args.contract}")
    return _ok(cli_line, exit_code=0, verdict=None, payload={"device_id": args.device_id, "markdown": describe_device(loaded, device)})  # fmt: skip


def _handle_check_sim(args: CheckSimArgs) -> RunReply:
    """``check_sim.sim_document``: the document `lockwire check-sim --json` and the MCP tool
    return. Reads the two files and writes nothing; never runs a simulation.

    This door's caller is a model, so unlike the CLI and the MCP tool it reads only inside the
    lock's folder: the sim file and every model it includes must resolve there (``sdf.CONFINE``)."""
    from lockwire import sdf  # noqa: PLC0415
    from lockwire.check_sim import sim_document  # noqa: PLC0415

    cli_line = _build_cli_line("lockwire", "check-sim", args.sim, "--lock", args.contract)
    folder = Path(args.contract).parent.resolve()  # as the app's guard: where the lock's name is, not where a link leads
    if not Path(args.sim).resolve().is_relative_to(folder):
        return _refusal(cli_line, 2, sdf.OUTSIDE_FOLDER)
    confined = sdf.CONFINE.set(folder)
    try:
        loaded = load_contract(Path(args.contract))
        _report, document = sim_document(Path(args.sim), loaded, Path(args.contract))
    except (*_LOAD_ERRORS, SyntaxError) as error:  # SyntaxError: XML that does not parse
        return _refusal(cli_line, 2, _no_contract(Path(args.contract)) or str(error))
    finally:
        sdf.CONFINE.reset(confined)
    return _document_reply(cli_line, document)


def _handle_swap_apply(args: SwapApplyArgs) -> RunReply:
    """Write one swap (``swap.apply_swap``) against the exact bytes the app opened."""
    from lockwire.swap import apply_swap  # noqa: PLC0415

    contract = Path(args.contract)
    cli_line = _build_cli_line("lockwire", "swap", args.contract, args.joint, "--use", args.part_id)
    _pv, result = apply_swap(
        contract,
        args.joint,
        args.part_id,
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(cli_line, exit_code=0, verdict=None, payload=api._edit_document(contract, result))


def _label_findings(document: dict[str, Any], contract: str) -> None:
    """Sidecar-only: name each finding for the app's rows (the CLI documents stay as they are)."""
    from lockwire import page as gui  # noqa: PLC0415
    from lockwire.report import Finding  # noqa: PLC0415

    findings = [Finding.model_validate(f) for f in document["findings"]]
    document["finding_labels"] = gui.finding_labels(api.load(contract), findings)


def _handle_plan(args: PlanArgs) -> RunReply:
    cli_line = f"lockwire plan {args.contract} {args.plan}"
    try:
        for file, what in ((args.contract, "lockfile"), (args.plan, "plan file")):
            if not Path(file).exists():  # the CLI's check, with the file's name
                return _refusal(cli_line, 2, f"{what} {_named(file, file)} not found; check the path")
        document = api.plan(args.contract, args.plan)
        _label_findings(document, args.contract)
        from lockwire import page as gui  # noqa: PLC0415

        by_step = gui.step_targets(api.load(args.contract), args.plan)
        document["motion"] = gui.motion_preview(api.load(args.contract), load_plan(Path(args.plan)))
        for step in document.get("steps", []):
            index = step["path"].split("/")[2:3]  # plan/steps/<i>/...
            if index and index[0].isdigit() and int(index[0]) < len(by_step):
                step["targets"] = by_step[int(index[0])]
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, _named(error, args.contract, args.plan, reading=True))
    return _document_reply(cli_line, document)


def _handle_plan_start(args: PlanStartArgs) -> RunReply:
    """Write a starter plan beside the lock, never over an existing one (`written` False then)."""
    from lockwire.start_operation import start_plan  # noqa: PLC0415

    cli_line = f"lockwire plan-start {args.contract}"
    try:
        if not Path(args.contract).exists():
            return _refusal(cli_line, 2, f"lockfile {_named(args.contract, args.contract)} not found; check the path")
        result = start_plan(args.contract)
    except _LOAD_ERRORS as error:
        # the lock was read before this handler ran (dispatch refuses an unreadable one), so a permission fault here is the write
        return _refusal(cli_line, 2, _named(error, args.contract))
    return _ok(cli_line, exit_code=0, verdict=None, payload=result)


def _handle_upgrade(args: UpgradeArgs) -> RunReply:
    """Write a current-format COPY of an older lock beside it, never over any file; the original is
    not touched. Reply: where it went and the engine's own "what changes" lines."""
    cli_line = f"lockwire upgrade {args.contract} --out {args.out}"
    try:  # a missing lock, or a link that dangles, is "not found" before any talk of where the copy sits
        Path(args.contract).stat()
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, _named(error, args.contract))
    contract, out = Path(args.contract).resolve(), Path(args.out).resolve()
    if out.parent != contract.parent:
        return _refusal(cli_line, 2, "the upgraded copy must sit beside the lockfile")
    try:
        notes = api.upgrade(contract, out=out, expected_revision=args.expected_revision)
    except FileExistsError:
        return _refusal(cli_line, 2, f"{out.name} is already there; Lockwire will not write over it")
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, _named(error, args.contract, args.out))
    return _ok(cli_line, exit_code=0, verdict=None, payload={"path": str(out), "written": True, "notes": notes})


def _handle_describe(args: DescribeArgs) -> RunReply:
    cli_line_parts = ["lockwire", "describe", args.contract]
    if args.out is not None:
        cli_line_parts += ["--out", args.out]
    cli_line = " ".join(cli_line_parts)
    try:
        files = api.describe(args.contract)["files"]
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, str(error))
    if args.out is None:
        return _ok(cli_line, exit_code=0, verdict=None, payload="\n\n".join(files.values()))
    try:  # inside the contract's folder, and a device id is not a path
        out_dir = confine(args.out, args.contract, Path(args.contract).resolve().parent)
        targets = {confine(out_dir / n, args.contract, out_dir): t for n, t in files.items()}
    except ValueError as error:
        return _refusal(cli_line, 2, str(error))
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for target, content in targets.items():
            target.write_text(content, encoding="utf-8")
    except OSError as error:
        return _refusal(cli_line, 2, f"could not write to {out_dir}: {error}")
    text = "\n".join(f"wrote {Path(args.out) / name}" for name in sorted(files))
    return _ok(cli_line, exit_code=0, verdict=None, payload=text)


def _handle_report(args: ReportArgs) -> RunReply:
    cli_line_parts = ["lockwire", "report", args.contract]
    if args.scene is not None:
        cli_line_parts += ["--scene", args.scene]
    for root in args.package_root:
        cli_line_parts += ["--package-root", root]
    if args.out is not None:
        cli_line_parts += ["--out", args.out]
    cli_line = " ".join(cli_line_parts)
    contract_path = Path(args.contract)
    if not contract_path.is_file():
        return _refusal(cli_line, 1, f"no lockfile at {contract_path}")
    try:
        loaded = load_contract(contract_path)
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 1, str(error))
    try:
        refuse_unreadable_model(loaded, contract_path)  # the report shows a verdict: none without the model
    except ModelFileRefusal as error:
        return _refusal(cli_line, 2, str(error))
    try:
        api.load_scene(contract_path, args.scene, args.package_root)
    except SceneRefusal as error:
        return _refusal(cli_line, 2, str(error))
    if args.out is None:
        return _ok(cli_line, exit_code=0, verdict=None, payload=render_html(loaded, contract_path))
    try:  # inside the contract's folder, never over a lockfile
        out_path = confine(args.out, contract_path, contract_path.resolve().parent)
    except ValueError as error:
        return _refusal(cli_line, 2, str(error))
    try:
        write_html_report(loaded, out_path, contract_path=contract_path)
    except OSError as error:
        return _refusal(cli_line, 1, f"could not write {out_path}: {error}")
    return _ok(cli_line, exit_code=0, verdict=None, payload=f"wrote {Path(args.out)}")


def page_reply(
    args: PageArgs, run_of: Callable[[Any], tuple[list[Any], str]] | None = None
) -> RunReply:
    """The window's document: the payload ``page.build_payload`` computes, returned in
    the reply. ``page`` has no CLI command of its own (a wrapper needs a
    twin only when one exists), so the ``cli_line`` names ``lockwire check``, the
    nearest command that reads the same contract. ``run_of(contract)`` is a plugin's
    way to hand the page extra findings; the free handler passes none."""
    cli_line = f"lockwire check {args.contract}"
    contract_path = Path(args.contract)
    if not contract_path.exists():
        return _refusal(cli_line, 1, f"no lockfile at {contract_path}")
    try:
        loaded = load_contract(contract_path)
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 1, str(error))
    try:
        refuse_unreadable_model(loaded, contract_path)  # the page shows a verdict: none without the model
    except ModelFileRefusal as error:
        return _refusal(cli_line, 2, str(error))
    run = None
    if run_of is not None:
        try:
            run = run_of(loaded)
        except _LOAD_ERRORS as error:
            return _refusal(cli_line, 1, str(error))
    try:
        loaded_scene, scene_source = api.load_scene(contract_path, args.scene, args.package_root)
    except SceneRefusal as error:
        return _refusal(cli_line, 2, str(error))
    plan_outcomes = None
    plan_path = Path(args.plan) if args.plan is not None else None
    if plan_path is not None:
        try:
            plan_report = validate_plan(loaded, load_plan(plan_path))
        except _LOAD_ERRORS as error:
            return _refusal(cli_line, 1, str(error))
        plan_outcomes = plan_report.outcomes
    document = api.page(
        loaded,
        preflight=run,
        scene=loaded_scene,
        scene_source=scene_source,
        contract_path=contract_path,
        plan_path=plan_path,
        plan_outcomes=plan_outcomes,
        cli_line=cli_line,
    )
    # No `exit_code`/`verdict` in the document itself (`PagePayload` carries
    # neither, seam 1 in api_payload.py) - the page's own convention: 0 whenever
    # the page was computed, never a decision gate.
    if args.section is not None:
        if args.section not in document:
            return _refusal(cli_line, 2, f"no page section {args.section!r}; sections: {', '.join(document)}")
        document = {args.section: document[args.section]}
    return _ok(cli_line, exit_code=0, verdict=None, payload=document)


def _handle_page(args: PageArgs) -> RunReply:
    return page_reply(args)


def _handle_log(args: LogArgs) -> RunReply:
    cli_line_parts = ["lockwire", "log"]
    if args.revision_range is not None:
        cli_line_parts.append(args.revision_range)
    cli_line_parts += ["--", args.contract]
    return _ok(
        " ".join(cli_line_parts),
        exit_code=0,
        verdict=None,
        payload=api.log(args.contract, args.revision_range),
    )


def _handle_contract_at(args: ContractAtArgs) -> RunReply:
    cli_line = f"git show {args.ref}:{args.contract}"
    try:
        payload = api.contract_at(args.contract, args.ref)
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, str(error))
    return _ok(cli_line, exit_code=0, verdict=None, payload=payload)


def _handle_diff(args: DiffArgs) -> RunReply:
    cli_line = f"lockwire diff {args.a}"
    if args.b is not None:
        cli_line += f" {args.b}"
    cli_line += f" --file {args.contract}"
    return _ok(
        cli_line,
        exit_code=0,
        verdict=None,
        payload=api.diff(args.contract, args.a, args.b, args.revisions_only),
    )


def _parse_locked_at(value: str | None) -> dt.date | None:
    return dt.date.fromisoformat(value) if value is not None else None


def _handle_declare(args: DeclareArgs) -> RunReply:
    from lockwire.edit import EditRefusal

    if args.formal and args.witness is None:
        raise EditRefusal("A formal declaration needs a name: say who is declaring.")
    cli_line = f"lockwire declare {args.contract} {args.path}"
    document = api.declare(
        args.contract,
        args.path,
        args.value,
        source=args.source,
        witness=args.witness,
        note=args.note,
        locked_at=_parse_locked_at(args.locked_at),
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(cli_line, exit_code=0, verdict=None, payload=document)


def _batch_step(c: BatchChangeArgs) -> tuple[str, Any]:
    """One item as (label, run(path)); a missing field for its op is a refusal."""
    from lockwire import edit  # noqa: PLC0415

    when = _parse_locked_at(c.locked_at)
    need = {"declare": ("path", "witness"), "add": ("kind",), "place": ("target", "on", "offset", "witness"), "move": ("target", "offset", "witness")}[c.op]  # fmt: skip
    if missing := [n for n in need if getattr(c, n) is None]:
        raise edit.EditRefusal(f"{c.op} needs {', '.join(missing)}")
    if c.op == "declare":
        change = edit.Change(c.path, c.value, c.source, c.witness, c.note, when, c.unit)
        return f"declare {c.path}", lambda p: edit.apply_changes(p, [change])
    if c.op == "add":
        return f"add {c.kind}", lambda p: edit.add_entry(p, c.kind, c.fields, source=c.source, witness=c.witness, note=c.note, locked_at=when)  # fmt: skip
    fn = edit.place if c.op == "place" else edit.move
    return f"{c.op} {c.target}", lambda p: fn(p, c.target, *([c.on] if c.op == "place" else []), c.offset, unit=c.unit, source=c.source, witness=c.witness, note=c.note, locked_at=when)  # fmt: skip


def _handle_batch_edit(args: BatchEditArgs) -> RunReply:
    """All changes in one write, so one undo step; any refusal writes and records nothing."""
    from lockwire import edit  # noqa: PLC0415

    if all(c.op == "declare" for c in args.changes):  # the original shape, unchanged
        changes = [
            edit.Change(c.path, c.value, c.source, c.witness, c.note, _parse_locked_at(c.locked_at), c.unit)  # fmt: skip
            for c in args.changes
        ]
        result = edit.apply_changes(Path(args.contract), changes, dry_run=args.dry_run, expected_revision=args.expected_revision, journal=args.journal)  # fmt: skip
    else:
        steps = []
        for index, c in enumerate(args.changes, start=1):
            try:
                steps.append(_batch_step(c))
            except edit.EditRefusal as error:
                raise edit.EditRefusal(f"item {index} ({c.op}): {error}") from error
        result = edit.apply_batch(Path(args.contract), steps, dry_run=args.dry_run, expected_revision=args.expected_revision, journal=args.journal)  # fmt: skip
    return _ok(
        f"lockwire batch-edit {args.contract}",
        exit_code=0,
        verdict=None,
        payload={"written": result.written, "diff": result.diff},
    )


def _handle_declare_form(args: DeclareFormArgs) -> RunReply:
    cli_line = f"lockwire declare-form {args.contract}"
    return _ok(
        cli_line,
        exit_code=0,
        verdict=None,
        payload=api.declare_form(args.contract),
    )


def _handle_add(args: AddArgs) -> RunReply:
    cli_line = f"lockwire add {args.kind} {args.contract}"
    document = api.add(
        args.contract,
        args.kind,
        id=args.id,
        source=args.source,
        witness=args.witness,
        note=args.note,
        locked_at=_parse_locked_at(args.locked_at),
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
        **args.fields,
    )
    return _ok(cli_line, exit_code=0, verdict=None, payload=document)


def _handle_delete(args: DeleteArgs) -> RunReply:
    from lockwire.edit import delete_entry
    from lockwire.report_json import envelope

    path = Path(args.contract)
    result = delete_entry(
        path,
        args.kind,
        args.name,
        source=args.source,
        witness=args.witness,
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
        index=args.index,
    )
    document = {"written": result.written, "diff": result.diff, "lines": list(result.lines)}
    document["contract_sha"] = api.contract_sha(path)
    document["revision"] = contract_revision(path)
    return _ok(
        f"lockwire delete {args.kind} {args.contract}",
        exit_code=0,
        verdict=None,
        payload=envelope("lockwire-edit-result", document),
    )


def _handle_rename(args: RenameArgs) -> RunReply:
    from lockwire.edit import rename_entry
    from lockwire.report_json import envelope

    path = Path(args.contract)
    result = rename_entry(
        path,
        args.kind,
        args.old,
        args.new,
        source=args.source,
        witness=args.witness,
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    document = {"written": result.written, "diff": result.diff, "lines": list(result.lines)}
    document["contract_sha"] = api.contract_sha(path)
    document["revision"] = contract_revision(path)
    return _ok(
        f"lockwire rename {args.kind} {args.contract}",
        exit_code=0,
        verdict=None,
        payload=envelope("lockwire-edit-result", document),
    )


def _handle_review(args: ReviewArgs) -> RunReply:
    cli_line = f"lockwire review {args.contract} {args.path} {args.state}"
    document = api.review(
        args.contract,
        args.path,
        args.state,
        witness=args.witness,
        note=args.note,
        locked_at=_parse_locked_at(args.locked_at),
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(cli_line, exit_code=0, verdict=None, payload=document)


def _handle_set_witness(args: SetWitnessArgs) -> RunReply:
    from lockwire.edit import write_default_witness

    name = write_default_witness(args.name)
    return _ok(
        "lockwire set-witness",
        exit_code=0,
        verdict=None,
        payload={"written": True, "witness": name},
    )


def _handle_commit(args: CommitArgs) -> RunReply:
    cli_line = f"lockwire commit {args.contract}"
    document = vcs.commit_contract(
        args.contract,
        message=args.message,
        paths=args.paths,
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(cli_line, exit_code=0, verdict=None, payload=document)


def _handle_findings_export(args: FindingsExportArgs) -> RunReply:
    from lockwire import findings_export
    from lockwire.checks import run_record_checks
    from lockwire.copy import names_of

    cli_line = f"lockwire check {args.contract} --format {args.format}"
    try:
        contract = load_contract(Path(args.contract))
        findings = run_record_checks(contract, contract_path=Path(args.contract))
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, str(error))
    with names_of(contract):
        payload = {
            "rows": findings_export.rows(findings),
            "verdict": findings_export.verdict_row(findings),
            "text": findings_export.table(findings, findings, "," if args.format == "csv" else "\t"),
        }
    return _ok(cli_line, exit_code=0, verdict=None, payload=payload)


def _handle_export(args: ExportArgs) -> RunReply:
    from lockwire import export_model

    fmt = args.format
    cli_line = f"lockwire export {args.contract} --format {fmt}"
    if fmt == "step":
        return _refusal(cli_line, 2, export_model.STEP_REFUSAL)
    mesh = fmt in ("stl", "obj", "dae")
    if not mesh and fmt not in export_model.SUFFIX:
        return _refusal(cli_line, 2, f"format must be urdf, sdf, mjcf, stl, obj or dae, not {fmt!r}")
    if not mesh and (args.units is not None or args.segments is not None):
        return _refusal(cli_line, 2, f"units and segments apply to stl, obj and dae, not {fmt}")
    contract = Path(args.contract)
    try:
        loaded = load_contract(contract)
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, str(error))
    if loaded.model is None:
        return _refusal(cli_line, 2, "the lockfile holds no model to export")
    default = export_model.default_stl_dir(contract, fmt) if mesh else export_model.default_out(contract, fmt)
    try:  # inside the contract's folder, never over a lockfile
        out = confine(args.out or default, contract, contract.resolve().parent)
        if mesh:
            kw = {} if args.segments is None else {"segments": args.segments}
            written, notes = export_model.write_mesh(
                loaded.model, out, fmt, args.units or "m", force=args.force,
                source_root=contract.parent, contract=contract, **kw,
            )
        else:
            written = [
                export_model.write(
                    loaded.model, fmt, out, force=args.force, source_root=contract.parent
                )
            ]
            notes = []
    except (OSError, ValueError) as error:
        return _refusal(cli_line, 2, str(error))
    units = (args.units or "m") if mesh else None
    payload = {"written": [str(p) for p in written], "notes": notes, "units": units}
    return _ok(cli_line, exit_code=0, verdict=None, payload=payload)


def _handle_undo(args: UndoArgs) -> RunReply:
    cli_line = f"lockwire undo {args.contract} --source {args.source}"
    plan = vcs.undo_plan(args.contract, source=args.source, mode=args.mode)
    if args.apply:
        if args.expected_revision is None:
            vcs.apply_undo(plan)
        else:
            vcs.apply_undo(plan, contract=args.contract, expected_revision=args.expected_revision)
    return _ok(cli_line, exit_code=0, verdict=None, payload=plan)


def _handle_undo_edit(args: StepArgs) -> RunReply:
    from lockwire.edit import undo_edit

    undo_edit(Path(args.contract))
    return _ok(
        f"lockwire undo {args.contract}", exit_code=0, verdict=None, payload={"undone": True}
    )


def _handle_redo_edit(args: StepArgs) -> RunReply:
    from lockwire.edit import redo_edit

    redo_edit(Path(args.contract))
    return _ok(
        f"lockwire redo {args.contract}", exit_code=0, verdict=None, payload={"redone": True}
    )


def _handle_place(args: PlaceArgs) -> RunReply:
    document = api.place(
        args.contract,
        args.target,
        args.on,
        args.offset,
        unit=args.unit,
        source=args.source,
        witness=args.witness,
        note=args.note,
        locked_at=_parse_locked_at(args.locked_at),
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(
        f"lockwire place {args.contract} {args.target}", exit_code=0, verdict=None, payload=document
    )


def _handle_move(args: MoveArgs) -> RunReply:
    document = api.move(
        args.contract,
        args.target,
        args.offset,
        unit=args.unit,
        source=args.source,
        witness=args.witness,
        note=args.note,
        locked_at=_parse_locked_at(args.locked_at),
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(
        f"lockwire move {args.contract} {args.target}", exit_code=0, verdict=None, payload=document
    )


def _handle_rotate(args: RotateArgs) -> RunReply:
    document = api.rotate(
        args.contract,
        args.target,
        args.rpy,
        unit=args.unit,
        source=args.source,
        witness=args.witness,
        note=args.note,
        locked_at=_parse_locked_at(args.locked_at),
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(
        f"lockwire rotate {args.contract} {args.target}",
        exit_code=0,
        verdict=None,
        payload=document,
    )


def _handle_reparent(args: ReparentArgs) -> RunReply:
    document = api.reparent(
        args.contract,
        args.target,
        args.to,
        source=args.source,
        witness=args.witness,
        note=args.note,
        locked_at=_parse_locked_at(args.locked_at),
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(
        f"lockwire reparent {args.contract} {args.target}",
        exit_code=0,
        verdict=None,
        payload=document,
    )


def _handle_mount_shape(args: MountShapeArgs) -> RunReply:
    document = api.mount_shape(
        args.contract,
        args.target,
        args.shape.model_dump(exclude_none=True),
        source=args.source,
        witness=args.witness,
        note=args.note,
        locked_at=_parse_locked_at(args.locked_at),
        dry_run=args.dry_run,
        expected_revision=args.expected_revision,
    )
    return _ok(
        f"lockwire mount-shape {args.contract} {args.target}",
        exit_code=0,
        verdict=None,
        payload=document,
    )


def _handle_starters(args: StartersArgs) -> RunReply:
    from lockwire.start_operation import starters

    return _ok("lockwire starters", exit_code=0, verdict=None, payload={"starters": starters()})


def _handle_start(args: StartArgs) -> RunReply:
    if args.blank:
        from lockwire.start_operation import start_blank

        cli_line = f"lockwire start --blank --out {args.out}"
        if args.out is None or args.example is not None or args.urdf is not None:
            return _refusal(cli_line, 2, "a blank robot needs an out path and nothing else")
        return _ok(cli_line, exit_code=0, verdict=None, payload=start_blank(args.out))
    if args.example is not None:
        from lockwire.start_operation import start_example

        cli_line = f"lockwire start --example {args.example} --out {args.out}"
        if args.out is None:
            return _refusal(cli_line, 2, "an example needs an out path")
        try:
            return _ok(
                cli_line, exit_code=0, verdict=None, payload=start_example(args.example, args.out)
            )
        except _LOAD_ERRORS as error:
            return _refusal(cli_line, 2, str(error))
    if args.urdf is None:
        return _refusal("lockwire start", 2, "give a model (urdf) or an example")
    out = args.out or Path(args.urdf).resolve().parent / "lockwire.yaml"
    cli_line = f"lockwire start {args.urdf} --out {out}"
    try:
        result = api.start(
            args.urdf, overwrite=args.overwrite, expected_revision=args.expected_revision, out=out
        )
    except _LOAD_ERRORS as error:
        return _refusal(cli_line, 2, str(error))
    return _ok(cli_line, exit_code=0, verdict=None, payload=result)


_FREE_COMMANDS = {
    "start": plugins.ServeCommand(_handle_start, StartArgs, StartCommand),
    "starters": plugins.ServeCommand(_handle_starters, StartersArgs, StartersCommand),
    "check": plugins.ServeCommand(_handle_check, CheckArgs, CheckCommand),
    "what-if": plugins.ServeCommand(_handle_what_if, WhatIfArgs, WhatIfCommand),
    "explain-finding": plugins.ServeCommand(_handle_explain_finding, ExplainFindingArgs, ExplainFindingCommand),
    "plan": plugins.ServeCommand(_handle_plan, PlanArgs, PlanCommand),
    "plan-start": plugins.ServeCommand(_handle_plan_start, PlanStartArgs, PlanStartCommand),
    "upgrade": plugins.ServeCommand(_handle_upgrade, UpgradeArgs, UpgradeCommand),
    "describe": plugins.ServeCommand(_handle_describe, DescribeArgs, DescribeCommand),
    "declare-form": plugins.ServeCommand(_handle_declare_form, DeclareFormArgs, DeclareFormCommand),
    "report": plugins.ServeCommand(_handle_report, ReportArgs, ReportCommand),
    "page": plugins.ServeCommand(_handle_page, PageArgs, PageCommand),
    "log": plugins.ServeCommand(_handle_log, LogArgs, LogCommand),
    "diff": plugins.ServeCommand(_handle_diff, DiffArgs, DiffCommand),
    "contract-at": plugins.ServeCommand(_handle_contract_at, ContractAtArgs, ContractAtCommand),
    "declare": plugins.ServeCommand(_handle_declare, DeclareArgs, DeclareCommand),
    "batch-edit": plugins.ServeCommand(_handle_batch_edit, BatchEditArgs, BatchEditCommand),
    "add": plugins.ServeCommand(_handle_add, AddArgs, AddCommand),
    "delete": plugins.ServeCommand(_handle_delete, DeleteArgs, DeleteCommand),
    "rename": plugins.ServeCommand(_handle_rename, RenameArgs, RenameCommand),
    "review": plugins.ServeCommand(_handle_review, ReviewArgs, ReviewCommand),
    "set-witness": plugins.ServeCommand(_handle_set_witness, SetWitnessArgs, SetWitnessCommand),
    "commit": plugins.ServeCommand(_handle_commit, CommitArgs, CommitCommand),
    "findings-export": plugins.ServeCommand(
        _handle_findings_export, FindingsExportArgs, FindingsExportCommand
    ),
    "export": plugins.ServeCommand(_handle_export, ExportArgs, ExportCommand),
    "undo": plugins.ServeCommand(_handle_undo, UndoArgs, UndoCommand),
    "undo-edit": plugins.ServeCommand(_handle_undo_edit, StepArgs, UndoEditCommand),
    "redo-edit": plugins.ServeCommand(_handle_redo_edit, StepArgs, RedoEditCommand),
    "place": plugins.ServeCommand(_handle_place, PlaceArgs, PlaceCommand),
    "move": plugins.ServeCommand(_handle_move, MoveArgs, MoveCommand),
    "rotate": plugins.ServeCommand(_handle_rotate, RotateArgs, RotateCommand),
    "reparent": plugins.ServeCommand(_handle_reparent, ReparentArgs, ReparentCommand),
    "mount-shape": plugins.ServeCommand(_handle_mount_shape, MountShapeArgs, MountShapeCommand),
    "swap-preview": plugins.ServeCommand(_handle_swap_preview, SwapPreviewArgs, SwapPreviewCommand),
    "suggest-fixes": plugins.ServeCommand(_fixes.handle, _fixes.SuggestFixesArgs, _fixes.SuggestFixesCommand),
    "catalog-parts": plugins.ServeCommand(_handle_catalog_parts, CatalogPartsArgs, CatalogPartsCommand),
    "catalog-robots": plugins.ServeCommand(_handle_catalog_robots, CatalogRobotsArgs, CatalogRobotsCommand),
    "parts-match": plugins.ServeCommand(_handle_parts_match, PartsMatchArgs, PartsMatchCommand),
    "describe-system": plugins.ServeCommand(_handle_describe_system, DescribeSystemArgs, DescribeSystemCommand),
    "describe-device": plugins.ServeCommand(_handle_describe_device, DescribeDeviceArgs, DescribeDeviceCommand),
    "check-sim": plugins.ServeCommand(_handle_check_sim, CheckSimArgs, CheckSimCommand),
    "swap-apply": plugins.ServeCommand(_handle_swap_apply, SwapApplyArgs, SwapApplyCommand),
}


def commands() -> dict[str, plugins.ServeCommand]:
    """The commands this sidecar serves: the free ones, then whatever a plugin registered."""
    return {**_FREE_COMMANDS, **plugins.SERVE_COMMANDS}


def export_args_schemas(path: Path | str) -> None:
    """Write every free command's real request-argument schema (what ``/v1/hello`` lists as
    ``args_schema``) as one JSON file: the app's Assistant tests its tools against it."""
    schemas = {n: c.args.model_json_schema() for n, c in sorted(_FREE_COMMANDS.items())}
    Path(path).write_text(json.dumps(schemas, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def request_type(table: dict[str, plugins.ServeCommand] | None = None) -> Any:
    """The `/v1/run` body: a discriminated union of the table's command models, built
    when the app is, so a plugin's commands are in it and nothing else is."""
    table = commands() if table is None else table
    return Annotated[
        Union[tuple(c.command for c in table.values())], Field(discriminator="command")
    ]


_REVISION_GUARDED_COMMANDS = frozenset(
    {
        "declare",
        "batch-edit",
        "add",
        "delete",
        "rename",
        "review",
        "commit",
        "undo",
        "place",
        "move",
        "rotate",
        "reparent",
        "mount-shape",
        "swap-apply",
    }
)


def _sidecar_write_needs_revision(body: Any) -> bool:
    """The app must name the exact bytes it opened before changing them."""
    if body.command not in _REVISION_GUARDED_COMMANDS:
        return False
    return body.args.apply if body.command == "undo" else not body.args.dry_run


#: The arguments every served command only READS (a lock, a diff side, a plan, a sim model, the
#: model `start` reads). A write target (`out` of report/export/describe) is not here: its failure
#: keeps the "cannot write" line. ``start`` also reads the lock at `out` when it overwrites it.
_READ_ARGS = ("contract", "a", "b", "plan", "sim", "urdf")


def _unreadable(body: Any) -> str | None:
    """The first file the request names that is there but cannot be read, as the request named it."""
    args = getattr(body, "args", None)
    names = [getattr(args, key, None) for key in _READ_ARGS]
    if body.command == "start" and getattr(args, "overwrite", False):
        names.append(getattr(args, "out", None))
    for name in names:
        if not name:
            continue
        try:
            os.stat(name)
        except PermissionError:  # a folder on the way cannot be entered
            return str(name)
        except (OSError, ValueError):  # missing, or no file at all: the handler says so
            continue
        if not os.access(name, os.R_OK):
            return str(name)
    return None


def dispatch(body: Any, state: Any = None) -> RunReply:
    """Run one parsed request. A plugin's command gets `(body, state)`, `state` being
    the app's `app.state`; a free handler gets its `args` (`check` its whole command)."""
    try:
        if _sidecar_write_needs_revision(body) and body.args.expected_revision is None:
            return _refusal(
                f"lockwire {body.command}",
                2,
                "expected_revision is required before applying an edit; reload first",
            )
        if (cannot := _unreadable(body)) is not None:  # a refusal (exit 2), never a crash or a raw Errno
            denied = PermissionError(errno.EACCES, "Permission denied", cannot)
            return _refusal(f"lockwire {body.command}", 2, _named(denied, cannot, reading=True))
        if body.command in plugins.SERVE_COMMANDS:
            return plugins.SERVE_COMMANDS[body.command].handler(body, state)
        handler = _FREE_COMMANDS[body.command].handler
        return handler(body) if isinstance(body, CheckCommand) else handler(body.args)
    except CheckCrashed as error:  # a check, plan or report threw: a bug, never a verdict
        _ACCESS_LOG.error("crash in %s", body.command, exc_info=True)  # detail stays in the log
        return _refusal(f"lockwire {body.command}", 2, f"lockwire stopped: {error.args[0]}; this is a bug in lockwire, not a verdict")  # fmt: skip
    except Exception as error:  # noqa: BLE001 - never a traceback over the wire
        return _refusal(f"lockwire {body.command}", 2, str(error))


# ---------------------------------------------------------------------------
# The app. Bound to 127.0.0.1 only by ``lockwire serve``; every route needs the
# per-launch token, hello included.
#
# The token is checked in **middleware**, not in a route dependency, and that is
# the whole point: FastAPI reads and validates a request body *before* it solves
# a route's dependencies, so a `Depends(_auth)` guard lets an unauthenticated
# caller reach pydantic with an arbitrary body and read a 422 back. Middleware
# runs before routing, so an unauthenticated request is a 401 and nothing of it
# is ever parsed (`test_token_checked_before_body_is_parsed`).
#
# There is deliberately **no CORS middleware**: a browser page must not be able
# to reach this sidecar at all. The Host check below is the other half of that -
# without it a page on any site can point a name it owns at 127.0.0.1 (DNS
# rebinding) and the same-origin rules would let it through.

#: The only commands the robot serves (a denylist let `describe --out`,
#: `health`, `run-start` and `preflight --json` write or start jobs there). Every other
#: command, a plugin's included, stays discoverable but is refused by name. `describe` is a
#: read only without `out`.
_ROBOT_READ_COMMANDS = frozenset(
    {"starters", "check", "what-if", "plan", "declare-form", "page", "swap-preview"}
)
_HOST_ONLY_COMMANDS = frozenset({"diff", "log", "contract-at"})

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _host_is_loopback(host_header: str | None) -> bool:
    """``Host`` must name the loopback we bound. Absent is fine (a raw HTTP/1.0
    client); anything else is someone else's name."""
    if host_header is None:
        return True
    host = host_header.rsplit(":", 1)[0] if not host_header.startswith("[") else "::1"
    return host in _LOOPBACK_HOSTS


def _token_ok(offered: str | None, expected: str) -> bool:
    """Constant time, always - a length or prefix leak is a token oracle."""
    if offered is None:
        return False
    return hmac.compare_digest(offered.encode("utf-8"), expected.encode("utf-8"))


_ACCESS_LOG = logging.getLogger("lockwire.serve")


def create_app(
    token: str,
    *,
    robot: bool = False,
    policy: Callable[[Any], Any] | None = None,
) -> FastAPI:
    """The app. `policy`, if given, rewrites each parsed request before it runs (a plugin's
    server-side limits); `plugins.load()` runs first so the command union includes its commands."""
    from fastapi import FastAPI, Request  # noqa: PLC0415 - the `serve` extra
    from fastapi.responses import JSONResponse  # noqa: PLC0415

    plugins.ensure()
    table = commands()

    @asynccontextmanager
    async def lifespan(_app):  # noqa: ANN001, ANN202 - starlette's shape
        yield
        # Server stopping: tell whatever a plugin started for the app (a running job) to stop.
        for hook in app.state.shutdown_hooks:
            await asyncio.to_thread(hook)

    app = FastAPI(title="lockwire sidecar", version=__version__, lifespan=lifespan)
    app.state.token = token
    app.state.robot = robot
    app.state.shutdown_hooks = []  # a plugin's setup appends zero-argument callables
    for setup in plugins.SERVE_SETUP:
        setup(app.state)

    @app.middleware("http")
    async def guard(request: Request, call_next):  # noqa: ANN001, ANN202 - starlette's shape
        # Method, path and status only - never headers, so the token (carried
        # only in the X-Lockwire-Token header) never reaches the log,
        # on any of the three exits below.
        if not _host_is_loopback(request.headers.get("host")):
            _ACCESS_LOG.info("%s %s -> 400", request.method, request.url.path)
            return JSONResponse({"detail": "Host is not this loopback"}, status_code=400)
        if not _token_ok(request.headers.get("X-Lockwire-Token"), app.state.token):
            _ACCESS_LOG.info("%s %s -> 401", request.method, request.url.path)
            return JSONResponse({"detail": "missing or invalid X-Lockwire-Token"}, status_code=401)
        response = await call_next(request)
        _ACCESS_LOG.info("%s %s -> %s", request.method, request.url.path, response.status_code)
        return response

    @app.get("/v1/hello", response_model=HelloReply)
    def hello() -> HelloReply:
        listed = [
            CommandInfo(name=name, args_schema=entry.args.model_json_schema())
            for name, entry in table.items()
        ]
        return HelloReply(version=__version__, commands=listed)

    def run(body):  # noqa: ANN001, ANN202 - annotated below, once the union exists
        if policy is not None:
            body = policy(body)
        if app.state.robot and body.command in _HOST_ONLY_COMMANDS:
            return _refusal(
                f"lockwire {body.command}",
                2,
                f"host-only commands are not served on the robot: {body.command}",
            )
        if app.state.robot and not (
            body.command in _ROBOT_READ_COMMANDS
            or (body.command == "describe" and body.args.out is None)
        ):
            return _refusal(
                f"lockwire {body.command}",
                2,
                f"write commands are not served on the robot: {body.command}",
            )
        return dispatch(body, app.state)

    run.__annotations__ = {"body": request_type(table), "return": RunReply}
    app.post("/v1/run", response_model=RunReply)(run)
    return app


# ---------------------------------------------------------------------------
# ``lockwire serve``: bind, mint a token, print the one ready line, run until
# stdin closes (the app was force-killed) or SIGTERM (uvicorn's own handler,
# installed because this runs on the main thread).


def _watch_stdin(server: uvicorn.Server) -> None:
    """A closed stdin is the whole orphan story: no stray process survives Electron."""
    while True:
        line = sys.stdin.readline()
        if line == "":
            server.should_exit = True
            return


def _log_dir() -> Path:
    """The platform's real log location - never the cwd (a packaged app's
    working directory is wherever it happened to be launched from) and never a
    location the release checklist's uninstall promise ("only the log folder"
    survives, per the release checklist) would have to special-case.

    macOS (the only shipping platform today): ``~/Library/Logs/Lockwire`` -
    the OS's own per-app log convention, shown by Console.app and untouched by an
    app bundle's own uninstall (dragging the .app to Trash). Linux/Windows follow
    each platform's equivalent convention so the same code holds if packaging ships them;
    no third-party dependency (stdlib + environment variables only).

    ``LOCKWIRE_LOG_DIR`` overrides everything above. The test suite sets it via an
    autouse fixture (``tests/conftest.py``) so no test run - including the
    subprocess-launched ``lockwire serve`` cases - ever writes into a developer's
    real ``~/Library/Logs``.
    """
    override = os.environ.get("LOCKWIRE_LOG_DIR")
    if override:
        base = Path(override)
        base.mkdir(parents=True, exist_ok=True)
        return base
    name = "Lockwire"
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Logs" / name
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        base = base / name / "logs"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
        base = base / "lockwire" / "log"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _configure_sidecar_logging(log_dir: Path) -> Path:
    """Rotating file, stdlib only (``logging.handlers.RotatingFileHandler`` - no
    dependency, no hand-rolled rotator): a size bound and a small number of kept
    files, oldest discarded, so a long-running sidecar cannot fill a disk and a
    user who reports "it stopped working" has real files to send.

    Formats only level/time/logger/message - request logging (the ``guard``
    middleware above) passes method, path and status, never headers, so the
    per-launch token never reaches this file.
    """
    log_path = log_dir / "sidecar.log"
    handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=200_000, backupCount=5, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    _ACCESS_LOG.handlers = [handler]
    _ACCESS_LOG.setLevel(logging.INFO)
    _ACCESS_LOG.propagate = False
    return log_path


def run_server(
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    robot: bool = False,
    exit_on_stdin_close: bool = False,
    profile: str | None = None,
    required_evidence: list[str] | None = None,
) -> int:
    """Serve the sidecar; returns a process exit code (never raises for a bind refusal).

    ``exit_on_stdin_close`` is opt-in, not always-on: the Electron parent passes it
    so no sidecar outlives a force-killed app, while a human running
    ``lockwire serve`` in a terminal (or CI redirecting stdin from /dev/null)
    keeps a server that does not vanish the moment stdin is not a live pipe.
    """
    if host not in _LOOPBACK_HOSTS:
        print(f"lockwire serve refuses to bind {host!r}: loopback only", file=sys.stderr)
        return 2

    policy = None
    if profile is not None or required_evidence:
        plugins.ensure()
        try:
            if plugins.SERVE_POLICY is None:
                raise ValueError("this install has no server policy to apply")
            policy = plugins.SERVE_POLICY(profile, required_evidence)
        except ValueError as error:
            print(f"lockwire serve refused: {error}", file=sys.stderr)
            return 2
    log_path = _configure_sidecar_logging(_log_dir())
    token = secrets.token_urlsafe(32)
    import uvicorn  # noqa: PLC0415 - the `serve` extra

    app = create_app(token, robot=robot, policy=policy)
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    original_startup = server.startup

    async def startup(sockets=None) -> None:  # noqa: ANN001 - matches uvicorn's own signature
        await original_startup(sockets=sockets)
        if server.started:
            bound_port = server.servers[0].sockets[0].getsockname()[1]
            # Written straight to stdout, never through the rich console: the
            # parent parses this line, and one ANSI escape makes it unparseable.
            sys.stdout.write(
                json.dumps(
                    {
                        "lockwire": "ready",
                        "version": __version__,
                        "port": bound_port,
                        "token": token,
                        "log": str(log_path),
                    }
                )
                + "\n"
            )
            sys.stdout.flush()
            if exit_on_stdin_close:
                threading.Thread(target=_watch_stdin, args=(server,), daemon=True).start()

    server.startup = startup  # type: ignore[method-assign]
    server.run()
    return 0
