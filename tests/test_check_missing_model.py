"""A lockfile whose model file is missing is refused clearly: when the model file
a lock names is missing, no door gives a verdict: exit 2 and one sentence naming the file.
A folder or an unreadable file refuses the same way (tests/test_serve_paths.py)."""

import asyncio
import re
import shutil
from pathlib import Path

import pytest
from conftest import FIXTURES
from typer.testing import CliRunner

from lockwire import serve
from lockwire.checks import shown_path
from lockwire.cli import app
from lockwire.edit import contract_revision
from lockwire.schema import SCHEMA_VERSION

runner = CliRunner()
SAID = "the model file testbot.urdf is missing, so there is no verdict; put it back, or re-lock from the model you have with lockwire start <your model> --force"  # fmt: skip


NOTE = "Note: the model file testbot.urdf named by the lockfile is missing, so nothing in this answer was compared with the model file."  # fmt: skip


def flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture
def lock(tmp_path: Path) -> Path:
    """contract_clean names testbot.urdf, which is not beside it."""
    shutil.copy(FIXTURES / "contract_clean.yaml", tmp_path / "contract.yaml")
    return tmp_path / "contract.yaml"


@pytest.mark.parametrize(
    "argv",
    [
        ["check", "{lock}"],
        ["check", "{lock}", "--json", "-"],
        ["check", "{lock}", "--all"],
        ["check", "{lock}", "--strict"],
        ["check", "{lock}", "--compare-to", "{lock}"],
        [
            "check",
            str(FIXTURES / "contract_clean.yaml"),
            "--compare-to",
            "{lock}",
        ],  # only the base is gone
        ["report", "{lock}", "--out", "{dir}/r.html"],
        ["accept", "model/structure_hash", "{lock}", "--reason", "x"],
    ],
)
def test_command_line_refuses(lock, argv):
    out = runner.invoke(app, [a.format(lock=lock, dir=lock.parent) for a in argv])
    assert out.exit_code == 2 and flat(out.output).endswith(f"{SAID} --out {lock}"), out.output


def _served(command: str, **args):
    body = serve.commands()[command].command.model_validate({"command": command, "args": args})
    return serve.dispatch(body)


@pytest.mark.parametrize("command", ["check", "page", "report", "what-if", "suggest-fixes"])
def test_served_doors_refuse(lock, command):
    extra = {
        "what-if": {
            "expected_revision": contract_revision(lock),
            "change": {
                "path": "topology/rails/rail.5v/capacity",
                "value": "1 W",
                "source": "s",
                "witness": "w",
            },
        },
        "suggest-fixes": {"finding": "topology/rails/rail.5v/capacity"},
    }.get(command, {})
    reply = _served(command, contract=str(lock), **extra)
    assert (reply.exit_code, reply.verdict, reply.payload) == (
        2,
        None,
        None,
    ) and SAID in reply.refusal


def test_mcp_check_contract_is_a_tool_error(lock):
    from mcp.client import Client

    from lockwire.mcp_server import build_server

    async def run():
        async with Client(build_server()) as client:
            return await client.call_tool("check_contract", {"contract": str(lock)})

    reply = asyncio.run(run())
    assert reply.is_error and SAID in reply.content[0].text


def test_from_the_filesystem_root_the_lock_is_named_absolute(lock, monkeypatch):
    """The app starts its engine with no working folder, so a Finder launch runs from the
    root, where every path is under the current folder: the pasted command needs the slash."""
    monkeypatch.chdir(Path(lock.anchor))
    assert shown_path(lock) == str(lock)
    assert flat(runner.invoke(app, ["check", str(lock)]).output).endswith(f"{SAID} --out {lock}")
    assert SAID + f" --out {lock}" in _served("check", contract=str(lock)).refusal


def test_shown_path_elsewhere_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert shown_path(None) == "lockwire.yaml"
    assert shown_path(Path("a/b.yaml")) == str(Path("a/b.yaml"))
    assert shown_path(tmp_path / "a" / "b.yaml") == str(Path("a/b.yaml"))
    assert shown_path(tmp_path.parent / "x.yaml") == str(tmp_path.parent / "x.yaml")


def test_plan_still_answers_from_the_lock(lock):
    """plan judges the lock's recorded joints and rails, never the model file."""
    plan = lock.parent / "plan.yaml"
    plan.write_text("steps: []\n")
    assert _served("plan", contract=str(lock), plan=str(plan)).refusal is None
    said = runner.invoke(app, ["plan", str(lock), str(plan)])
    assert said.exit_code != 2 and NOTE in flat(said.output)


@pytest.mark.parametrize("option", [[], ["--json", "-"]])
def test_plan_note_moves_no_verdict_and_no_exit_code(lock, option):
    """The same plan with the model file beside the lock differs by the note line only."""
    plan = lock.parent / "plan.yaml"
    plan.write_text("steps: []\n")
    argv = ["plan", str(lock), str(plan), *option]
    missing = runner.invoke(app, argv)
    shutil.copy(FIXTURES / "testbot.urdf", lock.parent / "testbot.urdf")
    present = runner.invoke(app, argv)
    assert NOTE in flat(missing.output) and NOTE not in flat(present.output)
    assert missing.exit_code == present.exit_code
    lines = lambda out: [ln for ln in out.output.splitlines() if NOTE not in " ".join(ln.split())]  # noqa: E731
    assert lines(missing) == lines(present)


@pytest.mark.parametrize(
    ("source", "model"),
    [
        ("testbot.urdf", "r.urdf"),
        ("fivebar_wide.sdf", "r.sdf"),
        ("webots/two_link.wbt", "r.wbt"),
        ("standoff.urdf.xacro", "r.urdf.xacro"),
        ("mjcf_frame_c_flat.xml", "r.xml"),
        ("testbot.urdf", "my robot.urdf"),
    ],
)
def test_every_model_kind(tmp_path, monkeypatch, source, model):
    (tmp_path / model).write_bytes((FIXTURES / source).read_bytes())
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["start", model, "--no-check"]).exit_code == 0
    (tmp_path / model).unlink()
    out = runner.invoke(app, ["check", "lockwire.yaml"])
    assert out.exit_code == 2 and f"the model file {model} is missing" in flat(out.output)
    relock = runner.invoke(app, ["start", (FIXTURES / source).as_posix(), "--no-check", "--force"])
    assert relock.exit_code == 0, relock.output  # the remedy the sentence offers works
    assert runner.invoke(app, ["check", "lockwire.yaml"]).exit_code != 2


@pytest.mark.parametrize("where", ["{tmp}/gone/testbot.urdf", "~nosuchuser0/testbot.urdf"])
def test_a_path_elsewhere_is_named_by_its_file_only(lock, where):
    lock.write_text(lock.read_text().replace("testbot.urdf", where.format(tmp=lock.parent)))
    out = flat(runner.invoke(app, ["check", str(lock)]).output)
    assert SAID in out and str(lock.parent / "gone") not in out


def test_a_lock_with_no_model_file_is_not_refused():
    out = runner.invoke(app, ["check", str(Path("src/lockwire/examples/servo-bench.yaml"))])
    assert out.exit_code != 2 and "no verdict" not in out.output


def test_a_url_model_source_still_gets_a_verdict(lock):
    lock.write_text(lock.read_text().replace("testbot.urdf", "https://example.com/testbot.urdf"))
    out = runner.invoke(app, ["check", str(lock)])
    assert out.exit_code != 2 and "so there is no verdict" not in out.output, out.output


def test_the_command_the_refusal_names_updates_the_lock_when_run_on_a_renamed_model(
    tmp_path, monkeypatch
):
    import re
    import shlex

    monkeypatch.chdir(tmp_path)
    shutil.copy(FIXTURES / "testbot.urdf", tmp_path / "testbot.urdf")
    assert runner.invoke(app, ["start", "testbot.urdf", "--no-check"]).exit_code == 0
    (tmp_path / "testbot.urdf").rename(tmp_path / "arm.urdf")
    refused = runner.invoke(app, ["check", "lockwire.yaml"])
    assert refused.exit_code == 2 and flat(refused.output).endswith(SAID), refused.output
    said = re.search(r"with (\S* ?lockwire start .*)$", flat(refused.output)).group(1)
    argv = shlex.split(said.replace("<your model>", "arm.urdf"))
    ran = runner.invoke(app, argv[argv.index("start") :])
    assert ran.exit_code == 0 and "arm.urdf" in flat(ran.output), ran.output
    assert runner.invoke(app, ["check", "lockwire.yaml"]).exit_code in (
        0,
        1,
    )  # a verdict, not the refusal
    assert "no verdict" not in runner.invoke(app, ["check", "lockwire.yaml"]).output


def test_the_sentence_names_the_lock_when_it_is_not_the_default_one(tmp_path, monkeypatch):
    """CI runs from the repository root on robots/arm/lockwire.yaml: the command must update
    that lock, not write a new ./lockwire.yaml and leave the refusal standing."""
    import re
    import shlex

    monkeypatch.chdir(tmp_path)
    (tmp_path / "robots" / "arm").mkdir(parents=True)
    shutil.copy(FIXTURES / "testbot.urdf", tmp_path / "robots" / "arm" / "testbot.urdf")
    lock = "robots/arm/lockwire.yaml"
    start = ["start", "robots/arm/testbot.urdf", "--out", lock, "--no-check"]
    assert runner.invoke(app, start).exit_code == 0
    (tmp_path / "robots" / "arm" / "testbot.urdf").rename(tmp_path / "robots" / "arm" / "arm.urdf")
    refused = runner.invoke(app, ["check", lock])
    assert refused.exit_code == 2 and flat(refused.output).endswith(f"{SAID} --out {lock}")
    said = re.search(r"with (\S* ?lockwire start .*)$", flat(refused.output)).group(1)
    argv = shlex.split(said.replace("<your model>", "robots/arm/arm.urdf"))
    ran = runner.invoke(app, argv[argv.index("start") :])
    assert ran.exit_code == 0, ran.output
    assert not (tmp_path / "lockwire.yaml").exists()
    assert "arm.urdf" in (tmp_path / lock).read_text()
    assert "no verdict" not in runner.invoke(app, ["check", lock]).output


def test_a_folder_refusal_carries_the_same_out(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "r").mkdir()
    shutil.copy(FIXTURES / "testbot.urdf", tmp_path / "r" / "testbot.urdf")
    assert (
        runner.invoke(app, ["start", "r/testbot.urdf", "--out", "r/l.yaml", "--no-check"]).exit_code
        == 0
    )
    (tmp_path / "r" / "testbot.urdf").unlink()
    (tmp_path / "r" / "testbot.urdf").mkdir()
    out = flat(runner.invoke(app, ["check", "r/l.yaml"]).output)
    assert out.endswith(
        "is a folder, not a file, so there is no verdict; point the lock at the model file inside it, or re-lock from the model you have with lockwire start <your model> --force --out r/l.yaml"
    ), out


def _page_pattern() -> re.Pattern[str]:
    """RESTORABLE from the page's openError.ts. Its source is a plain JS regex literal (anchor,
    alternation, `.+`, literal text), the same syntax in Python's `re`, so the text between the
    slashes is compiled as it stands."""
    src = (Path(__file__).parents[1] / "app/src/renderer/openError.ts").read_text()
    literal = re.search(r"^const RESTORABLE = /(.+)/;$", src, re.M)
    assert literal, "RESTORABLE not found in openError.ts"
    return re.compile(literal.group(1))


def _refusal_lines(path: Path) -> list[str]:
    from lockwire.schema import load_contract

    try:
        load_contract(path)
    except ValueError as error:
        return str(error).splitlines()
    raise AssertionError(f"{path.name} was accepted")


@pytest.mark.parametrize(
    "body",
    [
        b"rail: [unclosed\n",  # broken text: "not a lockfile, or cut short"
        f"schema_version: '{SCHEMA_VERSION}'\n".encode(),  # a field is missing: "may be cut short or not a lockfile"
        b"- just\n- a list\n",  # "is not a Lockwire lockfile"
        b"\xff\xfe\x00",  # not text: also ends "is not a Lockwire lockfile"
    ],
)
def test_page_pattern_recognises_the_engines_lockfile_refusals(tmp_path, body):
    bad = tmp_path / "bad.yaml"
    bad.write_bytes(body)
    pattern = _page_pattern()
    assert any(pattern.search(line) for line in _refusal_lines(bad))


def test_page_pattern_recognises_the_engines_missing_model_sentence(lock):
    refusal = _served("check", contract=str(lock)).refusal
    assert _page_pattern().search(refusal)


@pytest.mark.parametrize("kind", ["folder", "link"])
def test_plan_still_refuses_a_model_file_that_cannot_be_read(lock, kind):
    plan = lock.parent / "plan.yaml"
    plan.write_text("steps: []\n")
    target = lock.parent / "testbot.urdf"
    target.mkdir() if kind == "folder" else target.symlink_to(lock.parent / "nowhere.urdf")
    out = runner.invoke(app, ["plan", str(lock), str(plan)])
    assert out.exit_code == 2 and "so there is no verdict" in flat(out.output)
    assert "nothing in this answer" not in out.output
