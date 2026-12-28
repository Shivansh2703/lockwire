"""lockwire declare / apply / add — the edit primitive."""

from __future__ import annotations
import datetime as dt
import difflib
import hashlib
import json
import multiprocessing
import os
import queue
import re
import shutil
import stat
import sys
import time
import tomllib
import traceback
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock
import pytest
import yaml
from typer.testing import CliRunner
from lockwire import api
from lockwire import edit
from lockwire.cli import app
from lockwire.checks import run_record_checks
from lockwire.edit import (
    Change,
    EditConflict,
    EditRefusal,
    add_entry,
    apply_changes,
    contract_revision,
    delete_entry,
    parse_value,
    propose_changes,
)
from lockwire.schema import _model_structure_hash, load_contract


runner = CliRunner()

FIXTURE = Path(__file__).parent / "fixtures" / "x500" / "contract.yaml"
LOCKED_AT = dt.date(2026, 9, 6)


def _copy(tmp_path: Path, newline: str = "\n") -> Path:
    dest = tmp_path / "contract.yaml"
    dest.write_bytes(FIXTURE.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline.encode()))
    return dest


def _assert_newline_kept(path: Path, newline: str) -> None:
    raw = path.read_bytes()
    assert raw.count(b"\n") == raw.count(newline.encode())
    assert (b"\r" in raw) == (newline == "\r\n")


def _assert_diff_confined(result, before: str, after: str) -> None:
    """The RETURNED diff must be LF-only and exactly as long as the diff of the (newline-translated) texts."""
    ref = list(difflib.unified_diff(before.splitlines(True), after.splitlines(True)))
    assert "\r" not in result.diff
    assert len(result.diff.splitlines()) == len(ref)


NEWLINES = pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _semantic_sha(path: Path) -> str:
    """The parsed contract identity deliberately ignores YAML comments/formatting."""
    return hashlib.sha256(
        json.dumps(load_contract(path).model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()


def test_propose_changes_validates_without_creating_a_writer_lock(tmp_path):
    path = _copy(tmp_path)
    before = path.read_bytes(), path.stat().st_mtime_ns

    proposal = propose_changes(
        path,
        [Change("topology/rails/rail.pm02-5v/capacity", "20 W", "spec.pdf", "Pat")],
    )

    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert not path.with_name(f".{path.name}.lock").exists()
    assert proposal.contract.rail("rail.pm02-5v").capacity.value == 20.0


def test_propose_declared_rail_capacity_enforcement_is_pure(tmp_path):
    path = _copy(tmp_path)
    before = path.read_bytes()

    proposal = propose_changes(
        path,
        [
            Change(
                "topology/rails/rail.pm02-5v/capacity_enforced_by",
                "fuse",
                "spec.pdf",
                "Pat",
            )
        ],
    )

    assert path.read_bytes() == before
    assert proposal.contract.rail("rail.pm02-5v").capacity_enforced_by == "fuse"


def test_propose_power_choices_is_pure_and_rejects_unknown_modes(tmp_path):
    path = _copy(tmp_path)
    before = path.read_bytes()
    choice_path = "devices/dev.companion.jetson-orin-nano/power/choices"

    proposal = propose_changes(path, [Change(choice_path, ["7W"], "spec.pdf", "Pat")])

    assert path.read_bytes() == before
    assert proposal.contract.device("dev.companion.jetson-orin-nano").power.choices == ["7W"]
    with pytest.raises(EditRefusal, match="entry 1"):
        apply_changes(path, [Change(choice_path, ["missing"], "spec.pdf", "Pat")])
    assert path.read_bytes() == before


def _racing_edit(
    path: str,
    revision: str,
    value: str,
    start,
    results,
    worker: int,
    fault: str | None = None,
) -> None:
    """Run one racing writer and report phases back to its owning test."""
    pid = multiprocessing.current_process().pid

    def report(phase: str, **detail: str) -> None:
        results.put({"worker": worker, "pid": pid, "phase": phase, **detail})

    original_lock = edit._contract_lock

    @contextmanager
    def traced_lock(lock_path: Path):
        report("lock_wait", path=str(lock_path))
        with original_lock(lock_path):
            report("lock_held", path=str(lock_path))
            yield

    report("started")
    start.wait()
    try:
        if fault == "crash":
            raise RuntimeError("injected child crash")
        if fault == "timeout":
            report("forced_timeout")
            time.sleep(60)
        edit._contract_lock = traced_lock
        apply_changes(
            Path(path),
            [Change("topology/rails/rail.pm02-5v/capacity", value, "spec.pdf", "Pat")],
            expected_revision=revision,
        )
    except EditConflict:
        report("outcome", value="conflict")
    except BaseException as error:
        report(
            "exception",
            type=type(error).__name__,
            message=str(error),
            traceback=traceback.format_exc(),
        )
    else:
        report("outcome", value="written")
    finally:
        edit._contract_lock = original_lock


def _worker_state(workers) -> list[dict[str, int | bool | None]]:
    return [
        {"pid": worker.pid, "exitcode": worker.exitcode, "alive": worker.is_alive()}
        for worker in workers
        if worker.pid is not None
    ]


def _reap_workers(workers) -> bool:
    """Boundedly reap only the processes this helper started."""
    for worker in workers:
        if worker.pid is not None:
            worker.join(timeout=0.2)
    for worker in workers:
        if worker.pid is not None and worker.is_alive():
            worker.terminate()
    for worker in workers:
        if worker.pid is not None and worker.is_alive():
            worker.join(timeout=0.2)
    for worker in workers:
        if worker.pid is not None and worker.is_alive():
            worker.kill()
    for worker in workers:
        if worker.pid is not None and worker.is_alive():
            worker.join(timeout=0.2)
    return all(worker.pid is None or not worker.is_alive() for worker in workers)


def _run_racing_edits(
    candidates: list[tuple[Path, str]],
    revision: str,
    *,
    faults: tuple[str | None, ...] = (),
    wait_budget: float = 90,
    fault_budget: float = 90,
    owned_workers: list | None = None,
    owned_queues: list | None = None,
) -> list[str]:
    """Collect exact child outcomes or report every observable child state."""
    context = multiprocessing.get_context("spawn")
    start, results = context.Event(), context.Queue()
    workers = [
        context.Process(
            target=_racing_edit,
            args=(
                str(path),
                revision,
                value,
                start,
                results,
                index,
                faults[index] if index < len(faults) else None,
            ),
        )
        for index, (path, value) in enumerate(candidates)
    ]
    if owned_workers is not None:
        owned_workers.extend(workers)
    if owned_queues is not None:
        owned_queues.append(results)
    reports: list[dict[str, str | int | None]] = []
    outcomes: dict[int, str] = {}
    # Short fault-control clocks begin only after the injected branch is observed.
    pending_faults = {
        index: {"timeout": "forced_timeout", "crash": "exception"}[fault]
        for index, fault in enumerate(faults[: len(workers)])
        if fault in {"timeout", "crash"}
    }
    deadline_budget = fault_budget if pending_faults else wait_budget
    deadline_kind = "fault readiness" if pending_faults else "outcome"
    failure: str | None = None
    states_before_reap: list[dict[str, int | bool | None]] = []
    try:
        for worker in workers:
            worker.start()
        start.set()
        deadline = time.monotonic() + deadline_budget
        while len(outcomes) < len(workers):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failure = f"child {deadline_kind} deadline after {deadline_budget}s"
                break
            try:
                report = results.get(timeout=remaining)
            except queue.Empty:
                failure = f"child {deadline_kind} deadline after {deadline_budget}s"
                break
            reports.append(report)
            if pending_faults.get(int(report["worker"])) == report["phase"]:
                del pending_faults[int(report["worker"])]
                if not pending_faults:
                    deadline_budget, deadline_kind = wait_budget, "outcome"
                    deadline = time.monotonic() + wait_budget
            if report["phase"] == "outcome" and int(report["worker"]) not in outcomes:
                outcomes[int(report["worker"])] = str(report["value"])
                if not pending_faults:
                    deadline = time.monotonic() + wait_budget
            elif report["phase"] == "exception":
                failure = "child exception"
                break
        if failure is None:
            for worker in workers:
                worker.join(timeout=60)
                if worker.exitcode != 0:
                    failure = "child exited non-zero"
                    break
    except BaseException as error:
        failure = f"parent exception {type(error).__name__}: {error}"
    finally:
        states_before_reap = _worker_state(workers)
        reaped = _reap_workers(workers)
        results.cancel_join_thread()
        results.close()
    if failure is not None:
        raise AssertionError(
            f"{failure}; reports={reports!r}; workers_before_reap={states_before_reap!r}; "
            f"workers_after_reap={_worker_state(workers)!r}; reaped={reaped}"
        )
    return sorted(outcomes.values())


@pytest.fixture
def scripted_race(monkeypatch):
    """Drive the actual collector with a fake clock/queue, not real wait time."""
    now, messages = [0.0], []

    def get(*, timeout):
        if messages and messages[0][0] <= now[0] + timeout:
            now[0], report = messages.pop(0)
            return report
        now[0] += timeout
        raise queue.Empty

    results = Mock()
    results.get.side_effect = get
    workers = [Mock(pid=index + 1, exitcode=0) for index in range(2)]
    for worker in workers:
        worker.is_alive.return_value = False
    context = Mock()
    context.Queue.return_value = results
    context.Process.side_effect = workers
    monkeypatch.setattr(multiprocessing, "get_context", lambda _method: context)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    # Only collection is faked here; the genuine crash/timeout controls own cleanup proof.
    monkeypatch.setattr(f"{__name__}._reap_workers", Mock(return_value=True))
    return now, messages


def test_racing_edit_each_next_outcome_gets_original_wait_budget(scripted_race):
    now, messages = scripted_race
    messages.extend(
        [
            (5, {"worker": 0, "phase": "lock_wait"}),
            (14, {"worker": 0, "phase": "outcome", "value": "written"}),
            (20, {"worker": 1, "phase": "lock_held"}),
            (28, {"worker": 1, "phase": "outcome", "value": "conflict"}),
        ]
    )

    assert _run_racing_edits([(Path("unused"), "20 W")] * 2, "unused", wait_budget=15) == [
        "conflict",
        "written",
    ]
    assert now[0] == 28


def test_racing_edit_phase_messages_do_not_extend_outcome_deadline(scripted_race):
    now, messages = scripted_race
    messages.extend(
        (at, {"worker": 0, "phase": phase})
        for at, phase in [(5, "started"), (10, "lock_wait"), (14, "lock_held")]
    )

    with pytest.raises(AssertionError, match="child outcome deadline after 15s"):
        _run_racing_edits([(Path("unused"), "20 W")] * 2, "unused", wait_budget=15)
    assert now[0] == 15


def test_racing_edit_duplicate_outcome_does_not_extend_next_deadline(scripted_race):
    now, messages = scripted_race
    messages.extend(
        [
            (5, {"worker": 0, "phase": "outcome", "value": "written"}),
            (14, {"worker": 0, "phase": "outcome", "value": "written"}),
            (21, {"worker": 1, "phase": "outcome", "value": "conflict"}),
        ]
    )

    with pytest.raises(AssertionError, match="child outcome deadline after 15s"):
        _run_racing_edits([(Path("unused"), "20 W")] * 2, "unused", wait_budget=15)
    assert now[0] == 20


def test_racing_edit_fault_clock_starts_after_observed_injection(scripted_race):
    now, messages = scripted_race
    messages.extend(
        [
            (2, {"worker": 0, "phase": "started"}),
            (5, {"worker": 1, "phase": "outcome", "value": "written"}),
            (12, {"worker": 0, "phase": "forced_timeout"}),
            (12.5, {"worker": 0, "phase": "lock_wait"}),
        ]
    )

    with pytest.raises(AssertionError, match="child outcome deadline after 1s") as raised:
        _run_racing_edits(
            [(Path("unused"), "20 W")] * 2,
            "unused",
            faults=("timeout", None),
            wait_budget=1,
        )
    assert "forced_timeout" in str(raised.value)
    assert now[0] == 13


@pytest.mark.parametrize("fault", ["timeout", "crash"])
def test_racing_edit_progress_does_not_extend_fault_readiness(scripted_race, fault):
    now, messages = scripted_race
    messages.extend(
        [
            (5, {"worker": 0, "phase": "started"}),
            (10, {"worker": 1, "phase": "outcome", "value": "written"}),
            (14, {"worker": 0, "phase": "lock_wait"}),
        ]
    )

    with pytest.raises(AssertionError, match="child fault readiness deadline after 15s"):
        _run_racing_edits(
            [(Path("unused"), "20 W")] * 2,
            "unused",
            faults=(fault, None),
            wait_budget=1,
            fault_budget=15,
        )
    assert now[0] == 15


def test_expected_revision_refuses_a_stale_second_edit_without_touching_first_bytes(tmp_path):
    path = _copy(tmp_path)
    revision = contract_revision(path)
    apply_changes(
        path,
        [Change("topology/rails/rail.pm02-5v/capacity", "20 W", "spec.pdf", "Pat")],
        expected_revision=revision,
    )
    first_bytes = path.read_bytes()
    with pytest.raises(EditConflict, match="reload"):
        apply_changes(
            path,
            [Change("topology/rails/rail.pm02-5v/capacity", "21 W", "spec.pdf", "Pat")],
            expected_revision=revision,
        )
    assert path.read_bytes() == first_bytes


def test_raw_revision_conflicts_after_comment_only_change_with_same_semantic_contract(tmp_path):
    path = _copy(tmp_path)
    revision = contract_revision(path)
    semantic = _semantic_sha(path)
    path.write_bytes(b"# formatting-only change\n" + path.read_bytes())

    assert contract_revision(path) != revision
    assert _semantic_sha(path) == semantic
    unchanged = path.read_bytes()
    with pytest.raises(EditConflict, match="reload"):
        apply_changes(
            path,
            [Change("topology/rails/rail.pm02-5v/capacity", "20 W", "spec.pdf", "Pat")],
            expected_revision=revision,
        )
    assert path.read_bytes() == unchanged


def test_concurrent_processes_with_one_revision_cannot_both_write(tmp_path):
    path = _copy(tmp_path)
    revision = contract_revision(path)
    outcomes = _run_racing_edits([(path, "20 W"), (path, "21 W")], revision, wait_budget=90)

    assert outcomes == ["conflict", "written"]


def test_symlink_and_target_share_one_writer_lock_and_preserve_the_alias(tmp_path):
    path = _copy(tmp_path)
    alias = tmp_path / "alias.yaml"
    alias.symlink_to(path.name)
    revision = contract_revision(path)
    outcomes = _run_racing_edits([(path, "20 W"), (alias, "21 W")], revision, wait_budget=90)

    assert outcomes == ["conflict", "written"]
    assert alias.is_symlink()
    assert alias.read_bytes() == path.read_bytes()
    assert "spec.pdf" in path.read_text(encoding="utf-8")
    assert str(tmp_path) not in path.read_text(encoding="utf-8")


def test_racing_edit_child_crash_reports_traceback_and_reaps_owned_worker(tmp_path):
    path = _copy(tmp_path)
    workers, queues = [], []
    try:
        with pytest.raises(AssertionError) as raised:
            _run_racing_edits(
                [(path, "20 W"), (path, "21 W")],
                contract_revision(path),
                faults=("crash", None),
                wait_budget=1,
                owned_workers=workers,
                owned_queues=queues,
            )
        actual_states = _worker_state(workers)
    finally:
        _reap_workers(workers)
        for result in queues:
            result.cancel_join_thread()
            result.close()

    message = str(raised.value)
    assert "child exception" in message
    assert "RuntimeError" in message
    assert "injected child crash" in message
    assert "reaped=True" in message
    assert all(
        state["pid"] is not None and state["exitcode"] is not None and not state["alive"]
        for state in actual_states
    )


def test_racing_edit_child_timeout_reports_phases_and_reaps_owned_worker(tmp_path):
    path = _copy(tmp_path)
    workers, queues = [], []
    try:
        with pytest.raises(AssertionError) as raised:
            _run_racing_edits(
                [(path, "20 W"), (path, "21 W")],
                contract_revision(path),
                faults=("timeout", None),
                wait_budget=1,
                owned_workers=workers,
                owned_queues=queues,
            )
        actual_states = _worker_state(workers)
    finally:
        _reap_workers(workers)
        for result in queues:
            result.cancel_join_thread()
            result.close()

    message = str(raised.value)
    assert "child outcome deadline after 1s" in message
    assert "forced_timeout" in message
    assert "reaped=True" in message
    assert all(
        state["pid"] is not None and state["exitcode"] is not None and not state["alive"]
        for state in actual_states
    )


def _edit_once(path: Path) -> None:
    apply_changes(
        path,
        [Change("topology/rails/rail.pm02-5v/capacity", "20 W", "spec.pdf", "Pat")],
        expected_revision=contract_revision(path),
    )


def test_a_lock_folder_that_is_a_link_refuses_the_write_and_writes_nothing(tmp_path, monkeypatch):
    path = _copy(tmp_path)
    before = path.read_bytes()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "tmp").mkdir()
    (tmp_path / "tmp" / "lockwire-locks").symlink_to(elsewhere)
    monkeypatch.setattr(edit.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    with pytest.raises(EditRefusal, match=r"lockwire-locks is a link"):
        _edit_once(path)
    assert path.read_bytes() == before and list(elsewhere.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="Windows chmod sets only the read-only bit")
def test_a_lock_folder_with_looser_permissions_is_tightened_to_0700(tmp_path, monkeypatch):
    path = _copy(tmp_path)
    (tmp_path / "tmp").mkdir()
    folder = tmp_path / "tmp" / "lockwire-locks"
    folder.mkdir()
    folder.chmod(0o777)
    monkeypatch.setattr(edit.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    _edit_once(path)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_a_lock_folder_owned_by_another_user_is_not_trusted():
    # Another owner cannot be made without root, so the decision is tested on a stand-in stat.
    def fake(mode: int, uid: int) -> os.stat_result:
        return os.stat_result((mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))

    assert edit._lock_folder_problem(fake(stat.S_IFDIR | 0o700, 1000), 1000) is None
    assert "another user" in edit._lock_folder_problem(fake(stat.S_IFDIR | 0o700, 0), 1000)
    assert "link" in edit._lock_folder_problem(fake(stat.S_IFLNK | 0o777, 1000), 1000)


def test_pre_replace_failure_preserves_the_original_bytes(tmp_path, monkeypatch):
    path = _copy(tmp_path)
    before = path.read_bytes()

    def fail_replace(_source, _target):
        raise OSError("injected pre-replace failure")

    monkeypatch.setattr(edit.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected pre-replace failure"):
        apply_changes(
            path,
            [Change("topology/rails/rail.pm02-5v/capacity", "20 W", "spec.pdf", "Pat")],
            expected_revision=contract_revision(path),
        )
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "writer",
    ("changes", "review", "add_rail", "add_model", "add_battery"),
)
def test_distinct_edit_writers_preserve_original_bytes_when_replace_fails(
    tmp_path, monkeypatch, writer
):
    """Each writer reaches the one replace without losing the contract's bytes."""
    path = _copy(tmp_path)
    before = path.read_bytes()
    destinations = []

    def fail_replace(source, target):
        destinations.append(Path(target))
        raise OSError("injected contract replace failure")

    monkeypatch.setattr(edit.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected contract replace failure"):
        if writer == "changes":
            apply_changes(
                path,
                [Change("topology/rails/rail.pm02-5v/capacity", "20 W", "spec.pdf", "Pat")],
                expected_revision=contract_revision(path),
            )
        elif writer == "review":
            edit.apply_review(
                path,
                "topology/rails/rail.pm02-5v/capacity",
                "approved",
                witness="Pat",
                expected_revision=contract_revision(path),
            )
        elif writer == "add_rail":
            add_entry(
                path,
                "rail",
                {"id": "rail.pre-replace", "voltage": "5 V", "capacity": "10 W"},
                source="spec.pdf",
                witness="Pat",
                expected_revision=contract_revision(path),
            )
        elif writer == "add_model":
            add_entry(
                path,
                "model",
                {"id": "mdl.new", "family": "fam.camera.stereo"},
                source="spec.pdf",
                witness="Pat",
                expected_revision=contract_revision(path),
            )
        else:
            add_entry(
                path,
                "battery",
                {"capacity": "932.4 Wh", "nominal_voltage": "25.9 V"},
                source="spec.pdf",
                witness="Pat",
                expected_revision=contract_revision(path),
            )

    assert path.read_bytes() == before
    assert destinations == [path]
    assert not list(path.parent.glob(f".{path.name}.*.tmp"))


def test_invalid_edit_with_current_revision_preserves_original_bytes(tmp_path):
    path = _copy(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal):
        apply_changes(
            path,
            [Change("not/a/contract/path", "20 W", "spec.pdf", "Pat")],
            expected_revision=contract_revision(path),
        )
    assert path.read_bytes() == before


def _comment_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip().startswith("#")]


def _assert_only_data_lines_touched(before: str, after: str) -> None:
    """No comment line is inserted, removed or rewritten by the edit."""
    matcher = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines())
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for line in before.splitlines()[i1:i2] + after.splitlines()[j1:j2]:
            assert not line.strip().startswith("#"), f"comment line touched: {line!r}"


def _changed_lines(before: str, after: str) -> list[str]:
    """Lines a byte-diff actually touches — genuinely differing content only.

    A naive `unified_diff`/opcode count over-reports: a short unchanged line
    (e.g. a bare ``provenance:`` header) sandwiched between two edited lines
    gets swept into the same 'replace' block as both a deletion and an
    insertion even though its text is identical on both sides. Walking a
    'replace' block position-by-position and only counting pairs whose text
    actually differs gives the true confined-edit count.
    """
    # a write moves an older lock to 0.9: the version line and the end line are asserted on their own
    # (test_lockfile_end_*), so they are not counted as touched here
    def _body(text):
        return [x for x in text.splitlines() if not x.startswith("schema_version:") and x != "lockfile_end: complete"]

    b, a = _body(before), _body(after)
    matcher = difflib.SequenceMatcher(None, b, a)
    touched: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            for k in range(max(i2 - i1, j2 - j1)):
                old = b[i1 + k] if i1 + k < i2 else None
                new = a[j1 + k] if j1 + k < j2 else None
                if old != new:
                    touched += [line for line in (old, new) if line is not None]
        else:  # delete / insert
            touched += b[i1:i2] + a[j1:j2]
    return touched


# ---------------------------------------------------------------- parse_value


def test_parse_value_bare_number():
    assert parse_value("42", field_name="efficiency") == 42


def test_parse_value_quantity_string():
    assert parse_value("18 W", field_name="capacity") == {"value": 18.0, "unit": "W"}


def test_parse_value_mount_xyz_triple_space_form():
    assert parse_value("0.12 0 0.05 m", field_name="mount_xyz") == [
        {"value": 0.12, "unit": "m"},
        {"value": 0.0, "unit": "m"},
        {"value": 0.05, "unit": "m"},
    ]


def test_parse_value_mount_xyz_triple_bracket_form():
    assert parse_value("[0.12, 0, 0.05] m", field_name="mount_xyz") == parse_value(
        "0.12 0 0.05 m", field_name="mount_xyz"
    )


def test_parse_value_bool_and_string():
    assert parse_value("true", field_name="x") is True
    assert parse_value('"hello world"', field_name="x") == "hello world"


def test_parse_value_unknown_unit_refused():
    with pytest.raises(EditRefusal):
        parse_value("18 zorp", field_name="capacity")


# ---------------------------------------------------------------- declare (one change)


def test_declare_creates_mount_xyz_keeps_comments(tmp_path):
    contract_path = _copy(tmp_path)
    before_text = contract_path.read_text(encoding="utf-8")

    result = apply_changes(
        contract_path,
        [
            Change(
                path="devices/dev.flight-controller.pixhawk-6c/physical/mount_xyz",
                value="0.12 0 0.05 m",
                source="hand measurement",
                witness="w1",
                note="mounted at frame center",
                locked_at=LOCKED_AT,
            )
        ],
    )
    assert result.written
    after_text = contract_path.read_text(encoding="utf-8")

    assert _comment_lines(before_text) == _comment_lines(after_text)
    _assert_only_data_lines_touched(before_text, after_text)

    contract = load_contract(contract_path)
    device = contract.device("dev.flight-controller.pixhawk-6c")
    assert device.physical.mount_xyz is not None
    assert [q.value for q in device.physical.mount_xyz] == [0.12, 0.0, 0.05]
    # the device already had provenance (for its mass) — kept, not overwritten
    assert device.provenance.witness == "w0"
    assert (
        "docs.holybro.com/autopilot/pixhawk-6c/technical-specification" in device.provenance.source
    )
    assert "hand measurement" in device.provenance.source
    assert device.provenance.locked_at == LOCKED_AT
    assert "mounted at frame center" in device.provenance.note


def test_a_config_supplied_witness_default_is_marked(monkeypatch, tmp_path):
    """An OMITTED --witness (None) falls back to the per-machine config
    value, and the fallback is marked "(default)" — an explicit name is not.

    Named to match this change's accept line (``-k witness_default``) and its
    own mutation bite: stop appending the mark and this test goes red.
    This is the omission case that must not regress.
    """
    from lockwire.edit import resolve_witness

    config = tmp_path / "config.toml"
    config.write_text('witness = "Priya"\n', encoding="utf-8")
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(config))
    assert resolve_witness(None) == "Priya (default)"
    assert resolve_witness("Alice") == "Alice"


def test_resolve_witness_explicit_empty_string_is_refused_not_defaulted(monkeypatch, tmp_path):
    """An OMITTED --witness takes the config
    default (see test_a_config_supplied_witness_default_is_marked),
    but an EXPLICIT ``--witness ""`` is a different act — the caller
    deliberately passed nothing, so it must not silently be attributed a
    default witness. Refused with the existing blank-witness wording,
    before the config default is ever consulted.
    """
    from lockwire.edit import EditRefusal, resolve_witness

    config = tmp_path / "config.toml"
    config.write_text('witness = "Priya"\n', encoding="utf-8")
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(config))
    with pytest.raises(EditRefusal, match=r"--witness is missing"):
        resolve_witness("")
    with pytest.raises(EditRefusal, match=r"--witness is missing"):
        resolve_witness("  ")
    # omission (None) is unaffected by this refusal and still gets the default.
    assert resolve_witness(None) == "Priya (default)"


def test_resolve_witness_no_config_falls_through_to_blank(monkeypatch, tmp_path):
    """No config file at the (overridden) path: no default, same refusal as today."""
    from lockwire.edit import resolve_witness

    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(tmp_path / "does-not-exist.toml"))
    assert resolve_witness(None) == ""


def test_resolve_witness_rejects_you_and_assistant_name_as_default(monkeypatch, tmp_path):
    """A bad config default (blank, 'you', an assistant name) must not bypass
    validate_witness's bar under the "(default)" mark — it falls through to
    the same refusal a missing default gets.
    """
    from lockwire.edit import resolve_witness

    config = tmp_path / "config.toml"
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(config))
    for bad in ("you", "Claude", "  ", ""):
        config.write_text(f'witness = "{bad}"\n', encoding="utf-8")
        assert resolve_witness(None) == ""


_NO_PROVENANCE_FIXTURE = """schema_version: "0.3"
robot:
  name: witnessbot
families:
  - id: fam.plain
    name: Plain
device_models:
  - id: mdl.plain
    family: fam.plain
devices:
  - id: dev.plain.one
    model: mdl.plain
    owner: test
budgets: []
"""


def test_declare_cli_uses_config_default_witness_marked_on_all_surfaces(monkeypatch, tmp_path):
    """A first declare on a device with no prior provenance —
    so ``_stamp_provenance`` takes its fresh-block branch and writes
    ``prov["witness"]`` outright, rather than the existing-block branch that
    keeps an old witness and only appends the new one to the note (see
    ``test_declare_creates_mount_xyz_keeps_comments`` for that other branch,
    unrelated to this change) — comes back marked "(default)" both in the file
    itself and on the per-device reference page (``describe_device`` — the
    other surface that exists in this tree today; ``blame`` echoes the
    identical string once the shared wording lands).
    """
    from lockwire.describe import describe_device

    contract_path = tmp_path / "contract.yaml"
    contract_path.write_text(_NO_PROVENANCE_FIXTURE, encoding="utf-8")
    config = tmp_path / "config.toml"
    config.write_text('witness = "Priya"\n', encoding="utf-8")
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(config))

    result = runner.invoke(
        app,
        [
            "declare",
            str(contract_path),
            "devices/dev.plain.one/physical/mass",
            "20 g",
            "--source",
            "s",
        ],
    )
    assert result.exit_code == 0, result.output

    contract = load_contract(contract_path)
    device = contract.device("dev.plain.one")
    assert device.provenance is not None
    assert device.provenance.witness == "Priya (default)"

    page = describe_device(contract, device)
    assert "Priya (default)" in page


def test_declare_cli_negative_value_says_to_put_dashes_before_it(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_text(_NO_PROVENANCE_FIXTURE, encoding="utf-8")
    path = "devices/dev.plain.one/physical/mass"
    flags = ["--source", "s", "--witness", "w"]
    refused = runner.invoke(app, ["declare", str(contract_path), path, "-0.5", *flags])
    assert refused.exit_code == 2
    assert "Put -- before a negative value" in refused.output
    assert "No such option" not in refused.output
    other = runner.invoke(app, ["declare", str(contract_path), path, "1", "--bogus", *flags])
    assert "No such option: --bogus" in other.output  # other options parse as before
    typed = runner.invoke(app, ["declare", str(contract_path), path, *flags, "--", "-0.5"])
    assert "No such option" not in typed.output


def test_declare_negative_hint_only_when_the_negative_value_was_rejected(tmp_path):
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_text(_NO_PROVENANCE_FIXTURE, encoding="utf-8")
    path = "devices/dev.plain.one/physical/mass"
    flags = ["--source", "s", "--witness", "w"]
    for value in ("-0.5", "-5", "-.5"):
        said = runner.invoke(app, ["declare", str(contract_path), path, value, *flags]).output
        assert f"{value} reads as an option" in said, value
    typo = runner.invoke(
        app, ["declare", str(contract_path), path, "3", "--bogus", "--note", "-2", *flags]
    )
    assert "No such option: --bogus" in typo.output and "reads as an option" not in typo.output
    fine = runner.invoke(app, ["declare", str(contract_path), path, "3 g", "--note", "-2", *flags])
    assert fine.exit_code == 0, fine.output


def test_declare_help_exits_0_and_the_fix_names_no_private_click():
    import inspect

    from lockwire import cli

    helped = runner.invoke(app, ["declare", "--help"])
    assert helped.exit_code == 0 and "Declare one fact" in helped.output
    assert "_click" not in inspect.getsource(cli._DeclareCommand)


def test_declare_cli_refuses_explicit_empty_witness_even_with_config_default(monkeypatch, tmp_path):
    """End-to-end: ``lockwire declare --witness ""`` refuses, exit 2,
    nothing written — even though a config default exists and an OMITTED
    --witness on the same contract would succeed via it.
    """
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_text(_NO_PROVENANCE_FIXTURE, encoding="utf-8")
    config = tmp_path / "config.toml"
    config.write_text('witness = "Priya"\n', encoding="utf-8")
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(config))
    before = _sha(contract_path)

    result = runner.invoke(
        app,
        [
            "declare",
            str(contract_path),
            "devices/dev.plain.one/physical/mass",
            "20 g",
            "--source",
            "s",
            "--witness",
            "",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--witness is missing" in " ".join(result.output.split())
    assert _sha(contract_path) == before


def test_declare_refuses_without_witness(tmp_path):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="witness"):
        apply_changes(
            contract_path,
            [
                Change(
                    path="topology/rails/rail.pm02-5v/capacity",
                    value="18 W",
                    source="s",
                    witness="",
                )
            ],
        )
    assert _sha(contract_path) == before


def test_witness_refuses_you(tmp_path):
    """'you' is not a witness — it names no one."""
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="witness"):
        apply_changes(
            contract_path,
            [
                Change(
                    path="topology/rails/rail.pm02-5v/capacity",
                    value="18 W",
                    source="test",
                    witness="you",
                )
            ],
        )
    assert _sha(contract_path) == before


def test_witness_refuses_assistant_name(tmp_path):
    """An assistant's own name is not a human witness."""
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="witness"):
        apply_changes(
            contract_path,
            [
                Change(
                    path="topology/rails/rail.pm02-5v/capacity",
                    value="18 W",
                    source="test",
                    witness="Claude",
                )
            ],
        )
    assert _sha(contract_path) == before


def test_add_entry_refuses_you(tmp_path):
    """Add_entry's witness check refuses 'you' the same as declare/apply."""
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="witness"):
        add_entry(
            contract_path,
            "rail",
            {"id": "rail.new-unknown-v", "capacity": "10 W"},
            source="new PDB",
            witness="you",
        )
    assert _sha(contract_path) == before


def test_declare_refuses_value_schema_rejects(tmp_path):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal):
        apply_changes(
            contract_path,
            [
                Change(
                    path="topology/rails/rail.pm02-5v/capacity",
                    value="18 g",  # mass unit on a power field — dimension mismatch
                    source="s",
                    witness="w1",
                )
            ],
        )
    assert _sha(contract_path) == before


def test_declare_dry_run_writes_nothing(tmp_path):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    result = apply_changes(
        contract_path,
        [
            Change(
                path="topology/rails/rail.pm02-5v/capacity",
                value="18 W",
                source="s",
                witness="w1",
            )
        ],
        dry_run=True,
    )
    assert not result.written
    assert result.diff
    assert _sha(contract_path) == before


# ---------------------------------------------------------------- apply (many changes)


def test_apply_atomic_second_entry_bad_names_it(tmp_path):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    changes = [
        Change(
            path="topology/rails/rail.pm02-5v/capacity", value="18 W", source="s1", witness="w1"
        ),
        Change(
            path="topology/rails/rail.servo-motor/capacity",
            value="18 zorp",  # unknown unit — entry 2 is deliberately bad
            source="s2",
            witness="w2",
        ),
        Change(
            path="topology/rails/rail.pixhawk-telem1-5v/capacity",
            value="7.8 W",
            source="s3",
            witness="w3",
        ),
    ]
    with pytest.raises(EditRefusal, match=r"entry 2"):
        apply_changes(contract_path, changes)
    assert _sha(contract_path) == before


def test_apply_dry_run_refuses_a_negative_mass(tmp_path):
    """apply --dry-run must refuse a negative mass, not exit 0."""
    contract_path = _copy(tmp_path)
    before = contract_path.read_bytes()
    changes_file = tmp_path / "changes.yaml"
    changes_file.write_text(
        "- path: devices/dev.camera.oak-d-lite/physical/mass\n"
        "  value: -1 g\n"
        "  source: s1\n"
        "  witness: w1\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["apply", str(contract_path), str(changes_file), "--dry-run"])
    assert result.exit_code == 2, result.output
    assert "entry 1" in result.output
    assert contract_path.read_bytes() == before


def test_apply_three_good_changes_one_atomic_write(tmp_path):
    contract_path = _copy(tmp_path)
    changes = [
        Change(
            path="topology/rails/rail.pm02-5v/capacity", value="18 W", source="s1", witness="w1"
        ),
        Change(
            path="devices/dev.camera.oak-d-lite/power/draw",
            value="4 W",
            source="s2",
            witness="w2",
        ),
        Change(
            path="devices/dev.flight-controller.pixhawk-6c/physical/mount_xyz",
            value="0.1 0 0.02 m",
            source="s3",
            witness="w3",
        ),
    ]
    result = apply_changes(contract_path, changes)
    assert result.written
    assert len([x for x in result.lines if not x.startswith("format moved")]) == 3  # the fixture is a 0.2 lock
    assert result.diff.count("--- ") == 1  # one combined diff, not three

    contract = load_contract(contract_path)
    assert contract.rail("rail.pm02-5v").capacity.value == 18.0
    assert contract.device("dev.camera.oak-d-lite").power.draw.value == 4.0
    assert contract.device("dev.flight-controller.pixhawk-6c").physical.mount_xyz is not None


def test_apply_can_build_a_missing_physical_block_from_three_facts(tmp_path):
    """The camera has no `physical` block at all; apply builds one, atomically."""
    contract_path = _copy(tmp_path)
    contract = load_contract(contract_path)
    assert contract.device("dev.camera.oak-d-lite").physical is None

    changes = [
        Change(
            path="devices/dev.camera.oak-d-lite/physical/mass",
            value="80 g",
            source="s1",
            witness="w1",
        ),
        Change(
            path="devices/dev.camera.oak-d-lite/physical/mount_frame",
            value="x500_frame",
            source="s1",
            witness="w1",
        ),
        Change(
            path="devices/dev.camera.oak-d-lite/physical/mount_xyz",
            value="0.15 0 -0.02 m",
            source="s1",
            witness="w1",
        ),
    ]
    result = apply_changes(contract_path, changes)
    assert result.written
    contract = load_contract(contract_path)
    physical = contract.device("dev.camera.oak-d-lite").physical
    assert physical.mass.value == 80.0
    assert physical.mount_frame == "x500_frame"
    assert physical.mount_xyz is not None


# ---------------------------------------------------------------- add device|rail|bus


def test_add_rail(tmp_path):
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "rail",
        {"id": "rail.new-5v", "voltage": "5 V", "capacity": "10 W"},
        source="new PDB",
        witness="w1",
    )
    assert result.written
    contract = load_contract(contract_path)
    rail = contract.rail("rail.new-5v")
    assert rail is not None
    assert rail.capacity.value == 10.0
    assert rail.provenance.witness == "w1"


def test_add_device_with_existing_rail_reference(tmp_path):
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "device",
        {
            "id": "dev.sensor.new",
            "model": "mdl.camera.oak-d-lite",
            "owner": "perception",
            "power_rail": "rail.pm02-5v",
            "power_draw": "2 W",
        },
        source="new sensor",
        witness="w1",
    )
    assert result.written
    contract = load_contract(contract_path)
    device = contract.device("dev.sensor.new")
    assert device is not None
    assert device.power.rail == "rail.pm02-5v"


def test_add_device_unknown_rail_refused(tmp_path):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="unknown rail"):
        add_entry(
            contract_path,
            "device",
            {
                "id": "dev.sensor.new",
                "model": "mdl.camera.oak-d-lite",
                "owner": "perception",
                "power_rail": "rail.does-not-exist",
                "power_draw": "2 W",
            },
            source="s",
            witness="w1",
        )
    assert _sha(contract_path) == before


@pytest.mark.parametrize("bad", ["0x10 V", "Infinity V", "twelve volts", "'12 V'", "true"])
def test_quantity_field_refuses_text(tmp_path, bad):
    path = _copy(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match='voltage must be a number with a unit, like "12 V"'):
        add_entry(
            path, "rail", {"id": "r.x", "voltage": bad, "capacity": "10 W"}, source="s", witness="w"
        )
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("good", "volts"), [("12 V", 12.0), ("7.4 V", 7.4), ("12V", 12.0), ("1e3 V", 1000.0)]
)
def test_quantity_field_stores_a_quantity(tmp_path, good, volts):
    path = _copy(tmp_path)
    add_entry(
        path, "rail", {"id": "r.x", "voltage": good, "capacity": "10 W"}, source="s", witness="w"
    )
    assert (
        rail := load_contract(path).rail("r.x")
    ).voltage.value == volts and rail.voltage.unit == "V"


def test_add_rail_without_voltage_is_accepted(tmp_path):
    """Voltage is optional on a rail — capacity alone still describes it."""
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "rail",
        {"id": "rail.new-unknown-v", "capacity": "10 W"},
        source="new PDB",
        witness="w1",
    )
    assert result.written  # bites requiring --voltage
    contract = load_contract(contract_path)
    rail = contract.rail("rail.new-unknown-v")
    assert rail is not None
    assert rail.voltage is None
    assert rail.capacity.value == 10.0


def test_add_device_rail_without_draw_is_accepted(tmp_path):
    """A device may declare a rail with no draw — an unknown consumer."""
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "device",
        {
            "id": "dev.sensor.new",
            "model": "mdl.camera.oak-d-lite",
            "owner": "perception",
            "power_rail": "rail.pm02-5v",
        },
        source="new sensor",
        witness="w1",
    )
    assert result.written  # bites requiring --draw
    contract = load_contract(contract_path)
    device = contract.device("dev.sensor.new")
    assert device.power.rail == "rail.pm02-5v"
    assert device.power.draw is None


def test_add_device_power_draw_without_rail_is_refused(tmp_path):
    contract_path = _copy(tmp_path)
    with pytest.raises(EditRefusal, match="needs --rail"):
        add_entry(
            contract_path,
            "device",
            {
                "id": "dev.sensor.new",
                "model": "mdl.camera.oak-d-lite",
                "owner": "perception",
                "power_draw": "2 W",
            },
            source="s",
            witness="w1",
        )


def test_add_device_mass_without_mount_frame_is_accepted(tmp_path):
    """Mass and mount_frame are independently optional."""
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "device",
        {
            "id": "dev.sensor.new",
            "model": "mdl.camera.oak-d-lite",
            "owner": "perception",
            "physical_mass": "25 g",
        },
        source="new sensor",
        witness="w1",
    )
    assert result.written  # bites requiring --mount-frame
    contract = load_contract(contract_path)
    device = contract.device("dev.sensor.new")
    assert device.physical.mass.value == 25.0
    assert device.physical.mount_frame is None


def test_add_refuses_duplicate_id(tmp_path):
    contract_path = _copy(tmp_path)
    with pytest.raises(EditRefusal, match="already exists"):
        add_entry(
            contract_path,
            "rail",
            {"id": "rail.pm02-5v", "voltage": "5 V", "capacity": "10 W"},
            source="s",
            witness="w1",
        )


def test_add_device_unknown_model_refused(tmp_path):
    """Regression: `add device` must refuse an
    undeclared model id, the same posture as an undeclared rail/bus — before
    this fix `add device` accepted any --model string and `check` was the
    only place 16 dangling model references ever surfaced.
    """
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="model 'mdl\\.does-not-exist' is not declared"):
        add_entry(
            contract_path,
            "device",
            {"id": "dev.sensor.new", "model": "mdl.does-not-exist", "owner": "perception"},
            source="s",
            witness="w1",
        )
    assert _sha(contract_path) == before


# ---------------------------------------------------------------- add family|model|budget


def test_add_family(tmp_path):
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "family",
        {"id": "fam.new", "name": "New family"},
        source="s",
        witness="w1",
    )
    assert result.written
    contract = load_contract(contract_path)
    assert contract.family("fam.new").name == "New family"


def test_add_model_refuses_undeclared_family(tmp_path):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="family 'fam\\.does-not-exist' is not declared"):
        add_entry(
            contract_path,
            "model",
            {"id": "mdl.new", "family": "fam.does-not-exist"},
            source="s",
            witness="w1",
        )
    assert _sha(contract_path) == before


def test_add_model_rejects_stale_raw_revision_without_writing(tmp_path):
    path = _copy(tmp_path)
    revision = contract_revision(path)
    path.write_bytes(b"# another edit landed first\n" + path.read_bytes())
    before = path.read_bytes()
    with pytest.raises(EditConflict, match="reload"):
        add_entry(
            path,
            "model",
            {"id": "mdl.new", "family": "fam.camera.stereo"},
            source="spec.pdf",
            witness="Pat",
            expected_revision=revision,
        )
    assert path.read_bytes() == before


def test_add_model(tmp_path):
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "model",
        {
            "id": "mdl.new",
            "family": "fam.flight-controller.autopilot",
            "input_voltage_min": "7 V",
            "input_voltage_max": "51 V",
        },
        source="SPECS.md#power-module",
        witness="w1",
    )
    assert result.written
    contract = load_contract(contract_path)
    model = contract.device_model("mdl.new")
    assert model.family == "fam.flight-controller.autopilot"
    assert model.input_voltage_range.min.value == 7.0
    assert model.provenance.witness == "w1"


def test_add_budget_refuses_undeclared_rail(tmp_path):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="unknown rail"):
        add_entry(
            contract_path,
            "budget",
            {
                "id": "bud.new",
                "budget_kind": "rail_power",
                "rail": "rail.does-not-exist",
                "limit": "10 W",
                "owner": "power-integration",
            },
            source="s",
            witness="w1",
        )
    assert _sha(contract_path) == before


def test_add_budget(tmp_path):
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "budget",
        {
            "id": "bud.new-5v",
            "budget_kind": "rail_power",
            "rail": "rail.pm02-5v",
            "limit": "10 W",
            "owner": "power-integration",
        },
        source="s",
        witness="w1",
    )
    assert result.written
    contract = load_contract(contract_path)
    budget = next(b for b in contract.budgets if b.id == "bud.new-5v")
    assert budget.rail == "rail.pm02-5v"
    assert budget.limit.value == 10.0


def test_one_submit_writes_one_witness_line(tmp_path):
    """`add device` with a new --family and --model creates all
    three records in one write, and the file carries the witness's name
    exactly once — the family and model provenance created *because of* this
    device point at it instead of repeating the witness (anchored, not parity:
    the expected values below are literal, not derived from a second run).
    """
    contract_path = _copy(tmp_path)
    result = api.add(
        contract_path,
        "device",
        id="dev.camera.oakd-lite-2",
        family="fam.camera.depth",
        model="mdl.camera.oak-d-lite-2",
        owner="perception",
        source="datasheets/oakd-lite.pdf",
        witness="Maya Chen",
    )
    assert result["written"]
    text = contract_path.read_text(encoding="utf-8")
    assert text.count("Maya Chen") == 1
    contract = load_contract(contract_path)
    assert contract.family("fam.camera.depth").name == "Camera Depth"
    assert contract.family("fam.camera.depth").provenance.witness != "Maya Chen"
    assert contract.device_model("mdl.camera.oak-d-lite-2").provenance.witness != "Maya Chen"
    device = contract.device("dev.camera.oakd-lite-2")
    assert device.provenance.witness == "Maya Chen"
    assert device.provenance.source == "datasheets/oakd-lite.pdf"
    assert len([x for x in result["lines"] if not x.startswith("format moved")]) == 3


def test_one_submit_refuses_existing_model_from_different_family_without_writing(tmp_path):
    path = _copy(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="belongs to family 'fam.camera.stereo'"):
        add_entry(
            path,
            "device",
            {
                "id": "dev.camera.other-family",
                "family": "fam.camera.depth-new",
                "model": "mdl.camera.oak-d-lite",
                "owner": "perception",
            },
            source="datasheets/camera.pdf",
            witness="Maya Chen",
            expected_revision=contract_revision(path),
        )
    assert path.read_bytes() == before
    assert not path.with_name(path.name + ".bak").exists()


def test_device_is_never_written_without_its_family(tmp_path):
    """A test's name is a claim: every device this call writes must
    reference a family that exists in the SAME file — never a dangling
    reference to a family the batch writer skipped or wrote out of order."""
    contract_path = _copy(tmp_path)
    add_entry(
        contract_path,
        "device",
        {
            "id": "dev.camera.oakd-lite-3",
            "family": "fam.camera.depth-2",
            "model": "mdl.camera.oak-d-lite-3",
            "owner": "perception",
        },
        source="s",
        witness="w1",
    )
    contract = load_contract(contract_path)
    device = contract.device("dev.camera.oakd-lite-3")
    model = contract.device_model(device.model)
    assert contract.family(model.family) is not None


def test_a_failed_third_record_leaves_the_file_byte_identical(tmp_path):
    """The device id already exists, so the third record (the device) fails
    after the family and model would have been built — the whole submit is
    one transaction: nothing lands, not even the two records that were fine.
    """
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="already exists"):
        add_entry(
            contract_path,
            "device",
            {
                "id": "dev.camera.oak-d-lite",  # already in the x500 fixture
                "family": "fam.camera.depth-3",
                "model": "mdl.camera.oak-d-lite-4",
                "owner": "perception",
            },
            source="s",
            witness="w1",
        )
    assert _sha(contract_path) == before
    contract = load_contract(contract_path)
    assert contract.family("fam.camera.depth-3") is None  # never landed either


def test_an_absolute_source_path_is_refused(tmp_path):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="cannot travel with the lockfile"):
        add_entry(
            contract_path,
            "device",
            {
                "id": "dev.camera.oakd-lite-5",
                "family": "fam.camera.depth-4",
                "model": "mdl.camera.oak-d-lite-5",
                "owner": "perception",
            },
            source="/etc/passwd",
            witness="w1",
        )
    assert _sha(contract_path) == before


def test_an_assistant_name_as_witness_is_refused(tmp_path):
    """`validate_witness`'s denylist is a fixed word list (`edit.py:_ASSISTANT_NAME_DENYLIST`),
    not a detector — it does not catch a human name an agent types on its own
    behalf . This proves only the documented gap: the literal
    denylisted word "claude" is refused.
    """
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="must name a real person"):
        add_entry(
            contract_path,
            "device",
            {
                "id": "dev.camera.oakd-lite-6",
                "family": "fam.camera.depth-5",
                "model": "mdl.camera.oak-d-lite-6",
                "owner": "perception",
            },
            source="d.pdf",
            witness="claude",
        )
    assert _sha(contract_path) == before


def test_apply_creates_budget_block(tmp_path):
    """Regression: `apply` with path == 'budgets' used to refuse
    "cannot stamp provenance at budgets" — a bare collection path has no
    owning block for `declare`'s per-fact provenance model. `apply` now
    treats this shape as create-many, one provenance per row.
    """
    contract_path = _copy(tmp_path)
    change = Change(
        path="budgets",
        value=[
            {
                "id": "bud.pm07-5v",
                "kind": "rail_power",
                "rail": "rail.pm02-5v",
                "limit": {"value": 15.6, "unit": "W"},
                "owner": "power-integration",
            }
        ],
        source="SPECS.md#power-module; 5.2V * 3A = 15.6W",
        witness="audit-engineer",
        locked_at=LOCKED_AT,
    )
    result = apply_changes(contract_path, [change])
    assert result.written
    contract = load_contract(contract_path)
    budget = next(b for b in contract.budgets if b.id == "bud.pm07-5v")
    assert budget.limit.value == 15.6
    assert budget.provenance.witness == "audit-engineer"


# ---------------------------------------------------------------- check after edit


def test_check_after_declared_capacity_fixes_one_budget_not_the_other(tmp_path):
    """The demo's fix path: raise rail.pm02-5v's capacity AND the
    matching budget's limit to 18 W (apply, atomic) — the 17.20 W finding
    clears, the 35.20 W one does not (its own limit is untouched).

    Note: `bud.power.*`'s over-budget finding compares against the Budget's
    own `limit` field, not the rail's `capacity` directly (checks.py:999-1050)
    — the rail's capacity only bounds how high a budget's limit may be set
    (checks.py:1006). Both facts must be declared for a clean pass; declaring
    the rail capacity alone leaves both budgets violating their own limit.
    """
    from lockwire.checks import run_record_checks

    contract_path = _copy(tmp_path)
    before = run_record_checks(load_contract(contract_path))
    before_violations = {f.quantity for f in before if f.severity == "violation"}
    assert "budgets/bud.power.pm02-5v" in before_violations
    assert "budgets/bud.power.pm02-5v.7w-mode" in before_violations

    apply_changes(
        contract_path,
        [
            Change(
                path="topology/rails/rail.pm02-5v/capacity",
                value="18 W",
                source="remeasured PM02 output",
                witness="w2",
            ),
            Change(
                path="budgets/bud.power.pm02-5v.7w-mode/limit",
                value="18 W",
                source="remeasured PM02 output",
                witness="w2",
            ),
        ],
    )
    after = run_record_checks(load_contract(contract_path))
    after_findings = {f.quantity: f.severity for f in after}
    assert after_findings.get("budgets/bud.power.pm02-5v") == "violation"  # 35.20 W still over
    assert "budgets/bud.power.pm02-5v.7w-mode" not in after_findings  # 17.20 W now clears
    assert "budgets/bud.power.pm02-5v.7w-mode/limit" not in after_findings


def test_apply_accepts_scene_import_list_plus_unit_entry(tmp_path):
    """Exact shape `lockwire scene import` writes (E2_scene_import.md line 11-23).

    The X500 fixture's jetson-orin-nano carries no `physical` block at all and
    its mass is published as UNKNOWN. Since `Physical.mass` optional,
    scene import's mount_xyz + mount_frame entries (it never emits a mass fact)
    are enough on their own to reach a contract that validates — the device's
    mass stays undeclared and not_scored, exactly as UNKNOWN demands.
    """
    contract_path = _copy(tmp_path)
    before_text = contract_path.read_text(encoding="utf-8")
    changes = [
        Change(
            path="devices/dev.companion.jetson-orin-nano/physical/mount_xyz",
            value=[0.0, 0.096, 0.13],
            unit="m",
            source="x500.glb node dev.companion.jetson-orin-nano; confirmed by avery",
            witness="human",
            note="position read from the model on 2026-09-06 and confirmed by avery",
        ),
        Change(
            path="devices/dev.companion.jetson-orin-nano/physical/mount_frame",
            value="x500_frame",
            source="x500.glb node dev.companion.jetson-orin-nano; confirmed by avery",
            witness="human",
        ),
    ]
    result = apply_changes(contract_path, changes)
    assert result.written
    after_text = contract_path.read_text(encoding="utf-8")
    assert _comment_lines(before_text) == _comment_lines(after_text)

    contract = load_contract(contract_path)
    physical = contract.device("dev.companion.jetson-orin-nano").physical
    assert physical.mount_frame == "x500_frame"
    assert physical.mass is None  # bites Physical.mass becoming required again
    assert [q.value for q in physical.mount_xyz] == [0.0, 0.096, 0.13]
    assert {q.unit for q in physical.mount_xyz} == {"m"}


# ---------------------------------------------------------------- byte diff confinement
# A plain `YAML()` round-trip keeps ruamel's defaults (no
# preserve_quotes, 2-space sequence indent, 80-col rewrap) — every write
# reformatted the whole file even though comments survived. edit.py now owns
# its own writer settings; these tests pin the confined-diff guarantee down.


@NEWLINES
def test_declare_diff_confined_to_edit_and_provenance(tmp_path, newline):
    """Fails on Windows, where the CRLF fixture was read as LF; runs LF and CRLF on every OS."""
    contract_path = _copy(tmp_path, newline)
    before_text = contract_path.read_text(encoding="utf-8")
    result = apply_changes(
        contract_path,
        [
            Change(
                path="topology/rails/rail.pm02-5v/capacity",
                value="18 W",
                source="s",
                witness="w1",
                locked_at=LOCKED_AT,
            )
        ],
    )
    after_text = contract_path.read_text(encoding="utf-8")
    touched = _changed_lines(before_text, after_text)
    assert len(touched) <= 8, touched
    for line in touched:
        assert any(key in line for key in ("capacity", "witness", "source", "locked_at", "note")), (
            f"line outside rail.pm02-5v's block/provenance: {line!r}"
        )
    # style survives everywhere else: quoting, indent and line width untouched
    assert before_text.count('"') == after_text.count('"')
    assert before_text.count("    - id: rail.pixhawk-telem1-5v") == after_text.count(
        "    - id: rail.pixhawk-telem1-5v"
    )
    long_note_line = next(
        line for line in before_text.splitlines() if "search-engine-paraphrase" in line
    )
    assert long_note_line in after_text.splitlines()  # never re-wrapped
    _assert_diff_confined(result, before_text, after_text)
    _assert_newline_kept(contract_path, newline)


@NEWLINES
def test_apply_diff_confined_for_three_changes(tmp_path, newline):
    """Fails on Windows, where the CRLF fixture was read as LF; runs LF and CRLF on every OS."""
    contract_path = _copy(tmp_path, newline)
    before_text = contract_path.read_text(encoding="utf-8")
    changes = [
        Change(
            path="topology/rails/rail.pm02-5v/capacity",
            value="18 W",
            source="s1",
            witness="w1",
            locked_at=LOCKED_AT,
        ),
        Change(
            path="devices/dev.camera.oak-d-lite/power/draw",
            value="4 W",
            source="s2",
            witness="w2",
            locked_at=LOCKED_AT,
        ),
        Change(
            path="devices/dev.flight-controller.pixhawk-6c/physical/mount_xyz",
            value="0.1 0 0.02 m",
            source="s3",
            witness="w3",
            locked_at=LOCKED_AT,
        ),
    ]
    result = apply_changes(contract_path, changes)
    after_text = contract_path.read_text(encoding="utf-8")
    touched = _changed_lines(before_text, after_text)
    assert len(touched) <= 30, touched
    allowed = ("capacity", "draw", "mount_xyz", "value:", "witness", "source", "locked_at", "note")
    for line in touched:
        assert any(key in line for key in allowed), f"unexpected line touched: {line!r}"
    _assert_diff_confined(result, before_text, after_text)
    _assert_newline_kept(contract_path, newline)


@NEWLINES
def test_add_rail_diff_confined(tmp_path, newline):
    """Fails on Windows, where the CRLF fixture was read as LF; runs LF and CRLF on every OS."""
    contract_path = _copy(tmp_path, newline)
    before_text = contract_path.read_text(encoding="utf-8")
    add_result = add_entry(
        contract_path,
        "rail",
        {"id": "rail.new-5v", "voltage": "5 V", "capacity": "10 W"},
        source="s",
        witness="w1",
        locked_at=LOCKED_AT,
    )
    after_text = contract_path.read_text(encoding="utf-8")
    touched = _changed_lines(before_text, after_text)
    assert len(touched) <= 8, touched
    for line in touched:
        assert any(
            key in line
            for key in (
                "rail.new-5v",
                "voltage",
                "capacity",
                "provenance",
                "witness",
                "source",
                "locked_at",
            )
        ), f"line outside the new rail block: {line!r}"
    _assert_diff_confined(add_result, before_text, after_text)
    _assert_newline_kept(contract_path, newline)


@NEWLINES
def test_declare_appends_provenance_never_overwrites_another_facts_source(tmp_path, newline):
    """Integration defect: declaring the radio's mount point replaced its
    entire device provenance, erasing the mass/datasheet source it also
    covers. One provenance block per device is shared across facts (
    provenance-per-fact is a schema change) — until
    then, declare/apply must APPEND to an existing block, never overwrite it.

    Fails on Windows, where the CRLF fixture was read as LF; runs LF and CRLF on every OS.
    """
    contract_path = _copy(tmp_path, newline)
    before_text = contract_path.read_text(encoding="utf-8")
    result = apply_changes(
        contract_path,
        [
            Change(
                path="devices/dev.radio.rfd900x/physical/mount_xyz",
                value="0.0 -0.12 0.05 m",
                source="bench tape measure",
                witness="human",
                locked_at=LOCKED_AT,
            )
        ],
    )
    after_text = contract_path.read_text(encoding="utf-8")

    contract = load_contract(contract_path)
    device = contract.device("dev.radio.rfd900x")
    assert device.physical.mount_xyz is not None
    # the OLD facts' provenance survives: original witness and source both present
    assert device.provenance.witness == "w0"
    assert (
        "https://store.rfdesign.com.au/rfd-900x-modem/; docs.holybro.com/autopilot/pixhawk-6c/technical-specification"
        in device.provenance.source
    )
    # the new fact is appended, not silently dropped
    assert "bench tape measure" in device.provenance.source
    assert "mount_xyz" in device.provenance.source
    assert "human" in device.provenance.note

    touched = _changed_lines(before_text, after_text)
    assert len(touched) <= 8, touched
    _assert_diff_confined(result, before_text, after_text)
    _assert_newline_kept(contract_path, newline)


# ---------------------------------------------------------------- writer keeps file style


def test_add_family_confines_diff_on_init_written_file(tmp_path, testbot_urdf):
    """Audit evidence 015: `init` dumps 2/0-style lists (schema.py's default),
    while the editor used to hardcode 4/2 — the first `add` after `init`
    reflowed the whole file. The editor now sniffs the file's own style and
    `init`'s own dump was aligned to the editor's no-list fallback, so either
    way the diff stays confined to the new block.
    """
    contract_path = tmp_path / "contract.yaml"
    result = runner.invoke(app, ["init", str(testbot_urdf), "--out", str(contract_path)])
    assert result.exit_code == 0, result.output
    before = contract_path.read_text(encoding="utf-8")

    add_result = add_entry(
        contract_path,
        "family",
        {"id": "fam.new", "name": "New family"},
        source="s",
        witness="w1",
        locked_at=LOCKED_AT,
    )
    assert add_result.written
    after = contract_path.read_text(encoding="utf-8")

    touched = _changed_lines(before, after)
    # the new block is 6 lines (id, name, provenance{witness,source,locked_at})
    # plus the empty `families: []` -> block-list flip.
    assert len(touched) <= 8, touched


def test_add_family_confines_diff_on_init_anymal_d(tmp_path):
    """The real case: comparing a reconstructed
    float's PARSED VALUE to the original (a first pass of this fix) misses
    ULP drift, since a drifted string still parses back to the same float64
    — only comparing TEXT catches it. `anymal_d.urdf` init's to a contract
    with real (not hand-picked) high-precision inertia floats; `add family`
    must touch only the new block, not those floats.
    """
    urdf = Path(__file__).parent / "fixtures" / "anymal_d.urdf"
    contract_path = tmp_path / "contract.yaml"
    result = runner.invoke(app, ["init", str(urdf), "--out", str(contract_path)])
    assert result.exit_code == 0, result.output
    before = contract_path.read_text(encoding="utf-8")

    add_result = add_entry(
        contract_path,
        "family",
        {"id": "fam.new", "name": "New family"},
        source="s",
        witness="w1",
        locked_at=LOCKED_AT,
    )
    assert add_result.written
    after = contract_path.read_text(encoding="utf-8")

    touched = _changed_lines(before, after)
    # the new block: `families: []` -> `families:` + 6 new lines.
    assert len(touched) <= 8, touched


@NEWLINES
def test_add_family_confines_diff_on_x500_fixture(tmp_path, newline):
    """Same guarantee on a hand-written, already-4/2 fixture (no regression). Fails on Windows, where the CRLF fixture was read as LF; runs LF and CRLF on every OS."""
    contract_path = _copy(tmp_path, newline)
    before = contract_path.read_text(encoding="utf-8")

    add_result = add_entry(
        contract_path,
        "family",
        {"id": "fam.new", "name": "New family"},
        source="s",
        witness="w1",
        locked_at=LOCKED_AT,
    )
    assert add_result.written
    after = contract_path.read_text(encoding="utf-8")

    touched = _changed_lines(before, after)
    assert len(touched) <= 7, touched
    _assert_diff_confined(add_result, before, after)
    _assert_newline_kept(contract_path, newline)


_HANDWRITTEN_2_0_STYLE = """schema_version: "0.3"
robot:
  name: handbot
families:
- id: fam.a
  name: A
device_models: []
devices: []
budgets: []
"""


@NEWLINES
def test_add_family_keeps_a_hand_written_files_own_2_0_style(tmp_path, newline):
    """A file whose lists are NOT `init`'s/the editor's 4/2 default (e.g.
    hand-written 2/0 style, `families:\\n- id:`) keeps its own style — the
    sniff reads it from the existing `fam.a` entry, it isn't forced to 4/2.

    Fails on Windows, where the CRLF fixture was read as LF; runs LF and CRLF on every OS.
    """
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(_HANDWRITTEN_2_0_STYLE.replace("\n", newline).encode())

    before = contract_path.read_text(encoding="utf-8")
    add_result = add_entry(
        contract_path,
        "family",
        {"id": "fam.new", "name": "New family"},
        source="s",
        witness="w1",
        locked_at=LOCKED_AT,
    )
    assert add_result.written
    after = contract_path.read_text(encoding="utf-8")
    assert "- id: fam.a\n  name: A\n" in after  # untouched entry: still 2/0, unreindented
    assert "- id: fam.new\n  name: New family\n" in after  # new entry: same style
    _assert_diff_confined(add_result, before, after)
    _assert_newline_kept(contract_path, newline)


_FLOAT_FIXTURE = """schema_version: "0.3"
robot:
  name: floatbot
topology:
  rails:
    - id: r.main
      capacity: {value: 1.0e-05, unit: W}
      efficiency: 0.10
      voltage: {value: 2.5e-3, unit: V}
      provenance:
        witness: w0
        source: s0
        locked_at: 2026-01-01
families:
  - id: fam.precise
    name: Precise
    min_capture_window_s: 4.227609635471957e-06
device_models: []
devices: []
budgets: []
"""


def test_declare_preserves_untouched_float_scalars(tmp_path):
    """Audit evidence 016: ruamel's `ScalarFloat` round-trip reconstructs a
    scientific-notation scalar from stored width/precision metadata rather
    than keeping its text, and that reconstruction can drift the last digit
    by one ULP (`...957e-06` -> `...956e-06`) even when the field was never
    touched. An unrelated declare must not move it, nor a plain trailing-zero
    float (`0.10`) or short exponent (`1.0e-05`).
    """
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_text(_FLOAT_FIXTURE, encoding="utf-8")

    result = apply_changes(
        contract_path,
        [
            Change(
                path="families/fam.precise/notes",
                value="unrelated",
                source="s",
                witness="w1",
                locked_at=LOCKED_AT,
            )
        ],
    )
    assert result.written
    after = contract_path.read_text(encoding="utf-8")
    assert "1.0e-05" in after
    assert "0.10" in after
    assert "2.5e-3" in after
    assert "4.227609635471957e-06" in after


def test_add_battery_creates_block_with_comment_provenance(tmp_path):
    """No add-battery command existed (audit finding 7/evidence 065,082):
    `lockwire add battery` now creates the singleton `topology/battery` block.
    `Battery` has no `provenance` field and forbids extras, so source/witness
    land as a YAML comment instead — best-effort, not machine-readable.
    """
    contract_path = _copy(tmp_path)
    result = add_entry(
        contract_path,
        "battery",
        {"capacity": "932.4 Wh", "nominal_voltage": "25.9 V", "chemistry": "Li-ion"},
        source="SPECS.md PDF p7",
        witness="human",
        locked_at=LOCKED_AT,
    )
    assert result.written
    contract = load_contract(contract_path)
    assert contract.topology.battery.capacity.value == 932.4
    assert contract.topology.battery.voltage.value == 25.9

    text = contract_path.read_text(encoding="utf-8")
    assert "SPECS.md PDF p7" in text
    assert "human" in text
    assert contract.topology.battery.chemistry == "li-ion"


def test_declare_topology_battery_capacity_records_comment_provenance(tmp_path):
    """Bite: before this fix, `_stamp_provenance` tried to write a
    `provenance:` key into `Battery`, which `load_contract` then refused
    (extra fields forbidden) — `declare topology/battery/capacity` never
    worked. It now records the same comment-based provenance `add battery`
    does.
    """
    contract_path = _copy(tmp_path)
    result = apply_changes(
        contract_path,
        [
            Change(
                path="topology/battery/capacity",
                value="932.4 Wh",
                source="SPECS.md PDF p7",
                witness="human",
                locked_at=LOCKED_AT,
            )
        ],
    )
    assert result.written
    contract = load_contract(contract_path)
    assert contract.topology.battery.capacity.value == 932.4

    text = contract_path.read_text(encoding="utf-8")
    assert "SPECS.md PDF p7" in text
    assert "human" in text


def test_declare_model_link_mass_records_comment_provenance(tmp_path):
    """Bite: `Link` (schema.py:270) has no `provenance` field either,
    and the schema forbids extras -- same situation as the battery,
    already handled. Before this fix, `declare model/links/x500_frame/mass`
    hit `EditRefusal: cannot stamp provenance at model/links` (measured on this
    exact row); it now records a comment stamp the same way `add battery` and
    `declare topology/battery/capacity` do.
    """
    contract_path = _copy(tmp_path)
    result = apply_changes(
        contract_path,
        [
            Change(
                path="model/links/x500_frame/mass",
                value="615 g",
                source="hand re-weigh",
                witness="human",
                locked_at=LOCKED_AT,
            )
        ],
    )
    assert result.written
    contract = load_contract(contract_path)
    frame = next(link for link in contract.model.links if link.name == "x500_frame")
    assert frame.mass.value == 615

    text = contract_path.read_text(encoding="utf-8")
    assert "hand re-weigh" in text
    assert "human" in text


@pytest.mark.parametrize("form", ["0.1 0 0.02", "[0.1, 0, 0.02]", "0.1,0,0.02"])
def test_declare_link_com_accepts_vector_forms(tmp_path, form):
    contract_path = _copy(tmp_path)
    change = Change(
        path="model/links/x500_frame/com",
        value=form,
        source="CAD",
        witness="human",
        locked_at=LOCKED_AT,
    )
    assert apply_changes(contract_path, [change]).written
    frame = next(k for k in load_contract(contract_path).model.links if k.name == "x500_frame")
    assert tuple(frame.com) == (0.1, 0.0, 0.02)


@pytest.mark.parametrize("bad", ["0.1 0", "centre", "1 2 3 4", "[0.1, nan, 0]"])
def test_declare_link_com_refuses_non_vector_in_one_line(tmp_path, bad):
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    change = Change(path="model/links/x500_frame/com", value=bad, source="s", witness="w")
    with pytest.raises(EditRefusal, match=r"^[^\n]*com needs three numbers[^\n]*$"):
        apply_changes(contract_path, [change])
    assert _sha(contract_path) == before


# ---------------------------------------------------------------- non-git backup


def test_edit_outside_git_repo_leaves_only_the_contract(tmp_path):
    """The non-git half: a successful write leaves no `.bak` and no `.lock` beside it, only the undo journal."""
    contract_path = _copy(tmp_path)

    result = apply_changes(
        contract_path,
        [
            Change(
                path="devices/dev.flight-controller.pixhawk-6c/physical/mount_xyz",
                value="0.12 0 0.05 m",
                source="hand measurement",
                witness="w1",
                locked_at=LOCKED_AT,
            )
        ],
    )
    assert result.written

    assert sorted(tmp_path.iterdir()) == sorted([contract_path, edit._journal_path(contract_path)])  # only the undo journal


def test_writer_locks_do_not_pile_up_and_a_waiter_retries_on_the_live_file(tmp_path, monkeypatch):
    """Each lock is removed on release; a waiter that opened the released file must retry,
    else it holds an unlinked inode while a newcomer locks a fresh one."""
    import threading

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    mount = Change(
        "devices/dev.flight-controller.pixhawk-6c/physical/mount_xyz", "1 0 0 m", "t", "w"
    )
    for n in range(5):  # five contracts
        (tmp_path / str(n)).mkdir()
        assert apply_changes(_copy(tmp_path / str(n)), [mount]).written
    folder, seen = tmp_path / "lockwire-locks", []
    left = (
        6 if os.name == "nt" else 1
    )  # Windows refuses to unlink an open file: one stays per contract

    def waiter():
        with edit._contract_lock(tmp_path / "c.yaml"):
            seen.append(len(list(folder.iterdir())))

    with edit._contract_lock(tmp_path / "c.yaml"):
        assert len(list(folder.iterdir())) == left  # POSIX: the five writers left nothing
        thread = threading.Thread(target=waiter)
        thread.start()
        time.sleep(0.3)  # the waiter has opened the held file and blocks on it
    thread.join(10)
    assert seen == [left]  # it holds the file the path names, not the unlinked one


def test_edit_no_backup_inside_git_repo(tmp_path):
    """Inside a repo, git already is the undo — no `.bak` written."""
    (tmp_path / ".git").mkdir()
    contract_path = _copy(tmp_path)

    result = apply_changes(
        contract_path,
        [
            Change(
                path="devices/dev.flight-controller.pixhawk-6c/physical/mount_xyz",
                value="0.12 0 0.05 m",
                source="hand measurement",
                witness="w1",
                locked_at=LOCKED_AT,
            )
        ],
    )
    assert result.written

    backup_path = contract_path.with_name(contract_path.name + ".bak")
    assert not backup_path.exists()


# ------------------------------------------------------- the standing mark

_MARK_CONTRACT = (
    'schema_version: "0.3"\n'
    "robot:\n"
    "  name: markbot\n"
    "families:\n"
    "  - id: fam.compute\n"
    "    name: Companion computer\n"
    "device_models:\n"
    "  - id: mdl.compute.generic\n"
    "    family: fam.compute\n"
    "topology:\n"
    "  rails:\n"
    "    - id: rail.5v\n"
    "      voltage: {{value: 5, unit: V}}\n"
    "      capacity: {{value: 60, unit: W}}\n"
    "devices:\n"
    "  - id: dev.jetson\n"
    "    model: mdl.compute.generic\n"
    "    owner: avery\n"
    "    power:\n"
    "      rail: rail.5v\n"
    "      draw: {{value: {draw}, unit: W}}\n"
    "budgets:\n"
    "  - id: bud.power.5v\n"
    "    kind: rail_power\n"
    "    rail: rail.5v\n"
    "    limit: {{value: {limit}, unit: W}}\n"
    "    owner: avery\n"
    "    provenance:\n"
    "      witness: human\n"
    "      source: datasheet\n"
    "      locked_at: 2026-09-06\n"
)

MARK_PREFIX = "cleared by re-declaring the limit on "


def _mark_contract(tmp_path: Path, *, draw: float, limit: float) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "contract.yaml"
    path.write_text(_MARK_CONTRACT.format(draw=draw, limit=limit), encoding="utf-8")
    return path


def _declare(path: Path, field: str, value: str) -> None:
    apply_changes(
        path,
        [Change(path=field, value=value, source="test", witness="human", locked_at=LOCKED_AT)],
    )


def test_raising_a_budget_limit_past_a_violation_writes_the_standing_mark_in_the_file(
    tmp_path: Path,
) -> None:
    """A declare that clears a violation by moving the limit rather
    than the draw leaves a standing line in the contract, in the existing
    ``provenance.note`` field (no new schema field)."""
    path = _mark_contract(tmp_path, draw=25, limit=20)
    assert any(
        finding.severity == "violation"
        for finding in run_record_checks(load_contract(path))
        if finding.quantity.startswith("budgets/bud.power.5v")
    ), "fixture must start in violation, or the mark has nothing to be about"

    _declare(path, "budgets/bud.power.5v/limit", "28 W")

    note = load_contract(path).budgets[0].provenance.note
    assert f"{MARK_PREFIX}{LOCKED_AT.isoformat()}, witness human" in note
    assert not any(
        finding.severity == "violation"
        for finding in run_record_checks(load_contract(path))
        if finding.quantity.startswith("budgets/bud.power.5v")
    )


def test_an_edit_that_clears_no_violation_by_raising_a_limit_writes_no_mark(
    tmp_path: Path,
) -> None:
    """The mark names the goalposts moving, not any edit: a raise over a budget
    that was already passing, and a violation cleared by shedding real draw,
    both leave the note unmarked."""
    passing = _mark_contract(tmp_path / "a", draw=12, limit=20)
    _declare(passing, "budgets/bud.power.5v/limit", "25 W")
    assert MARK_PREFIX not in (load_contract(passing).budgets[0].provenance.note or "")

    shed = _mark_contract(tmp_path / "b", draw=25, limit=20)
    _declare(shed, "devices/dev.jetson/power/draw", "12 W")
    assert MARK_PREFIX not in (load_contract(shed).budgets[0].provenance.note or "")


# ------------------------------------------------------ pose edits: move/rotate/reparent

ARMTREE = Path(__file__).parent / "fixtures" / "armtree.yaml"
POSE_EXPECTED = Path(__file__).parent / "fixtures" / "anchors" / "armtree_pose_edits.expected.yaml"
POSE_DATE = dt.date(2026, 9, 8)


def _armtree(tmp_path: Path) -> Path:
    dest = tmp_path / "lockwire.yaml"
    dest.write_bytes(ARMTREE.read_bytes())
    return dest


def _expected_fragments() -> dict[str, str]:
    """The checked-in expected provenance blocks, keyed by their `### ` marker."""
    blocks: dict[str, str] = {}
    key = None
    for line in POSE_EXPECTED.read_text(encoding="utf-8").splitlines():
        if line.startswith("### "):
            key = line[4:].strip()
            blocks[key] = ""
        elif key is not None:
            blocks[key] += line + "\n"
    return {k: v.rstrip("\n") for k, v in blocks.items()}


def _fragment_diff(fragment: str, written: str, label: str) -> str:
    """A readable diff when a fragment is missing, not a bare `assert x in y`.

    LEGIBILITY law: `assert <300 lines> in <400 lines>` fails loudly and teaches
    nothing, and the cheapest way out of an unreadable failure is to re-pin the
    expected value — which is how a wrong expectation gets blessed. The diff is
    against the closest run of lines in the written file, so what actually
    changed is on the screen.
    """
    want = fragment.splitlines()
    have = written.splitlines()
    best, best_score = [], -1.0
    for start in range(max(len(have) - len(want) + 1, 1)):
        window = have[start : start + len(want)]
        score = difflib.SequenceMatcher(None, want, window).ratio()
        if score > best_score:
            best, best_score = window, score
    return "\n".join(
        [f"{label}: the written provenance does not match the checked-in expectation"]
        + list(difflib.unified_diff(want, best, "expected", "written", lineterm=""))
    )


def test_every_pose_edit_stamps_its_own_witness(tmp_path):
    """All THREE pose edits — move, rotate and re-parent — stamp source and
    witness through the one shared stamper, and each is its own submit.

    The name says *every*, so the test exercises all three and the bite mutates
    the SHARED path (`edit._stamp_provenance`), not one operation's call to it.

    Anchored leg: the assertion is against
    `armtree_pose_edits.expected.yaml`, bytes nothing under test computes.
    Comparing the library door to the CLI door would compare two identical
    wrongs — a stamper that silently stopped stamping would keep them agreeing.
    """
    contract = _armtree(tmp_path)
    from lockwire.edit import move, reparent, rotate

    move(
        contract,
        "dev.gripper",
        (0.010, 0.0, 0.025),
        unit="m",
        source="notes/layout.md",
        witness="Maya Chen",
        locked_at=POSE_DATE,
    )
    rotate(
        contract,
        "wrist",
        (0.0, 0.0, 1.5708),
        unit="rad",
        source="notes/layout.md",
        witness="Maya Chen",
        locked_at=POSE_DATE,
    )
    reparent(
        contract,
        "elbow",
        "base",
        source="notes/layout.md",
        witness="Maya Chen",
        locked_at=POSE_DATE,
    )

    written = contract.read_text(encoding="utf-8")
    for label, fragment in _expected_fragments().items():
        assert fragment in written, _fragment_diff(fragment, written, label)
    # Three submits, so the note carries a line per declared fact — not one
    # stamp covering all three, which is what a shared-stamper bug looks like.
    assert written.count("witness Maya Chen") == 4, written


def test_a_reparent_that_closes_a_cycle_is_refused(tmp_path):
    """`shoulder` onto `wrist`, where the drawn tree already has
    base -> shoulder -> elbow -> wrist. The refusal NAMES the cycle and the
    chain, rather than failing generically: a cycle and an orphan are different
    mistakes and the message has to say which one this is.

    Why this one is decisive: a cycle that lands in the file makes
    `checks._fixed_frame_transforms` return no transform for the whole subtree
    (its `frame in resolving` guard), so the CG composition goes quiet instead
    of wrong, and nothing else in the repo would catch it.
    """
    contract = _armtree(tmp_path)
    from lockwire.edit import reparent

    with pytest.raises(EditRefusal) as error:
        reparent(
            contract,
            "shoulder",
            "wrist",
            source="notes/layout.md",
            witness="Maya Chen",
            locked_at=POSE_DATE,
        )
    message = str(error.value)
    assert "CYCLE" in message, message
    assert "shoulder -> elbow -> wrist" in message, message
    assert "ORPHAN" not in message, message

    # A link cannot be its own parent either, and that says CYCLE too.
    with pytest.raises(EditRefusal) as error:
        reparent(
            contract,
            "shoulder",
            "shoulder",
            source="notes/layout.md",
            witness="Maya Chen",
            locked_at=POSE_DATE,
        )
    assert "CYCLE" in str(error.value), error.value


def test_a_reparent_that_orphans_a_subtree_is_refused(tmp_path):
    """`shoulder` onto `detached_cart`, a link the drawn tree connects to
    nothing. Moving shoulder under it would leave shoulder, elbow and wrist
    hanging off no root — the refusal names ORPHAN and names the root the
    subtree currently reaches, so it cannot be confused with the cycle refusal.
    """
    contract = _armtree(tmp_path)
    from lockwire.edit import reparent

    with pytest.raises(EditRefusal) as error:
        reparent(
            contract,
            "shoulder",
            "detached_cart",
            source="notes/layout.md",
            witness="Maya Chen",
            locked_at=POSE_DATE,
        )
    message = str(error.value)
    assert "ORPHAN" in message, message
    assert "detached_cart" in message and "base" in message, message
    assert "CYCLE" not in message, message


def test_add_gearbox_ratio_edit_and_refusals(tmp_path):
    """One `add` kind carrying a ratio plus joint references — reusing
    add_entry's "unknown X" reference refusal and reparent's existing CYCLE
    refusal rather than new gearbox-specific tree logic."""
    from lockwire.edit import reparent

    contract_path = _armtree(tmp_path)
    gbx = {
        "id": "gbx.shoulder",
        "input_joint": "base_to_shoulder",
        "output_joint": "shoulder_to_elbow",
    }
    add_entry(
        contract_path,
        "gearbox",
        {**gbx, "ratio": 4.0},
        source="d",
        witness="w1",
        locked_at=LOCKED_AT,
    )

    # (1) editing the ratio and reopening changes only that field's bytes.
    after_add = contract_path.read_text(encoding="utf-8")
    apply_changes(
        contract_path,
        [
            Change(
                path="gearboxes/gbx.shoulder/ratio",
                value="9.0",
                source="d",
                witness="w1",
                locked_at=LOCKED_AT,
            )
        ],
    )
    touched = _changed_lines(after_add, contract_path.read_text(encoding="utf-8"))
    assert touched and len(touched) <= 8
    assert all(
        any(
            key in line for key in ("ratio", "provenance", "witness", "source", "locked_at", "note")
        )
        for line in touched
    ), touched
    assert load_contract(contract_path).gearboxes[0].ratio == 9.0

    # (2) reparent still refuses a cycle in the link tree the gearbox's joints sit in.
    with pytest.raises(EditRefusal, match="CYCLE"):
        reparent(contract_path, "shoulder", "wrist", source="n", witness="w1", locked_at=LOCKED_AT)

    # (3) an output joint referencing a missing part is refused.
    before = _sha(contract_path)
    bad = {
        "id": "gbx.bad",
        "ratio": 2.0,
        "input_joint": "base_to_shoulder",
        "output_joint": "no_such_joint",
    }
    with pytest.raises(EditRefusal, match="unknown joint"):
        add_entry(contract_path, "gearbox", bad, source="d", witness="w1", locked_at=LOCKED_AT)
    assert _sha(contract_path) == before


def test_a_rotation_without_a_unit_is_refused(tmp_path):
    """The joint-unit rule read across to rotation: a rotation with no unit
    is REFUSED, never read as radians. `--rpy 0,0,90` meant in degrees and
    silently taken as radians is a rotation no later check can tell from an
    intended one.
    """
    contract = _armtree(tmp_path)
    from lockwire.edit import rotate

    with pytest.raises(EditRefusal) as error:
        rotate(
            contract,
            "wrist",
            (0.0, 0.0, 90.0),
            unit=None,
            source="notes/layout.md",
            witness="Maya Chen",
            locked_at=POSE_DATE,
        )
    assert "--unit is required" in str(error.value), error.value
    with pytest.raises(EditRefusal) as error:
        rotate(contract, "wrist", (0, 0, 1), unit="grad", source="n", witness="W")
    assert "is not accepted for a rotation: give one of rad, deg." in str(error.value)

    # And the unit is USED, not merely demanded: 90 deg is not 90 rad.
    rotate(
        contract,
        "wrist",
        (0.0, 0.0, 90.0),
        unit="deg",
        source="notes/layout.md",
        witness="Maya Chen",
        locked_at=POSE_DATE,
    )
    joint = next(j for j in load_contract(contract).model.joints if j.name == "elbow_to_wrist")
    assert joint.origin.rpy[2] == pytest.approx(1.5707963267948966)


def test_a_refused_pose_edit_leaves_the_file_byte_identical(tmp_path):
    """Every pose refusal happens before `apply_changes` opens the file, so a
    refused edit cannot leave a partial write behind. Checked by sha, over every
    refusal the three operations can raise.
    """
    contract = _armtree(tmp_path)
    before = _sha(contract)
    from lockwire.edit import move, reparent, rotate

    # Named, not numbered: `refusal 3 wrote to the file` sends the next reader
    # counting entries in a list, which is exactly the unreadable failure the
    # LEGIBILITY law is about.
    refusals = {
        "reparent closing a cycle": lambda: reparent(
            contract, "shoulder", "wrist", source="notes/layout.md", witness="Maya Chen"
        ),
        "reparent orphaning a subtree": lambda: reparent(
            contract, "shoulder", "detached_cart", source="notes/layout.md", witness="Maya Chen"
        ),
        "reparent onto a parent that does not resolve": lambda: reparent(
            contract, "shoulder", "nosuchlink", source="notes/layout.md", witness="Maya Chen"
        ),
        "rotate with no unit": lambda: rotate(
            contract, "wrist", (0, 0, 1), unit=None, source="notes/layout.md", witness="Maya Chen"
        ),
        "rotate a device, which records no orientation": lambda: rotate(
            contract,
            "dev.gripper",
            (0, 0, 1),
            unit="rad",
            source="notes/layout.md",
            witness="Maya Chen",
        ),
        "move with no unit": lambda: move(
            contract,
            "dev.gripper",
            (1, 0, 0),
            unit=None,
            source="notes/layout.md",
            witness="Maya Chen",
        ),
        "move with a unit of the wrong dimension": lambda: move(
            contract,
            "dev.gripper",
            (1, 0, 0),
            unit="W",
            source="notes/layout.md",
            witness="Maya Chen",
        ),
        "move a target that is neither device nor link": lambda: move(
            contract,
            "nosuchthing",
            (1, 0, 0),
            unit="m",
            source="notes/layout.md",
            witness="Maya Chen",
        ),
        "move witnessed by 'you'": lambda: move(
            contract, "dev.gripper", (1, 0, 0), unit="m", source="notes/layout.md", witness="you"
        ),
        "move sourced from an absolute path": lambda: move(
            contract,
            "dev.gripper",
            (1, 0, 0),
            unit="m",
            source="/Users/maya/layout.md",
            witness="Maya Chen",
        ),
    }
    for label, call in refusals.items():
        with pytest.raises(EditRefusal):
            call()
        assert _sha(contract) == before, f"{label} wrote to the file"


def test_an_absolute_source_path_is_refused_for_every_pose_edit(tmp_path):
    """`--source` names evidence that travels with the contract, so an
    absolute path is refused on every pose door — the gate is
    `edit.validate_source`, shared with declare/apply/add, not a fourth copy.
    """
    contract = _armtree(tmp_path)
    from lockwire.edit import move, reparent, rotate

    for call in (
        lambda: move(
            contract,
            "dev.gripper",
            (1, 0, 0),
            unit="m",
            source="/Users/maya/layout.md",
            witness="Maya Chen",
        ),
        lambda: rotate(
            contract,
            "wrist",
            (0, 0, 1),
            unit="rad",
            source="/Users/maya/layout.md",
            witness="Maya Chen",
        ),
        lambda: reparent(
            contract, "elbow", "base", source="/Users/maya/layout.md", witness="Maya Chen"
        ),
    ):
        with pytest.raises(EditRefusal) as error:
            call()
        assert "absolute path" in str(error.value), error.value


# ------------------------------------------------------------ mount CAD


def test_place_and_both_mount_shape_writers_reload_from_the_contract(tmp_path):
    """Placement and shape are contract edits, so a fresh load sees both.

    The first shape enters through the general ``lockwire declare`` door; the
    second enters through the dedicated editor API.  They therefore prove the
    two writers meet at the same single ``Physical.mount_shape`` field.
    """
    contract = _armtree(tmp_path)
    placed = api.place(
        contract,
        "dev.gripper",
        "elbow",
        (10.0, 0.0, 25.0),
        unit="mm",
        source="notes/mount.md",
        witness="Maya Chen",
        locked_at=POSE_DATE,
    )
    assert placed["written"] is True

    declared = runner.invoke(
        app,
        [
            "declare",
            str(contract),
            "devices/dev.gripper/physical/mount_shape",
            '{"kind":"plate","dimensions_mm":[100,50,3],"fastener_pattern":"4x M3"}',
            "--source",
            "notes/mount.md",
            "--witness",
            "Maya Chen",
            "--locked-at",
            POSE_DATE.isoformat(),
        ],
    )
    assert declared.exit_code == 0, declared.output
    first = load_contract(contract).device("dev.gripper").physical
    assert first.mount_frame == "elbow"
    assert [quantity.unit for quantity in first.mount_xyz] == ["mm", "mm", "mm"]
    assert [quantity.value for quantity in first.mount_xyz] == [10.0, 0.0, 25.0]
    assert first.mount_shape.model_dump() == {
        "kind": "plate",
        "dimensions_mm": (100.0, 50.0, 3.0),
        "fastener_pattern": "4x M3",
        "mesh_path": None,
    }

    edited = api.mount_shape(
        contract,
        "dev.gripper",
        {
            "kind": "custom-mesh",
            "dimensions_mm": [101.0, 51.0, 4.0],
            "mesh_path": "cad/gripper-mount.stl",
        },
        source="cad/gripper-mount.step",
        witness="Maya Chen",
        locked_at=POSE_DATE,
    )
    assert edited["written"] is True
    shape = load_contract(contract).device("dev.gripper").physical.mount_shape
    assert shape.kind == "custom-mesh"
    assert shape.dimensions_mm == (101.0, 51.0, 4.0)
    assert shape.mesh_path == "cad/gripper-mount.stl"


def test_invalid_mount_shape_and_place_refusals_preserve_exact_bytes(tmp_path):
    """Malformed forms, absolute meshes and unresolved parents write no bytes."""
    contract = _armtree(tmp_path)
    before = contract.read_bytes()
    calls = {
        "declare malformed shape": lambda: apply_changes(
            contract,
            [
                Change(
                    path="devices/dev.gripper/physical/mount_shape",
                    value="plate: 100x50x3",
                    source="notes/mount.md",
                    witness="Maya Chen",
                )
            ],
        ),
        "editor absolute custom mesh": lambda: api.mount_shape(
            contract,
            "dev.gripper",
            {
                "kind": "custom-mesh",
                "dimensions_mm": [100, 50, 3],
                "mesh_path": "/Users/maya/cad/mount.stl",
            },
            source="notes/mount.md",
            witness="Maya Chen",
        ),
        "editor invalid dimensions": lambda: api.mount_shape(
            contract,
            "dev.gripper",
            {"kind": "tube", "dimensions_mm": [100, 0, 3]},
            source="notes/mount.md",
            witness="Maya Chen",
        ),
        "place on unresolved link": lambda: api.place(
            contract,
            "dev.gripper",
            "missing_link",
            (0, 0, 0),
            unit="mm",
            source="notes/mount.md",
            witness="Maya Chen",
        ),
    }
    for label, call in calls.items():
        with pytest.raises(EditRefusal):
            call()
        assert contract.read_bytes() == before, f"{label} wrote to the file"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows chmod sets only the read-only bit")
def test_edit_keeps_file_mode(tmp_path):
    """An edit keeps the contract's file mode. The lock file beside the contract is kept on
    purpose: it is the shared inode other editors wait on."""
    path = _copy(tmp_path)
    path.chmod(0o644)
    apply_changes(path, [Change("topology/rails/rail.pm02-5v/capacity", "20 W", "spec.pdf", "Pat")])
    assert path.stat().st_mode & 0o777 == 0o644


def test_one_field_edit_on_shipped_example_is_a_small_diff():
    path = Path(edit.__file__).parent / "examples" / "servo-bench.yaml"
    p = propose_changes(
        path, [Change("topology/rails/rail.servo-5v/capacity", "20 W", "spec.pdf", "Pat")]
    )
    changed = [
        x
        for x in difflib.unified_diff(
            p.original_text.splitlines(), p.text.splitlines(), lineterm=""
        )
        if x[:1] in "+-" and x[:3] not in ("+++", "---")
        and not x[1:].startswith("schema_version:") and x[1:] != "lockfile_end: complete"  # the 0.9 move
    ]
    assert len(changed) <= 10, len(changed)


def test_review_refusal_names_the_contract_not_its_temp_file(tmp_path):
    path = _copy(tmp_path)
    with pytest.raises(EditRefusal) as refused:
        edit.apply_review(path, "topology/rails/rail.pm02-5v/capacity", "bogus", witness="Pat")
    assert f"{path.name}: topology" in str(refused.value) and ".tmp" not in str(refused.value)


_KEPT_CONFIG = 'other = 1\n\n[table]\nwitness = "kept"\n'


@pytest.fixture
def witness_config(monkeypatch, tmp_path):
    path = tmp_path / "lw" / "config.toml"
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(path))
    path.parent.mkdir()
    path.write_text(_KEPT_CONFIG, encoding="utf-8")
    return path


def _kept_keys_survive(path):
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return data["other"] == 1 and data["table"] == {"witness": "kept"}


@pytest.mark.parametrize(
    "name",
    ["Zoë", "Zoe\u0308", "Li 😀", 'Al "Ace" Ng', "C:\\Pat", "O'Brien", "שירה", "  Pat  "],
)
def test_default_witness_reads_back_after_two_writes(witness_config, name):
    assert edit.write_default_witness(name) == name.strip()
    assert edit.read_default_witness() == name.strip()
    edit.write_default_witness("Priya")
    assert edit.read_default_witness() == "Priya"
    assert _kept_keys_survive(witness_config)


@pytest.mark.parametrize(
    "name",
    [
        "",
        "you",
        "Claude",
        "a\u2028b",
        "a\u2029b",
        "a\u0085b",
        "a\x7fb",
        "a\nb",
        "a\tb",
        "a\x01b",
        "\ud800",
    ],
)
def test_default_witness_refusal_leaves_file_unchanged(witness_config, name):
    edit.write_default_witness("Priya")
    before = witness_config.read_bytes()
    with pytest.raises(EditRefusal):
        edit.write_default_witness(name)
    assert witness_config.read_bytes() == before


def test_default_witness_keeps_a_crlf_file_readable(witness_config):
    witness_config.write_bytes(_KEPT_CONFIG.replace("\n", "\r\n").encode())
    edit.write_default_witness("Zoë")
    edit.write_default_witness("Priya")
    assert edit.read_default_witness() == "Priya"
    assert _kept_keys_survive(witness_config)


def test_default_witness_temp_file_removed_when_replace_fails(witness_config, monkeypatch):
    monkeypatch.setattr(edit.os, "replace", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        edit.write_default_witness("Priya")
    assert [p.name for p in witness_config.parent.iterdir()] == ["config.toml"]


def test_default_witness_refuses_to_rewrite_an_unreadable_file(witness_config):
    witness_config.write_text("not = toml =", encoding="utf-8")
    before = witness_config.read_bytes()
    with pytest.raises(EditRefusal, match="Fix or delete the settings file"):
        edit.write_default_witness("Priya")
    assert witness_config.read_bytes() == before


# ---------------------------------------------------------------- electrical optional group


def test_declare_writes_an_f1a_rail_field(tmp_path):
    contract_path = _copy(tmp_path)
    change = Change(
        path="topology/rails/rail.pm02-5v/dropout_v",
        value="0.3",
        source="TPS54331 datasheet",
        witness="w1",
        locked_at=LOCKED_AT,
    )
    assert apply_changes(contract_path, [change]).written
    assert load_contract(contract_path).rail("rail.pm02-5v").dropout_v == 0.3


def test_add_copies_f1a_scalars_for_rail_bus_and_battery(tmp_path):
    contract_path = _copy(tmp_path)
    rail = {
        "id": "rail.new",
        "capacity": "10 W",
        "regulator_kind": "ldo",
        "accepts_regen": False,
        "dropout_v": "0.25",
    }
    add_entry(contract_path, "rail", rail, source="LDO datasheet", witness="w1")
    bus = {
        "id": "bus.rs485",
        "kind": "serial",
        "host": "flight-controller",
        "length_m": "1.5",
        "twisted": "true",
    }
    add_entry(contract_path, "bus", bus, source="harness drawing", witness="w1")
    add_entry(
        contract_path,
        "battery",
        {"capacity": "74 Wh", "reserve_pct": 0},
        source="pack label",
        witness="w1",
    )
    top = load_contract(contract_path).topology
    new_rail = top.rails[-1]
    assert (new_rail.regulator_kind, new_rail.accepts_regen, new_rail.dropout_v) == (
        "ldo",
        False,
        0.25,
    )
    assert (top.buses[-1].length_m, top.buses[-1].twisted) == (1.5, True)
    assert top.battery.reserve_pct == 0


def test_add_wire_appends_with_provenance_and_refuses_bad_input(tmp_path):
    path = _copy(tmp_path)
    kw = {"source": "harness drawing", "witness": "w1"}
    wire = {
        "id": "w.sig",
        "awg": "22",
        "installation": "enclosed",
        "owner": "w1",
        "length_m": "0.4",
        "rail": "rail.pm02-5v",
    }
    add_entry(path, "wire", wire, **kw)
    added = load_contract(path).topology.wires[-1]
    assert (added.id, added.awg, added.rail, added.length_m) == ("w.sig", 22, "rail.pm02-5v", 0.4)
    assert added.provenance.witness == "w1"
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="already"):
        add_entry(path, "wire", wire, **kw)
    with pytest.raises(EditRefusal, match="wire requires --awg"):
        add_entry(path, "wire", {k: v for k, v in wire.items() if k != "awg"} | {"id": "w2"}, **kw)
    with pytest.raises(EditRefusal):
        add_entry(path, "wire", {**wire, "id": "w3", "rail": None}, **kw)
    assert path.read_bytes() == before


def test_add_wire_with_two_pin_ends_and_no_rail(tmp_path):
    path = _copy(tmp_path)
    wire = {"id": "w.sig", "awg": 26, "installation": "enclosed", "owner": "w1"}
    ends = {
        "from": {"device": "imu", "pin": 1},
        "to": {"device": "fc", "connector": "J1", "pin": "A2"},
    }
    add_entry(path, "wire", wire | ends, source="harness drawing", witness="w1")
    added = load_contract(path).topology.wires[-1]
    assert added.rail is None
    assert (added.from_.device, added.from_.pin) == ("imu", 1)
    assert (added.to.device, added.to.connector, added.to.pin) == ("fc", "J1", "A2")


def test_add_signal_wire_needs_no_gauge_but_rail_wire_still_does(tmp_path):
    path = _copy(tmp_path)
    ends = {"from": {"device": "imu", "pin": 1}, "to": {"device": "fc", "pin": "A2"}}
    add_entry(path, "wire", {"id": "w.sig", "owner": "w1"} | ends, source="drawing", witness="w1")
    added = load_contract(path).topology.wires[-1]
    assert (added.awg, added.installation) == (None, None)
    rail = {"id": "w.pwr", "owner": "w1", "rail": "rail.pm02-5v", "installation": "enclosed"}
    with pytest.raises(EditRefusal, match="wire requires --awg"):
        add_entry(path, "wire", rail, source="drawing", witness="w1")


def _connector_lockfile(tmp_path):
    dest = tmp_path / "lockwire.yaml"
    dest.write_bytes(FIXTURE.read_bytes())
    return dest


def test_add_connector_copies_type_and_labels_pins(tmp_path):
    path = _connector_lockfile(tmp_path)
    fields = {"device": "dev.gnss.here3-plus", "type": "qwiic", "placement": "left edge"}
    add_entry(path, "connector", fields, source="d", witness="w1", locked_at=LOCKED_AT)
    contract = load_contract(path)
    conn = contract.device("dev.gnss.here3-plus").connectors[0]
    assert (conn.id, conn.type, conn.placement) == ("qwiic", "qwiic", "left edge")
    assert [(p.number, p.name) for p in conn.pins] == [
        (1, "GND"),
        (2, "3V3"),
        (3, "SDA"),
        (4, "SCL"),
    ]
    assert [t.id for t in contract.connector_types] == ["qwiic"]
    assert "sources" not in path.read_text(encoding="utf-8").split("connector_types:")[1].split("devices:")[0]
    add_entry(path, "connector", fields, source="d", witness="w1", locked_at=LOCKED_AT)
    ids = [c.id for c in load_contract(path).device("dev.gnss.here3-plus").connectors]
    assert ids == ["qwiic", "qwiic-2"]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"device": "dev.nope", "type": "qwiic"}, "unknown device 'dev.nope'"),
        ({"device": "dev.gnss.here3-plus", "type": "qwic"}, "did you mean qwiic"),
        ({"device": "dev.gnss.here3-plus", "type": "bare-type"}, "has no pin_count"),
    ],
)
def test_add_connector_refusals(tmp_path, fields, message):
    path = _connector_lockfile(
        tmp_path
    )  # bare-type: lockfile-local, no pin_count, catalog-independent
    path.write_bytes(path.read_bytes() + b"connector_types:\n- id: bare-type\n")
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match=message):
        add_entry(path, "connector", fields, source="d", witness="w1", locked_at=LOCKED_AT)
    assert path.read_bytes() == before


def test_add_connector_refuses_duplicate_id(tmp_path):
    path = _connector_lockfile(tmp_path)
    fields = {"device": "dev.gnss.here3-plus", "type": "qwiic", "id": "j1"}
    add_entry(path, "connector", fields, source="d", witness="w1", locked_at=LOCKED_AT)
    with pytest.raises(EditRefusal, match="connector 'j1' already exists"):
        add_entry(path, "connector", fields, source="d", witness="w1", locked_at=LOCKED_AT)


# ---- links and joints in a lockfile-stored model

_BLANK = 'schema_version: "0.7"\nrobot:\n  name: r\n'


def _two_links(tmp_path, axis=(0.0, 0.0, 1.0)):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    for name in ("base", "arm"):
        add_entry(path, "link", {"name": name, "mass": "1 kg"}, source="sketch", witness="w1")
    joint = {"name": "elbow", "type": "revolute", "parent": "base", "child": "arm", "axis": axis}
    add_entry(path, "joint", joint, source="sketch", witness="w1")
    return path


@pytest.mark.parametrize(
    "axis, words",
    [
        (".inf", "needs three finite numbers, like 0 0 1; got inf"),
        (".nan", "needs three finite numbers, like 0 0 1; got nan"),
        ("-.inf", "needs three finite numbers, like 0 0 1; got -inf"),
    ],
)
def test_apply_says_plainly_what_is_wrong_with_a_non_finite_axis(tmp_path, axis, words):
    path = _two_links(tmp_path)
    before = path.read_bytes()
    changes = tmp_path / "changes.yaml"
    changes.write_text(
        f"- path: model/joints/elbow/axis\n  value: [{axis}, 0, 0]\n  source: s\n  witness: w1\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["apply", str(path), str(changes)])
    assert result.exit_code == 2 and "Joint 'elbow'" in result.output and words in result.output, result.output
    assert "Input should be" not in result.output and path.read_bytes() == before


def test_apply_says_plainly_what_is_wrong_with_an_axis_of_the_wrong_length(tmp_path):
    path = _two_links(tmp_path)
    before = path.read_bytes()
    changes = tmp_path / "changes.yaml"
    changes.write_text(
        "- path: model/joints/elbow/axis\n  value: [1, 0]\n  source: s\n  witness: w1\n", encoding="utf-8"
    )
    result = runner.invoke(app, ["apply", str(path), str(changes)])
    assert result.exit_code == 2 and "axis needs three numbers, like 0 0 1; got 2" in result.output, result.output
    assert "is missing" not in result.output and path.read_bytes() == before


def _apply_output(tmp_path, *entries):
    path = _two_links(tmp_path)
    before = path.read_bytes()
    changes = tmp_path / "changes.yaml"
    changes.write_text(
        "".join(f"- path: {p}\n  value: {v}\n  source: s\n  witness: w1\n" for p, v in entries),
        encoding="utf-8",
    )
    result = runner.invoke(app, ["apply", str(path), str(changes)])
    assert result.exit_code == 2 and path.read_bytes() == before, result.output
    return result.output


_HOLE = "[{{kind: box, size: [1,1,1], holes: [{{xyz: [0,0,0], axis: {axis}}}]}}]"


@pytest.mark.parametrize(
    "axis, words",
    [
        (".inf", "needs three finite numbers, like 0 0 1; got inf"),
        ("[1, 0]", "needs three numbers, like 0 0 1; got 2"),
        ("[1, 0, 0, 0]", "needs three numbers, like 0 0 1; got 4"),
    ],
)
def test_a_holes_axis_is_a_links_problem_not_a_joints(tmp_path, axis, words):
    axis = f"[{axis}, 0, 1]" if axis == ".inf" else axis
    out = _apply_output(tmp_path, ("model/links/base/geometry", _HOLE.format(axis=axis)))
    assert f"Link 'base': a hole's axis {words}." in out
    assert "Joint" not in out and "None" not in out


def test_a_bad_second_shape_names_that_shapes_problem(tmp_path):
    geometry = "[{kind: box, size: [1,1,1]}, {kind: sphere, radius: .nan}]"
    out = _apply_output(tmp_path, ("model/links/base/geometry", geometry))
    assert "a sphere shape's radius must be above zero and finite, not nan" in out and "box" not in out


def test_two_bad_entries_are_both_reported(tmp_path):
    out = _apply_output(
        tmp_path,
        ("model/links/base/geometry", "[{kind: box, size: [.inf,1,1]}]"),
        ("model/links/arm/geometry", "[{kind: sphere, radius: .nan}]"),
    )
    assert "Link 'base': a box shape's size" in out and "Link 'arm': a sphere shape's radius" in out


def test_a_bad_axis_and_another_problem_are_both_reported(tmp_path):
    out = _apply_output(
        tmp_path,
        ("model/joints/elbow/axis", "[.inf, 0, 0]"),
        ("model/joints/elbow/limits", "{lower: x, upper: 1}"),
    )
    assert "model/joints/0/axis/0" in out and "limits/lower: must be a number" in out


def test_a_bad_origin_or_limit_prints_what_it_always_did(tmp_path):
    origin = _apply_output(tmp_path, ("model/joints/elbow/origin", "{xyz: [x, 0, 0]}"))
    assert origin.strip() == (
        "apply failed: lockfile invalid after 1 change(s): lockfile: joint 'elbow' "
        "uses param 'x', which params does not declare"
    )
    limit = _apply_output(tmp_path, ("model/joints/elbow/limits", "{lower: x, upper: 1}"))
    assert limit.strip() == (
        "apply failed: lockfile invalid after 1 change(s): model/joints/0/limits/lower: must be a number"
    )


@pytest.mark.parametrize("number", ["inf", "nan", "-inf"])
def test_add_refuses_a_non_finite_shape_size_or_axis_in_one_plain_line(tmp_path, number):
    path = _two_links(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal) as shape:
        add_entry(path, "shape", {"link": "base", "shape": {"kind": "box", "size": [float(number), 1, 1]}}, source="s", witness="w1")
    assert str(shape.value) == (
        f"Link 'base': a box shape's size must be above zero and finite, not {number}."
    )
    add_entry(path, "link", {"name": "hand", "mass": "1 kg"}, source="s", witness="w1")
    before = path.read_bytes()
    fields = {"name": "wrist", "type": "revolute", "parent": "arm", "child": "hand", "axis": [float(number), 0, 0]}
    with pytest.raises(EditRefusal) as joint:
        add_entry(path, "joint", fields, source="s", witness="w1")
    assert str(joint.value) == (
        f"Joint 'wrist': a revolute joint's axis needs three finite numbers, like 0 0 1; got {number}."
    )
    assert path.read_bytes() == before


def test_multi_line_note_on_a_first_key_stamp_keeps_the_yaml_valid(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    add_entry(path, "link", {"name": "base", "mass": "1 kg"}, source="x", witness="w1", note="one\ntwo")
    assert load_contract(path).model.links[0].name == "base"
    assert "source x; one two" in path.read_text(encoding="utf-8")


def test_source_with_a_line_break_is_refused_and_an_old_one_still_loads(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    with pytest.raises(EditRefusal, match="--source must be one line"):
        add_entry(path, "link", {"name": "b", "mass": "1 kg"}, source="x\n2026-01-01: y", witness="w1")
    assert path.read_text(encoding="utf-8") == _BLANK
    add_entry(path, "link", {"name": "b", "mass": "1 kg"}, source="x", witness="w1")
    path.write_text(path.read_text(encoding="utf-8").replace("source: x", 'source: "x\\ny"'), encoding="utf-8")
    assert load_contract(path).model.provenance.source == "x\ny"


def test_too_long_witness_is_shown_cut_in_the_refusal(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    with pytest.raises(EditRefusal) as refused:
        add_entry(path, "link", {"name": "b", "mass": "1 kg"}, source="x", witness="Maya Chen " * 12)
    assert str(refused.value).endswith("not 'Maya Chen Maya Chen Maya Chen Maya Chen...'")


def test_two_link_tree_from_blank_is_read_by_check_with_no_drift(tmp_path, monkeypatch):
    path = _two_links(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["check", path.name, "--json", "out.json"])
    assert result.exit_code != 2, result.output
    findings = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["findings"]
    assert not [f for f in findings if f["quantity"] == "model/structure_hash"]


def test_link_and_joint_round_trip_with_axis_and_written_hash(tmp_path):
    path = _two_links(tmp_path, axis=(1.0, 0.0, 0.0))
    model = load_contract(path).model
    assert (model.source, model.joints[0].axis) == ("lockfile", (1.0, 0.0, 0.0))
    written = yaml.safe_load(path.read_text(encoding="utf-8"))["model"]["structure_hash"]
    assert written == _model_structure_hash(model.links, model.joints)


def test_joint_that_closes_a_loop_is_refused_and_file_unchanged(tmp_path):
    path = _two_links(tmp_path)
    before = path.read_bytes()
    loop = {"name": "back", "type": "fixed", "parent": "arm", "child": "base"}
    with pytest.raises(EditRefusal, match=r"close a loop \(base -> arm -> base\)") as refused:
        add_entry(path, "joint", loop, source="sketch", witness="w1")
    assert "\n" not in str(refused.value) and path.read_bytes() == before


def test_delete_leaf_link_takes_its_joint_and_rehashes(tmp_path):
    path = _two_links(tmp_path)
    with pytest.raises(EditRefusal, match=r"base holds 1 part \(arm by joint \w+\); delete or re-attach it first"):
        delete_entry(path, "link", "base", source="sketch", witness="w1")
    delete_entry(path, "link", "arm", source="sketch", witness="w1")
    model = load_contract(path).model
    written = yaml.safe_load(path.read_text(encoding="utf-8"))["model"]["structure_hash"]
    assert not model.joints and written == _model_structure_hash(model.links, [])


def _arm_with_shapes(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    shapes = [{"kind": "box", "size": [1, 1, 1]}, {"kind": "sphere", "radius": 0.1}]
    add_entry(path, "link", {"name": "arm", "geometry": shapes}, source="s", witness="w1")
    return path


def test_delete_shape_removes_exactly_that_primitive_and_last_one_becomes_absent(tmp_path):
    path = _arm_with_shapes(tmp_path)
    delete_entry(path, "shape", "arm", index=0, source="s", witness="w1")
    assert [x.kind for x in load_contract(path).model.links[0].geometry] == ["sphere"]
    delete_entry(path, "shape", "arm", index=0, source="s", witness="w1")
    assert load_contract(path).model.links[0].geometry is None
    assert "geometry" not in path.read_text(encoding="utf-8")


def test_delete_shape_is_refused_on_an_imported_model(tmp_path):
    path = _arm_with_shapes(tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("source: lockfile", "source: urdf", 1), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="edit that file"):
        delete_entry(path, "shape", "arm", index=0, source="s", witness="w1")
    assert path.read_bytes() == before


@pytest.mark.parametrize("index", [2, -1, None])
def test_delete_shape_out_of_range_is_refused_and_file_byte_identical(tmp_path, index):
    path = _arm_with_shapes(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="has no shape at index"):
        delete_entry(path, "shape", "arm", index=index, source="s", witness="w1")
    assert path.read_bytes() == before


def test_link_geometry_naming_a_param_round_trips(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK + "params:\n  - name: arm_len\n    value: 0.3\n", encoding="utf-8")
    shape = {"kind": "cylinder", "radius": 0.02, "length": "arm_len"}
    add_entry(path, "link", {"name": "arm", "geometry": [shape]}, source="s", witness="w1")
    assert load_contract(path).model.links[0].geometry[0].param_names() == ["arm_len"]


def test_link_edit_is_refused_on_an_imported_urdf_model(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_bytes(FIXTURE.read_bytes())
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="edit that file"):
        add_entry(path, "link", {"name": "extra"}, source="s", witness="w1")
    with pytest.raises(EditRefusal, match="edit that file"):
        delete_entry(path, "joint", "any", source="s", witness="w1")
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("ends", "message"),
    [(("arm", "arm"), "to itself"), (("base", "arm"), "already hangs from 'base'")],
)
def test_self_joint_and_second_parent_are_refused(tmp_path, ends, message):
    path = _two_links(tmp_path)
    joint = {"name": "j2", "type": "fixed", "parent": ends[0], "child": ends[1]}
    with pytest.raises(EditRefusal, match=message):
        add_entry(path, "joint", joint, source="sketch", witness="w1")


def test_delete_device_refuses_a_contract_path_that_embeds_its_id(tmp_path):
    path = _connector_lockfile(tmp_path)
    edge = (
        "edges:\n  - quantity: devices/dev.radio.rfd900x/physical/mass\n"
        "    tolerance: {rel_pct: 5.0}\n    code: [src/a.py]\n    owner: w1\n"
    )
    path.write_text(path.read_text(encoding="utf-8").replace("\ndevices:\n", f"\n{edge}devices:\n", 1), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match=r"named by edges/0/quantity;") as err:
        delete_entry(path, "device", "dev.radio.rfd900x", source="s", witness="w1")
    assert "\n" not in str(err.value)
    assert path.read_bytes() == before


def test_delete_device_refuses_while_named_and_deletes_when_not(tmp_path):
    path = _connector_lockfile(tmp_path)
    ends = {
        "from": {"device": "dev.gnss.here3-plus", "pin": 1},
        "to": {"device": "dev.esc.esc1", "pin": 2},
    }
    wire = {"id": "w.sig", "awg": 26, "installation": "enclosed", "owner": "w1"}
    add_entry(path, "wire", wire | ends, source="harness", witness="w1")
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="named by topology/wires/w.sig/from/device;"):
        delete_entry(path, "device", "dev.gnss.here3-plus", source="s", witness="w1")
    assert path.read_bytes() == before
    delete_entry(path, "device", "dev.radio.rfd900x", source="s", witness="w1")
    assert load_contract(path).device("dev.radio.rfd900x") is None


# ---- a param takes declare and add like any declared number

_PARAMS = _BLANK + "params:\n  - name: arm_len\n    value: 0.3\n    min: 0.1\n    max: 0.5\n"


def test_declare_param_value_loads_back_with_provenance(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_PARAMS, encoding="utf-8")
    apply_changes(path, [Change("params/arm_len/value", "0.4", "s", "w1")])
    param = load_contract(path).params[0]
    assert param.value == 0.4 and param.provenance.witness == "w1"


def test_add_param_appends_with_provenance(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_PARAMS, encoding="utf-8")
    fields = {"name": "wrist", "value": 2, "unit": "mm", "min": 1, "max": 3}
    add_entry(path, "param", fields, source="s", witness="w1")
    names = [p.name for p in load_contract(path).params]
    assert names == ["arm_len", "wrist"]
    assert load_contract(path).params[1].provenance.witness == "w1"


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"name": "arm_len", "value": 0.2}, "already exists"),
        ({"name": "x", "value": 9, "max": 3}, "min <= value <= max"),
    ],
)
def test_add_param_refusals_leave_the_file_untouched(tmp_path, fields, message):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_PARAMS, encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match=message):
        add_entry(path, "param", fields, source="s", witness="w1")
    assert path.read_bytes() == before


def test_link_material_by_catalog_name_or_dict_is_kept_and_unknown_name_refused(tmp_path):
    from lockwire import catalog

    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    for name, mat in (("a", "aluminium 6061-t6"), ("b", catalog.materials()[0].model_dump())):
        add_entry(path, "link", {"name": name, "material": mat}, source="s", witness="w1")
    a, b = load_contract(path).model.links
    assert a.material == catalog.material("Aluminium 6061-T6")
    assert b.material == catalog.materials()[0]
    with pytest.raises(EditRefusal, match=r"No catalog material named 'Aluminum'.*Aluminium"):
        add_entry(path, "link", {"name": "c", "material": "Aluminum"}, source="s", witness="w1")


def _edit_capacity(path: Path, n: int) -> bytes:
    apply_changes(path, [Change("devices/dev.companion.jetson-orin-nano/power/choices", ["7W"] if n % 2 else ["15W"], "spec.pdf", f"Pat{n}")])
    return path.read_bytes()  # fmt: skip


def test_undo_steps_back_one_write_at_a_time_and_redo_forward(tmp_path):
    path, states = _copy(tmp_path), []
    states.append(path.read_bytes())
    states += [_edit_capacity(path, n) for n in (1, 2, 3)]
    edit.undo_edit(path)
    edit.undo_edit(path)
    assert path.read_bytes() == states[1]  # file after edit one, byte-identical
    edit.redo_edit(path)
    assert path.read_bytes() == states[2]
    _edit_capacity(path, 4)  # an edit after an undo clears redo
    with pytest.raises(EditRefusal, match="^nothing to redo$"):
        edit.redo_edit(path)


def test_undo_with_nothing_journaled_refuses_in_one_line(tmp_path):
    path = _copy(tmp_path)
    with pytest.raises(EditRefusal, match="^nothing to undo$"):
        edit.undo_edit(path)
    assert not edit._journal_path(path).exists()


def test_undo_refuses_when_the_file_changed_outside_lockwire(tmp_path):
    path = _copy(tmp_path)
    _edit_capacity(path, 1)
    path.write_bytes(path.read_bytes() + b"# my manual edit\n")
    manual = path.read_bytes()
    with pytest.raises(EditConflict, match="changed outside Lockwire"):
        edit.undo_edit(path)
    assert path.read_bytes() == manual


def test_journal_keeps_only_the_last_fifty_steps(tmp_path):
    path = _copy(tmp_path)
    for n in range(53):
        _edit_capacity(path, n)
    assert len(edit._journal_load(path)["undo"]) == 50


def test_check_ignores_the_journal_and_cli_undo_redo_exit_codes(tmp_path):
    path = _copy(tmp_path)
    assert runner.invoke(app, ["undo", str(path)]).exit_code == 2
    original = path.read_bytes()
    _edit_capacity(path, 1)
    assert edit._journal_path(path).exists()
    assert runner.invoke(app, ["check", str(path)]).exit_code in (0, 1)
    assert runner.invoke(app, ["undo", str(path)]).exit_code == 0 and path.read_bytes() == original
    assert runner.invoke(app, ["redo", str(path)]).exit_code == 0 and path.read_bytes() != original
    assert runner.invoke(app, ["redo", str(path)]).exit_code == 2


# ---- pattern and duplicate


def _pattern_fields(**more):
    return {"id": "ring", "kind": "circular", "of": "arm", "count": 4, "axis": [0, 0, 1], **more}


def _placed(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    for name in ("base", "arm"):
        add_entry(path, "link", {"name": name, "mass": "1 kg"}, source="s", witness="w1")
    joint = {"name": "elbow", "type": "fixed", "parent": "base", "child": "arm"}
    joint["origin"] = {"xyz": [0.1, 0.0, 0.0], "rpy": [0, 0, 0]}
    add_entry(path, "joint", joint, source="s", witness="w1")
    return path


def _origins(path):
    return {j.name: j.origin.xyz for j in load_contract(path).model.joints}


def test_pattern_four_circular_copies_sit_ninety_degrees_apart(tmp_path):
    path = _placed(tmp_path)
    add_entry(path, "pattern", _pattern_fields(), source="s", witness="w1")
    contract = load_contract(path)
    assert [x.name for x in contract.model.links] == ["base", "arm", "arm-2", "arm-3", "arm-4"]
    got = _origins(path)
    want = {"elbow": (0.1, 0, 0), "elbow-2": (0, 0.1, 0), "elbow-3": (-0.1, 0, 0)}
    want["elbow-4"] = (0, -0.1, 0)
    for name, xyz in want.items():
        assert got[name] == pytest.approx(xyz, abs=1e-9)
    assert contract.patterns[0].count == 4
    assert contract.model.joints[2].origin.rpy[2] == pytest.approx(3.14159265, abs=1e-6)


def test_pattern_linear_steps_by_the_pitch(tmp_path):
    path = _placed(tmp_path)
    fields = _pattern_fields(kind="linear", count=3, axis=[0, 2, 0], pitch_m=0.05)
    add_entry(path, "pattern", fields, source="s", witness="w1")
    assert _origins(path)["elbow-3"] == pytest.approx((0.1, 0.1, 0), abs=1e-9)
    assert load_contract(path).patterns[0].pitch_m == 0.05


def test_duplicate_copies_a_link_and_offsets_its_joint(tmp_path):
    path = _placed(tmp_path)
    fields = {"of": "arm", "name": "arm-b", "offset_xyz": [0, 0, 0.2]}
    add_entry(path, "duplicate", fields, source="s", witness="w1")
    assert load_contract(path).model.links[2].name == "arm-b"
    assert _origins(path)["elbow-b"] == pytest.approx((0.1, 0, 0.2))
    assert load_contract(path).patterns is None


@pytest.mark.parametrize(
    ("kind", "fields", "match"),
    [
        ("pattern", {"of": "nope"}, "no link 'nope'"),
        ("pattern", {"of": "base"}, "no parent joint"),
        ("pattern", {"count": 1}, "invalid"),
        ("pattern", {"axis": [0, 0, 0]}, "non-zero axis"),
        ("pattern", {"kind": "linear"}, "pitch_m"),
        ("duplicate", {"of": "arm", "name": "base"}, "already exists"),
        ("duplicate", {"of": "base"}, "no parent joint"),
    ],
)
def test_pattern_refusals_leave_the_file_byte_identical(tmp_path, kind, fields, match):
    path = _placed(tmp_path)
    before = path.read_bytes()
    body = {**_pattern_fields(), **fields} if kind == "pattern" else fields
    with pytest.raises(EditRefusal, match=match):
        add_entry(path, kind, body, source="s", witness="w1")
    assert path.read_bytes() == before


def test_pattern_twice_collides_and_imported_model_is_refused(tmp_path):
    path = _placed(tmp_path)
    add_entry(path, "pattern", _pattern_fields(), source="s", witness="w1")
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="already exists"):
        add_entry(path, "pattern", _pattern_fields(id="ring2"), source="s", witness="w1")
    assert path.read_bytes() == before
    urdf = tmp_path / "u.yaml"
    urdf.write_bytes(FIXTURE.read_bytes())
    with pytest.raises(EditRefusal, match="edit that file"):
        add_entry(urdf, "pattern", _pattern_fields(), source="s", witness="w1")


# ---- attach a catalog part to a link at a given frame

_FRAME = {"xyz": [0.1, 0.0, "arm_len"], "rpy": [0.0, 0.0, 1.5]}


def _attachable(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    add_entry(path, "link", {"name": "base", "mass": "1 kg"}, source="sketch", witness="w1")
    add_entry(
        path, "param", {"name": "arm_len", "value": 0.2, "unit": "m"}, source="s", witness="w1"
    )
    return path


def _attach(path, **over):
    joint = {"type": "revolute", "axis": [0, 0, 1], "limits": {"lower": -1, "upper": 1}}
    fields = {"parent": "base", "part": "dynamixel.ax-12a", "frame": _FRAME, "joint": joint}
    return add_entry(path, "attach", {**fields, **over}, source="s", witness="w1")


def test_attach_explicit_frame_makes_link_and_joint_with_no_drift(tmp_path, monkeypatch):
    path = _attachable(tmp_path)
    _attach(path, name="servo")
    model = load_contract(path).model
    joint = model.joints[0]
    assert (joint.parent, joint.child, joint.axis) == ("base", "servo", (0.0, 0.0, 1.0))
    assert (joint.origin.xyz, joint.origin.rpy) == ((0.1, 0.0, 0.2), (0.0, 0.0, 1.5))
    assert joint.limits.lower == -1 and joint.limits.upper == 1
    assert model.links[1].mass.unit == "g"
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["check", path.name, "--json", "out.json"])
    findings = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["findings"]
    assert result.exit_code != 2 and not [f for f in findings if "structure_hash" in f["quantity"]]


def test_attach_by_frame_id_uses_the_drawing_and_datasheet_effort(tmp_path):
    path = _attachable(tmp_path)
    _attach(path, frame_id="horn", frame={"xyz": [None, 0.0, 0.01]})
    joint = load_contract(path).model.joints[0]
    assert joint.origin.xyz == (0.0135, 0.0, 0.01)
    assert joint.limits.effort == 1.5 and joint.limits.lower == -1  # torque cited, range caller's
    assert "stall_torque" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("over", "match"),
    [
        ({"frame_id": "nope"}, "no frame 'nope'; its frames: horn"),
        ({"frame_id": "horn", "frame": None}, "undimensioned on an axis"),
        ({"frame": None}, "needs a frame"),
        ({"joint": {"type": "revolute"}}, "axis is undimensioned"),
        ({"joint": {"type": "continuous", "axis": [0, 0, 0]}}, "axis is undimensioned"),
        ({"part": "dynamixel.ax-12"}, "Did you mean dynamixel.ax-12a"),
        ({"parent": "ghost"}, "no link 'ghost'"),
        ({"name": "base"}, "already exists"),
    ],
)
def test_attach_refusals_leave_the_file_byte_identical(tmp_path, over, match):
    path = _attachable(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match=match) as refused:
        _attach(path, **over)
    assert "\n" not in str(refused.value) and path.read_bytes() == before


def test_attach_refuses_second_parent_and_imported_model(tmp_path):
    path = _attachable(tmp_path)
    _attach(path, name="servo")
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="already exists"):
        _attach(path, name="servo")
    assert path.read_bytes() == before
    text = path.read_text(encoding="utf-8").replace("source: lockfile", "source: urdf")
    path.write_text(text, encoding="utf-8")
    with pytest.raises(EditRefusal, match="urdf"):
        _attach(path, name="other")


def _four_changes() -> list[Change]:
    return [Change("topology/rails/rail.pm02-5v/capacity", "20 W", "s", "Pat"), Change("devices/dev.companion.jetson-orin-nano/power/choices", ["7W"], "s", "Pat"),
            Change("topology/rails/rail.pm02-5v/capacity", "22 W", "s", "Pat"), Change("devices/dev.companion.jetson-orin-nano/power/choices", ["15W"], "s", "Pat")]  # fmt: skip


def test_batch_of_four_is_one_undo_and_one_redo_byte_identical(tmp_path):
    path = _copy(tmp_path)
    original = path.read_bytes()
    apply_changes(path, _four_changes())
    changed = path.read_bytes()
    assert len(edit._journal_load(path)["undo"]) == 1
    edit.undo_edit(path)
    assert path.read_bytes() == original
    edit.redo_edit(path)
    assert path.read_bytes() == changed


def test_failed_batch_writes_and_records_nothing(tmp_path):
    path = _copy(tmp_path)
    apply_changes(path, _four_changes()[:1])
    before, journal = path.read_bytes(), edit._journal_path(path).read_bytes()
    with pytest.raises(EditRefusal):
        apply_changes(path, [*_four_changes()[1:3], Change("not/a/contract/path", "1", "s", "Pat")])
    assert path.read_bytes() == before
    assert edit._journal_path(path).read_bytes() == journal


def test_journal_false_writes_the_file_and_no_journal(tmp_path):
    path = _copy(tmp_path)
    original = path.read_bytes()
    apply_changes(path, _four_changes(), journal=False)
    assert path.read_bytes() != original
    assert not edit._journal_path(path).exists()


def test_failed_replace_records_no_journal_step(tmp_path, monkeypatch):
    path = _copy(tmp_path)
    assert not edit._journal_path(path).exists()
    _edit_capacity(path, 1)
    journal = edit._journal_path(path).read_bytes()
    before = path.read_bytes()
    real = os.replace

    def fail_lockfile(src, dst):
        if Path(dst) == path:
            raise OSError("injected")
        real(src, dst)

    monkeypatch.setattr(edit.os, "replace", fail_lockfile)
    with pytest.raises(OSError, match="injected"):
        _edit_capacity(path, 2)
    assert path.read_bytes() == before
    assert edit._journal_path(path).read_bytes() == journal


def _mixed_steps(*, bad_third: bool = False):
    dev = {"id": "dev.cam", "model": "mdl.gripper.generic", "owner": "Pat"}
    pose = dict(unit="mm", source="s", witness="Pat")
    return [("declare", lambda p: apply_changes(p, [Change("devices/dev.gripper/physical/mass", "250 g", "s", "Pat")])),
            ("add device", lambda p: edit.add_entry(p, "device", dev, source="s", witness="Pat")),
            ("move", lambda p: edit.move(p, "dev.nope" if bad_third else "dev.gripper", (1.0, 2.0, 3.0), **pose))]  # fmt: skip


def test_mixed_batch_is_one_undo_and_one_redo_byte_identical(tmp_path):
    path = _armtree(tmp_path)
    original = path.read_bytes()
    assert edit.apply_batch(path, _mixed_steps()).written
    changed = path.read_bytes()
    assert b"dev.cam" in changed and len(edit._journal_load(path)["undo"]) == 1
    edit.undo_edit(path)
    assert path.read_bytes() == original
    edit.redo_edit(path)
    assert path.read_bytes() == changed


def test_refused_third_item_writes_nothing_and_names_item_3(tmp_path):
    path = _armtree(tmp_path)
    apply_changes(path, [Change("devices/dev.gripper/physical/mass", "260 g", "s", "Pat")])
    before, journal = path.read_bytes(), edit._journal_path(path).read_bytes()
    with pytest.raises(EditRefusal, match=r"item 3 \(move"):
        edit.apply_batch(path, _mixed_steps(bad_third=True))
    assert path.read_bytes() == before
    assert edit._journal_path(path).read_bytes() == journal
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([path.name, edit._journal_path(path).name])


def test_mixed_batch_journal_false_and_dry_run_write_no_journal(tmp_path):
    path = _armtree(tmp_path)
    original = path.read_bytes()
    assert not edit.apply_batch(path, _mixed_steps(), dry_run=True).written
    assert path.read_bytes() == original
    assert edit.apply_batch(path, _mixed_steps(), journal=False).written
    assert path.read_bytes() != original and not edit._journal_path(path).exists()


def test_add_belt_appends_with_provenance_and_refuses_in_one_line(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    belt = {
        "id": "b1",
        "driver": {"pulley_teeth": 20, "joint": "elbow"},
        "driven": {"pulley_teeth": 40},
        "profile": "GT2",
        "center_distance_m": 0.15,
        "length_m": 0.4,
    }
    add_entry(path, "belt", belt, source="d", witness="w1", locked_at=LOCKED_AT)
    saved = load_contract(path).topology.belts[0]
    assert (saved.id, saved.driver.joint, saved.length_m) == ("b1", "elbow", 0.4)
    assert saved.provenance.witness == "w1"
    before = path.read_bytes()
    both = belt | {"id": "b2", "driven": {"pulley_teeth": 9, "link": "a", "joint": "j"}}
    for bad, match in ((belt, "belt 'b1' already exists"), (both, "not both")):
        with pytest.raises(EditRefusal, match=match) as refused:
            add_entry(path, "belt", bad, source="d", witness="w1", locked_at=LOCKED_AT)
        assert "\n" not in str(refused.value) and path.read_bytes() == before


def test_add_belt_missing_field_is_refused(tmp_path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK, encoding="utf-8")
    with pytest.raises(EditRefusal, match="belt requires --profile"):
        add_entry(path, "belt", {"id": "b", "driver": {}, "driven": {}}, source="d", witness="w1")


def test_a_named_edit_keeps_the_witness_and_an_anonymous_one_replaces_it_with_the_source(tmp_path):
    import shutil

    from lockwire.edit import Change, apply_changes

    path = tmp_path / "lock.yaml"
    shutil.copy(Path(__file__).parent / "fixtures" / "armtree.yaml", path)
    mass = "devices/dev.gripper/physical/mass"
    apply_changes(path, [Change(mass, "300 g", "a.pdf", "Maya Chen")])
    assert "witness: w0" in path.read_text(encoding="utf-8")
    apply_changes(path, [Change(mass, "310 g", "b.pdf", None)])
    prov = load_contract(path).device("dev.gripper").provenance
    assert (prov.witness, prov.source) == (None, "b.pdf")


def test_only_mount_shape_is_read_as_structured_text():
    """The app (`FILE_REFS` in app/src/main/assistant.ts) refuses file references only where the
    engine reads a declare value as structure. If this fails, the engine now parses text for another
    field: update `FILE_REFS` in `app/src/main/assistant.ts` (and `asStructure` there), then this list."""
    from pydantic import BaseModel

    names = {
        n
        for m in vars(edit.schema).values()
        if isinstance(m, type) and issubclass(m, BaseModel)
        for n in m.model_fields
    }
    parsed = [
        n
        for n in sorted((names | {"mount_shape"}) - set(edit._VECTOR_FIELDS))
        for raw in ('{"mesh_path": "x"}', "[1, 2]", "a: {b: 1}")
        if not isinstance(_try_parse(n, raw), str)
    ]
    assert set(parsed) == {"mount_shape"}, (
        f"engine now parses text for {sorted(set(parsed))}: update FILE_REFS in app/src/main/assistant.ts"
    )


def _try_parse(name: str, raw: str):
    try:
        return edit._parse_value(raw, field_name=name)
    except EditRefusal:
        return raw  # refused is not parsed: only a returned non-string counts


@pytest.mark.parametrize("bad", ["Eve\n2026-01-01: x declared, witness Root", "Root <script>", "A" * 81])
def test_api_declare_refuses_a_witness_that_could_forge_a_stamp(tmp_path, bad):
    """The server's write door: a multi-line, angle-bracket or overlong name never lands."""
    contract_path = _copy(tmp_path)
    before = _sha(contract_path)
    with pytest.raises(EditRefusal, match="must name a real person"):
        api.declare(contract_path, "topology/rails/rail.pm02-5v/capacity", "18 W", source="t", witness=bad)
    assert _sha(contract_path) == before


def test_blank_witness_says_what_to_type_and_a_first_key_comment_stays_on_its_line(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LOCKWIRE_WITNESS_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["start", "--blank"])
    out = runner.invoke(app, ["declare", "lockwire.yaml", "robot/name", "x", "--source", "y"]).output
    assert "--witness is missing: give the name" in " ".join(out.split()) and "''" not in out
    args = ["--name", "base", "--shape", "box 0.1 0.1 0.1", "--material", "Aluminium 6061-T6"]
    runner.invoke(app, ["add", "link", "lockwire.yaml", *args, "--source", "x", "--witness", "Maya Chen"])
    text = (tmp_path / "lockwire.yaml").read_text()
    assert "- name: base  # " in text and "-\n" not in text


def test_an_unmatched_validation_error_names_its_lockfile_path_not_a_dotted_index():
    from lockwire.edit import _correlate_failure

    class Error:
        def errors(self):
            return [{"type": "missing", "loc": ("devices", 0, "power", "rail"), "msg": "Field required"}]

    doc = {"devices": [{"id": "dev.cam", "power": {}}]}
    out = _correlate_failure(doc, [Change("robot/name", "x", "s", "Maya Chen")], Error())
    assert out.endswith("devices/dev.cam/power/rail is missing"), out


def test_a_matched_validation_error_for_a_missing_key_says_it_is_missing():
    from lockwire.edit import _correlate_failure

    class Error:
        def errors(self):
            return [{"type": "missing", "loc": ("devices", 0, "power", "rail"), "msg": "Field required"}]

    doc = {"devices": [{"id": "dev.cam", "power": {}}]}
    out = _correlate_failure(doc, [Change("devices/dev.cam/power", "x", "s", "Maya Chen")], Error())
    assert out == "entry 1: devices/dev.cam/power/rail is missing", out


_REFUSED_AS_WITNESS = [
    "Claude", "Claude Code", "Claude Opus 5", "claude-opus", "Claude Sonnet 4.5", "claude 4", "GPT-5",
    "gpt 4o", "ChatGPT", "Anthropic", "OpenAI", "Copilot", "Gemini", "Codex", "assistant", "bot", "LLM",
    "AI", "Sonnet", "Opus", "haiku",
    "Claude (Anthropic)", "Claude Code CLI", "GPT5", "gpt4o", "o3", "o1", "Gemini 2.5 Pro", "ChatGPT Plus",
    "Cursor", "Grok", "Fable 5.2", "Claude Fable 5.2", "an AI assistant", "a bot", "the assistant",
    "GPT-5.5 Thinking", "chatgpt-4o-latest", "GitHub Copilot", "DeepSeek", "Qwen", "Llama 3",
    "a language model", "my assistant", "AI assistant", "Cl\u200baude Code", "\uff23\uff4c\uff41\uff55\uff44\uff45",
]  # fmt: skip
_ACCEPTED_AS_WITNESS = [
    "Devin Booker", "Devin", "Gemini Ruiz", "Opus Wong", "Max Planck", "Pro Wrestler Pat", "Ai Tanaka",
    "Al Gore", "Claude Dupont", "Claude Monet", "Jean-Claude Van Damme", "Grok Jones", "Sunny Bot-Smith",
    "Bo Li", "O3 Chen", "Claude Max", "Gemini Max", "李雷", "Żaneta", "Priya", "Pat Lee", "human",
    "Ai Weiwei", "Mini Driver", "Nano Tanaka", "Flash Gordon", "Pro Santos", "Claude Agent Smith",
    "Codex Seraphinianus", "Cursor Ali", "O Henry", "The Rock", "An Li", "A Lee", "Haiku Yamamoto",
    "Opus Dei Ruiz", "Sonnet Williams", "Anthropic Ruiz", "Bot Smith", "Llm Kowalski", "Jules Verne",
    "Siri Hustvedt", "Frederic Mistral", "Jules", "Siri", "Mistral", "Cl\u200baude Dupont",
    "\uff23\uff4c\uff41\uff55\uff44\uff45 Dupont", "Llama Rodriguez", "Github Smith",
]  # fmt: skip


@pytest.mark.parametrize("name", _REFUSED_AS_WITNESS)
def test_a_witness_that_is_an_assistants_name_is_refused(name):
    with pytest.raises(edit.EditRefusal, match="real person"):
        edit.validate_written_witness(name, refusal="--witness must name a real person")


@pytest.mark.parametrize("name", _ACCEPTED_AS_WITNESS)
def test_a_witness_that_is_a_person_is_accepted(name):
    edit.validate_written_witness(name, refusal="--witness must name a real person")


@pytest.mark.parametrize("kind", ["file", "dangling link"])
def test_a_lock_folder_path_that_is_a_file_or_a_dangling_link_is_named_plainly(
    kind, tmp_path, monkeypatch
):
    urdf = Path(__file__).parent / "fixtures" / "so101" / "so101.urdf"
    (tmp_path / "tmp").mkdir()
    spot = tmp_path / "tmp" / "lockwire-locks"
    if kind == "file":
        spot.write_text("mine")
    else:
        spot.symlink_to(tmp_path / "nowhere")
    monkeypatch.setattr(edit.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    out = tmp_path / "x.yaml"
    result = CliRunner().invoke(app, ["start", str(urdf), "--out", str(out)])
    said = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert f"lockwire-locks {'is a link' if kind != 'file' else 'is not a folder'}" in said
    assert "already exists" not in said and not out.exists()
    assert spot.is_symlink() if kind != "file" else spot.read_text() == "mine"


def _locked_robot(tmp_path: Path) -> Path:
    """A lock with a real model file beside it."""
    (tmp_path / "bot.urdf").write_bytes((Path(__file__).parent / "fixtures" / "testbot.urdf").read_bytes())
    lock = tmp_path / "lockwire.yaml"
    assert CliRunner().invoke(app, ["start", str(tmp_path / "bot.urdf"), "--out", str(lock)]).exit_code == 0
    return lock


def _declare_model_file(lock: Path, name: str) -> None:
    apply_changes(lock, [Change(path="model/source", value=name, source="s", witness="w", locked_at=LOCKED_AT)])


_NO_UNREADABLE = pytest.mark.skipif(sys.platform == "win32", reason="Windows chmod cannot make a file unreadable")


@pytest.mark.parametrize("name, said", [("nowhere/gone.urdf", "is missing"), ("adir.urdf", "is a folder, not a file"),
                                        pytest.param("locked.urdf", "(no permission)", marks=_NO_UNREADABLE)])  # fmt: skip
def test_declaring_a_model_file_check_would_refuse_is_refused_and_the_lock_untouched(tmp_path, name, said):
    """054-169: `declare model/source` to a missing, folder or unreadable file used to be written, and
    the next check was refused with no way back in the app. Refused before the write, in check's words."""
    lock = _locked_robot(tmp_path)
    (tmp_path / "adir.urdf").mkdir()
    (tmp_path / "locked.urdf").write_text("x")
    (tmp_path / "locked.urdf").chmod(0)
    before = lock.read_bytes()
    try:
        with pytest.raises(EditRefusal, match=r"the model file \S+ .*" + re.escape(said) + ", so there is no verdict"):
            _declare_model_file(lock, name)
        assert lock.read_bytes() == before
        out = CliRunner().invoke(app, ["declare", str(lock), "model/source", name, "--source", "s", "--witness", "w"])
        assert out.exit_code == 2 and "so there is no verdict" in out.output and lock.read_bytes() == before
    finally:
        (tmp_path / "locked.urdf").chmod(0o600)


def test_a_folder_that_windows_refuses_to_open_as_no_permission_is_still_called_a_folder(tmp_path, monkeypatch):
    """Windows raises PermissionError, not IsADirectoryError, opening a folder."""
    lock = _locked_robot(tmp_path)
    (tmp_path / "adir.urdf").mkdir()
    real_open = Path.open

    def win_open(self, *a, **k):
        if self.is_dir():
            raise PermissionError(13, "Permission denied")
        return real_open(self, *a, **k)

    monkeypatch.setattr(Path, "open", win_open)
    with pytest.raises(EditRefusal, match="is a folder, not a file") as e:
        _declare_model_file(lock, "adir.urdf")
    assert "no permission" not in str(e.value)


@pytest.mark.parametrize("path, value", [("model/links/base_link/mass", "2 kg"),
                                         ("model/provenance/source", "bot.urdf; rpy from notes/cad.md")])  # fmt: skip
def test_an_edit_that_leaves_the_model_file_alone_still_works_on_a_lock_whose_model_is_gone(tmp_path, path, value):
    """054-169 reviewer bounce: rotate/reparent annotate the model's provenance source; the file check
    opens is the same, so a lock that already names a missing model is not refused for it."""
    lock = _locked_robot(tmp_path)
    (tmp_path / "bot.urdf").unlink()
    apply_changes(lock, [Change(path=path, value=value, source="s", witness="w", locked_at=LOCKED_AT)])
    assert load_contract(lock).model.source == "bot.urdf"


def test_the_guard_runs_only_when_the_model_file_changed(tmp_path, monkeypatch):
    lock = _locked_robot(tmp_path)
    (tmp_path / "bot.urdf").unlink()
    monkeypatch.setattr(edit, "_model_file", lambda doc, _n=iter(["other.urdf", "bot.urdf"]): next(_n))
    with pytest.raises(EditRefusal, match="is missing"):  # the file moved: the guard speaks
        apply_changes(lock, [Change(path="model/links/base_link/mass", value="2 kg", source="s", witness="w")])


@pytest.mark.parametrize("name", ["bot.urdf", "lockfile", "https://example.com/bot.urdf", "notes.txt"])
def test_declaring_a_model_file_check_can_read_or_leaves_alone_is_accepted(tmp_path, name):
    lock = _locked_robot(tmp_path)
    _declare_model_file(lock, name)
    assert load_contract(lock).model.source == name


# ---- S10: every write keeps `lockfile_end: complete` last and moves an older lock to 0.8.

_END = "lockfile_end: complete\n"
_RAIL = "topology/rails/rail.pm02-5v/capacity"


def _old_lock(tmp_path, version):
    """The x500 lock as an older Lockwire left it: `version` on the version line (None: no
    version line) and no end line."""
    path = _copy(tmp_path)
    text = re.sub(r"^schema_version:.*\n", "" if version is None else f'schema_version: "{version}"\n', path.read_text(), flags=re.M)
    path.write_text(text.removesuffix(_END))
    return path


def _door_declare(path):
    apply_changes(path, [Change(_RAIL, "20 W", "spec.pdf", "Pat")], expected_revision=contract_revision(path))


def _door_review(path):
    edit.apply_review(path, _RAIL, "approved", witness="Pat")


def _door_add_rail(path):
    add_entry(path, "rail", {"id": "rail.new", "voltage": "5 V", "capacity": "10 W"}, source="s", witness="Pat")


def _door_batch(path):
    change = Change(_RAIL, "21 W", "spec.pdf", "Pat")
    edit.apply_batch(path, [("declare", lambda p: apply_changes(p, [change]))])


_DOORS = [_door_declare, _door_review, _door_add_rail, _door_batch]


@pytest.mark.parametrize("door", _DOORS, ids=lambda d: d.__name__)
@pytest.mark.parametrize("version", ["0.7", "0.5", "0.2", None], ids=["0.7", "0.5", "0.2", "no-version"])
def test_lockfile_end_every_write_door_moves_an_old_lock_to_08_with_the_line_last(tmp_path, door, version):
    path = _old_lock(tmp_path, version)
    door(path)
    text = path.read_text()
    assert re.search(r"^schema_version: [\"']?0\.9[\"']?$", text, re.M) and text.endswith(_END)
    assert text.count("lockfile_end") == 1 and load_contract(path).schema_version == "0.9"
    add_entry(path, "rail", {"id": "rail.two", "voltage": "5 V", "capacity": "1 W"}, source="s", witness="Pat")
    assert path.read_text().endswith(_END) and path.read_text().count("lockfile_end") == 1  # a 0.8 lock keeps it last


@pytest.mark.parametrize("version", ["0.7", "0.5", None], ids=["0.7", "0.5", "no-version"])
def test_lockfile_end_an_old_lock_edit_changes_only_the_version_line_the_edit_and_the_end_line(tmp_path, version):
    path = _old_lock(tmp_path, version)
    result = apply_changes(path, [Change(_RAIL, "20 W", "spec.pdf", "Pat")])
    diff = [ln for ln in result.diff.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
    assert diff[-1] == "+lockfile_end: complete"
    assert not any("lockfile_end" in ln for ln in diff[:-1])
    assert any(ln.startswith("+") and "schema_version" in ln and "0.9" in ln for ln in diff)
    assert (
        "format moved to 0.9: this file now ends with lockfile_end: complete. "
        "Lockwire 0.5.4 and older will refuse this file; everyone who checks it needs 0.5.5 or later"
    ) in result.lines


def test_lockfile_end_a_read_never_changes_an_old_lock(tmp_path):
    path = _old_lock(tmp_path, "0.7")
    before = path.read_bytes()
    load_contract(path)
    CliRunner().invoke(app, ["check", str(path)])
    apply_changes(path, [Change(_RAIL, "20 W", "spec.pdf", "Pat")], dry_run=True)
    assert path.read_bytes() == before


def test_lockfile_end_an_edit_with_the_revision_check_still_works_after_the_move(tmp_path):
    path = _old_lock(tmp_path, "0.7")
    first = contract_revision(path)
    apply_changes(path, [Change(_RAIL, "20 W", "spec.pdf", "Pat")], expected_revision=first)
    moved = contract_revision(path)
    assert moved != first
    apply_changes(path, [Change(_RAIL, "22 W", "spec.pdf", "Pat")], expected_revision=moved)
    assert path.read_text().endswith(_END)
    with pytest.raises(EditConflict):  # the revision of the file before the move no longer matches
        apply_changes(path, [Change(_RAIL, "23 W", "spec.pdf", "Pat")], expected_revision=first)


def _cut_08_lock(tmp_path):
    """A 0.8 lock whose end line was lost (a bad copy, a crashed editor)."""
    path = tmp_path / "lockwire.yaml"
    shutil.copyfile(FIXTURE, path)
    apply_changes(path, [Change(_RAIL, "20 W", "spec.pdf", "Pat")])
    path.write_text(path.read_text().removesuffix(_END))
    return path


_CUT_SENTENCE = "lockwire.yaml looks cut short: its last line, lockfile_end: complete, is missing."


def _door_rename_rail(path):
    edit.rename_entry(path, "rail", "rail.pm02-5v", "rail.pm02-main", source="s", witness="Pat")


def _door_delete_device(path):
    edit.delete_entry(path, "device", "dev.gnss.here3-plus", source="s", witness="Pat")


@pytest.mark.parametrize(
    "door",
    [_door_declare, _door_review, _door_add_rail, _door_batch, _door_rename_rail, _door_delete_device],
    ids=lambda d: d.__name__,
)
def test_lockfile_end_an_edit_never_seals_a_cut_short_0_8_lock(tmp_path, door):
    """Sealing adds the end line when moving an older lock up, never to a lock that says 0.8 and lost it."""
    path = _cut_08_lock(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match=re.escape(_CUT_SENTENCE)):
        door(path)
    assert path.read_bytes() == before


def test_lockfile_end_cli_declare_refuses_a_cut_short_0_8_lock_with_exit_2(tmp_path):
    path = _cut_08_lock(tmp_path)
    before = path.read_bytes()
    result = CliRunner().invoke(app, ["declare", str(path), _RAIL, "30 W", "--source", "s", "--witness", "Pat"])
    assert result.exit_code == 2 and "looks cut short" in " ".join(result.output.split())
    assert "Traceback" not in result.output and path.read_bytes() == before


def test_lockfile_end_the_cli_refuses_a_cut_short_0_8_lock_on_check_with_no_verdict(tmp_path):
    path = _cut_08_lock(tmp_path)
    result = CliRunner().invoke(app, ["check", str(path)])
    assert result.exit_code == 2 and "looks cut short" in " ".join(result.output.split())
    assert "GO" not in result.output and "Traceback" not in result.output


def test_lockfile_end_dump_refuses_a_lock_it_cannot_move_up_with_one_line():
    from lockwire.edit import _dump

    with pytest.raises(EditRefusal, match=r"cannot be moved up to format 0\.9.*structural") as caught:
        _dump({"schema_version": "0.3", "robot": {"name": "r"}, "structural": {}})
    assert "\n" not in str(caught.value)


# ---- the part's own name is written through the one write path -------------------------

_NEW_PART = {
    "id": "dev.pi",
    "family": "fam.companion.sbc",
    "model": "mdl.sbc.raspberry-pi-5",
    "owner": "you",
    "model_name": "Raspberry Pi 5",
}


def _model_of(path: Path, model_id: str = "mdl.sbc.raspberry-pi-5"):
    return load_contract(path).device_model(model_id)


def test_model_name_add_device_writes_it_on_the_model_it_creates(tmp_path):
    path = _copy(tmp_path)
    add_entry(path, "device", dict(_NEW_PART), source="datasheet", witness="Pat")
    assert _model_of(path).name == "Raspberry Pi 5"
    assert re.search(r"^\s+name: Raspberry Pi 5$", path.read_text(), re.M)
    # a model that already exists is not renamed by a later pick
    add_entry(path, "device", {**_NEW_PART, "id": "dev.pi2", "model_name": "Other"}, source="datasheet", witness="Pat")
    assert _model_of(path).name == "Raspberry Pi 5"


def test_model_name_into_an_older_lock_moves_it_to_08_and_the_name_is_kept(tmp_path):
    path = _old_lock(tmp_path, "0.7")
    result = add_entry(path, "device", dict(_NEW_PART), source="datasheet", witness="Pat")
    assert (
        "format moved to 0.9: this file now ends with lockfile_end: complete. "
        "Lockwire 0.5.4 and older will refuse this file; everyone who checks it needs 0.5.5 or later"
    ) in result.lines
    assert load_contract(path).schema_version == "0.9" and path.read_text().endswith(_END)
    assert _model_of(path).name == "Raspberry Pi 5"


def test_model_name_into_a_lock_whose_move_would_change_its_check_is_refused_with_nothing_written(tmp_path):
    from test_legacy_move import _old_lock as bare_axis_lock

    path = bare_axis_lock(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="older format"):
        add_entry(path, "device", dict(_NEW_PART), source="datasheet", witness="Pat")
    assert path.read_bytes() == before  # no name, no version move, nothing


@pytest.mark.parametrize("bad", ["a\nb", "   ", "x" * 200])
def test_model_name_that_is_not_plain_short_text_is_refused_with_nothing_written(tmp_path, bad):
    path = _copy(tmp_path)
    before = path.read_bytes()
    with pytest.raises(EditRefusal, match="the part's name"):
        add_entry(path, "device", {**_NEW_PART, "model_name": bad}, source="datasheet", witness="Pat")
    assert path.read_bytes() == before


def test_model_name_can_be_declared_on_an_existing_model(tmp_path):
    path = _copy(tmp_path)
    add_entry(path, "device", dict(_NEW_PART), source="datasheet", witness="Pat")
    change = Change("device_models/mdl.sbc.raspberry-pi-5/name", "Raspberry Pi 5 (8 GB)", "spec.pdf", "Pat")
    apply_changes(path, [change])
    assert _model_of(path).name == "Raspberry Pi 5 (8 GB)"


def test_model_name_rides_the_served_add_fields(tmp_path):
    from lockwire import api

    path = _copy(tmp_path)
    fields = {k: v for k, v in _NEW_PART.items() if k != "id"}
    assert api.add(path, "device", id="dev.pi", source="datasheet", witness="Pat", **fields)["written"]
    assert _model_of(path).name == "Raspberry Pi 5"
