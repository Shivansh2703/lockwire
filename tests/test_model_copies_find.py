"""`start`, a first `check` and an update look near the model for the robot's other files.

Fixtures are written here from made-up names: a chain of links `base`, `l_<joint>`, one hinge per
joint, in URDF and in MuJoCo. Layout: `repo/.git/`, `repo/urdf/robot.urdf`, `repo/mjcf/`.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lockwire import copy_finder
from lockwire.cli import app
from lockwire.schema import load_contract

J = ["j1", "j2"]
INERTIA = 'ixx="0.02" iyy="0.02" izz="0.005" ixy="0" ixz="0" iyz="0"'


def _urdf(joints, last=1.5):
    names = ["base", *(f"l_{j}" for j in joints)]
    mass = lambda n: last if n == names[-1] else 2.0  # noqa: E731
    links = "".join(
        f'<link name="{n}"><inertial><mass value="{mass(n)}"/><origin xyz="0 0 0"/><inertia {INERTIA}/></inertial></link>'
        for n in names
    )
    hinges = "".join(
        f'<joint name="{j}" type="revolute"><parent link="{names[i]}"/><child link="{names[i + 1]}"/>'
        f'<axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="10" velocity="2"/></joint>'
        for i, j in enumerate(joints)
    )
    return f'<robot name="arm">{links}{hinges}</robot>'


def _mjcf(joints, last=1.5):
    names = ["base", *(f"l_{j}" for j in joints)]
    inner = ""
    for i in range(len(names) - 1, -1, -1):
        mass = last if i == len(names) - 1 else 2.0
        joint = f'<joint name="{joints[i - 1]}" type="hinge" axis="0 0 1" range="-1 1"/>' if i else ""
        pos = 'pos="0 0 0"'
        inner = (
            f'<body name="{names[i]}" {pos}><inertial pos="0 0 0" mass="{mass}" diaginertia="0.02 0.02 0.005"/>'
            f"{joint}{inner}</body>"
        )
    motors = "".join(f'<motor joint="{j}" forcerange="-10 10"/>' for j in joints)
    return f'<mujoco><compiler angle="radian"/><worldbody>{inner}</worldbody><actuator>{motors}</actuator></mujoco>'


def _put(rel, text):
    path = Path(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _run(*args):
    result = CliRunner().invoke(app, list(args))
    return result.exit_code, result.output


MODEL, LOCK = "repo/urdf/robot.urdf", "repo/lockwire.yaml"


def _start(*extra):
    return _run("start", MODEL, "--out", LOCK, *extra)


def _listed():
    return load_contract(Path(LOCK)).model.other_files


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    _put(MODEL, _urdf(J))
    return tmp_path


def test_start_lists_a_copy_that_agrees_and_says_so_in_one_line(world):
    _put("repo/mjcf/robot.xml", _mjcf(J))
    code, out = _start()
    assert code == 0 and _listed() == ["mjcf/robot.xml"]
    lines = [x for x in out.splitlines() if "Listed a copy of this robot" in x]
    assert len(lines) == 1 and "repo/mjcf/robot.xml" in lines[0] and "--remove-copy" in lines[0]


def test_start_shows_a_differing_copy_under_the_verdict_and_does_not_list_it(world):
    _put("repo/mjcf/robot.xml", _mjcf(J, last=1.8))
    code, out = _start()
    assert code == 0 and not _listed()
    assert "Listed a copy" not in out
    shown = out[out.index("repo/mjcf/robot.xml differs from the lock") :]
    assert "robot.xml says 1.8 kg" in shown and "the lock says 1.5 kg" in shown and "sim file" not in shown and "--add-copy=repo/mjcf/robot.xml" in shown
    assert out.index("repo/mjcf/robot.xml differs") > out.index("GO: records agree")


def test_a_file_of_another_robot_or_with_more_or_fewer_joints_is_not_mentioned(world):
    _put("repo/mjcf/other.xml", _mjcf(["a1", "a2"]))
    _put("repo/mjcf/more.xml", _mjcf([*J, "j3"]))
    _put("repo/mjcf/fewer.xml", _mjcf(["j1"]))
    _put("repo/mjcf/robot.xml", _mjcf(J))  # the same robot, so the others were looked at too
    code, out = _start()
    assert code == 0 and _listed() == ["mjcf/robot.xml"]
    assert not any(n in out for n in ("other.xml", "more.xml", "fewer.xml"))


def test_four_differing_files_name_three_and_count_the_rest(world):
    for i in range(4):
        _put(f"repo/mjcf/m{i}.xml", _mjcf(J, last=1.6 + i / 10))
    code, out = _start()
    assert code == 0
    assert out.count("differs from the lock") == 3 and "1 more file looks like this robot" in out


@pytest.mark.parametrize("flags", [[], ["--strict"]])
def test_a_found_differing_file_never_moves_the_exit_code(world, flags):
    _, plain = _run("check", MODEL, *flags)
    code_before, _ = _run("check", MODEL, *flags)
    _put("repo/mjcf/robot.xml", _mjcf(J, last=1.8))
    code, out = _run("check", MODEL, *flags)
    assert "repo/mjcf/robot.xml differs from the lock" in out
    assert code == code_before
    assert not Path(LOCK).exists()


def test_a_first_check_with_no_lock_reports_a_copy_and_writes_nothing(world):
    _put("repo/mjcf/robot.xml", _mjcf(J))
    before = sorted(p.as_posix() for p in world.rglob("*"))
    code, out = _run("check", MODEL)
    assert code == 0 and out.count("Found a copy of this robot that agrees: repo/mjcf/robot.xml") == 1
    assert sorted(p.as_posix() for p in world.rglob("*")) == before


def test_a_first_check_with_no_lock_names_a_differing_copy_from_where_the_user_is(world):
    _put("repo/mjcf/robot.xml", _mjcf(J, last=1.8))
    code, out = _run("check", MODEL)
    assert code == 0 and ": repo/mjcf/robot.xml says 1.8 kg" in out and "../" not in out


def test_every_printed_copy_option_comes_from_the_one_writer():
    """A hand-written `--add-copy <name>` breaks on a name that starts with a dash (S15 round 9)."""
    src = Path(copy_finder.__file__).parent
    calls = re.compile(r"""(?:option_value|_option)\(\s*["']--(?:add|remove)-copy["']""")
    loose = re.compile(r"""["'][^"'\n]*--(?:add|remove)-copy[= ]\{""")
    text = {p.name: p.read_text() for p in src.rglob("*.py")}
    assert {n for n, t in text.items() if calls.search(t)} == {"checks.py", "copy_finder.py"}
    assert not [n for n, t in text.items() if loose.search(t)]
    assert "option_value(option, path)" in text["copy_finder.py"]


def test_a_first_check_that_keeps_a_lock_lists_the_agreeing_copy(world):
    _put("repo/mjcf/robot.xml", _mjcf(J))
    code, out = _run("check", MODEL, "--lock", LOCK)
    assert code == 0 and _listed() == ["mjcf/robot.xml"]


def test_update_of_an_old_lock_finds_a_copy_and_keeps_what_was_declared(world):
    assert _start("--mass", "3.5 kg")[0] == 0 and not _listed()  # a lock made before copies existed
    _put("repo/mjcf/robot.xml", _mjcf(J))
    code, out = _start("--force")
    assert code == 0 and _listed() == ["mjcf/robot.xml"]
    assert "bud.mass" in Path(LOCK).read_text()


def test_an_update_keeps_a_copy_already_listed(world):
    _put("repo/mjcf/robot.xml", _mjcf(J))
    _start()
    (world / "repo/mjcf/robot.xml").rename(world / "repo/mjcf/renamed.xml")
    _put("repo/urdf/robot.urdf", _urdf(J))
    code, _ = _start("--force")
    assert code == 0 and "mjcf/robot.xml" in _listed()


def test_a_named_copy_is_listed_even_where_nothing_looks_and_even_when_it_differs(world):
    _put("outside/heavy.xml", _mjcf(J, last=1.8))
    assert _start()[0] == 0 and not _listed()
    code, out = _start("--force", "--add-copy", "outside/heavy.xml")
    assert code == 0 and _listed() == ["../outside/heavy.xml"]
    code, out = _run("check", LOCK)
    assert code == 1 and "NO-GO" in out and "copies/../outside/heavy.xml/" in out


def test_naming_a_copy_removes_it_and_that_update_does_not_list_it_again(world):
    _put("repo/mjcf/robot.xml", _mjcf(J))
    _start()
    code, out = _start("--force", "--remove-copy", "repo/mjcf/robot.xml")
    assert code == 0 and not _listed() and "Removed the copy repo/mjcf/robot.xml" in out
    code, out = _start("--force")  # a later plain update finds it again
    assert _listed() == ["mjcf/robot.xml"]


def test_removing_a_copy_that_is_not_listed_stops_before_anything_is_written(world):
    _start()
    before = Path(LOCK).read_bytes()
    code, out = _start("--force", "--remove-copy", "repo/mjcf/nope.xml")
    assert code == 1 and "is not listed in" in out and Path(LOCK).read_bytes() == before


def test_the_cap_limits_how_many_files_are_opened_and_says_so(world, monkeypatch):
    for i in range(5000):
        _put(f"repo/gen/f{i}.urdf", '<robot name="r"/>')
    opened = []
    real = copy_finder._look
    monkeypatch.setattr(copy_finder, "_look", lambda p: (opened.append(p), real(p))[1])
    code, out = _start()
    assert code == 0 and 0 < len(opened) <= copy_finder.MAX_LOOKED_AT <= 2000
    assert out.count(f"Looked at {copy_finder.MAX_LOOKED_AT} model files and stopped") == 1


def test_hidden_dependency_and_symlinked_folders_are_not_entered(world, monkeypatch):
    for d in (".hidden", "node_modules", "build", "venv", "site-packages"):
        _put(f"repo/{d}/c.xml", _mjcf(J))
    _put("elsewhere/d.xml", _mjcf(J))
    _put("repo/mjcf/robot.xml", _mjcf(J))  # the one place that is looked in
    (world / "repo" / "link").symlink_to(world / "elsewhere", target_is_directory=True)
    opened = []
    real = copy_finder._look
    monkeypatch.setattr(copy_finder, "_look", lambda p: (opened.append(p), real(p))[1])
    code, out = _start()
    assert code == 0 and _listed() == ["mjcf/robot.xml"] and len(opened) == 1


def test_a_plain_check_of_an_existing_lock_never_looks(world, monkeypatch):
    _put("repo/mjcf/robot.xml", _mjcf(J))
    _start()
    _put("repo/mjcf/second.xml", _mjcf(J))  # would be found by a look
    seen = []

    def spy(name):
        real = getattr(copy_finder, name)
        return lambda *a, **k: (seen.append(name), real(*a, **k))[1]

    for name in ("_look", "candidates", "find_copies"):
        monkeypatch.setattr(copy_finder, name, spy(name))
    code, out = _run("check", LOCK)
    assert code == 0 and seen == [] and "second.xml" not in out
    _start("--force")  # an update does look
    assert "find_copies" in seen and "mjcf/second.xml" in _listed()


def _cli(*args, timeout=20):
    """The command in its own process under a hard time limit: a hang fails the test."""
    try:
        done = subprocess.run(
            [sys.executable, "-m", "lockwire", *args], capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"lockwire {args[0]} did not finish in {timeout} s")
    return done.returncode, done.stdout + done.stderr


needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")


@needs_fifo
def test_a_named_pipe_called_xml_is_skipped_and_start_finishes(world):
    _put("repo/mjcf/robot.xml", _mjcf(J))
    os.mkfifo(world / "repo/mjcf/fifo.xml")
    code, out = _cli("start", MODEL, "--out", LOCK)
    assert code == 0 and _listed() == ["mjcf/robot.xml"] and "fifo.xml" not in out
    code, out = _cli("check", MODEL)  # a first check looks the same way
    assert code == 0 and "fifo.xml" not in out


def test_a_folder_called_copy_xml_is_skipped(world):
    _put("repo/mjcf/robot.xml", _mjcf(J))
    (world / "repo/mjcf/copy.xml").mkdir()
    code, out = _start()
    assert code == 0 and _listed() == ["mjcf/robot.xml"] and "copy.xml" not in out


@needs_fifo
def test_add_copy_on_a_named_pipe_or_a_folder_stops_in_one_plain_line_and_writes_nothing(world):
    assert _start()[0] == 0
    before = Path(LOCK).read_bytes()
    os.mkfifo(world / "pipe.xml")
    (world / "folder.xml").mkdir()
    for name, what in (("pipe.xml", "not a regular file"), ("folder.xml", "a folder")):
        code, out = _cli("start", MODEL, "--out", LOCK, "--force", "--add-copy", name)
        assert code == 2 and f"{name} is {what}" in out and "pass a URDF, MuJoCo or SDF file" in out
        assert Path(LOCK).read_bytes() == before


def test_agreeing_copies_print_three_lines_and_a_count_but_all_are_listed(world):
    for i in range(5):
        _put(f"repo/mjcf/c{i}.xml", _mjcf(J))
    code, out = _start()
    assert code == 0 and len(_listed()) == 5
    assert out.count("Listed a copy of this robot") == 3 and "2 more copies agree and were listed" in out
    code, out = _run("check", MODEL)  # no lock beside the model: the first check reports
    assert out.count("Found a copy of this robot that agrees") == 3 and "2 more copies agree" in out


def test_a_path_with_a_space_is_quoted_in_the_commands_the_output_prints(world):
    _put("repo/sp ace/my copy.xml", _mjcf(J))
    _put("repo/sp ace/my heavy.xml", _mjcf(J, last=1.8))
    code, out = _start()
    assert "'--remove-copy=repo/sp ace/my copy.xml'" in out
    assert "'--add-copy=repo/sp ace/my heavy.xml'" in out


def _copies(n):
    for i in range(n):
        _put(f"repo/mjcf/c{i}.xml", _mjcf(J))
    assert _start()[0] == 0 and len(_listed()) == n


THREE_AGREE = (
    "scored 66: 65 add up, 0 do not, 1 model check (links and joints unchanged since the lock) · 0 not scored\n\n"
    "GO: records agree (66 scored), no findings\n"
    + "".join(f"mjcf/c{i}.xml agrees with the lock (21 values compared)\n" for i in range(3))
    + "Passed: 65 checks\n"
)


def test_three_agreeing_copies_print_exactly_one_line_each(world):
    _copies(3)
    assert _run("check", LOCK) == (0, THREE_AGREE)


def test_five_agreeing_copies_name_three_and_fold_the_rest_with_their_value_count(world):
    _copies(5)
    code, out = _run("check", LOCK)
    assert code == 0 and out.count("agrees with the lock (21 values compared)") == 3
    assert out.count("2 more copies agree with the lock (42 values compared)") == 1
    assert "c3.xml" not in out and "c4.xml" not in out
    _, out = _start("--force")  # the same fold in `start`'s own check
    assert out.count("2 more copies agree with the lock (42 values compared)") == 1


def test_a_copy_that_differs_or_is_missing_always_prints_in_full_beside_a_fold(world):
    _put("outside/heavy.xml", _mjcf(J, last=1.8))
    _copies(5)
    assert _start("--force", "--add-copy", "outside/heavy.xml")[0] == 0
    (world / "repo/mjcf/c0.xml").unlink()
    code, out = _run("check", LOCK)
    assert code == 1 and "copies/../outside/heavy.xml/" in out and "c0.xml was not found" in out
    assert sum(x.startswith("mjcf/c") and "agrees with the lock (21" in x for x in out.splitlines()) == 3
    assert out.count("1 more copy agrees with the lock (21 values compared)") == 1


def test_the_json_document_and_the_csv_rows_are_not_folded(world):
    _put("outside/heavy.xml", _mjcf(J, last=1.8))
    _copies(5)
    assert _start("--force", "--add-copy", "outside/heavy.xml")[0] == 0
    doc = world / "doc.json"
    _run("check", LOCK, "--json", str(doc))
    import json

    notes = json.loads(doc.read_text())["notes"]
    assert sum("agrees with the lock (21 values compared)" in n for n in notes) == 5
    _, rows = _run("check", LOCK, "--format", "csv")
    assert "copies/../outside/heavy.xml/model/links/l_j2/mass" in rows


@needs_fifo
def test_the_finder_never_opens_a_named_pipe_at_the_file_walk(world):
    (world / "repo/mjcf").mkdir()
    os.mkfifo(world / "repo/mjcf/pipe.xml")
    found = copy_finder.candidates(world / MODEL, world / "repo", set())
    assert [p for p in found if p.name == "pipe.xml"] == []


def _returns_within(fn, seconds=5):
    import threading

    out = []
    t = threading.Thread(target=lambda: out.append(fn()), daemon=True)
    t.start()
    t.join(seconds)
    return (not t.is_alive()), out


@needs_fifo
def test_the_look_itself_refuses_a_named_pipe(world):
    pipe = world / "pipe.xml"
    os.mkfifo(pipe)
    done, out = _returns_within(lambda: copy_finder._look(pipe))
    if not done:  # free the blocked reader so the test process ends clean
        os.close(os.open(pipe, os.O_RDWR))
    assert done and out == [None]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_a_file_with_an_entity_declaration_is_never_parsed_or_listed(world, monkeypatch, encoding):
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE robot [<!ENTITY a "aaaa">]><robot name="&a;"><link name="base"/></robot>'
    )
    path = world / "repo/mjcf/bomb.xml"
    path.parent.mkdir(parents=True)
    path.write_bytes(bomb.encode(encoding))
    _put("repo/mjcf/robot.xml", _mjcf(J))
    import xml.etree.ElementTree as ET

    real, reached = ET.fromstring, []

    def guarded(raw, *a, **k):
        if b"ENTITY" in raw or "ENTITY".encode("utf-16-le") in raw:
            reached.append(raw)  # recorded, not asserted: _look swallows an exception from the parser
        return real(raw, *a, **k)

    monkeypatch.setattr(copy_finder.ET, "fromstring", guarded)
    assert copy_finder._look(path) is None
    code, out = _start()
    assert reached == [], "a file with an entity declaration reached the parser"
    assert code == 0 and _listed() == ["mjcf/robot.xml"] and "bomb.xml" not in out


def test_a_path_starting_with_a_dash_is_printed_so_it_cannot_read_as_an_option(world):
    _put("repo/mjcf/-dash.xml", _mjcf(J))
    _put("repo/mjcf/-heavy.xml", _mjcf(J, last=1.8))
    code, out = _start()
    assert "--remove-copy=repo/mjcf/-dash.xml" in out  # inside a folder it is not at the start
    monkey_free = world / "-top.xml"
    monkey_free.write_text(_mjcf(J))
    code, out = _run("start", MODEL, "--out", LOCK, "--force", "--add-copy", "./-top.xml")
    assert "--remove-copy=-top.xml" in out  # joined with =, so a leading dash is its value


def test_the_two_copy_options_have_short_plain_help():
    flat = " ".join(_run("start", "--help")[1].split())
    assert "Hold another model file of this robot (URDF, MuJoCo, SDF) to the lock. Repeat for more. Needs --force on an existing lock." in flat
    assert "Take a copy off the lock's list. Repeat for more. Needs --force on an existing lock." in flat
    assert "as listed" not in flat


def test_a_named_copy_with_other_joint_names_says_how_to_take_it_off(world):
    _put("outside/other.xml", _mjcf(["a1", "a2"]))
    assert _start("--force", "--add-copy", "outside/other.xml")[0] == 0
    code, out = _run("check", LOCK)
    assert code == 1 and "other.xml has no joint j1" in out
    assert "if it is another robot, take it off the list: lockwire start" in out and "--remove-copy" in out
