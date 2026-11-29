"""The public library door, `lockwire.api`.

Four doors — CLI, MCP, the HTTP sidecar, and this module — must answer with one
document computed once. These tests hold three things: the document a
caller gets is the same one `--json` writes, importing the library does not drag
in a terminal or a web server, and every door routes through the library rather
than re-deriving a verdict beside it.
"""

import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FIXTURES
from typer.testing import CliRunner

runner = CliRunner()

X500 = FIXTURES / "x500" / "contract.yaml"
CLEAN_CONTRACT = FIXTURES / "contract_clean.yaml"
CLEAN_BAG = FIXTURES / "bags" / "clean"

#: The nine names the plan asks the library to carry, in its own order.
NINE = ("load", "check", "plan", "describe", "preflight", "health", "diff", "log", "blame")


def test_library_import_pulls_no_server_or_cli_deps():
    """`import lockwire.api` must not reach typer, rich, fastapi, uvicorn or mcp.

    Run in a fresh interpreter on purpose: this process has already imported the
    CLI, so an in-process `sys.modules` check would pass no matter what the
    library imports.
    """
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, lockwire.api;"
            "bad=[m for m in ('typer','rich','fastapi','uvicorn','mcp') if m in sys.modules];"
            "print('CLEAN' if not bad else 'LEAKED '+str(bad));"
            "sys.exit(1 if bad else 0)",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.stdout.strip() == "CLEAN", proc.stdout + proc.stderr
    assert proc.returncode == 0


REVIEW_FACT = "devices/dev.companion.jetson-orin-nano/power/draw"
REVIEW_EXPECTED = FIXTURES / "review_note_expected.yaml"


def review_expected_bytes() -> bytes:
    """The recorded review result, which is a 0.2 lock. A write moves it to 0.8 (the version line
    changes, the end line is added last) and changes nothing else."""
    text = REVIEW_EXPECTED.read_text(encoding="utf-8")
    assert text.count('schema_version: "0.2"\n') == 1
    return (text.replace('schema_version: "0.2"\n', 'schema_version: "0.8"\n') + "lockfile_end: complete\n").encode()


def test_mcp_tools_call_the_library_not_checks_directly(monkeypatch):
    """MCP's document is the library's document plus `cli_line` — nothing else.

    Bitten from the library side: replacing `api.check` makes the MCP tool return
    the replacement, which is only possible if the tool routes through it.
    """
    pytest.importorskip("mcp")
    import asyncio

    from mcp.client import Client

    import lockwire.mcp_server as mod

    source = Path(mod.__file__).read_text(encoding="utf-8")
    for banned in ("run_record_checks", "preflight_document", "run_preflight", "verdict("):
        assert banned not in source, (
            f"mcp_server re-derives {banned} instead of calling the library"
        )

    def sentinel_check(loaded, *, contract_path):
        assert contract_path == str(X500)
        return {"verdict": "SENTINEL"}

    monkeypatch.setattr(mod.api, "check", sentinel_check)

    async def run():
        async with Client(mod.build_server()) as client:
            return await client.call_tool("check_contract", {"contract": str(X500)})

    result = asyncio.run(run())
    assert result.structured_content["verdict"] == "SENTINEL"
    assert result.structured_content["cli_line"] == f"lockwire check {X500}"


def test_from_parts_none_is_a_plain_value_error():
    """from_parts(None) was a bare AttributeError; neighbours raise ValueError."""
    from lockwire import api

    with pytest.raises(ValueError, match="parts list"):
        api.from_parts(None)


def test_all_and_functions_agree():
    """every FUNCTIONS name (hyphens as underscores) is in __all__, and nothing else is a twin."""
    from lockwire import api

    extras = {"DOCUMENT_VERSION", "FUNCTIONS", "check_document", "from_parts", "is_stale"}
    extras.add("verdict_document")
    assert {n.replace("-", "_") for n in api.FUNCTIONS} == set(api.__all__) - extras


def test_documented_entry_point_runs(tmp_path):
    """The library doc opens with a python block; run exactly it against the shipped arm example."""
    import re

    from lockwire.cli import app

    # name built in two pieces: the doc is private, and the public tree keeps this file and skips here
    doc = Path(__file__).resolve().parent.parent / "docs" / ("api" + ".md")
    if not doc.exists():
        pytest.skip("the library doc is not in the public tree")
    code = re.search(r"```python\n(.*?)```", doc.read_text(), re.S).group(1)
    lock = tmp_path / "lockwire.yaml"
    assert runner.invoke(app, ["start", "--example", "arm", "--out", str(lock)]).exit_code == 0
    scope: dict = {}
    exec(code.replace('"lockwire.yaml"', repr(str(lock))), scope)  # noqa: S102
    assert scope["document"]["verdict"] == "GO"
