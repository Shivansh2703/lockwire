"""Where a door may write, and what a refusal may say back.

Every writer (`check --json`, `plan --json`, `report`, `describe --out`, and the
sidecar's `report`/`describe`) routes its target through ``confine``: a lockfile is
never an output, and the sidecar, whose caller can be a model, stays inside the
contract's folder (reads are free, writes need a signature).
"""

import re
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

_LOCKFILE_SUFFIXES = {".yaml", ".yml"}
# pydantic's `[type=..., input_value=..., input_type=...]` carries the file's own values.
_INPUT_ECHO = re.compile(r", input_value=.*, input_type=\w+\]$", re.MULTILINE)


def confine(out: Path | str, contract: Path | str | None, root: Path | str | None = None) -> Path:
    """Resolve ``out``; refuse a lockfile (the contract above all) and, given ``root``, anything outside it."""
    target = Path(out).resolve()
    if contract is not None and target == Path(contract).resolve():
        raise ValueError(f"refusing to write over a lockfile: {out}")
    if target.suffix.lower() in _LOCKFILE_SUFFIXES:
        raise ValueError(
            f"refusing to write {out}: an output named .yaml or .yml could be a lockfile; "
            "give it another name"
        )
    if root is not None and not target.is_relative_to(Path(root).resolve()):
        raise ValueError(f"refusing to write outside {root}: {out}")
    return target


def is_lockfile(path: Path | str) -> bool:
    """A file (a link is followed) the lockfile loader accepts, or any YAML mapping with a
    ``schema_version`` key (a newer or garbled lockfile). A file over the loader's size cap is not
    a lockfile and is not parsed."""
    from lockwire.schema import MAX_CONTRACT_BYTES, load_contract

    try:
        p = Path(path)
        if not p.is_file() or p.stat().st_size > MAX_CONTRACT_BYTES:
            return False
        try:
            load_contract(p)
            return True
        except Exception:  # noqa: BLE001 - any refusal means "not loadable"; the key test decides
            pass
        raw = p.read_bytes()
        if b"schema_version" not in raw:
            return False
        doc = YAML(typ="safe").load(raw)
    except (OSError, YAMLError, ValueError, RecursionError):
        return False
    return isinstance(doc, dict) and "schema_version" in doc


def refuse_lockfiles(paths, contract: Path | str | None = None) -> None:
    """For a command that writes fixed names into a folder: if any of ``paths`` already holds a
    lockfile (or is the command's own ``contract``), refuse before anything is written."""
    for path in paths:
        own = contract is not None and Path(contract).exists() and Path(path).exists()
        if (own and Path(path).samefile(contract)) or is_lockfile(path):
            raise ValueError(
                f"refusing to write over a lockfile: {path}; choose another folder or move that file"
            )


def without_values(message: str) -> str:
    """A refusal names the field and the error type, never the value it read."""
    return _INPUT_ECHO.sub("]", message)
