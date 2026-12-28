"""S15 fix 2: a copy's finding is built with the copy's name; nothing rewrites it afterwards.

Names here are hostile on purpose (backslash-digit, \\g<0>, brackets, quotes, a leading dash, the
phrases "sim file" and "lock says"); the words must carry each one verbatim.
"""

import json
import random
import shlex
from pathlib import Path
from xml.sax.saxutils import quoteattr

import pytest
from typer.testing import CliRunner

from lockwire import api
from lockwire.checks import _ScoreBook, check_model_copies
from lockwire.cli import app
from lockwire.schema import load_contract
from lockwire.start_operation import set_other_files, start_contract

INERTIA = 'ixx="0.02" iyy="0.02" izz="0.005" ixy="0" ixz="0" iyz="0"'


def _urdf(joints, links, last=1.5, effort=10):
    names = ["base", *links]
    mass = lambda n: last if n == names[-1] else 2.0  # noqa: E731
    body = "".join(
        f"<link name={quoteattr(n)}><inertial><mass value=\"{mass(n)}\"/><origin xyz=\"0 0 0\"/>"
        f"<inertia {INERTIA}/></inertial></link>"
        for n in names
    )
    hinges = "".join(
        f"<joint name={quoteattr(j)} type=\"revolute\"><parent link={quoteattr(names[i])}/>"
        f"<child link={quoteattr(names[i + 1])}/><axis xyz=\"0 0 1\"/>"
        f"<limit lower=\"-1\" upper=\"1\" effort=\"{effort}\" velocity=\"2\"/></joint>"
        for i, j in enumerate(joints)
    )
    return f'<robot name="arm">{body}{hinges}</robot>'


def _mjcf(joints, links, last=1.5, effort=10):
    names = ["base", *links]
    inner = ""
    for i in range(len(names) - 1, -1, -1):
        mass = last if i == len(names) - 1 else 2.0
        joint = f'<joint name={quoteattr(joints[i - 1])} type="hinge" axis="0 0 1" range="-1 1"/>' if i else ""
        inner = (
            f'<body name={quoteattr(names[i])} pos="0 0 0"><inertial pos="0 0 0" mass="{mass}" '
            f'diaginertia="0.02 0.02 0.005"/>{joint}{inner}</body>'
        )
    motors = "".join(f'<motor joint={quoteattr(j)} forcerange="-{effort} {effort}"/>' for j in joints)
    return f'<mujoco><compiler angle="radian"/><worldbody>{inner}</worldbody><actuator>{motors}</actuator></mujoco>'


def _lock(folder: Path, joints, links, listed: str, copy_text: str, lock_name="lockwire.yaml") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "arm.urdf").write_text(_urdf(joints, links))
    lock = folder / lock_name
    start_contract(folder / "arm.urdf", out=lock)
    copy = folder / listed
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text(copy_text)
    set_other_files(lock, [listed])
    return lock


# --- the five cases the checker ran ---------------------------------------------------------


def test_a_copy_named_with_backslash_one_does_not_stop_the_check(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _lock(tmp_path, ["j1", "j2"], ["l1", "l2"], "a\\1b.xml", _mjcf(["j1", "j2"], ["l1", "l2"], effort=50))
    result = CliRunner().invoke(app, ["check", "lockwire.yaml"])
    assert result.exit_code == 1 and "stopped" not in result.output
    assert "a\\1b.xml says 50 N*m" in result.output


def test_a_copy_named_with_a_group_reference_is_printed_whole(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _lock(tmp_path, ["j1", "j2"], ["l1", "l2"], "c\\g<0>d.xml", _mjcf(["j1", "j2"], ["l1", "l2"], effort=50))
    out = CliRunner().invoke(app, ["check", "lockwire.yaml"]).output
    assert "c\\g<0>d.xml says 50 N*m" in out and "csim filed" not in out


def test_joints_named_like_the_words_keep_their_own_names(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    joints = ["sim file", "sim body", "the sim joint", "lock says"]
    links = ["l a", "l b", "l c", "l d"]
    _lock(tmp_path, joints, links, "cp.xml", _mjcf(joints, links, effort=50))
    out = CliRunner().invoke(app, ["check", "lockwire.yaml"]).output
    for j in joints:
        assert f"<joint name='{j}'>: cp.xml says 50 N*m" in out, j


@pytest.mark.parametrize("lock_name", ["-lock.yaml", "dash/-lock.yaml"])
def test_the_run_line_of_a_lock_named_with_a_leading_dash_runs(tmp_path, monkeypatch, lock_name):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "dash").mkdir()
    folder = tmp_path / ("dash" if "/" in lock_name else ".")
    _lock(folder, ["j1", "j2"], ["l1", "l2"], "cp.xml", _mjcf(["j1", "j2"], ["l1", "l2"], effort=50), "-lock.yaml")
    monkeypatch.chdir(folder)  # the report is printed where `-lock.yaml` is a bare name
    first = CliRunner().invoke(app, ["check", "./-lock.yaml"])
    line = next(x for x in first.output.splitlines() if x.startswith("  run: "))[len("  run: ") :]
    args = shlex.split(line)
    again = CliRunner().invoke(app, args[args.index("check") :])
    assert "No such option" not in again.output and again.exit_code == 1


def test_a_copy_named_with_brackets_is_printed_whole_in_the_text_report(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _lock(tmp_path, ["j1", "j2"], ["l1", "l2"], "br[ack]et(s).xml", _mjcf(["j1", "j2"], ["l1", "l2"], effort=50))
    out = CliRunner().invoke(app, ["check", "lockwire.yaml"]).output
    assert "br[ack]et(s).xml says 50 N*m" in out and "source: br[ack]et(s).xml" in out


def test_a_joint_named_like_markup_prints_literally(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    joints = ["[red]j", "j2"]
    _lock(tmp_path, joints, ["l1", "l2"], "cp.xml", _mjcf(joints, ["l1", "l2"], effort=50))
    out = CliRunner().invoke(app, ["check", "lockwire.yaml"]).output
    assert "<joint name='[red]j'>: cp.xml says 50 N*m" in out


# --- the property: any name, same words ----------------------------------------------------

POOL = [
    "a", "B", "7", " ", "\\1", "\\g<0>", "$", "'", '"', "[", "]", "(", ")", "é", "日本", "-",
    "sim file", "lock says", "the sim joint", "sim body", "&", "<", ">", "x", ".",
]  # fmt: skip
SEED = 15
CASES = 300


def _name(rng, folders=False, pool=POOL):
    text = "".join(rng.choice(pool) for _ in range(rng.randint(1, 3))).strip().strip(".")
    text = " ".join(text.split()) or "n"  # one space between words: wrapped output compares the same
    if folders:
        text = rng.choice(["", "", "sub/", "sp ace/", "-d/"]) + text
    return text


def _case(rng, n, pool=POOL):
    joints, links = [], []
    while len(joints) < 2:
        j, link = _name(rng, pool=pool), "L " + _name(rng, pool=pool)
        if "$(" in j + link:  # xacro would expand it: not a name the URDF reader keeps
            continue
        if j not in joints and j != link and link not in links and j not in ("base",) and j != "n" + str(n):
            joints.append(j)
            links.append(link)
    listed = _name(rng, folders=True, pool=pool) + ".xml"
    if listed.startswith("\\"):  # a leading backslash is read as a rooted path, not a name
        listed = "x" + listed
    return joints, links, listed


def _check_words(name, f, joints, links):
    quantity = f.quantity[len(f"copies/{name}/") :].split("/")
    names = [name]
    if f.severity == "violation":
        assert name in f.observed, (name, f.observed)
        if quantity[:2] == ["model", "joints"]:
            assert f"<joint name='{quantity[2]}'>" in f.observed, f.observed
            names.append(quantity[2])
        if quantity[:2] == ["model", "links"]:
            assert f"<body name='{quantity[2]}'>" in f.observed, f.observed
            names.append(quantity[2])
    said = " ".join((f.observed, f.expected, f.action or ""))
    if "sim file" in said:
        assert any("sim file" in n for n in [*names, *joints, *links]), said


def test_any_name_makes_the_same_words_in_the_engine(tmp_path):
    rng = random.Random(SEED)
    done = 0
    for n in range(CASES):
        joints, links, listed = _case(rng, n)
        folder = tmp_path / f"c{n}"
        text = _mjcf(joints, links, last=1.8, effort=50)
        lock = _lock(folder, joints, links, listed, text)
        c = load_contract(lock)
        found = check_model_copies(c, scores=_ScoreBook(), contract_path=lock)
        assert found, listed
        for f in found:
            if f.quantity.startswith(f"copies/{listed}/"):
                _check_words(listed, f, joints, links)
        assert any(f.severity == "violation" for f in found)
        done += 1
    assert done == CASES


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def test_any_name_prints_whole_in_every_output_form(tmp_path, monkeypatch):
    import csv
    import io

    rng = random.Random(SEED + 1)
    for n in range(60):
        joints, links, listed = _case(rng, n)
        folder = tmp_path / f"f{n}"
        lock = _lock(folder, joints, links, listed, _mjcf(joints, links, last=1.8, effort=50))
        monkeypatch.chdir(folder)
        runner = CliRunner()
        text = runner.invoke(app, ["check", "lockwire.yaml"])
        assert text.exit_code == 1 and "stopped" not in text.output, (listed, text.output)
        assert f"{listed} says" in " ".join(text.output.split()), (listed, text.output)
        runner.invoke(app, ["check", "lockwire.yaml", "--json", "doc.json"])
        csv_out = runner.invoke(app, ["check", "lockwire.yaml", "--format", "csv"]).output
        annotation = runner.invoke(app, ["check", "lockwire.yaml", "--format", "github"]).output
        pieces = {
            "json": list(_strings(json.loads((folder / "doc.json").read_text()))),
            "csv": [c for row in csv.reader(io.StringIO(csv_out)) for c in row],
            "annotation": [annotation],
            "page": list(_strings(api.page(lock))),
        }
        for form, strings in pieces.items():
            assert any(f"{listed} says" in s or listed in s for s in strings), (form, listed)
            if "sim file" not in " ".join([*joints, *links, listed]):
                assert not any("sim file" in s.lower() for s in strings), (form, listed)


# --- every printed command runs ------------------------------------------------------------


def _printed_commands(output: str) -> list[str]:
    found = []
    for line in output.splitlines():
        if "already exists" in line:  # an older message, not the copies work (reported)
            continue
        for verb in ("lockwire start ", "lockwire check "):
            if verb in line:
                found.append(line[line.index(verb) :].strip())
    return found


# where the lock's folder is, and where the command is run from (the folder it was printed in)
CONTEXTS = {
    "same-folder": (".", "."),
    "sub-folder": ("sub", "sub"),
    "folder-with-space": ("with space", "with space"),
    "from-parent": ("sub", ""),
    "from-parent-space": ("with space", ""),
    "absolute": ("sub", "ABSOLUTE"),
}
STYLES = {"dash": ("-arm.urdf", "-lock.yaml", "-same.xml", "-diff.xml", "-other.xml"), "plain": ("arm.urdf", "lock.yaml", "same.xml", "diff.xml", "other.xml")}


def _listed(lock):
    return load_contract(lock).model.other_files or []


@pytest.mark.parametrize("style", sorted(STYLES))
@pytest.mark.parametrize("context", sorted(CONTEXTS))
def test_every_printed_command_runs_and_does_what_it_says(tmp_path, monkeypatch, context, style):
    lock_dir_name, cwd_name = CONTEXTS[context]
    folder = tmp_path / lock_dir_name
    folder.mkdir(exist_ok=True)
    model, lock_name, same, diff, other = STYLES[style]
    (folder / model).write_text(_urdf(["j1", "j2"], ["l1", "l2"]))
    (folder / same).write_text(_mjcf(["j1", "j2"], ["l1", "l2"]))
    (folder / diff).write_text(_mjcf(["j1", "j2"], ["l1", "l2"], effort=50))
    (folder / other).write_text(_mjcf(["k1", "k2"], ["l1", "l2"]))
    cwd = tmp_path if cwd_name in ("", "ABSOLUTE") else folder
    monkeypatch.chdir(cwd)
    if cwd_name == "ABSOLUTE":
        arg = lambda n: str(folder / n)  # noqa: E731
    elif cwd == tmp_path:
        arg = lambda n: f"{lock_dir_name}/{n}"  # noqa: E731
    else:
        arg = lambda n: f"./{n}"  # noqa: E731
    lock = folder / lock_name
    runner = CliRunner()
    seen = runner.invoke(app, ["start", arg(model), "--out", arg(lock_name), "--no-check"]).output
    seen += runner.invoke(app, ["check", arg(model), "--lock", arg(lock_name)]).output
    runner.invoke(app, ["start", arg(model), "--out", arg(lock_name), "--force", "--no-check",
                        f"--add-copy={arg(other)}", f"--add-copy={arg(diff)}"])  # fmt: skip
    seen += runner.invoke(app, ["check", arg(lock_name)]).output
    commands = _printed_commands(seen)
    assert any("--add-copy" in c for c in commands) and any("--remove-copy" in c for c in commands)
    assert any(c.startswith("lockwire check") for c in commands)
    names = (same, diff, other)
    for command in commands:
        args = shlex.split(command)[1:]
        target = next((n for n in names if any(a.endswith(n) for a in args)), None)
        if "--remove-copy" in command:
            set_other_files(lock, [target])  # listed, so there is something to take off
        elif "--add-copy" in command:
            set_other_files(lock, [])  # not listed
        result = runner.invoke(app, args)
        assert result.exit_code != 2 and "No such" not in result.output, (command, result.output)
        if "--remove-copy" in command:
            assert result.exit_code == 0, (command, result.output)
            assert not any(e.endswith(target) for e in _listed(lock)), (command, _listed(lock))
        if "--add-copy" in command:
            assert any(e.endswith(target) for e in _listed(lock)), (command, _listed(lock))


# --- text from a file is printed as it is: never parsed, never escaped ----------------------

MARKUP_POOL = [
    "a", "b", "[b]", "[red]", "[/]", "[/red]", "\\[", "\\", "\\\\", "x", "1", ".", "'", "(", ")", "é", "-",
]  # fmt: skip


def _flat(text):
    return " ".join(text.split())


def test_a_joint_named_with_a_trailing_backslash_prints_as_it_is(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "arm.urdf").write_text(_urdf(["a\\", "[b]", "c\\\\"], ["l1", "l2", "l3"]))
    start_contract(tmp_path / "arm.urdf", out=tmp_path / "lock.yaml")
    (tmp_path / "o.urdf").write_text(_urdf(["x"], ["l1", "l2"]))
    set_other_files(tmp_path / "lock.yaml", ["o.urdf"])
    out = CliRunner().invoke(app, ["check", "lock.yaml"]).output
    assert "copies/o.urdf/model/joints/a\\: observed o.urdf has no joint a\\, expected" in out
    assert "joints/c\\\\: observed o.urdf has no joint c\\\\" in out
    assert "no joint [b]," in out


def test_any_markup_looking_name_prints_exactly_as_the_json_has_it(tmp_path, monkeypatch):
    rng = random.Random(SEED + 2)
    checked = 0
    for n in range(210):
        joints, links, listed = _case(rng, n, MARKUP_POOL)
        folder = tmp_path / f"m{n}"
        _lock(folder, joints, links, listed, _mjcf(joints, links, last=1.8, effort=50))
        monkeypatch.chdir(folder)
        runner = CliRunner()
        said = _flat(runner.invoke(app, ["check", "lockwire.yaml"]).output)
        runner.invoke(app, ["check", "lockwire.yaml", "--json", "doc.json"])
        findings = json.loads((folder / "doc.json").read_text())["findings"]
        assert findings, listed
        for f in findings:
            for key in ("quantity", "observed", "expected"):
                assert _flat(f[key]) in said, (key, f[key], said)
            if f["severity"] == "violation":
                assert _flat(f"{f['quantity']}: observed {f['observed']}, expected {f['expected']}") in said
            checked += 1
    assert checked >= 200


# --- the Check page: a copy's file name is whole in its card's title, body and fix ----------


def _cards(lock):
    found = []

    def walk(o):
        if isinstance(o, dict):
            if "fix" in o and "title" in o and "body" in o:
                found.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(api.page(lock))
    return found


def _shown(name):  # the page shows a listed name over 40 characters as its base name
    return name if len(name) <= 40 else name.rsplit("/", 1)[-1]


def test_a_joint_named_x_does_not_reach_into_a_copys_path_on_the_page(tmp_path):
    listed = "/".join(["x"] * 20) + "/x.xml"
    lock = _lock(tmp_path, ["x", "j2"], ["l1", "l2"], listed, _mjcf(["x", "j2"], ["l1", "l2"], effort=50))
    cards = _cards(lock)
    assert cards and all(c["fix"].startswith("The lock and x.xml disagree") for c in cards), cards


def test_a_joint_named_like_the_file_does_not_rewrite_the_file_name_on_the_page(tmp_path):
    listed = "long_directory_name_here/aaaaaaaa/aaaaaaaaaaa.xml"
    joints = ["aaaaaaaaaaa.xml", "j2"]
    lock = _lock(tmp_path, joints, ["l1", "l2"], listed, _mjcf(joints, ["l1", "l2"], effort=50))
    fixes = [c["fix"] for c in _cards(lock)]
    assert fixes and all(f == "The lock and aaaaaaaaaaa.xml disagree by more than 1 %; fix whichever is stale" for f in fixes)


FILE_POOL = ["x", "x/", "free_air", "Joint", "mass", "aaaa", ".", "-", "a b", "sim", "[b]", "é"]


def test_any_file_name_is_whole_on_the_card_even_when_a_joint_is_part_of_it(tmp_path):
    rng = random.Random(SEED + 3)
    seen = 0
    for n in range(210):
        stem = "".join(rng.choice(FILE_POOL) for _ in range(rng.randint(1, 4))).strip("/ .") or "x"
        stem = " ".join(stem.split())
        folder_part = rng.choice(["", "x/x/x/", "x/" * 22, "long_directory_name_here/aaaaaaaa/"])
        listed = f"{folder_part}{stem}.xml"
        pieces = [stem, f"{stem}.xml", "x", "x.xml", stem.rsplit("/", 1)[-1], "Joint"]
        j1 = rng.choice([p for p in pieces if p and "$(" not in p])
        j2 = f"j{n}"
        if j1 == j2 or j1.startswith("/") or j1.endswith("/"):
            continue
        links = ["l1", "l2"]
        lock = _lock(tmp_path / f"p{n}", [j1, j2], links, listed, _mjcf([j1, j2], links, effort=50))
        cards = _cards(lock)
        assert cards, (listed, j1)
        shown = _shown(listed)
        for c in cards:
            for part in ("title", "body", "fix"):
                assert shown in c[part], (part, shown, c)
            seen += 1
    assert seen >= 200
