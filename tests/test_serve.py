"""The sidecar: GET /v1/hello, POST /v1/run for the read-only commands,
and ``lockwire serve``'s lifecycle. Uses FastAPI's TestClient for the app itself
(no socket involved) and one real subprocess test for the actual bind/port/token/
exit lifecycle a real Electron parent would drive.

The sidecar's HTTP surface is private to the app — these tests hold that
shape, not a published contract.
"""

import hashlib
import inspect
import json
import logging
import os
import re
import signal
import shutil
import socket
import subprocess
import time
import tomllib
from pathlib import Path

import pytest
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from conftest import FIXTURES
from tests.test_api_library import review_expected_bytes
from lockwire import __version__
from lockwire import api, plugins
from lockwire import serve
from lockwire import api_payload
from lockwire.api_payload import EditPayload
from lockwire.edit import Change, contract_revision
from lockwire.api import contract_sha
from lockwire.plan import load_plan
from lockwire.schema import load_contract
from lockwire.serve import create_app


REPO_ROOT = Path(__file__).resolve().parent.parent


X500 = FIXTURES / "x500" / "contract.yaml"


CONTRACT_EMPTY = FIXTURES / "contract_empty.yaml"


SERVE_ARGV = ["uv", "run", "lockwire", "serve"]
TOKEN = "test-token"


def _client(app) -> TestClient:
    """Loopback base_url, so the Host header the tests send is the one a real
    caller sends. TestClient's default is ``http://testserver``, and accepting
    that name would mean a test-only bypass living in the production guard."""
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.fixture
def client() -> TestClient:
    return _client(create_app(TOKEN))


def _auth(token: str = TOKEN) -> dict[str, str]:
    return {"X-Lockwire-Token": token}


# --------------------------------------------------------------------- hello


def test_hello_needs_token(client: TestClient):
    response = client.get("/v1/hello")
    assert response.status_code == 401


def test_hello_wrong_token(client: TestClient):
    response = client.get("/v1/hello", headers=_auth("wrong"))
    assert response.status_code == 401


def test_hello_ok(client: TestClient):
    response = client.get("/v1/hello", headers=_auth())
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == __version__
    names = {command["name"] for command in body["commands"]}
    # `scan` and `preflight --live` are off this API entirely (O9);
    # `mcp` is a door, not a command to serve through another door.
    assert set(serve._FREE_COMMANDS) <= names


FREE_COMMANDS = {
    "start", "check", "page", "declare-form", "declare", "add", "delete", "rename", "review", "commit", "undo",
    "place", "move", "rotate", "reparent", "mount-shape", "describe", "what-if", "plan", "diff",
    "log", "report", "starters", "swap-preview", "swap-apply", "set-witness", "undo-edit", "redo-edit",
    "contract-at", "findings-export", "batch-edit", "export",
    "catalog-parts", "catalog-robots", "parts-match", "describe-system", "describe-device", "check-sim",
    "suggest-fixes", "plan-start", "upgrade",
    "explain-finding",
}  # fmt: skip


def _property_names(node) -> set[str]:
    if isinstance(node, dict):
        names = set(node.get("properties", {}))
        return names.union(*(_property_names(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(_property_names(v) for v in node))
    return set()


def test_free_sidecar_serves_exactly_the_free_commands(monkeypatch: pytest.MonkeyPatch):
    """With no plugin loaded the dispatch table is the free list and nothing else, no request
    model carries a `recording` or `preflight` field, and any other command is a 422."""
    from lockwire import plugins

    monkeypatch.setattr(plugins, "entry_points", lambda group: [])
    monkeypatch.setattr(plugins, "_ready", False)
    monkeypatch.setattr(plugins, "SERVE_COMMANDS", {})
    monkeypatch.setattr(plugins, "SERVE_SETUP", [])
    monkeypatch.setattr(plugins, "SERVE_POLICY", None)
    assert set(serve.commands()) == FREE_COMMANDS
    assert set(serve._FREE_COMMANDS) == FREE_COMMANDS
    for entry in serve.commands().values():
        names = _property_names(entry.command.model_json_schema())
        assert not names & {"recording", "preflight"}, (entry.command.__name__, names)

    client = _client(create_app(TOKEN))
    hello = client.get("/v1/hello", headers=_auth()).json()
    assert {c["name"] for c in hello["commands"]} == FREE_COMMANDS
    reply = client.post("/v1/run", headers=_auth(), json={"command": "no-such-command", "args": {}})
    assert reply.status_code == 422


# ----------------------------------------------------------------------- run


def test_run_needs_token(client: TestClient):
    response = client.post("/v1/run", json={"command": "check", "args": {"contract": str(X500)}})
    assert response.status_code == 401


def test_declare_dry_run_with_a_placeholder_name_returns_a_diff_and_writes_nothing(tmp_path: Path):
    """The Assistant previews an edit before anyone signs it, so a dry run must be
    accepted with a stand-in name and show the change without touching the file."""
    contract = tmp_path / "contract.yaml"
    contract.write_bytes((FIXTURES / "contract_clean.yaml").read_bytes())
    (tmp_path / "testbot.urdf").write_bytes((FIXTURES / "testbot.urdf").read_bytes())
    before = contract.read_bytes()
    reply = (
        _client(create_app(TOKEN))
        .post(
            "/v1/run",
            headers=_auth(),
            json={
                "command": "declare",
                "args": {
                    "contract": str(contract),
                    "path": "topology/rails/rail.5v/capacity",
                    "value": "1 W",
                    "source": "docs/datasheet.pdf",
                    "witness": "your name",
                    "dry_run": True,
                    "expected_revision": contract_revision(contract),
                },
            },
        )
        .json()
    )
    assert reply["refusal"] is None
    assert reply["payload"]["written"] is False
    assert reply["payload"]["diff"]
    assert contract.read_bytes() == before


@pytest.mark.skipif(os.name == "nt", reason="Windows chmod sets only the read-only bit")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a read-only file")
def test_a_served_edit_never_replaces_a_read_only_lock(tmp_path: Path):
    contract = tmp_path / "contract.yaml"
    contract.write_bytes((FIXTURES / "contract_clean.yaml").read_bytes())
    (tmp_path / "testbot.urdf").write_bytes((FIXTURES / "testbot.urdf").read_bytes())
    args = {
        "contract": str(contract),
        "path": "topology/rails/rail.5v/capacity",
        "value": "1 W",
        "source": "docs/datasheet.pdf",
        "witness": "Pat",
        "expected_revision": contract_revision(contract),
    }
    contract.chmod(0o400)
    before = contract.read_bytes()
    try:
        reply = (
            _client(create_app(TOKEN))
            .post("/v1/run", headers=_auth(), json={"command": "declare", "args": args})
            .json()
        )
    finally:
        contract.chmod(0o644)
    assert "contract.yaml is read-only" in (reply["refusal"] or "")
    assert contract.read_bytes() == before


def test_what_if_is_api_routed_stale_checked_and_never_writes(tmp_path: Path):
    contract = tmp_path / "contract.yaml"
    contract.write_bytes((FIXTURES / "contract_clean.yaml").read_bytes())
    (tmp_path / "testbot.urdf").write_bytes((FIXTURES / "testbot.urdf").read_bytes())
    ledger = contract.with_name("contract.health.jsonl")
    ledger.write_bytes(b"existing health receipt\n")
    before_contract, before_ledger = contract.read_bytes(), ledger.read_bytes()
    args = {
        "contract": str(contract),
        "expected_revision": contract_revision(contract),
        "change": {
            "path": "topology/rails/rail.5v/capacity",
            "value": "1 W",
            "source": "docs/datasheet.pdf",
            "witness": "Maya Chen",
        },
    }
    response = _client(create_app(TOKEN)).post(
        "/v1/run", headers=_auth(), json={"command": "what-if", "args": args}
    )
    reply = response.json()
    assert response.status_code == 200
    assert reply["refusal"] is None
    assert reply["payload"] == plugins.pick("what_if", api.what_if)(
        contract,
        [
            Change(
                path=args["change"]["path"],
                value=args["change"]["value"],
                source=args["change"]["source"],
                witness=args["change"]["witness"],
            )
        ],
    )
    assert contract.read_bytes() == before_contract
    assert ledger.read_bytes() == before_ledger

    stale = {**args, "expected_revision": "0" * 64}
    stale_reply = (
        _client(create_app(TOKEN))
        .post("/v1/run", headers=_auth(), json={"command": "what-if", "args": stale})
        .json()
    )
    assert stale_reply["payload"] is None
    assert stale_reply["refusal"] == "lockfile changed since it was opened; reload before comparing"
    assert contract.read_bytes() == before_contract
    assert ledger.read_bytes() == before_ledger

    malformed = {**args, "change": {**args["change"], "apply": True}}
    malformed_response = _client(create_app(TOKEN)).post(
        "/v1/run", headers=_auth(), json={"command": "what-if", "args": malformed}
    )
    assert malformed_response.status_code == 422
    assert contract.read_bytes() == before_contract
    assert ledger.read_bytes() == before_ledger


def test_swap_preview_reads_and_swap_apply_refuses_a_stale_revision(tmp_path, monkeypatch):
    from lockwire.api_payload import SwapPreviewPayload

    monkeypatch.setenv("HOME", str(tmp_path))  # no private parts.yaml
    contract = tmp_path / "lockwire.yaml"
    shutil.copy(Path(serve.__file__).parent / "examples/servo-bench.yaml", contract)
    before, client = contract.read_bytes(), _client(create_app(TOKEN))
    run = lambda command, **a: client.post(  # noqa: E731
        "/v1/run", headers=_auth(), json={"command": command, "args": {"contract": str(contract), "joint": "wrist", **a}}
    ).json()  # fmt: skip
    pv = SwapPreviewPayload.model_validate(run("swap-preview")["payload"])
    assert pv.candidates and pv.chosen == pv.candidates[0].id and contract.read_bytes() == before
    stale = run("swap-apply", part_id=pv.chosen, expected_revision="0" * 64)
    assert stale["payload"] is None and "lockfile changed" in stale["refusal"]
    assert contract.read_bytes() == before  # bites a swap-apply that ignores the revision
    done = run("swap-apply", part_id=pv.chosen, expected_revision=contract_revision(contract))
    assert EditPayload.model_validate(done["payload"]).written
    assert f"wrist: {pv.chosen}" in contract.read_text()


def test_read_commands_for_the_assistant_write_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # no private parts.yaml
    contract = tmp_path / "lockwire.yaml"
    shutil.copy(Path(serve.__file__).parent / "examples/servo-bench.yaml", contract)
    before, client = contract.read_bytes(), _client(create_app(TOKEN))
    run = lambda command, **a: client.post("/v1/run", headers=_auth(), json={"command": command, "args": a}).json()  # noqa: E731
    parts = run("catalog-parts", query="servo", limit=1)["payload"]
    assert len(parts["parts"]) == 1 and parts["total"] > 1
    assert all(p["kind"] == "part" for p in run("catalog-parts", family="servo")["payload"]["parts"])
    assert run("catalog-robots")["payload"]["robots"]
    assert run("parts-match", parts="Dynamixel XL430\nnot a real part")["payload"]
    assert run("describe-system", contract=str(contract))["payload"]["markdown"]
    ident = next(d.id for d in load_contract(contract).devices)
    assert ident in run("describe-device", contract=str(contract), device_id=ident)["payload"]["markdown"]
    assert "no device" in run("describe-device", contract=str(contract), device_id="nope")["refusal"]
    assert list(run("page", contract=str(contract), section="robot_graph")["payload"]) == ["robot_graph"]
    assert "no page section" in run("page", contract=str(contract), section="zz")["refusal"]
    assert run("parts-match", parts="x", out="f").get("payload") is None  # no file argument exists
    so101 = Path(__file__).parent / "fixtures" / "so101"
    sim = run("check-sim", contract=str(so101 / "lockwire.yaml"), sim=str(so101 / "so101_drift.xml"))
    assert sim["verdict"] == sim["payload"]["verdict"] and "sim file says" in json.dumps(sim["payload"])
    assert "no.xml" in run("check-sim", contract=str(contract), sim=str(tmp_path / "no.xml"))["refusal"]
    assert contract.read_bytes() == before and list(tmp_path.iterdir()) == [contract]


def test_explain_finding_serves_the_checks_own_rule_and_the_finding_as_check_reported_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # no private parts.yaml
    contract = tmp_path / "lockwire.yaml"
    shutil.copy(Path(serve.__file__).parent / "examples/servo-bench.yaml", contract)
    before, client = contract.read_bytes(), _client(create_app(TOKEN))
    post = lambda command, **a: client.post("/v1/run", headers=_auth(), json={"command": command, "args": a}).json()  # noqa: E731
    explain = lambda finding, c=contract: post("explain-finding", contract=str(c), finding=finding)  # noqa: E731
    path = "model/joints/wrist/limits/effort"
    reported = next(f for f in post("check", contract=str(contract))["payload"]["findings"] if f["quantity"] == path)
    by_path, by_name = explain(path)["payload"], explain("servo_stall")["payload"]
    assert by_path["findings"] == by_name["findings"] and by_path["rules"] == by_name["rules"]
    (row,) = by_path["findings"]
    assert row["check"] == "servo_stall" and row["severity"] == "violation"
    assert row["inputs"] == {"observed": reported["observed"], "source": reported["source"]}
    assert row["threshold"] == {"expected": reported["expected"], "delta": reported["delta"]}
    assert row["clear"] == {"action": reported["action"]} and "lockwire swap" in reported["action"]
    guide = (Path(__file__).parents[1] / "docs/guides/checks.md").read_text()
    assert f"- **`servo_stall`**: {by_path['rules']['servo_stall']['rule']}\n" in guide  # the guide's own line
    assert "first matching pattern wins" in by_path["rules"]["servo_stall"]["detail"]  # the rest of the docstring
    passed = explain("gravity_reach")["payload"]
    assert passed["findings"] == [] and list(passed["rules"]) == ["gravity_reach"] and "no finding" in passed["note"]
    unknown = explain("zz")["payload"]
    assert unknown["rules"] == {} and path in unknown["note"]
    assert "no lockfile" in explain(path, tmp_path / "gone.yaml")["refusal"]
    assert contract.read_bytes() == before and list(tmp_path.iterdir()) == [contract]


def test_served_check_sim_reads_nothing_outside_the_locks_folder(tmp_path, monkeypatch):
    # The assistant's check-sim: a sim file, an include or a link that lands outside the lock's folder gets one fixed
    # sentence, the same whether or not the target exists. A person's own `lockwire check-sim` still follows it.
    from lockwire import sdf
    from lockwire.check_sim import sim_document

    robot, out = tmp_path / "robot", tmp_path / "outside"
    shutil.copytree(FIXTURES / "sdf_include", robot / "models")  # porter includes model://suspension, beside it
    lock, sim = robot / "lockwire.yaml", robot / "models" / "porter" / "model.sdf"
    shutil.copy(FIXTURES / "so101" / "lockwire.yaml", tmp_path / "lock.yaml")
    lock.symlink_to(tmp_path / "lock.yaml")  # the lock's folder is where its name is, not where a link leads
    (robot / "models" / "linked").mkdir()
    (robot / "models" / "linked" / "model.sdf").symlink_to(out / "m" / "model.sdf")
    monkeypatch.setenv("GZ_SIM_RESOURCE_PATH", str(out))
    client = _client(create_app(TOKEN))

    def served(uri: str | None, sim: Path = sim) -> dict:
        if uri:
            sim.write_text(f"<sdf version='1.6'><model name='p'><include><uri>{uri}</uri></include></model></sdf>")
        return client.post("/v1/run", headers=_auth(), json={"command": "check-sim", "args": {"contract": str(lock), "sim": str(sim)}}).json()  # fmt: skip

    assert served(None)["payload"]["verdict"]  # an include that stays inside the folder is still followed
    # `..`, an absolute folder, the Gazebo path variable, a link named model.sdf; then the sim file itself, outside and linked
    asks = [(u, sim) for u in ("model://../../outside/m", f"model://{out}/m", "model://m", "model://linked")]
    asks += [(None, out / "m" / "model.sdf"), (None, robot / "models" / "linked" / "model.sdf")]
    absent = [served(*ask) for ask in asks]
    (out / "m").mkdir(parents=True)
    (out / "m" / "model.sdf").write_text(  # an outside model that parses, with one value that is not a number
        "<sdf version='1.6'><model name='SENTINEL'><link name='l'><inertial><mass>SENTINEL-password=hunter2</mass></inertial></link></model></sdf>"
    )
    for ask, before in zip(asks, absent, strict=True):
        reply = served(*ask)
        assert reply["refusal"] == sdf.OUTSIDE_FOLDER and reply["payload"] is None, ask
        assert reply == before and "SENTINEL" not in json.dumps(reply), ask  # no sign that it exists
    served("model://../../outside/m")
    with pytest.raises(ValueError, match="SENTINEL"):  # the CLI and MCP door: unchanged, it reads the outside model
        sim_document(sim, load_contract(lock), lock)


def test_served_check_sim_does_not_read_an_mjcf_include_that_links_outside_the_locks_folder(tmp_path):
    # The sim file is inside the lock's folder; its include is a link to a file outside it. The reply is the same whether the
    # target exists or not, and nothing from the outside file reaches it.
    robot, out = tmp_path / "robot", tmp_path / "outside"
    robot.mkdir()
    shutil.copy(FIXTURES / "so101" / "lockwire.yaml", robot / "lockwire.yaml")
    sim = robot / "s.xml"
    sim.write_text('<mujoco><include file="linked.xml"/></mujoco>')
    (robot / "linked.xml").symlink_to(out / "arm.xml")
    client = _client(create_app(TOKEN))

    def served() -> dict:
        args = {"contract": str(robot / "lockwire.yaml"), "sim": str(sim)}
        return client.post("/v1/run", headers=_auth(), json={"command": "check-sim", "args": args}).json()

    absent = served()
    out.mkdir()
    (out / "arm.xml").write_text(
        '<mujoco><worldbody><body name="SENTINEL-password=hunter2"><joint name="SENTINEL" range="-1 1"/></body></worldbody></mujoco>'
    )
    reply = served()
    assert reply["payload"] is None and "is not a file inside" in reply["refusal"] and reply["exit_code"] == 2
    assert reply == absent and "SENTINEL" not in json.dumps(reply)


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("place", {"target": "dev.gripper", "on": "elbow", "offset": [10, 0, 25], "unit": "mm"}),
        ("move", {"target": "dev.gripper", "offset": [10, 0, 25], "unit": "mm"}),
        ("rotate", {"target": "wrist", "rpy": [0, 0, 90], "unit": "deg"}),
        ("reparent", {"target": "elbow", "to": "base"}),
        (
            "mount-shape",
            {"target": "dev.gripper", "shape": {"kind": "plate", "dimensions_mm": [100, 50, 3]}},
        ),
    ],
)
def test_served_cad_edits_use_the_existing_api_document_and_reopen_contract(
    tmp_path: Path, command: str, args: dict
):
    contract = tmp_path / "armtree.yaml"
    shutil.copy(FIXTURES / "armtree.yaml", contract)
    response = _client(create_app(TOKEN)).post(
        "/v1/run",
        headers=_auth(),
        json={
            "command": command,
            "args": {
                "contract": str(contract),
                **args,
                "source": "notes/cad.md",
                "witness": "Maya Chen",
                "expected_revision": contract_revision(contract),
            },
        },
    )
    body = response.json()
    assert response.status_code == 200
    assert body["refusal"] is None
    payload = EditPayload.model_validate(body["payload"])
    assert payload.written is True
    assert load_contract(contract).robot.name == "armbot"
    assert payload.contract_sha == contract_sha(contract)


def test_authenticated_cad_write_is_not_refused_when_its_sha_reread_fails(
    tmp_path: Path, monkeypatch
):
    contract = tmp_path / "armtree.yaml"
    shutil.copy(FIXTURES / "armtree.yaml", contract)
    before = contract.read_bytes()

    def _failed_reread(_path):
        raise OSError("post-write reread failed")

    monkeypatch.setattr("lockwire.api.contract_sha", _failed_reread)
    response = _client(create_app(TOKEN)).post(
        "/v1/run",
        headers=_auth(),
        json={
            "command": "move",
            "args": {
                "contract": str(contract),
                "target": "dev.gripper",
                "offset": [10, 0, 25],
                "unit": "mm",
                "source": "notes/cad.md",
                "witness": "Maya Chen",
                "expected_revision": contract_revision(contract),
            },
        },
    )

    body = response.json()
    assert response.status_code == 200
    assert body["refusal"] is None
    payload = EditPayload.model_validate(body["payload"])
    assert contract.read_bytes() != before
    assert payload.written is True
    assert payload.contract_sha is None
    assert payload.contract_sha_error == "post-write reread failed"


@pytest.mark.parametrize("parent, word", [("wrist", "CYCLE"), ("detached_cart", "ORPHAN")])
def test_served_cad_reparent_refusals_preserve_contract_bytes(
    tmp_path: Path, parent: str, word: str
):
    contract = tmp_path / "armtree.yaml"
    shutil.copy(FIXTURES / "armtree.yaml", contract)
    before = contract.read_bytes()
    body = (
        _client(create_app(TOKEN))
        .post(
            "/v1/run",
            headers=_auth(),
            json={
                "command": "reparent",
                "args": {
                    "contract": str(contract),
                    "target": "shoulder",
                    "to": parent,
                    "source": "notes/cad.md",
                    "witness": "Maya Chen",
                    "expected_revision": contract_revision(contract),
                },
            },
        )
        .json()
    )
    assert body["refusal"] is not None and word in body["refusal"]
    assert contract.read_bytes() == before


@pytest.mark.parametrize(
    "body",
    [
        {
            "command": "move",
            "args": {
                "contract": "x",
                "target": "d",
                "offset": [1, 2],
                "unit": "mm",
                "source": "s",
                "witness": "w",
            },
        },
        {
            "command": "rotate",
            "args": {
                "contract": "x",
                "target": "l",
                "rpy": [0, 0, 1],
                "unit": "rad",
                "source": "s",
                "witness": "w",
                "extra": True,
            },
        },
        {
            "command": "mount-shape",
            "args": {
                "contract": "x",
                "target": "d",
                "shape": {"kind": "sphere", "dimensions_mm": [1, 2, 3]},
                "source": "s",
                "witness": "w",
            },
        },
    ],
)
def test_served_cad_requests_refuse_malformed_shapes_before_dispatch(
    client: TestClient, body: dict
):
    assert client.post("/v1/run", headers=_auth(), json=body).status_code == 422
    assert client.post("/v1/run", json=body).status_code == 401


def test_run_check_no_go(client: TestClient):
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "check", "args": {"contract": str(X500)}},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["exit_code"] == 1
    assert body["verdict"] == "NO-GO"  # JSON verdict spelling is hyphenated
    assert body["refusal"] is None
    assert body["cli_line"] == f"lockwire check {X500}"

    # The payload IS the library's document, not a second one assembled here.
    # No `scene` key here: scene discovery only matches a scene sharing the
    # contract's own stem (`cli.py:454`, `_find_scene`) — X500's checked-in
    # fixture is `contract.yaml` beside `x500.glb`, a deliberate stem
    # mismatch, so nothing is discovered for THIS path (measured; see
    # `_x500_with_matching_scene_stem` below for the discoverable case).
    from lockwire import api

    assert body["payload"] == api.check(X500)


def test_run_declare_form_returns_library_payload(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    from lockwire import api

    expected = api.declare_form(X500)
    calls: list[Path | str] = []

    def producer(contract: Path | str):
        calls.append(contract)
        return expected

    monkeypatch.setattr(serve.api, "declare_form", producer)
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "declare-form", "args": {"contract": str(X500)}},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["cli_line"] == f"lockwire declare-form {X500}"
    assert body["exit_code"] == 0
    assert body["verdict"] is None
    assert body["refusal"] is None
    assert body["payload"] == jsonable_encoder(expected)
    assert calls == [str(X500)]
    robot_body = (
        _client(create_app(TOKEN, robot=True))
        .post(
            "/v1/run",
            headers=_auth(),
            json={"command": "declare-form", "args": {"contract": str(X500)}},
        )
        .json()
    )
    assert robot_body["refusal"] is None


def test_run_declare_form_malformed_args_is_422_only_after_auth(client: TestClient):
    payload = {"command": "declare-form", "args": {"contract": 7, "unexpected": True}}
    assert client.post("/v1/run", headers=_auth(), json=payload).status_code == 422
    assert client.post("/v1/run", json=payload).status_code == 401


def test_run_diff_reuses_the_real_history_producer(tmp_path: Path, client: TestClient):
    """The served seam keeps its refs and contract path; it invents no diff."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    for key, value in (("user.email", "test@example.com"), ("user.name", "test")):
        subprocess.run(["git", "config", key, value], cwd=repo, check=True)
    contract = repo / "lockwire.yaml"
    source = (FIXTURES / "contract_clean.yaml").read_text(encoding="utf-8")
    old = "capacity: {value: 5, unit: W}"
    for capacity in ("1", "8"):
        contract.write_text(
            source.replace(old, f"capacity: {{value: {capacity}, unit: W}}"), encoding="utf-8"
        )
        subprocess.run(["git", "add", "lockwire.yaml"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", f"capacity {capacity}"], cwd=repo, check=True)

    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "diff", "args": {"contract": str(contract), "a": "HEAD~1", "b": "HEAD"}},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["cli_line"] == f"lockwire diff HEAD~1 HEAD --file {contract}"
    assert body["payload"] == api.diff(contract, "HEAD~1", "HEAD")
    assert body["payload"]["changes"][0]["old"] == 1.0
    assert body["payload"]["changes"][0]["new"] == 8.0


def test_run_diff_refuses_missing_ref_and_extra_args(client: TestClient):
    missing = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "diff", "args": {"contract": str(X500), "a": "no-such-ref"}},
    )
    assert missing.status_code == 200
    assert missing.json()["exit_code"] == 2
    assert "no such ref 'no-such-ref'" in missing.json()["refusal"]

    malformed = {"command": "diff", "args": {"contract": str(X500), "scope": "all"}}
    assert client.post("/v1/run", headers=_auth(), json=malformed).status_code == 422
    assert client.post("/v1/run", json=malformed).status_code == 401


def _two_commit_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    for key, value in (("user.email", "t@example.com"), ("user.name", "t")):
        subprocess.run(["git", "config", key, value], cwd=repo, check=True)
    source = (FIXTURES / "contract_clean.yaml").read_text(encoding="utf-8")
    for capacity in ("1", "8"):
        text = source.replace(
            "capacity: {value: 5, unit: W}", f"capacity: {{value: {capacity}, unit: W}}"
        )
        (repo / "lockwire.yaml").write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", "lockwire.yaml"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", f"c{capacity}"], cwd=repo, check=True)
    return repo / "lockwire.yaml"


def _contract_at(client: TestClient, contract: Path, ref: str) -> dict:
    body = {"command": "contract-at", "args": {"contract": str(contract), "ref": ref}}
    return client.post("/v1/run", headers=_auth(), json=body).json()


def test_contract_at_reads_the_older_revision_and_leaves_the_tree_alone(
    tmp_path: Path, client: TestClient
):
    contract = _two_commit_repo(tmp_path)
    before = contract.read_bytes()
    reply = _contract_at(client, contract, "HEAD~1")
    assert "capacity: {value: 1, unit: W}" in reply["payload"]["lockfile"]
    assert "capacity: {value: 8" not in reply["payload"]["lockfile"]
    assert reply["payload"]["page"]["robot"]
    assert contract.read_bytes() == before
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=contract.parent, capture_output=True, text=True
    )
    assert status.stdout == ""


def test_contract_at_refuses_missing_ref_and_option_looking_ref_in_one_line(
    tmp_path: Path, client: TestClient
):
    contract = _two_commit_repo(tmp_path)
    assert _contract_at(client, contract, "nope")["refusal"] == "no such ref 'nope'"
    assert _contract_at(client, contract, "-x")["refusal"] == "a ref cannot start with '-'"


def test_contract_at_refuses_a_file_absent_at_the_ref_and_a_non_repo(
    tmp_path: Path, client: TestClient
):
    contract = _two_commit_repo(tmp_path)
    other = contract.parent / "other.yaml"
    other.write_text("x: 1\n", encoding="utf-8")
    assert "did not exist at HEAD" in _contract_at(client, other, "HEAD")["refusal"]
    loose = tmp_path / "loose"
    loose.mkdir()
    (loose / "lockwire.yaml").write_text("x: 1\n", encoding="utf-8")
    assert (
        "not a git repository" in _contract_at(client, loose / "lockwire.yaml", "HEAD")["refusal"]
    )


def test_run_page_returns_the_page_document(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """`PagePayload` had no producer — this crosses the sidecar's real
    HTTP boundary (`client.post`, not `_handle_page` called in-process), which
    is the thing that catches a document mangled on the way out."""
    import lockwire.report_html as report_html_module

    monkeypatch.setattr(report_html_module, "_now_utc", lambda: "2026-01-01T00:00:00Z")
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "page", "args": {"contract": str(X500)}},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["exit_code"] == 0  # `gui`'s own convention: never a decision gate
    assert body["verdict"] is None
    assert body["refusal"] is None
    assert body["cli_line"] == f"lockwire check {X500}"

    from lockwire import api
    from lockwire.api_payload import PagePayload

    expected = api.page(X500, cli_line=body["cli_line"])
    assert body["payload"] == expected
    # Anchored on the union's own model, not just on
    # agreement between the two doors: a real HTTP round trip (JSON in, JSON
    # out) must still validate as the union member other code builds on.
    PagePayload.model_validate(
        {k: v for k, v in body["payload"].items() if k in PagePayload.model_fields}
    )


def _x500_with_matching_scene_stem(tmp_path: Path) -> Path:
    """Copy X500's contract + glb into `tmp_path` under one shared stem
    (`contract.yaml` / `contract.glb`), the same trick
    `test_gui_discovers_a_sidecar_scene_beside_the_contract` (`tests/test_cli.py`)
    uses — scene discovery (`_find_scene`) only matches `contract.with_suffix(ext)`,
    and the checked-in X500 fixture's `x500.glb` deliberately does not share
    `contract.yaml`'s stem."""
    contract_path = tmp_path / "contract.yaml"
    contract_path.write_bytes(X500.read_bytes())
    (tmp_path / "contract.glb").write_bytes((X500.parent / "x500.glb").read_bytes())
    return contract_path


def test_check_reply_carries_a_discovered_scenes_hash_undecimated(
    client: TestClient, tmp_path: Path
):
    contract_path = _x500_with_matching_scene_stem(tmp_path)
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "check", "args": {"contract": str(contract_path)}},
    )
    scene = response.json()["payload"]["scene"]
    assert scene["source"] == "contract.glb (found beside the lockfile)"
    assert isinstance(scene["hash"], str) and len(scene["hash"]) == 64
    import hashlib

    asset = tmp_path / "contract.glb"
    assert scene["asset_path"] == str(asset.resolve())
    assert scene["asset_sha256"] == hashlib.sha256(asset.read_bytes()).hexdigest()
    assert scene["expected_asset_sha256"] is None
    # Un-decimated (v8 line 317): the display cap is `gui --out`'s, not this door's.
    assert scene["display_triangles"] == scene["triangles"]


def test_matching_scene_hash_ships_no_geometry(client: TestClient, tmp_path: Path):
    contract_path = _x500_with_matching_scene_stem(tmp_path)
    first = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "check", "args": {"contract": str(contract_path)}},
    )
    current_hash = first.json()["payload"]["scene"]["hash"]

    second = client.post(
        "/v1/run",
        headers=_auth(),
        json={
            "command": "check",
            "args": {"contract": str(contract_path)},
            "scene": {"have": current_hash},
        },
    )
    short = second.json()["payload"]["scene"]
    assert short["unchanged"] is True
    assert short["asset_sha256"] == first.json()["payload"]["scene"]["asset_sha256"]
    assert short["expected_asset_sha256"] is None
    assert "parts" not in short
    # The accept line's own bar: a reply with the geometry skipped is small.
    assert len(second.content) < 50_000


def test_changed_scene_hash_ships_geometry_with_its_new_hash(client: TestClient, tmp_path: Path):
    contract_path = _x500_with_matching_scene_stem(tmp_path)
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={
            "command": "check",
            "args": {"contract": str(contract_path)},
            "scene": {"have": "not-the-real-hash"},
        },
    )
    scene = response.json()["payload"]["scene"]
    assert "unchanged" not in scene
    assert isinstance(scene["hash"], str) and len(scene["hash"]) == 64
    assert scene["parts"]


def test_anymal_check_payload_contains_dae_meshes(client: TestClient):
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "check", "args": {"contract": str(FIXTURES / "anymal" / "contract.yaml")}},
    )
    scene = response.json()["payload"]["scene"]
    assert len(scene["parts"]) == 40
    assert scene["triangles"] > 0
    assert {part["id"] for part in scene["parts"]} >= {"base", "top_shell", "bottom_shell"}
    assert all(part["positions"]["data"] and part["indices"]["data"] for part in scene["parts"])


def test_parsed_scene_cached_by_path_and_content_digest(client: TestClient, tmp_path: Path):
    from lockwire import serve

    contract_path = _x500_with_matching_scene_stem(tmp_path)
    serve._SCENE_CACHE.clear()
    client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "check", "args": {"contract": str(contract_path)}},
    )
    assert len(serve._SCENE_CACHE) == 1
    client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "check", "args": {"contract": str(contract_path)}},
    )
    # Same (path, content digest) -> still exactly one entry, not re-parsed into a
    # second cache slot.
    assert len(serve._SCENE_CACHE) == 1


def test_selected_mesh_reparses_after_an_unselected_cache_entry(tmp_path: Path):
    """A root-only cache entry cannot bypass a later selected-model binding (`${` probes xacro)."""
    import hashlib

    from lockwire.scene import SceneRefusal

    mesh = tmp_path / "mesh.stl"
    mesh.write_text(
        "solid triangle\nfacet normal 0 0 1\nouter loop\n"
        "vertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\n"
        "endloop\nendfacet\nendsolid triangle\n"
    )
    scene = tmp_path / "lockwire.urdf"
    scene.write_text(
        '<robot name="mesh"><!-- ${x} --><link name="base"><visual><geometry>'
        '<mesh filename="mesh.stl"/></geometry></visual></link></robot>'
    )
    contract = load_contract(X500)
    assert contract.model is not None
    contract.model.source = "elsewhere/lockwire.urdf"
    contract.model.source_sha256 = "0" * 64
    contract.model.external_assets = []
    contract_path = tmp_path / "lockwire.yaml"
    contract_path.write_text(json.dumps(contract.model_dump(mode="json")))
    serve._SCENE_CACHE.clear()
    serve._cached_scene(contract_path)
    assert len(serve._SCENE_CACHE) == 1

    contract.model.source = scene.name
    contract.model.source_sha256 = hashlib.sha256(scene.read_bytes()).hexdigest()
    contract_path.write_text(json.dumps(contract.model_dump(mode="json")))
    with pytest.raises(SceneRefusal, match="no declared sha256"):
        serve._cached_scene(contract_path)


def test_owner_call_run_check_on_a_lock_whose_model_file_is_missing_is_refused(client: TestClient):
    """Before: exit 3, NOT_SCORED (the missing model file was its one not-scored row)."""
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "check", "args": {"contract": str(CONTRACT_EMPTY)}},
    )
    body = response.json()
    assert response.status_code == 200
    assert (body["exit_code"], body["verdict"]) == (2, None)
    assert "the model file empty.urdf is missing, so there is no verdict" in body["refusal"]


def test_run_bad_contract_path_is_a_refusal(client: TestClient):
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "check", "args": {"contract": "no/such/contract.yaml"}},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["verdict"] is None
    assert body["payload"] is None
    assert "no lockfile at" in body["refusal"]


def test_run_unknown_command_is_422(client: TestClient):
    response = client.post(
        "/v1/run", headers=_auth(), json={"command": "delete-everything", "args": {}}
    )
    assert response.status_code == 422


def test_report_and_gui_call_library_load_scene(client: TestClient, tmp_path: Path):
    """``report`` and ``gui`` both call ``api.load_scene`` instead of each
    carrying their own "which scene, from where" lookup — the
    same block that used to sit duplicated as ``serve._load_scene`` beside
    ``cli._load_scene_for_cli``.

    Bite: monkeypatch the library function to refuse and watch both handlers'
    refusals change from whatever they were to the injected message."""
    import lockwire.serve as serve_module
    from lockwire.scene import SceneRefusal

    def _boom(contract_path, scene, package_root):
        raise SceneRefusal("planted by test_report_and_gui_call_library_load_scene")

    original = serve_module.api.load_scene
    serve_module.api.load_scene = _boom
    try:
        report_response = client.post(
            "/v1/run",
            headers=_auth(),
            json={
                "command": "report",
                "args": {"contract": str(X500), "out": str(tmp_path / "r.html")},
            },
        )
    finally:
        serve_module.api.load_scene = original

    for response in (report_response,):
        assert response.status_code == 200
        body = response.json()
        assert body["exit_code"] == 2
        assert "planted by test_report_and_gui_call_library_load_scene" in body["refusal"]


# ---------------------------------------------------------- mutation bite target


def test_token_check_is_load_bearing(client: TestClient):
    """The 401 tests above fail if the token comparison in ``serve.py``'s
    middleware is deleted or short-circuited — the bite this test targets."""
    assert client.get("/v1/hello").status_code == 401
    assert client.post("/v1/run", json={"command": "check", "args": {}}).status_code == 401


# ------------------------------------------------------------- lockwire serve
#
# ``uv run lockwire serve ...`` forks a real, independent ``lockwire serve``
# process rather than exec'ing into it (measured 2026-09-09: the ``Popen``
# object's pid is ``uv``'s own wrapper pid; the actual server is a distinct
# child pid, reparented to init once ``uv`` exits). A plain ``proc.kill()``
# on that ``Popen`` only kills the wrapper — the real server, and its bound
# port, keep running forever. That is how a pile of
# orphaned ``lockwire serve`` processes leaked. Every test
# below launches through ``start_serve`` and never manages the kill itself
# (give the lifetime to a fixture that owns it) —
# ``start_new_session=True`` makes the server its own process-group leader, so
# ``_stop_process_group`` can reap the WHOLE group, wrapper and server both.


def _direct_children(pid: int) -> set[int]:
    """Return direct children on the Unix hosts that run this subprocess test."""
    try:
        rows = subprocess.run(
            ["ps", "-axo", "pid=,ppid="], capture_output=True, check=True, text=True
        ).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        return set()

    children = set()
    for row in rows:
        fields = row.split()
        if len(fields) == 2 and int(fields[1]) == pid:
            children.add(int(fields[0]))
    return children


def _stop_process_group(proc: subprocess.Popen, pgid: int) -> None:
    """Stop ``uv``'s child first, so ``uv`` reaps it before the group dies.

    Killing the whole group at once leaves the server as an unreapable zombie
    under a non-reaping container PID 1 on Linux.  ``uv`` is still its parent
    here, so terminating the direct child lets ``proc.wait`` reap both.
    """
    deadline = time.monotonic() + 5
    while proc.poll() is None:
        child_pids = _direct_children(proc.pid)
        if child_pids:
            for child_pid in child_pids:
                try:
                    os.kill(child_pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait(timeout=5)


@pytest.fixture
def start_serve():
    """Factory fixture: launches ``lockwire serve`` subprocesses and guarantees
    every one of them (whole process group, not just the ``uv`` wrapper) is
    gone by the time the test ends, regardless of how the test itself exits."""
    procs: list[tuple[subprocess.Popen, int]] = []

    def _start(*args: str, env: dict[str, str] | None = None) -> subprocess.Popen:
        proc = subprocess.Popen(
            [*SERVE_ARGV, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            env=env,
        )
        procs.append((proc, proc.pid))
        return proc

    yield _start

    for proc, pgid in procs:
        _stop_process_group(proc, pgid)


def _spawn_served_group() -> tuple[subprocess.Popen, int]:
    """Launch ``lockwire serve`` in its own process group and wait for it to
    be ready. Returns the ``Popen`` (``uv``'s wrapper) and the group's pgid."""
    proc = subprocess.Popen(
        [*SERVE_ARGV, "--port", "0"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    pgid = proc.pid
    json.loads(proc.stdout.readline())
    proc.stdin.close()
    return proc, pgid


def test_serve_subprocess_group_has_no_survivor_after_stop():
    """The fixture's cleanup leaves no running process or zombie in its group.

    This checks only the group created by this test.  The mutation bite is to
    replace the child-first stop with ``proc.kill()``: that kills only ``uv``
    and leaves the live server in this group, so the assertion fails.
    """
    proc, pgid = _spawn_served_group()
    _stop_process_group(proc, pgid)
    with pytest.raises((ProcessLookupError, PermissionError)):
        os.killpg(pgid, 0)


def test_served_native_start_real_http_reuse_stale_and_readback(start_serve, tmp_path):
    import httpx
    import selectors

    source = tmp_path / "robot.urdf"
    source.write_text('<robot name="robot"><link name="base"/></robot>')
    proc = start_serve("--port", "0", "--exit-on-stdin-close")
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        assert selector.select(timeout=60), "sidecar did not become ready"
    ready = json.loads(proc.stdout.readline())
    with httpx.Client(
        base_url=f"http://127.0.0.1:{ready['port']}",
        headers={"X-Lockwire-Token": ready["token"]},
        timeout=60,
    ) as client:

        def run(command, args):
            return client.post("/v1/run", json={"command": command, "args": args}).json()

        result = run("start", {"urdf": str(source)})
        assert result["refusal"] is None and result["payload"]["written"]
        target = Path(result["payload"]["path"])
        assert target == tmp_path / "lockwire.yaml"
        assert (
            run("page", {"contract": str(target)})["payload"]["revision"]
            == result["payload"]["revision"]
        )
        assert run("start", {"urdf": str(source)})["payload"]["written"] is False
        target.write_bytes(target.read_bytes() + b"\n# external edit\n")
        changed = target.read_bytes()
        refused = run(
            "start",
            {
                "urdf": str(source),
                "overwrite": True,
                "expected_revision": result["payload"]["revision"],
            },
        )
        assert refused["exit_code"] == 2 and "changed since" in refused["refusal"]
        assert target.read_bytes() == changed
        accepted = run(
            "start",
            {
                "urdf": str(source),
                "overwrite": True,
                "expected_revision": hashlib.sha256(changed).hexdigest(),
            },
        )
        assert accepted["payload"]["written"] is True
        assert not (tmp_path / "lockwire-gui.html").exists()
    proc.stdin.close()
    assert proc.wait(timeout=30) == 0


def test_serve_lifecycle_ready_line_auth_and_clean_exit(start_serve):
    proc = start_serve("--port", "0", "--exit-on-stdin-close")
    ready_line = proc.stdout.readline()
    data = json.loads(ready_line)
    assert data["lockwire"] == "ready"
    assert data["version"] == __version__
    port = data["port"]
    token = data["token"]
    assert isinstance(port, int) and port > 0
    assert isinstance(token, str) and len(token) > 10

    import httpx

    response = httpx.get(
        f"http://127.0.0.1:{port}/v1/hello", headers={"X-Lockwire-Token": token}, timeout=5
    )
    assert response.status_code == 200

    response = httpx.get(f"http://127.0.0.1:{port}/v1/hello", timeout=5)
    assert response.status_code == 401

    proc.stdin.close()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pytest.fail("lockwire serve did not exit within 5s of stdin closing")
    assert proc.returncode == 0


def test_serve_binds_loopback_only_lan_connection_refused(start_serve):
    lan_ip = None
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        candidate = probe.getsockname()[0]
        if not candidate.startswith("127."):
            lan_ip = candidate
    except OSError:
        pass
    finally:
        probe.close()
    if lan_ip is None:
        pytest.skip("no non-loopback IP on this machine")

    proc = start_serve("--port", "0", "--exit-on-stdin-close")
    data = json.loads(proc.stdout.readline())
    port = data["port"]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(3)
    with pytest.raises(OSError):
        sock.connect((lan_ip, port))
    sock.close()
    proc.stdin.close()


def test_serve_refuses_non_loopback_host():
    result = subprocess.run(
        [*SERVE_ARGV, "--host", "0.0.0.0", "--port", "0"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert "loopback only" in result.stderr


# ------------------------------------------------------- the amendment's tests


def test_serve_module_is_the_import_path():
    """The sidecar lives at ``lockwire.serve``; ``lockwire.api`` is the public
    library and must not be the sidecar. Both halves, or the rename could
    be undone by re-exporting one from the other."""
    from lockwire import api

    assert serve.create_app.__module__ == "lockwire.serve"
    assert not hasattr(api, "create_app")
    assert not hasattr(api, "run_server")
    assert "load" in api.FUNCTIONS  # api.py is still the library, not a stub


def test_handlers_call_the_library_not_the_checks():
    """Every command with a ``lockwire.api`` twin is served by calling that twin.

    Walks the commands that return a document and asserts each handler's body names
    ``api.<name>``. It also asserts no handler reaches a check module directly, which is
    the duplication the project forbids. ``report`` returns no document, so it is checked
    by the one shared computation it calls (``api.load_scene``).
    """
    twins = {"check", "plan", "describe", "log", "diff"}
    assert twins <= set(serve._FREE_COMMANDS), "a twinned command stopped being served"
    for name in twins:
        handler = serve._FREE_COMMANDS[name].handler
        body = inspect.getsource(handler)
        assert f"api.{name.replace('-', '_')}(" in body, f"{name} does not call the library"

    forbidden = ("run_record_checks", "validate_plan(", "describe_all(")
    for name in twins:
        body = inspect.getsource(serve._FREE_COMMANDS[name].handler)
        for symbol in forbidden:
            assert symbol not in body, f"{name} recomputes with {symbol}"

    body = inspect.getsource(serve._FREE_COMMANDS["report"].handler)
    assert "api.load_scene(" in body, "report does not call api.load_scene"


def test_token_checked_before_body_is_parsed(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """A body pydantic would reject must still read 401, not 422, without a token.

    This is why the check is middleware: FastAPI parses and validates a request
    body *before* it solves a route's dependencies, so a ``Depends`` guard would
    let an unauthenticated caller learn the body schema from a 422.
    """
    response = client.post("/v1/run", json={"command": "delete-everything", "args": {}})
    assert response.status_code == 401
    response = client.post("/v1/run", content=b"not json at all")
    assert response.status_code == 401

    # ...and the route was never entered at all. A guard that runs *after* the
    # route still returns 401 while having parsed and dispatched the body, which
    # is the same hole wearing the right status code.
    monkeypatch.setattr(
        serve, "dispatch", lambda body: pytest.fail("an unauthenticated body was dispatched")
    )
    assert (
        client.post(
            "/v1/run", json={"command": "check", "args": {"contract": str(X500)}}
        ).status_code
        == 401
    )
    # ...and with the token the same body is the 422 it deserves.
    response = client.post(
        "/v1/run", headers=_auth(), json={"command": "delete-everything", "args": {}}
    )
    assert response.status_code == 422


def test_token_compared_in_constant_time():
    """``_token_ok`` compares with ``hmac.compare_digest``, never ``==``, so a
    wrong token leaks neither its length nor its matching prefix."""
    assert "compare_digest" in inspect.getsource(serve._token_ok)
    assert not serve._token_ok(None, "secret")
    assert not serve._token_ok("", "secret")
    assert not serve._token_ok("secre", "secret")
    assert not serve._token_ok("secrets", "secret")
    assert serve._token_ok("secret", "secret")
    # A non-ASCII offering must be a plain False, never a TypeError out of
    # compare_digest — that would be a 500 and a stack trace over the wire.
    assert not serve._token_ok("secr\u00e9t", "secret")


def test_wrong_host_header_is_refused(client: TestClient):
    """DNS rebinding: a browser page pointing a name it owns at 127.0.0.1 must
    not reach the sidecar even once it has guessed the token."""
    response = client.get("/v1/hello", headers={**_auth(), "Host": "evil.example.com"})
    assert response.status_code == 400
    # TestClient's own default name is refused too: no test-only bypass in the guard.
    assert client.get("/v1/hello", headers={**_auth(), "Host": "testserver"}).status_code == 400
    assert client.get("/v1/hello", headers={**_auth(), "Host": "127.0.0.1:8000"}).status_code == 200


def test_no_cors_middleware_is_mounted():
    """A browser must not be able to read this sidecar's replies at all."""
    app = create_app(TOKEN)
    assert not any(
        "CORS" in type(middleware.cls).__name__ or "CORS" in str(middleware.cls)
        for middleware in app.user_middleware
    )


def test_robot_mode_lists_write_commands_in_hello():
    robot = _client(create_app(TOKEN, robot=True))
    names = {c["name"] for c in robot.get("/v1/hello", headers=_auth()).json()["commands"]}
    # robot mode is an allowlist now; what it refuses is still listed.
    assert set(serve._FREE_COMMANDS) - serve._ROBOT_READ_COMMANDS <= names


@pytest.mark.parametrize("command", ["diff", "log"])
def test_robot_mode_lists_but_refuses_host_only_history(
    command: str, monkeypatch: pytest.MonkeyPatch
):
    robot = _client(create_app(TOKEN, robot=True))
    names = {c["name"] for c in robot.get("/v1/hello", headers=_auth()).json()["commands"]}
    assert serve._HOST_ONLY_COMMANDS <= names
    monkeypatch.setattr(
        serve.api,
        command,
        lambda *_args, **_kwargs: pytest.fail("robot refusal reached the history producer"),
    )
    response = robot.post(
        "/v1/run",
        headers=_auth(),
        json={"command": command, "args": {"contract": "lockwire.yaml"}},
    )
    assert response.status_code == 200
    assert response.json() == {
        "version": __version__,
        "cli_line": f"lockwire {command}",
        "exit_code": 2,
        "verdict": None,
        "payload": None,
        "refusal": f"host-only commands are not served on the robot: {command}",
    }


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("declare", {"contract": "x", "path": "p", "value": 1, "source": "s", "witness": "w"}),
        ("add", {"contract": "x", "kind": "bus", "source": "s", "witness": "w"}),
        ("review", {"contract": "x", "path": "p", "state": "approved", "witness": "w"}),
        (
            "commit",
            {
                "contract": "x",
                "message": "witness: w",
                "paths": ["x"],
                "expected_revision": "revision",
            },
        ),
        ("undo", {"contract": "x"}),
        (
            "place",
            {
                "contract": "x",
                "target": "d",
                "on": "link",
                "offset": [0, 0, 0],
                "unit": "mm",
                "source": "s",
                "witness": "w",
            },
        ),
        (
            "move",
            {
                "contract": "x",
                "target": "d",
                "offset": [0, 0, 0],
                "unit": "mm",
                "source": "s",
                "witness": "w",
            },
        ),
        (
            "rotate",
            {
                "contract": "x",
                "target": "link",
                "rpy": [0, 0, 0],
                "unit": "rad",
                "source": "s",
                "witness": "w",
            },
        ),
        ("reparent", {"contract": "x", "target": "d", "to": "link", "source": "s", "witness": "w"}),
        (
            "mount-shape",
            {
                "contract": "x",
                "target": "d",
                "shape": {"kind": "plate", "dimensions_mm": [1, 1, 1]},
                "source": "s",
                "witness": "w",
            },
        ),
    ],
)
def test_robot_mode_refuses_each_write_command_by_name(command: str, args: dict):
    robot = _client(create_app(TOKEN, robot=True))
    response = robot.post("/v1/run", headers=_auth(), json={"command": command, "args": args})
    assert response.status_code == 200
    assert response.json()["refusal"] == f"write commands are not served on the robot: {command}"


@pytest.mark.parametrize("command", ["report"])
def test_robot_renderer_cannot_replace_contract_through_out(tmp_path: Path, command: str):
    contract = tmp_path / "contract.yaml"
    shutil.copy(X500, contract)
    before = contract.read_bytes()
    robot = _client(create_app(TOKEN, robot=True))
    response = robot.post(
        "/v1/run",
        headers=_auth(),
        json={"command": command, "args": {"contract": str(contract), "out": str(contract)}},
    )
    assert response.status_code == 200
    assert response.json()["refusal"] == f"write commands are not served on the robot: {command}"
    assert response.json()["exit_code"] == 2
    assert contract.read_bytes() == before


@pytest.mark.parametrize("command", ["describe", "report"])
def test_describe_and_report_with_no_out_return_their_text_and_write_nothing(tmp_path, command):
    contract = tmp_path / "contract.yaml"
    shutil.copy(X500, contract)
    before = contract.read_bytes()
    body = _run(command, {"contract": str(contract)})
    assert body["refusal"] is None and len(body["payload"]) > 1000
    assert sorted(p.name for p in tmp_path.iterdir()) == ["contract.yaml"]
    assert contract.read_bytes() == before


def test_review_preserves_the_library_written_bytes(tmp_path: Path):
    contract = tmp_path / "contract.yaml"
    shutil.copy(X500, contract)
    response = _client(create_app(TOKEN)).post(
        "/v1/run",
        headers=_auth(),
        json={
            "command": "review",
            "args": {
                "contract": str(contract),
                "path": "devices/dev.companion.jetson-orin-nano/power/draw",
                "state": "questioned",
                "witness": "Maya Chen",
                "note": "datasheet p.2 says 20.0 W",
                "locked_at": "2026-09-08",
                "expected_revision": contract_revision(contract),
            },
        },
    )
    body = response.json()
    assert body["payload"]["written"] is True
    assert contract.read_bytes() == review_expected_bytes()


@pytest.mark.parametrize("command", ["declare", "add", "review"])
def test_edit_write_handlers_return_the_library_document_verbatim(
    command: str, monkeypatch: pytest.MonkeyPatch
):
    document = {"artifact_type": "sentinel", "nested": {"bytes": [1, 2, 3]}}
    monkeypatch.setattr(serve.api, command, lambda *args, **kwargs: document)
    args = {
        "declare": {
            "contract": "c",
            "path": "p",
            "value": 1,
            "source": "s",
            "witness": "w",
            "expected_revision": "r",
        },
        "add": {
            "contract": "c",
            "kind": "bus",
            "source": "s",
            "witness": "w",
            "expected_revision": "r",
        },
        "review": {
            "contract": "c",
            "path": "p",
            "state": "approved",
            "witness": "w",
            "expected_revision": "r",
        },
    }[command]
    body = (
        _client(create_app(TOKEN))
        .post("/v1/run", headers=_auth(), json={"command": command, "args": args})
        .json()
    )
    assert body["payload"] == document


def test_commit_returns_the_vcs_document_verbatim(monkeypatch: pytest.MonkeyPatch):
    document = {"argv": ["git", "commit"], "committed": False, "sha": None}
    monkeypatch.setattr(serve.vcs, "commit_contract", lambda *args, **kwargs: document)
    body = (
        _client(create_app(TOKEN))
        .post(
            "/v1/run",
            headers=_auth(),
            json={
                "command": "commit",
                "args": {
                    "contract": "c",
                    "message": "witness: Maya",
                    "paths": ["c"],
                    "dry_run": True,
                    "expected_revision": "revision",
                },
            },
        )
        .json()
    )
    assert body["payload"] == document


def test_undo_plans_before_optional_apply_and_returns_that_plan(monkeypatch: pytest.MonkeyPatch):
    plan = {"kind": "restore", "argv": ["restore"], "scope": ["lockwire.yaml"]}
    planned: list[tuple[str, str]] = []

    modes: list[str] = []

    def plan_undo(contract: str, *, source: str, mode: str) -> dict:
        planned.append((contract, source))
        modes.append(mode)
        return plan

    monkeypatch.setattr(serve.vcs, "undo_plan", plan_undo)
    applied: list[tuple[dict, dict]] = []
    monkeypatch.setattr(
        serve.vcs, "apply_undo", lambda plan, **kwargs: applied.append((plan, kwargs))
    )
    desktop = _client(create_app(TOKEN))

    preview = desktop.post(
        "/v1/run", headers=_auth(), json={"command": "undo", "args": {"contract": "c"}}
    ).json()
    assert preview["payload"] == plan
    assert applied == []
    assert planned == [("c", "HEAD")]

    result = desktop.post(
        "/v1/run",
        headers=_auth(),
        json={
            "command": "undo",
            "args": {"contract": "c", "source": "HEAD~1", "apply": True, "expected_revision": "r"},
        },
    ).json()
    assert result["payload"] == plan
    assert applied == [(plan, {"contract": "c", "expected_revision": "r"})]
    assert planned == [("c", "HEAD"), ("c", "HEAD~1")]
    assert modes == ["last", "last"]  # today's behaviour is the default
    desktop.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "undo", "args": {"contract": "c", "source": "abc", "mode": "version"}},
    )
    assert modes[-1] == "version"


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("declare", {"path": "p", "value": 1, "source": "s", "witness": "w"}),
        ("add", {"kind": "bus", "source": "s", "witness": "w"}),
        ("review", {"path": "p", "state": "approved", "witness": "w"}),
        ("commit", {"message": "witness: w", "paths": ["ignored"]}),
        ("undo", {"apply": True}),
        (
            "place",
            {
                "target": "d",
                "on": "link",
                "offset": [0, 0, 0],
                "unit": "mm",
                "source": "s",
                "witness": "w",
            },
        ),
        ("move", {"target": "d", "offset": [0, 0, 0], "unit": "mm", "source": "s", "witness": "w"}),
        (
            "rotate",
            {"target": "link", "rpy": [0, 0, 0], "unit": "rad", "source": "s", "witness": "w"},
        ),
        ("reparent", {"target": "d", "to": "link", "source": "s", "witness": "w"}),
        (
            "mount-shape",
            {
                "target": "d",
                "shape": {"kind": "plate", "dimensions_mm": [1, 1, 1]},
                "source": "s",
                "witness": "w",
            },
        ),
    ],
)
def test_sidecar_write_commands_refuse_missing_raw_revision_before_touching_bytes(
    tmp_path: Path, command: str, args: dict
):
    contract = tmp_path / "contract.yaml"
    shutil.copy(X500, contract)
    before = contract.read_bytes()

    body = (
        _client(create_app(TOKEN))
        .post(
            "/v1/run",
            headers=_auth(),
            json={"command": command, "args": {"contract": str(contract), **args}},
        )
        .json()
    )

    assert body["exit_code"] == 2
    assert (
        body["refusal"]
        == "expected_revision is required before applying an edit; reload first"
    )
    assert contract.read_bytes() == before


def test_sidecar_undo_requires_the_raw_revision_but_preview_stays_read_only(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for argv in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
    ):
        subprocess.run(argv, cwd=repo, check=True)
    contract = repo / "lockwire.yaml"
    contract.write_text("name: base\n", encoding="utf-8")
    subprocess.run(["git", "add", contract.name], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    contract.write_text("name: changed\n", encoding="utf-8")
    desktop = _client(create_app(TOKEN))

    preview = desktop.post(
        "/v1/run", headers=_auth(), json={"command": "undo", "args": {"contract": str(contract)}}
    ).json()
    assert preview["refusal"] is None
    assert contract.read_text(encoding="utf-8") == "name: changed\n"

    missing = desktop.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "undo", "args": {"contract": str(contract), "apply": True}},
    ).json()
    assert (
        missing["refusal"]
        == "expected_revision is required before applying an edit; reload first"
    )
    assert contract.read_text(encoding="utf-8") == "name: changed\n"

    stale = contract_revision(contract)
    semantic = contract_sha(contract)
    assert stale != semantic
    contract.write_text("# formatting only\nname: changed\n", encoding="utf-8")
    before = contract.read_bytes()
    for expected_revision in (stale, semantic):
        reply = desktop.post(
            "/v1/run",
            headers=_auth(),
            json={
                "command": "undo",
                "args": {
                    "contract": str(contract),
                    "apply": True,
                    "expected_revision": expected_revision,
                },
            },
        ).json()
        assert reply["refusal"] is not None and "reload" in reply["refusal"]
        assert contract.read_bytes() == before

    current = desktop.post(
        "/v1/run",
        headers=_auth(),
        json={
            "command": "undo",
            "args": {
                "contract": str(contract),
                "apply": True,
                "expected_revision": contract_revision(contract),
            },
        },
    ).json()
    assert current["refusal"] is None
    assert contract.read_text(encoding="utf-8") == "name: base\n"


@pytest.mark.skipif(os.name == "nt", reason="Windows chmod sets only the read-only bit")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a read-only file")
def test_a_served_undo_never_replaces_a_read_only_lock(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for argv in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
    ):
        subprocess.run(argv, cwd=repo, check=True)
    contract = repo / "lockwire.yaml"
    contract.write_text("name: base\n", encoding="utf-8")
    subprocess.run(["git", "add", contract.name], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    contract.write_text("name: changed\n", encoding="utf-8")
    args = {"contract": str(contract), "apply": True, "expected_revision": contract_revision(contract)}
    contract.chmod(0o400)
    try:
        reply = (
            _client(create_app(TOKEN))
            .post("/v1/run", headers=_auth(), json={"command": "undo", "args": args})
            .json()
        )
        mode = contract.stat().st_mode & 0o777
    finally:
        contract.chmod(0o644)
    assert "lockwire.yaml is read-only" in (reply["refusal"] or "") and reply["exit_code"] != 0
    assert mode == 0o400 and contract.read_text(encoding="utf-8") == "name: changed\n"
    ok = _client(create_app(TOKEN)).post(  # a writable lock still undoes
        "/v1/run", headers=_auth(), json={"command": "undo", "args": args}
    ).json()
    assert ok["refusal"] is None and contract.read_text(encoding="utf-8") == "name: base\n"


def test_sidecar_stale_commit_refuses_before_touching_contract_or_git(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for argv in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
    ):
        subprocess.run(argv, cwd=repo, check=True)
    contract = repo / "lockwire.yaml"
    contract.write_text("name: base\n", encoding="utf-8")
    subprocess.run(["git", "add", contract.name], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)

    opened_revision = contract_revision(contract)
    contract.write_text("# formatting only\nname: base\n", encoding="utf-8")
    before_head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    before_status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    before_bytes = contract.read_bytes()
    lock_path = contract.with_name(f".{contract.name}.lock")
    assert not lock_path.exists()

    reply = (
        _client(create_app(TOKEN))
        .post(
            "/v1/run",
            headers=_auth(),
            json={
                "command": "commit",
                "args": {
                    "contract": str(contract),
                    "message": "lockwire sidecar update; witness: Test Operator",
                    "paths": [str(contract)],
                    "expected_revision": opened_revision,
                },
            },
        )
        .json()
    )

    assert reply["exit_code"] == 2
    assert reply["payload"] is None
    assert reply["refusal"] == "lockfile changed since it was opened; reload before committing"
    assert (
        subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
        ).stdout
        == before_head
    )
    assert (
        subprocess.run(
            ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
        ).stdout
        == before_status
    )
    assert contract.read_bytes() == before_bytes
    assert not lock_path.exists()


def test_exit_on_stdin_close_is_opt_in(start_serve):
    """Without the flag, a closed stdin must NOT kill the server — otherwise
    ``lockwire serve`` is unusable by hand or in CI, where stdin is /dev/null.

    This is the test that leaked every time before this change: it deliberately
    keeps the server alive past stdin closing, so it never reaches a self-exit
    to reap cleanly, and the old raw ``proc.kill()`` teardown only killed the
    ``uv`` wrapper (see the module comment above) — ``start_serve`` is what
    now guarantees the real server dies too."""
    assert inspect.signature(serve.run_server).parameters["exit_on_stdin_close"].default is False

    proc = start_serve("--port", "0")
    json.loads(proc.stdout.readline())
    proc.stdin.close()
    with pytest.raises(subprocess.TimeoutExpired):
        proc.wait(timeout=3)


def test_ready_line_has_no_ansi(start_serve):
    """The parent parses this line; one escape byte from the rich console makes
    it unparseable. Written with ``sys.stdout.write``, never through a Console."""
    source = inspect.getsource(serve.run_server)
    assert "sys.stdout.write(" in source
    assert "Console(" not in source

    proc = start_serve(
        "--port",
        "0",
        "--exit-on-stdin-close",
        env={**os.environ, "FORCE_COLOR": "1", "CLICOLOR_FORCE": "1"},
    )
    line = proc.stdout.readline()
    assert re.search(r"\x1b\[", line) is None, repr(line)
    assert json.loads(line)["lockwire"] == "ready"
    proc.stdin.close()


def test_pyproject_serve_extra_and_dev_group_both_carry_fastapi_uvicorn():
    """CI runs a plain ``uv sync --dev``: without these in the dev group the whole
    of this file silently never runs, and without the extra a packaged app has no
    sidecar."""
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    extra = " ".join(data["project"]["optional-dependencies"]["serve"])
    dev = " ".join(data["dependency-groups"]["dev"])
    for package in ("fastapi", "uvicorn"):
        assert package in extra, f"{package} missing from the serve extra"
        assert package in dev, f"{package} missing from the dev group"


# ------------------------------------------------------- rotating sidecar log


@pytest.fixture
def sidecar_logger():
    """Isolate lockwire.serve's module logger: configure it fresh, then strip
    whatever handler this test attached so later tests never inherit it."""
    logger = logging.getLogger("lockwire.serve")
    yield logger
    logger.handlers = []


def test_rotating_log_writes_past_bound_and_caps_kept_files(tmp_path, sidecar_logger):
    """The whole claim: a size bound (not unbounded growth) and a small,
    capped number of kept files, oldest discarded — real files, not a config read.

    Volume is well past six rotations (~250 bytes/line x 12000 =~ 3MB against a
    200KB bound), not just past one — the retention count matters here, not only
    that rotation happened at all: weakening ``backupCount`` from 5 changes the
    file count this test asserts, which the first attempt did not (4000 lines produced 5 files under backupCount 5 *or* 500)."""
    log_path = serve._configure_sidecar_logging(tmp_path)
    line = "x" * 200
    for _ in range(12000):
        sidecar_logger.info(line)

    files = sorted(tmp_path.glob("sidecar.log*"))
    assert log_path in files
    assert len(files) > 1, "never rotated past the bound"
    assert len(files) == 6, f"expected base + backupCount(5) kept files, got: {files}"
    for f in files:
        assert f.stat().st_size <= 200_000 + 512, f"{f} grew past the size bound"


def test_rotating_log_never_contains_the_token(tmp_path, sidecar_logger):
    """The per-launch token authenticates every request; the access log
    line logs only method/path/status (serve.py's ``guard`` middleware) so a
    real request carrying the token in its header never reaches this file."""
    token = "super-secret-per-launch-token-do-not-log-me"
    app = create_app(token)
    serve._configure_sidecar_logging(tmp_path)
    with _client(app) as client:
        client.get("/v1/hello", headers={"X-Lockwire-Token": token})
        client.get("/v1/hello", headers={"X-Lockwire-Token": "wrong"})
        client.post(
            "/v1/run",
            headers={"X-Lockwire-Token": token},
            json={"command": "check", "args": {"contract": "missing.yaml"}},
        )

    log_text = (tmp_path / "sidecar.log").read_text()
    assert "GET /v1/hello -> 200" in log_text
    assert "POST /v1/run -> 200" in log_text
    assert token not in log_text


def test_refusal_responses_are_logged_too(tmp_path, sidecar_logger):
    """The guard middleware returns 400/401 *before* ``call_next`` runs — a user
    reporting "it stopped working" is overwhelmingly likely to be looking at a
    token or Host rejection (its whole reason to exist), and the first attempt's
    log line ran only on the success path, leaving those two cases silent."""
    token = "another-super-secret-token-do-not-log-me"
    app = create_app(token)
    serve._configure_sidecar_logging(tmp_path)
    with _client(app) as client:
        client.get("/v1/hello", headers={"X-Lockwire-Token": "wrong"})
        client.get("/v1/hello", headers={"Host": "evil.example.com", "X-Lockwire-Token": token})

    log_text = (tmp_path / "sidecar.log").read_text()
    assert "GET /v1/hello -> 401" in log_text
    assert "GET /v1/hello -> 400" in log_text
    assert token not in log_text


def test_plan_reply_steps_carry_targets_on_the_wire(client: TestClient, tmp_path: Path):
    plan = tmp_path / "plan.yaml"
    plan.write_text(
        "steps:\n  - kind: rail_load\n    rail: rail.servo-motor\n    draw: {value: 5, unit: W}\n"
    )
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "plan", "args": {"contract": str(X500), "plan": str(plan)}},
    )
    steps = response.json()["payload"]["steps"]
    assert steps[0]["targets"][0]["id"] == "rail.servo-motor"


def test_served_start_example_writes_once_and_checks_no_go(client, tmp_path):
    out = tmp_path / "ex" / "lockwire.yaml"

    def run(args):
        return client.post(
            "/v1/run", headers=_auth(), json={"command": "start", "args": args}
        ).json()

    first = run({"example": "servo-bench", "out": str(out)})
    assert first["payload"]["written"] is True and out.is_file()
    assert run({"example": "servo-bench", "out": str(out)})["payload"]["written"] is False
    assert run({"example": "../x", "out": str(out)})["refusal"]
    drone = tmp_path / "drone" / "lockwire.yaml"
    assert run({"example": "drone", "out": str(drone)})["payload"]["written"] is True
    assert drone.with_suffix(".glb").is_file()
    checked = client.post(
        "/v1/run", headers=_auth(), json={"command": "check", "args": {"contract": str(out)}}
    ).json()
    assert checked["verdict"] == "NO-GO"


@pytest.mark.parametrize(
    ("command", "out_arg"),
    [("report", "elsewhere/victim.txt"), ("describe", "elsewhere"), ("report", "lockwire.yaml")],
)
def test_sidecar_writes_stay_in_the_contract_folder(tmp_path: Path, command: str, out_arg: str):
    """the sidecar's report/describe never write outside the
    contract's folder, nor over the contract (the measured chain turned it into HTML)."""
    (tmp_path / "pkg").mkdir()
    contract = tmp_path / "pkg" / "lockwire.yaml"
    shutil.copy(X500, contract)
    victim = tmp_path / "elsewhere" / "victim.txt"
    victim.parent.mkdir()
    victim.write_text("precious user notes\n")
    out = contract if out_arg == "lockwire.yaml" else tmp_path / out_arg
    body = {"command": command, "args": {"contract": str(contract), "out": str(out)}}
    reply = _client(create_app(TOKEN)).post("/v1/run", headers=_auth(), json=body).json()
    assert reply["exit_code"] == 2 and reply["refusal"].startswith("refusing to write")
    assert (
        list(victim.parent.iterdir()) == [victim] and victim.read_text() == "precious user notes\n"
    )
    assert contract.read_bytes() == X500.read_bytes()


@pytest.mark.parametrize("command", ["diff", "plan"])
def test_refusals_never_echo_file_values(tmp_path: Path, command: str):
    """A refusal names the field, never the value read."""
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text("aws_access_key_id: FAKE-KEY-NOT-REAL-0000\n")
    args = {"a": str(secrets), "b": str(X500)} if command == "diff" else {"plan": str(secrets)}
    body = {"command": command, "args": {"contract": str(X500), **args}}
    reply = _client(create_app(TOKEN)).post("/v1/run", headers=_auth(), json=body).json()
    assert reply["exit_code"] == 2 and "aws_access_key_id" in reply["refusal"]
    assert "FAKE-KEY-NOT-REAL-0000" not in reply["refusal"]


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("describe", {"out": "described"}),
        ("check", {}),
    ],
)
def test_robot_mode_serves_an_allowlist_of_reads(tmp_path: Path, command: str, args: dict):
    """robot mode allows reads only; describe --out, health json_out
    and run-start wrote or started jobs on the robot. check is still served."""
    robot = _client(create_app(TOKEN, robot=True))
    if command not in serve.commands():
        pytest.skip(f"{command} is not installed here")
    args = {"contract": str(X500), **{k: str(tmp_path / v) for k, v in args.items()}}
    reply = robot.post("/v1/run", headers=_auth(), json={"command": command, "args": args}).json()
    refused = f"write commands are not served on the robot: {command}"
    assert reply["refusal"] == (None if command == "check" else refused)
    assert list(tmp_path.iterdir()) == []


def test_serve_without_extra_tells_a_pip_user_what_to_run(monkeypatch, capsys):
    monkeypatch.setitem(__import__("sys").modules, "uvicorn", None)
    __import__("lockwire.cli").cli.app(["serve"], standalone_mode=False)
    assert "pip install 'lockwire[serve]'" in capsys.readouterr().err


def test_plan_reply_carries_the_motion_preview_on_the_wire(client: TestClient, tmp_path: Path):
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from test_statics import two_link

    from lockwire.schema import Contract, RobotInfo, save_contract

    contract = tmp_path / "lockwire.yaml"
    save_contract(Contract(robot=RobotInfo(name="arm"), model=two_link()), contract)
    plan = tmp_path / "plan.yaml"
    plan.write_text("segments:\n  - pose: {j1: 0.0, j2: 0.0}\n  - pose: {j1: 1.0, j2: 0.5}\n")
    response = client.post(
        "/v1/run",
        headers=_auth(),
        json={"command": "plan", "args": {"contract": str(contract), "plan": str(plan)}},
    )
    motion = response.json()["payload"]["motion"]
    assert [j["name"] for j in motion["joints"]] == ["j1", "j2"] and motion["time_s"][-1] > 0


# ---- delete and add-param through the sidecar

_BLANK_LOCKFILE = 'schema_version: "0.7"\nrobot:\n  name: r\n'


def _joined_lockfile(tmp_path: Path) -> Path:
    from lockwire.edit import add_entry

    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK_LOCKFILE)
    for name in ("base", "arm"):
        add_entry(path, "link", {"name": name}, source="s", witness="w1")
    joint = {"name": "elbow", "type": "revolute", "parent": "base", "child": "arm"}
    add_entry(path, "joint", joint, source="s", witness="w1")
    return path


def _run(command: str, args: dict, *, robot: bool = False) -> dict:
    client = _client(create_app(TOKEN, robot=robot))
    return client.post("/v1/run", headers=_auth(), json={"command": command, "args": args}).json()


def _delete_args(path: Path, kind: str, name: str) -> dict:
    return {
        "contract": str(path),
        "kind": kind,
        "name": name,
        "source": "s",
        "witness": "w1",
        "expected_revision": contract_revision(path),
    }


def test_delete_joint_through_serve_removes_it_from_the_file(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    reply = _run("delete", _delete_args(path, "joint", "elbow"))
    assert reply["refusal"] is None and reply["payload"]["written"] is True
    assert "elbow" not in path.read_text()


def test_refused_delete_returns_the_engine_line_verbatim_and_writes_nothing(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    before = path.read_bytes()
    reply = _run("delete", _delete_args(path, "link", "base"))
    assert reply["refusal"] == "base holds 1 part (arm by joint elbow); delete or re-attach it first"
    assert path.read_bytes() == before


def test_delete_shape_through_serve_removes_that_primitive(tmp_path: Path):
    from lockwire.edit import add_entry

    path = _joined_lockfile(tmp_path)
    shapes = [{"kind": "box", "size": [1, 1, 1]}, {"kind": "sphere", "radius": 0.1}]
    add_entry(path, "link", {"name": "hand", "geometry": shapes}, source="s", witness="w1")
    reply = _run("delete", {**_delete_args(path, "shape", "hand"), "index": 1})
    assert reply["refusal"] is None
    assert [x.kind for x in load_contract(path).model.links[-1].geometry] == ["box"]
    refused = _run("delete", {**_delete_args(path, "shape", "hand"), "index": 5})
    assert "has no shape at index 5" in refused["refusal"]


def test_delete_with_a_stale_revision_is_refused_and_file_unchanged(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    before = path.read_bytes()
    reply = _run("delete", {**_delete_args(path, "joint", "elbow"), "expected_revision": "0" * 64})
    assert "lockfile changed since it was opened" in reply["refusal"]
    assert path.read_bytes() == before


def test_delete_dry_run_writes_nothing_and_needs_no_revision(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    before = path.read_bytes()
    args = {**_delete_args(path, "joint", "elbow"), "dry_run": True}
    del args["expected_revision"]
    reply = _run("delete", args)
    assert reply["refusal"] is None and reply["payload"]["written"] is False
    assert "elbow" in reply["payload"]["diff"] and path.read_bytes() == before


def test_add_param_through_serve_appends_it(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    args = {
        "contract": str(path),
        "kind": "param",
        "fields": {"name": "arm_len", "value": 0.3, "unit": "m"},
        "source": "s",
        "witness": "w1",
        "expected_revision": contract_revision(path),
    }
    assert _run("add", args)["refusal"] is None
    assert [p.name for p in load_contract(path).params] == ["arm_len"]


def test_add_stock_through_serve_makes_a_derived_plate(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    fields = {
        "stock": "stock.plate",
        "dimensions": {"length": 0.3, "width": 0.2, "thickness": 0.003},
        "material": "Aluminium 6061-T6",
        "parent": "base",
        "frame": {"xyz": [0, 0, 0.1]},
        "joint": {"type": "fixed"},
        "name": "deck",
    }
    args = {
        "contract": str(path),
        "kind": "stock",
        "fields": fields,
        "source": "s",
        "witness": "w1",
    }
    assert _run("add", {**args, "expected_revision": contract_revision(path)})["refusal"] is None
    deck = load_contract(path).model.links[-1]
    assert deck.name == "deck" and deck.mass.value == pytest.approx(0.486)


def test_robot_mode_refuses_delete_and_hello_lists_it(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    before = path.read_bytes()
    reply = _run("delete", _delete_args(path, "joint", "elbow"), robot=True)
    assert reply["refusal"] == "write commands are not served on the robot: delete"
    assert path.read_bytes() == before
    hello = _client(create_app(TOKEN, robot=True)).get("/v1/hello", headers=_auth()).json()
    assert "delete" in [c["name"] for c in hello["commands"]]


def test_undo_edit_and_redo_edit_routes_step_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # no private parts.yaml
    contract = tmp_path / "lockwire.yaml"
    shutil.copy(Path(serve.__file__).parent / "examples/servo-bench.yaml", contract)
    original, client = contract.read_bytes(), _client(create_app(TOKEN))
    run = lambda command: client.post(  # noqa: E731
        "/v1/run", headers=_auth(), json={"command": command, "args": {"contract": str(contract)}}
    ).json()  # fmt: skip
    assert "nothing to undo" in run("undo-edit")["refusal"]
    part = client.post("/v1/run", headers=_auth(), json={"command": "swap-preview", "args": {"contract": str(contract), "joint": "wrist"}}).json()["payload"]["chosen"]  # fmt: skip
    swap = client.post("/v1/run", headers=_auth(), json={"command": "swap-apply", "args": {
        "contract": str(contract), "joint": "wrist", "part_id": part, "expected_revision": contract_revision(contract)}}).json()  # fmt: skip
    changed = contract.read_bytes()
    assert swap["payload"] and changed != original
    assert run("undo-edit")["payload"] == {"undone": True} and contract.read_bytes() == original
    assert run("redo-edit")["payload"] == {"redone": True} and contract.read_bytes() == changed


def test_attach_through_serve_adds_link_and_joint(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    fields = {
        "parent": "base",
        "part": "dynamixel.ax-12a",
        "name": "servo",
        "frame": {"xyz": [0, 0, 0.1], "rpy": [0, 0, 0]},
        "joint": {"type": "fixed"},
    }
    args = {
        "contract": str(path),
        "kind": "attach",
        "fields": fields,
        "source": "s",
        "witness": "w1",
        "expected_revision": contract_revision(path),
    }
    assert _run("add", args)["refusal"] is None
    assert load_contract(path).model.joints[-1].child == "servo"


def test_batch_edit_route_is_one_undo_step_and_journal_false_leaves_none(tmp_path):
    contract = tmp_path / "lockwire.yaml"
    shutil.copy(Path(serve.__file__).parent / "examples/servo-bench.yaml", contract)
    original, client = contract.read_bytes(), _client(create_app(TOKEN))
    change = lambda n: {"path": "topology/rails/rail.servo-5v/capacity", "value": f"{20 + n} W", "source": "s", "witness": "Pat"}  # noqa: E731  # fmt: skip
    post = lambda **a: client.post("/v1/run", headers=_auth(), json={"command": "batch-edit", "args": {"contract": str(contract), **a}}).json()  # noqa: E731  # fmt: skip
    assert "expected_revision is required" in post(changes=[change(1)])["refusal"]
    done = post(changes=[change(1), change(2), change(3)], expected_revision=contract_revision(contract))
    assert done["payload"]["written"] and contract.read_bytes() != original
    client.post("/v1/run", headers=_auth(), json={"command": "undo-edit", "args": {"contract": str(contract)}})
    assert contract.read_bytes() == original
    hidden = tmp_path / "hidden.yaml"
    hidden.write_bytes(original)
    post_hidden = client.post("/v1/run", headers=_auth(), json={"command": "batch-edit", "args": {"contract": str(hidden), "journal": False, "changes": [change(1)], "expected_revision": contract_revision(hidden)}}).json()  # fmt: skip
    assert post_hidden["payload"]["written"] and not list(tmp_path.glob(".hidden*"))


def test_batch_edit_route_takes_add_place_move_in_one_undo_step(tmp_path):
    contract = tmp_path / "lockwire.yaml"
    contract.write_bytes((FIXTURES / "armtree.yaml").read_bytes())
    original, client = contract.read_bytes(), _client(create_app(TOKEN))
    pose = {"unit": "mm", "source": "s", "witness": "Pat"}
    items = [{"op": "add", "kind": "device", "fields": {"id": "dev.cam", "model": "mdl.gripper.generic", "owner": "Pat"}, "source": "s", "witness": "Pat"},
             {"op": "place", "target": "dev.cam", "on": "elbow", "offset": [1, 2, 3], **pose},
             {"op": "move", "target": "dev.gripper", "offset": [4, 5, 6], **pose}]  # fmt: skip
    post = lambda path, **a: client.post("/v1/run", headers=_auth(), json={"command": "batch-edit", "args": {"contract": str(path), "expected_revision": contract_revision(path), **a}}).json()  # noqa: E731  # fmt: skip
    bad = post(contract, changes=[*items[:2], {**items[2], "target": "dev.nope"}])
    assert "item 3 (move" in bad["refusal"] and contract.read_bytes() == original
    assert post(contract, changes=items)["payload"]["written"]
    assert "dev.cam" in contract.read_text()
    client.post("/v1/run", headers=_auth(), json={"command": "undo-edit", "args": {"contract": str(contract)}})
    assert contract.read_bytes() == original
    hidden = tmp_path / "hidden.yaml"
    hidden.write_bytes(original)
    assert post(hidden, changes=items, journal=False)["payload"]["written"] and not list(tmp_path.glob(".hidden*"))


_ROVER = FIXTURES.parent.parent / "src" / "lockwire" / "examples" / "rover-param"


def _rover_lock(tmp_path: Path) -> Path:
    lock = tmp_path / "lockwire.yaml"
    lock.write_text((_ROVER / "contract.yaml").read_text())
    return lock


def _servo_lock(tmp_path: Path) -> Path:  # has inertia, which MJCF needs; the rover has shapes
    source = tmp_path / "servo_arm.urdf"
    source.write_text((FIXTURES / "servo_arm.urdf").read_text())
    assert _run("start", {"urdf": str(source), "out": str(tmp_path / "lockwire.yaml")})["refusal"] is None
    return tmp_path / "lockwire.yaml"


def _export(lock: Path, fmt: str, **args) -> dict:
    return _run("export", {"contract": str(lock), "format": fmt, **args})


@pytest.mark.parametrize("fmt", ["urdf", "sdf", "mjcf", "stl", "obj", "dae"])
def test_export_writes_each_format(tmp_path: Path, fmt: str):
    mesh = fmt in ("stl", "obj", "dae")
    reply = _export(_rover_lock(tmp_path) if mesh else _servo_lock(tmp_path), fmt)
    assert reply["refusal"] is None and reply["exit_code"] == 0
    assert reply["payload"]["written"] and all(Path(p).exists() for p in reply["payload"]["written"])
    assert reply["payload"]["units"] == ("m" if mesh else None)


def test_export_outside_the_contract_folder_is_refused(tmp_path: Path):
    (tmp_path / "a").mkdir()
    lock = _rover_lock(tmp_path / "a")
    outside = tmp_path / "elsewhere.urdf"
    reply = _export(lock, "urdf", out=str(outside))
    assert "refusing to write outside" in reply["refusal"] and reply["exit_code"] == 2
    assert not outside.exists()


def test_export_step_is_refused_in_one_line(tmp_path: Path):
    reply = _export(_rover_lock(tmp_path), "step")
    assert reply["refusal"] == "STEP export is not built (it would need a new dependency)"


def test_export_overwrites_only_with_force(tmp_path: Path):
    lock = _rover_lock(tmp_path)
    assert _export(lock, "urdf")["refusal"] is None
    assert "already exists" in _export(lock, "urdf")["refusal"]
    assert _export(lock, "urdf", force=True)["refusal"] is None


def test_export_refuses_units_on_urdf(tmp_path: Path):
    reply = _export(_rover_lock(tmp_path), "urdf", units="mm")
    assert "apply to stl, obj and dae" in reply["refusal"]


def test_export_is_not_served_on_a_robot(tmp_path: Path):
    reply = _run("export", {"contract": str(_rover_lock(tmp_path)), "format": "urdf"}, robot=True)
    assert reply["refusal"] and not (tmp_path / "lockwire.urdf").exists()


# ---- rename through the sidecar


def _rename_args(path: Path, **over) -> dict:
    args = {"contract": str(path), "kind": "link", "old": "arm", "new": "forearm", "source": "s",
            "witness": "w1", "expected_revision": contract_revision(path)}  # fmt: skip
    return {**args, **over}


def test_rename_through_serve_changes_the_id_and_its_references(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    reply = _run("rename", _rename_args(path))
    assert reply["refusal"] is None and reply["payload"]["written"] is True
    joint = load_contract(path).model.joints[0]
    assert (joint.parent, joint.child) == ("base", "forearm")


def test_refused_rename_returns_the_engine_line_and_writes_nothing(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    before = path.read_bytes()
    reply = _run("rename", _rename_args(path, new="base"))
    assert reply["refusal"] == "There is already a link named 'base'."
    assert reply["exit_code"] == 2 and path.read_bytes() == before


def test_rename_is_not_served_on_the_robot(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    before = path.read_bytes()
    reply = _run("rename", _rename_args(path), robot=True)
    assert reply["exit_code"] == 2 and path.read_bytes() == before


# ---- witness optional: an edit through serve with no witness records no name


@pytest.fixture
def login_sentinel(monkeypatch: pytest.MonkeyPatch) -> str:
    import getpass

    monkeypatch.setattr(getpass, "getuser", lambda: "login-sentinel")
    return "login-sentinel"


@pytest.mark.parametrize("witness", [{}, {"witness": None}], ids=["omitted", "null"])
def test_anonymous_serve_add_writes_no_witness_and_no_login_name(
    tmp_path: Path, login_sentinel: str, witness: dict
):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK_LOCKFILE)
    args = {"contract": str(path), "kind": "link", "fields": {"name": "base"}, "source": "s",
            "expected_revision": contract_revision(path)}
    reply = _run("add", {**args, **witness})
    assert reply["refusal"] is None and reply["payload"]["written"] is True
    text = path.read_text()
    assert "witness" not in text and login_sentinel not in text
    assert load_contract(path).model.provenance.source == "s"


def test_named_serve_add_keeps_its_provenance(tmp_path: Path, login_sentinel: str):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK_LOCKFILE)
    args = {"contract": str(path), "kind": "link", "fields": {"name": "base"}, "source": "s",
            "expected_revision": contract_revision(path)}
    assert _run("add", {**args, "witness": "Maya Chen"})["refusal"] is None
    assert load_contract(path).model.provenance.witness == "Maya Chen"
    assert login_sentinel not in path.read_text()


def test_anonymous_serve_add_still_refuses_a_blank_witness(tmp_path: Path):
    path = tmp_path / "lockwire.yaml"
    path.write_text(_BLANK_LOCKFILE)
    args = {"contract": str(path), "kind": "link", "fields": {"name": "b"}, "source": "s",
            "expected_revision": contract_revision(path)}
    assert "witness" in _run("add", {**args, "witness": "  "})["refusal"]


def _armtree(tmp_path: Path) -> Path:
    path = tmp_path / "armtree.yaml"
    shutil.copy(FIXTURES / "armtree.yaml", path)
    return path


def _gripper_mass(path: Path, **over) -> dict:
    return {"contract": str(path), "path": "devices/dev.gripper/physical/mass", "value": "300 g",
            "source": "notes/scale.md", "expected_revision": contract_revision(path), **over}  # fmt: skip


@pytest.mark.parametrize("witness", [{}, {"witness": None}], ids=["omitted", "null"])
def test_anonymous_serve_declare_records_the_source_and_no_name(
    tmp_path: Path, login_sentinel: str, witness: dict
):
    path = _armtree(tmp_path)
    assert _run("declare", _gripper_mass(path, note="weighed", **witness))["refusal"] is None
    text, prov = path.read_text(), load_contract(path).device("dev.gripper").provenance
    assert "notes/scale.md" in text and login_sentinel not in text
    assert load_contract(path).schema_version == "0.8" and prov.witness is None and prov.source == "notes/scale.md"


def test_anonymous_declare_with_no_source_drops_the_old_name_and_records_nothing(tmp_path: Path):
    path = _armtree(tmp_path)
    assert _run("declare", _gripper_mass(path, source=""))["refusal"] is None
    assert load_contract(path).device("dev.gripper").provenance is None


def test_formal_declare_without_a_name_is_refused_in_one_line(tmp_path: Path):
    path = _armtree(tmp_path)
    before = path.read_bytes()
    reply = _run("declare", _gripper_mass(path, formal=True))
    assert reply["refusal"] == "A formal declaration needs a name: say who is declaring."
    assert path.read_bytes() == before
    assert _run("declare", _gripper_mass(path, formal=True, witness=""))["refusal"] is not None
    assert path.read_bytes() == before


def test_anonymous_batch_edit_records_no_name(tmp_path: Path, login_sentinel: str):
    path = _armtree(tmp_path)
    change = {"path": "devices/dev.gripper/physical/mass", "value": "300 g", "source": "notes/scale.md"}
    args = {"contract": str(path), "changes": [change], "expected_revision": contract_revision(path)}
    assert _run("batch-edit", args)["refusal"] is None
    assert load_contract(path).device("dev.gripper").provenance.witness is None


@pytest.mark.parametrize("verb", ["delete", "rename"])
def test_anonymous_serve_delete_and_rename_keep_the_source_and_drop_the_stale_model_name(
    tmp_path: Path, login_sentinel: str, verb: str
):
    path = _joined_lockfile(tmp_path)
    assert load_contract(path).model.provenance.witness == "w1"
    args = _delete_args(path, "joint", "elbow") if verb == "delete" else _rename_args(path)
    del args["witness"]
    assert _run(verb, args)["refusal"] is None
    prov = load_contract(path).model.provenance
    assert prov.witness is None and prov.source == "s"
    assert login_sentinel not in path.read_text() and "witness: w1" not in path.read_text()


def test_anonymous_serve_place_drops_the_named_provenance_of_the_changed_device(
    tmp_path: Path, login_sentinel: str
):
    contract = tmp_path / "armtree.yaml"
    shutil.copy(FIXTURES / "armtree.yaml", contract)
    args = {"contract": str(contract), "target": "dev.gripper", "on": "elbow",
            "offset": [10, 0, 25], "unit": "mm", "source": "notes/cad.md",
            "expected_revision": contract_revision(contract)}  # fmt: skip
    assert _run("place", args)["refusal"] is None
    device = load_contract(contract).device("dev.gripper")
    assert device.provenance.witness is None and device.provenance.source == "notes/cad.md"
    assert device.physical.mount_frame == "elbow"
    assert login_sentinel not in contract.read_text()


# ---- groups through the sidecar


def test_group_add_rename_and_delete_through_serve(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    rev = lambda: contract_revision(path)  # noqa: E731
    base = {"contract": str(path), "source": "s", "witness": "w1"}
    add = _run("add", {**base, "kind": "group", "fields": {"name": "g", "members": ["arm"]},
                       "expected_revision": rev()})  # fmt: skip
    assert add["refusal"] is None and [g.members for g in load_contract(path).groups] == [["arm"]]
    ren = _run("rename", {**base, "kind": "group", "old": "g", "new": "h", "expected_revision": rev()})
    assert ren["refusal"] is None and load_contract(path).groups[0].name == "h"
    gone = _run("delete", _delete_args(path, "group", "h"))
    assert gone["refusal"] is None and load_contract(path).groups is None


def test_promote_through_serve_adds_link_and_joint(tmp_path: Path):
    from lockwire.edit import Change, add_entry, apply_changes

    path = _joined_lockfile(tmp_path)
    fields = {"id": "dev.s.x", "model": "m.x", "family": "f.x", "owner": "me"}
    add_entry(path, "device", fields, source="s", witness="w1")
    for leaf, value in (("mount_frame", '"base"'), ("mount_xyz", "0.1 0 0.05 m")):
        change = Change(f"devices/dev.s.x/physical/{leaf}", value, source="s", witness="w1")
        apply_changes(path, [change])
    args = {
        "contract": str(path),
        "kind": "promote",
        "fields": {"device": "dev.s.x", "joint": {"type": "fixed"}},
        "source": "s",
        "witness": "w1",
        "expected_revision": contract_revision(path),
    }
    assert _run("add", args)["refusal"] is None
    assert load_contract(path).model.joints[-1].origin.xyz == pytest.approx((0.1, 0.0, 0.05))


def test_add_mirror_through_serve_copies_the_arm_across_xz(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    fields = {"of": "arm", "plane": "xz", "rename": {"from": "arm", "to": "arm-r"}}
    args = {"contract": str(path), "kind": "mirror", "fields": fields, "source": "s", "witness": "w1"}  # fmt: skip
    assert _run("add", {**args, "expected_revision": contract_revision(path)})["refusal"] is None
    assert "arm-r" in [x.name for x in load_contract(path).model.links]


def _real_login() -> str:
    import getpass

    return getpass.getuser()


def _quick_edit_lockfile(tmp_path: Path) -> Path:
    from lockwire.edit import add_entry

    path = _joined_lockfile(tmp_path)
    add_entry(path, "param", {"name": "arm_len", "value": 0.3, "unit": "m"}, source="s", witness="w1")
    return path


def _quick_declare(path: Path, decl: str, value, **over) -> dict:
    # A panel's quick edit as the app sends it after main/ipc drops the blank name: no witness key.
    args = {"contract": str(path), "path": decl, "value": value, "source": "typed in the app",
            "expected_revision": contract_revision(path), **over}  # fmt: skip
    return _run("declare", args)


@pytest.mark.parametrize(
    ("panel", "decl", "value"),
    [("efficiency", "topology/rails/rail.5v/efficiency", 0.9), ("named size", "params/arm_len/value", 0.4),
     ("material", "model/links/arm/material", {"name": "Aluminium 6061-T6", "density_kg_m3": 2700, "source": "catalog"}), ("mass compare", "budgets/bud.mass/nominal", "2 kg")],
)  # fmt: skip
def test_quick_panel_edit_with_no_saved_name_is_written_and_names_nobody(tmp_path: Path, panel: str, decl: str, value):
    if panel == "efficiency":
        path = tmp_path / "lockwire.yaml"
        shutil.copy(FIXTURES / "contract_clean.yaml", path)
    else:
        path = _quick_edit_lockfile(tmp_path)
    if panel == "mass compare":
        fields = {"budget_kind": "mass_total", "sources": "links", "nominal": "1 kg", "tolerance_pct": 5, "limit": "1.05 kg", "owner": "you"}
        add = {"contract": str(path), "kind": "budget", "id": "bud.mass", "fields": fields, "source": "typed in the app", "expected_revision": contract_revision(path)}  # fmt: skip
        assert _run("add", add)["refusal"] is None
    reply = _quick_declare(path, decl, value)
    assert reply["refusal"] is None and reply["payload"]["written"] is True, panel
    assert _real_login() not in path.read_text()


def test_delete_with_no_witness_is_written_and_names_nobody(tmp_path: Path):
    path = _joined_lockfile(tmp_path)
    args = _delete_args(path, "joint", "elbow")
    del args["witness"]
    reply = _run("delete", args)
    assert reply["refusal"] is None and reply["payload"]["written"] is True
    assert _real_login() not in path.read_text()


def test_committed_assistant_args_schema_is_not_stale(tmp_path):
    """The app's Assistant snapshot of the served commands' argument schemas byte-matches its exporter."""
    from pathlib import Path

    from lockwire.serve import export_args_schemas

    generated = tmp_path / "args.json"
    export_args_schemas(generated)
    committed = Path(__file__).parent.parent / "app" / "src" / "main" / "assistant-args.gen.json"
    assert committed.read_bytes() == generated.read_bytes()


def test_shutdown_calls_every_hook_a_plugin_registered(monkeypatch):
    """A plugin that starts work for the app gets told when the server shuts down."""
    from lockwire import plugins

    said: list[str] = []
    monkeypatch.setattr(
        plugins,
        "SERVE_SETUP",
        [lambda state: state.shutdown_hooks.append(lambda: said.append("bye"))],
    )
    with _client(create_app(TOKEN)) as running:
        assert running.get("/v1/hello", headers=_auth()).status_code == 200
        assert said == []
    assert said == ["bye"]


@pytest.mark.parametrize("kind", ["missing", "garbled", "newer"])
def test_run_check_load_refusal_exits_2_not_the_no_go_code(client: TestClient, tmp_path, kind):
    path = tmp_path / "lockwire.yaml"
    if kind == "garbled":
        path.write_text("schema_version: [unclosed\n  - : :\n")
    elif kind == "newer":
        path.write_text('schema_version: "99.0"\n')
    response = client.post(
        "/v1/run", headers=_auth(), json={"command": "check", "args": {"contract": str(path)}}
    )
    body = response.json()
    assert (body["exit_code"], body["verdict"], body["payload"]) == (2, None, None)
    assert body["refusal"]


def test_generic_edit_doors_refuse_an_accepted_row_when_the_model_file_is_missing(tmp_path: Path):
    from typer.testing import CliRunner

    from lockwire.cli import app

    gap = "datasheet/turtlebot3-waffle-pi/mass_total"
    urdf = tmp_path / "turtlebot3_waffle_pi.urdf"
    shutil.copy(FIXTURES / "turtlebot3" / urdf.name, urdf)
    lock = tmp_path / "lockwire.yaml"
    assert CliRunner().invoke(app, ["start", str(urdf), "--out", str(lock)]).exit_code == 0
    row = {"id": gap, "observed": "URDF sum of link masses: 1.554", "reason": "sheet counts the battery"}
    accept = {"path": "accepted", "value": [row], "source": "lockwire check", "witness": "sam"}
    add = {"op": "add", "kind": "family", "fields": {"id": "f.x", "name": "x"}, "source": "s", "witness": "sam"}
    served = lambda *changes: _run("batch-edit", {"contract": str(lock), "changes": list(changes), "expected_revision": contract_revision(lock)})  # noqa: E731  # fmt: skip
    urdf.unlink()
    before = lock.read_bytes()
    for reply in (served(accept), served(add, {"op": "declare", **accept})):
        assert "the model file turtlebot3_waffle_pi.urdf is missing, so there is no verdict" in reply["refusal"]
        assert ".batch-" not in reply["refusal"] and lock.read_bytes() == before
    cli = CliRunner().invoke(app, ["accept", gap, str(lock), "--reason", "x"])
    assert cli.exit_code == 2 and "the model file turtlebot3_waffle_pi.urdf is missing" in " ".join(cli.output.split())
    shutil.copy(FIXTURES / "turtlebot3" / urdf.name, urdf)  # model present: the same change writes
    assert served(accept)["payload"]["written"] and gap in lock.read_text()


def test_served_check_carries_the_printed_mass_with_its_unit_and_check_json_does_not(tmp_path: Path):
    from typer.testing import CliRunner

    from lockwire.cli import app

    urdf = tmp_path / "turtlebot3_waffle_pi.urdf"
    shutil.copy(FIXTURES / "turtlebot3" / urdf.name, urdf)
    lock = tmp_path / "lockwire.yaml"
    assert CliRunner().invoke(app, ["start", str(urdf), "--out", str(lock)]).exit_code == 0
    served = _run("check", {"contract": str(lock)})["payload"]
    rows = served["findings"]
    checked = api_payload.CheckPayload.model_validate(served)  # the app's typed reply declares the field: the renderer's schema forbids unknown keys
    assert next(f for f in checked.findings if f.observed_shown).observed_shown.endswith("1.554 kg")
    assert "observed_shown" not in checked.model_dump_json()  # a dump never writes it: check --json and the MCP tool keep the stored keys
    (gap,) = [f for f in rows if f["quantity"] == "datasheet/turtlebot3-waffle-pi/mass_total"]
    assert gap["observed"] == "URDF sum of link masses: 1.554"
    assert gap["observed_shown"] == "URDF sum of link masses: 1.554 kg"
    assert not any("observed_shown" in f for f in rows if f is not gap)
    CliRunner().invoke(app, ["check", str(lock), "--json", str(tmp_path / "out.json")])
    out = (tmp_path / "out.json").read_text()
    assert "observed_shown" not in out and "URDF sum of link masses: 1.554" in out


def test_served_declare_of_a_missing_model_file_is_refused_and_the_lock_untouched(tmp_path: Path):
    """054-169: the served door refuses `model/source` naming a file check would refuse."""
    from typer.testing import CliRunner

    from lockwire.cli import app

    (tmp_path / "bot.urdf").write_bytes((FIXTURES / "testbot.urdf").read_bytes())
    path = tmp_path / "lockwire.yaml"
    assert CliRunner().invoke(app, ["start", str(tmp_path / "bot.urdf"), "--out", str(path)]).exit_code == 0
    before = path.read_bytes()
    args = {"contract": str(path), "path": "model/source", "value": "nowhere/gone.urdf", "source": "s", "witness": "w",
            "expected_revision": contract_revision(path)}
    assert "is missing, so there is no verdict" in _run("declare", args)["refusal"]
    assert path.read_bytes() == before
    assert _run("declare", {**args, "value": "bot.urdf"})["refusal"] is None


def _plan_start(client, contract):
    return client.post("/v1/run", headers=_auth(), json={"command": "plan-start", "args": {"contract": str(contract)}}).json()


def test_plan_start_writes_once_never_overwrites_and_the_starter_scores(client, tmp_path):
    lock = tmp_path / "lockwire.yaml"
    lock.write_bytes((REPO_ROOT / "src/lockwire/examples/arm/contract.yaml").read_bytes())
    first = _plan_start(client, lock)
    plan = tmp_path / "lockwire.plan.yaml"
    assert first["payload"] == {"path": str(plan.resolve()), "written": True}
    text = plan.read_text()
    assert "# A plan:" in text and "kind: joint_target" in text
    scored = client.post("/v1/run", headers=_auth(), json={"command": "plan", "args": {"contract": str(lock), "plan": str(plan)}}).json()
    assert not scored["refusal"] and scored["payload"]["steps"][0]["status"] != "UNSCORED"
    plan.write_text("steps: []\n")  # the person's own edit
    assert _plan_start(client, lock)["payload"]["written"] is False
    assert plan.read_text() == "steps: []\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []  # no temp file left


def test_plan_start_on_a_robot_with_no_movable_joint_writes_no_steps(client, tmp_path):
    lock = tmp_path / "lockwire.yaml"
    lock.write_bytes(CONTRACT_EMPTY.read_bytes())
    assert _plan_start(client, lock)["payload"]["written"] is True
    plan = load_plan(tmp_path / "lockwire.plan.yaml")
    assert plan.steps == []


def test_plan_start_refuses_a_missing_lock_in_one_line(client, tmp_path):
    reply = _plan_start(client, tmp_path / "nope.yaml")
    assert "not found" in reply["refusal"] and "\n" not in reply["refusal"] and str(tmp_path) not in reply["refusal"]
    assert not list(tmp_path.iterdir())


def _arm_lock(folder: Path) -> Path:
    folder.mkdir(exist_ok=True)
    lock = folder / "lockwire.yaml"
    lock.write_bytes((REPO_ROOT / "src/lockwire/examples/arm/contract.yaml").read_bytes())
    return lock


def test_plan_start_never_replaces_what_the_precheck_does_not_see(tmp_path, monkeypatch):
    """The link step is the guard, not the exists() look before it: a dangling symlink, and a file that
    appears after the look, are both kept and `written` is false. A plain write would follow or replace them."""
    from lockwire.start_operation import start_plan

    lock = _arm_lock(tmp_path)
    plan = tmp_path / "lockwire.plan.yaml"
    elsewhere = tmp_path / "nowhere.txt"
    plan.symlink_to(elsewhere)  # dangling: exists() is False
    assert start_plan(lock) == {"path": str(plan.resolve().parent / plan.name), "written": False}
    assert plan.is_symlink() and not elsewhere.exists()
    plan.unlink()

    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: False if self.name == plan.name else real_exists(self))
    plan.write_text("steps: []  # appeared after the look\n")
    assert start_plan(lock)["written"] is False
    assert plan.read_text() == "steps: []  # appeared after the look\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_plan_start_starter_says_its_step_is_an_example(tmp_path):
    from lockwire.start_operation import start_plan

    start_plan(_arm_lock(tmp_path))
    first = (tmp_path / "lockwire.plan.yaml").read_text().splitlines()[0]
    assert "EXAMPLE" in first and "not this robot's plan" in first


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_plan_start_in_a_read_only_folder_says_it_cannot_write(client, tmp_path):
    lock = _arm_lock(tmp_path)
    tmp_path.chmod(0o555)
    try:
        reply = _plan_start(client, lock)
    finally:
        tmp_path.chmod(0o755)
    assert "cannot write" in reply["refusal"] and "cannot read" not in reply["refusal"] and "\n" not in reply["refusal"]
    assert not (tmp_path / "lockwire.plan.yaml").exists()


def test_name_never_leaks_between_two_locks_served_at_once(tmp_path):
    """Two locks with the SAME device id, one recording a model name, one not, `page` requests for
    both interleaved over a thread pool. `/v1/run` is a plain `def` route, so the served engine
    answers requests on worker threads at the same time (a context variable per request, never a
    global). Every answer for either lock must equal that lock's own answer from a quiet engine."""
    import json
    import re
    from concurrent.futures import ThreadPoolExecutor

    from conftest import lock_with_picked_part

    import shutil

    named_dir, plain_dir = tmp_path / "named", tmp_path / "plain"
    named_dir.mkdir()
    named, device = lock_with_picked_part(named_dir)
    shutil.copytree(named_dir, plain_dir)  # the model file travels with the lock
    plain = plain_dir / "picked.yaml"
    plain.write_text(re.sub(r"^\s+name: Raspberry Pi 5\n", "", named.read_text(), flags=re.M))
    assert "name: Raspberry Pi 5" not in plain.read_text() and device in plain.read_text()
    app = create_app(TOKEN)

    def page(path):
        reply = _client(app).post("/v1/run", headers=_auth(), json={"command": "page", "args": {"contract": str(path)}}).json()
        text = json.dumps(reply["payload"], sort_keys=True)
        return re.sub(r"(?:" + re.escape(str(path.parent)) + r"|generated \d[\dT:Z-]+)", "", text)

    quiet = {named: page(named), plain: page(plain)}
    assert "Raspberry Pi 5" in quiet[named].replace("Raspberry Pi 5 typical", "") and "Rpi Pi 5 1" in quiet[plain]
    paths = [named, plain] * 15
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(page, paths))
    assert all(answer == quiet[path] for path, answer in zip(paths, answers))
    assert quiet[named] != quiet[plain]  # the two locks really do read differently
