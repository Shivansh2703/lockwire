"""`lockwire agent-setup`: put the three agent rules, a pre-commit hook and a CI workflow in a repo."""

import json
import os
import re
import shutil
import sys
from pathlib import Path

import lockwire
from lockwire.gitref import git_path
from lockwire.cli_line import cli_line

START, END = "<!-- lockwire:start -->", "<!-- lockwire:end -->"
RULES = """{START}
## Lockwire (physical-assumption checks)
{note}
- Run `{lw} check` before editing a model file (URDF, SDF, lockwire.yaml).
- Run `{lw} plan lockwire.yaml plan.yaml` before any motion.
- Never change a declared value without a human witness: `--witness <name>`.

Get started: `{lw} check <your robot.urdf>`, then `{lw} start <your robot.urdf>` to lock it.
{END}
"""


def rules() -> str:
    """The rules with the program token that reached lockwire when they were written."""
    lw = cli_line("lockwire")
    note = f"\nCommands say `{lw}`, what ran setup; type `lockwire` if installed.\n"
    note = "" if lw == "lockwire" else note
    return RULES.format(START=START, END=END, lw=lw, note=note)


PRE_COMMIT = r"""  - repo: https://github.com/Shivansh2703/lockwire
    rev: v{version}
    hooks:
      - id: lockwire-check
        files: (?i)(\.(urdf|xacro|sdf)|(^|/)lockwire\.ya?ml)$
"""
WORKFLOW = """name: lockwire
on: [push, pull_request]
jobs:
  lockwire:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: Shivansh2703/lockwire@v0
        with:
          contract: lockwire.yaml
"""
# $0 is the interpreter. Same gate as plugin/hooks/hook-check.sh: model files only, any case.
_GATE = (
    'p=$(cat); case $(printf %s "$p" | tr "[:upper:]" "[:lower:]") in'
    ' *.urdf\\"* | *.sdf\\"* | *.xacro\\"* | *lockwire.yaml\\"*) ;; *) exit 0 ;; esac;'
)
# run CMD: use CMD only if `CMD --version` exits 0 (a stale launcher with no module behind it is
# skipped); its hook-check decides, and a crash blocks the edit. Nothing runs: block with one line.
_RUN = (
    ' run() { "$@" --version >/dev/null 2>&1 </dev/null || return 0;'
    ' printf %s "$p" | "$@" hook-check && exit 0;'
    ' [ $? = 2 ] || echo "lockwire hook-check crashed (see above); re-run lockwire agent-setup'
    ' --claude" >&2; exit 2; };'
)
_LAST = (
    " run lockwire; run uvx --from lockwire lockwire;"
    ' echo "lockwire could not be run, so this robot-model edit is blocked: install or repair it'
    " (uv tool install lockwire, then lockwire agent-setup --claude) and retry, or remove the"
    ' PreToolUse entry with lockwire hook-check from .claude/settings.local.json"'
    " >&2; exit 2"
)
# $0 is the Python that ran agent-setup: its own lockwire first, as long as it still runs.
GUARD = _GATE + _RUN + ' [ -x "$0" ] && run "$0" -m lockwire;' + _LAST
# An interpreter inside uv's cache (uvx) is gone after a cache clean or on a teammate's machine,
# so name the command instead: a `lockwire` on PATH that runs, else `uvx lockwire`.
GUARD_PORTABLE = _GATE + _RUN + _LAST


def _repo_root_for(root: Path) -> tuple[Path, str] | None:
    """(top folder, ``root``'s path inside it) for a subfolder of a checkout or linked worktree.

    A linked worktree's own top folder is its root for pre-commit and GitHub. None keeps today's
    behaviour: files in ``root`` itself (not a repository, git missing, or ``root`` is the top).
    """
    top = git_path(root, "--show-toplevel")
    if top is None or root.resolve() == top:
        return None
    return top, root.resolve().relative_to(top).as_posix()


def _can_append(old: str) -> bool:
    """True when a hook entry written at two-space indent can go after the last line of ``old``."""
    if not re.search(r"(?m)^repos:\s*(#.*)?$", old):
        return False
    after = old[re.search(r"(?m)^repos:", old).end() :]
    if re.search(r"(?m)^[A-Za-z_][\w-]*\s*:", after):  # a later top-level key
        return False
    return all(m == "  " for m in re.findall(r"(?m)^(\s*)- repo:", old))


def agent_setup(root: Path, *, ci_only: bool = False) -> list[str]:
    """Write what is missing under ``root``; return one line per file. Re-running changes nothing.

    In a subfolder of a git repository the pre-commit config and the workflow go to the repository
    root (pre-commit and GitHub read only there) and name the subfolder's lockfile.
    """
    lines = []
    sub = _repo_root_for(root)

    def put(
        name: str, text: str, *, append: bool = False, head: str = "", base: Path = root
    ) -> None:
        # ponytail: fixed names under base, so no `confine` (it refuses .yaml targets by design).
        path = base / name
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old is not None and (not append or text.split("\n")[0] in old):
            lines.append(f"kept {name}")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            head + text if old is None else old.rstrip("\n") + "\n\n" + text, encoding="utf-8"
        )
        lines.append(f"wrote {name}")

    for name in () if ci_only else ("CLAUDE.md", "AGENTS.md"):
        put(name, rules(), append=True)
    if sub:
        top, rel = sub
        contract = f"{rel}/lockwire.yaml"
        if not ci_only:
            _sub_pre_commit(top, rel, contract, lines)
        slug = re.sub(r"[^a-z0-9]+", "-", rel.lower()).strip("-")
        name = f".github/workflows/lockwire-{slug}.yml"
        lines.append(
            f"{top / name}: this folder is inside a git repository; GitHub runs workflows only "
            "from the repository root"
        )
        text = WORKFLOW.replace("name: lockwire\n", f"name: lockwire {rel}\n").replace(
            "lockwire.yaml", _q(contract)
        )
        mine = f"contract: {_q(contract)}"
        found = (top / name).is_file() and re.search(
            r"(?m)^\s*contract:.*$", (top / name).read_text(encoding="utf-8")
        )
        if found and found[0].strip() != mine:  # another robot's file, or its line is gone
            lines.append(
                f"{name} already checks another robot ({found[0].strip()[10:].strip()}); "
                f"{contract} is not checked by CI: save these lines as another workflow file"
            )
            lines.extend(text.rstrip("\n").split("\n"))
        elif (top / name).is_file() and not found:
            lines.append(
                f"{name} already checks another robot (no contract line); {contract} is not "
                "checked by CI: save these lines as another workflow file"
            )
            lines.extend(text.rstrip("\n").split("\n"))
        else:
            put(name, text, base=top)
        return lines
    # ponytail: appends after the last line, so a config whose `repos:` is not last needs a hand merge.
    if not ci_only:
        # the hook pins the lockwire that wrote it: an older one refuses the lockfiles this one writes
        entry = PRE_COMMIT.format(version=lockwire.__version__)
        put(".pre-commit-config.yaml", entry, append=True, head="repos:\n")
        if lines[-1] == "kept .pre-commit-config.yaml":
            old = stale_pin((root / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
            if old:  # told, not rewritten: the file is the user's
                lines[-1] = (
                    f"kept .pre-commit-config.yaml, but its Lockwire pin rev: {old} is older than this "
                    f"Lockwire and may not read its lockfiles; change that line to rev: v{lockwire.__version__}"
                )
    put(".github/workflows/lockwire.yml", WORKFLOW)
    return lines


def _q(s: str) -> str:
    """``s`` as a YAML scalar: bare when it is plain path characters, else double-quoted."""
    return s if re.fullmatch(r"[\w./-]+", s) else json.dumps(s)


def _sub_pre_commit(top: Path, rel: str, contract: str, lines: list[str]) -> None:
    """One hook entry per robot in the repository root's config, found again by its ``args`` line."""
    path = top / ".pre-commit-config.yaml"
    lines.append(
        f"{path}: this folder is inside a git repository; pre-commit reads its config only at "
        "the repository root"
    )
    args = f"args: [{_q(contract)}]"
    files = f"files: (?i)^{re.escape(rel)}/(.*\\.(urdf|xacro|sdf)|(.*/)?lockwire\\.ya?ml)$"
    if not rel.replace("/", "").replace("-", "").replace("_", "").isalnum():  # not plain: quote
        files = "files: " + json.dumps(files[7:])
    entry = PRE_COMMIT.split("        files:")[0].format(version=lockwire.__version__)
    entry += f"        {files}\n        {args}\n"
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if old is not None and args in old:
        lines.append("kept .pre-commit-config.yaml")
    elif old is not None and not _can_append(old):
        lines.append(
            f"{path.name} already has content this tool cannot add to; {contract} is not checked "
            "by the commit hook: add these lines by hand under repos:"
        )
        lines.extend(entry.rstrip("\n").split("\n"))
    else:
        path.write_text(
            "repos:\n" + entry if old is None else old.rstrip("\n") + "\n" + entry,
            encoding="utf-8",
        )
        lines.append("wrote .pre-commit-config.yaml")


def stale_pin(config: str) -> str | None:
    """The rev of the Lockwire pre-commit entry when it is older than this Lockwire, else None."""
    found = re.search(r"Shivansh2703/lockwire\s*\n\s*rev:\s*['\"]?([^\s'\"]+)", config)
    if found is None:
        return None
    number = lambda v: tuple(int(x) for x in re.findall(r"\d+", v)[:3])  # noqa: E731
    return found[1] if number(found[1]) < number(lockwire.__version__) else None


def hook_is_portable() -> bool:
    """True when this Python lives in uv's cache (uvx): the hook then names no machine path."""
    return any(
        p.startswith(("archive-v", "environments-v", "builds-v"))
        for p in Path(sys.executable).parts
    )


def _is_ours(hook: dict) -> bool:
    return "lockwire hook-check" in str(hook.get("command", ""))


def _move_out_of_shared(root: Path) -> str | None:
    """Drop the hook an older run wrote into the committed ``.claude/settings.json``.

    Rewrites the file only when re-saving it leaves every other byte as it was (it was saved
    in the same JSON layout); otherwise names the entry to delete by hand.
    """
    path = root / ".claude" / "settings.json"
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    try:
        settings = json.loads(text)
        groups = settings["hooks"]["PreToolUse"]
    except (ValueError, KeyError, TypeError):
        return None
    if not any(_is_ours(h) for g in groups for h in g.get("hooks", [])):
        return None
    if json.dumps(settings, indent=2) + "\n" != text:
        return (
            "your .claude/settings.json still has an older Lockwire edit hook: delete its "
            "PreToolUse entry whose command contains `lockwire hook-check`"
        )
    for group in groups:
        group["hooks"] = [h for h in group.get("hooks", []) if not _is_ours(h)]
    groups[:] = [g for g in groups if g.get("hooks")]
    if not groups:
        del settings["hooks"]["PreToolUse"]
    if not settings["hooks"]:
        del settings["hooks"]
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return (
        "moved the Lockwire edit hook out of .claude/settings.json into .claude/settings.local.json"
    )


def _on_windows() -> bool:
    return os.name == "nt"


def local_settings_root(root: Path) -> tuple[Path, str]:
    """Where Claude Code reads ``.claude/settings.local.json`` for ``root``, and one line saying why.

    In a linked git worktree that is the main checkout (git's common dir is ``<main>/.git``); in a
    subfolder of a normal checkout it is the repository root; anywhere else, or if git is missing
    or the layout is unclear, it is ``root`` itself.
    """
    top, common = git_path(root, "--show-toplevel"), git_path(root, "--git-common-dir")
    if top is None or common is None:  # not a repo (or git missing): today's behaviour
        return root, "" if shutil.which(
            "git"
        ) else "git is not available, so this folder is used as is"
    if common == top / ".git":
        if root.resolve() == top:
            return root, ""
        if _on_windows():
            return (
                root,
                "this folder is inside a git repository, but on Windows Claude Code reads local settings here",
            )
        if top == Path.home().resolve():
            return (
                root,
                "the repository root is your home folder, so Claude Code reads local settings here",
            )
        return (
            top,
            "this folder is inside a git repository; Claude Code reads local settings from the repository root",
        )
    main = common.parent
    gitdir = git_path(root, "--git-dir")  # a registered linked worktree: <common>/worktrees/<name>
    if (
        gitdir is None
        or gitdir.parent != common / "worktrees"
        or common.name != ".git"
        or not (main / ".git").is_dir()
        or git_path(main, "--show-toplevel") != main
    ):
        return root, "git layout unclear (no main checkout found), so this folder is used as is"
    # Claude Code also keeps the file beside settings.json when the repo root is not owned by the
    # user; that ownership check is out of scope here (worktree and subfolder cases alike).
    if _on_windows():
        return root, "this is a git worktree, but on Windows Claude Code reads local settings here"
    if main == Path.home().resolve():
        return (
            root,
            "this is a git worktree of your home folder, so Claude Code reads local settings here",
        )
    return (
        main,
        "this folder is a git worktree; Claude Code reads local settings from the main checkout",
    )


def claude_hook(root: Path) -> list[str]:
    """Merge the PreToolUse edit hook into ``root/.claude/settings.local.json``; re-running adds nothing.

    The local file, not the committed ``settings.json``: the hook can name this machine's
    Python. Claude Code merges hook lists from both files, so a hook an older run left in
    ``settings.json`` is moved out. The command names this interpreter, not a bare ``lockwire``
    on PATH: a stale or broken install there exits 1, and Claude Code lets an edit through on
    any exit but 2. GUARD passes other files untouched and turns a gone interpreter (a cleaned
    uvx cache) or a crash into 2.
    """
    command = (
        cli_line("sh", "-c", GUARD_PORTABLE)
        if hook_is_portable()
        else cli_line("sh", "-c", GUARD, sys.executable)
    )
    moved = _move_out_of_shared(root)
    lines = [moved] if moved else []
    target, why = local_settings_root(root)
    path = target / ".claude" / "settings.local.json"
    if why:
        lines.append(f"{path}: {why}" if target != root else why)
    settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    groups = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
    ours = [h for g in groups for h in g.get("hooks", []) if _is_ours(h)]
    if [h["command"] for h in ours] == [command]:
        return [*lines, "kept .claude/settings.local.json"]
    for hook in ours:  # an older entry (bare `lockwire hook-check`) now runs the guard
        hook["command"] = command
    if not ours:
        groups.append(
            {"matcher": "Edit|Write|MultiEdit", "hooks": [{"type": "command", "command": command}]}
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return [
        *lines,
        f"wrote .claude/settings.local.json (edit hook: {command}; to remove it, delete the "
        "PreToolUse entry whose command contains `lockwire hook-check`)",
    ]
