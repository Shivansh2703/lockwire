"""Re-record the app's three whole-page fixtures from a FREE engine.

    uv run python scripts/record_page_fixtures.py          # rewrite the three files
    uv run python scripts/record_page_fixtures.py --check  # compare (floats within 1e-9), write nothing

The paid plugin never loads: the `lockwire.plugins` entry-point lookup is blanked before
the engine is imported, so what is written is what a free engine sends. `record()` asserts
that on every run (no key outside `PagePayload`, no `PRO_COMMANDS` name in `command_modes`).
Each page is built in a fresh temp folder from a relative lockfile path, and the clock is pinned to
2026-01-01 while recording (`_pinned_clock`), and `document_identity`'s version is pinned too, so a run
writes identical bytes on any day or time zone.
"""

import contextlib
import datetime
import json
import math
import os
import re
import shutil
import sys
import tempfile
import types
from pathlib import Path

from lockwire import plugins

plugins.entry_points = lambda **_kw: []  # free engine only; must come before anything loads plugins

from lockwire import report_html, serve  # noqa: E402
from lockwire.api_payload import PagePayload  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
PINNED = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


class _Date(datetime.date):
    @classmethod
    def today(cls):
        return cls(PINNED.year, PINNED.month, PINNED.day)


class _DateTime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(PINNED.timestamp(), tz)


_FAKE_DT = types.SimpleNamespace(**vars(datetime))
_FAKE_DT.date, _FAKE_DT.datetime = _Date, _DateTime


@contextlib.contextmanager
def _pinned_clock():
    """Every clock the recording reaches reads PINNED: the `dt` module (or `datetime` class)
    each engine module holds is swapped for a stand-in, so the lockfile hash is computed from
    the pinned date (sdf/urdf/mjcf/webots/swap/scene_import `locked_at`, edit's stamps, hw's
    `now`), and `report_html._now_utc` (the page's `generated`). Restored afterwards."""
    saved = []
    for mod in [m for n, m in list(sys.modules.items()) if n.startswith("lockwire.")]:
        for attr, fake in (("dt", _FAKE_DT), ("datetime", _DateTime)):
            if getattr(mod, attr, None) in (datetime, datetime.datetime):
                saved.append((mod, attr, getattr(mod, attr)))
                setattr(mod, attr, fake)
    saved.append((report_html, "_now_utc", report_html._now_utc))
    report_html._now_utc = lambda: PINNED.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        yield
    finally:
        for mod, attr, old in reversed(saved):
            setattr(mod, attr, old)


# name -> (file, json.dumps options): each file keeps the formatting it already had.
FILES = {
    "arm-power": (
        REPO / "app/src/renderer/armPower.page.fixture.json",
        dict(separators=(",", ":")),
        "",
    ),
    "rotated-link": (REPO / "app/src/main/page-rotated-link.recorded.json", {}, "\n"),
    "fivebar": (REPO / "app/src/renderer/fivebar.page.recorded.json", dict(indent=1), "\n"),
}
# the forearm joint turned 90 degrees about z (tests/test_page.py builds the same edit)
_ROTATE_FROM = "    child: forearm\n    origin:\n      xyz: [0.12, 0, 0]\n"
_ROTATE_TO = _ROTATE_FROM + "      rpy: [0, 0, 1.5707963]\n"


def _page(folder: Path, lockfile: str) -> dict:
    here = os.getcwd()
    os.chdir(folder)  # a relative path keeps absolute temp folders out of the reply
    try:
        reply = serve.dispatch(serve.PageCommand(args=serve.PageArgs(contract=lockfile)))
    finally:
        os.chdir(here)
    assert reply.refusal is None, reply.refusal
    page = json.loads(json.dumps(reply.payload))
    # ponytail: pins the whole "lockwire <version> · generated <UTC>" tail; the hash before it is the engine's own
    page["document_identity"] = re.sub(
        r" · lockwire .*$",
        " · lockwire 0.1.0 · generated 2026-01-01T00:00:00Z",
        page["document_identity"],
    )
    return page


def _start(args: serve.StartArgs) -> None:
    reply = serve.dispatch(serve.StartCommand(args=args))
    assert reply.refusal is None, reply.refusal


def record() -> dict[str, dict]:
    with _pinned_clock():
        return _record()


def _record() -> dict[str, dict]:
    pages = {}
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        _start(serve.StartArgs(example="arm-power", out=str(folder / "lockwire.yaml")))
        pages["arm-power"] = _page(folder, "lockwire.yaml")
        text = (folder / "lockwire.yaml").read_text()
        assert _ROTATE_FROM in text
        (folder / "contract.yaml").write_text(text.replace(_ROTATE_FROM, _ROTATE_TO))
        pages["rotated-link"] = _page(folder, "contract.yaml")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        shutil.copy(REPO / "tests/fixtures/fivebar.sdf", folder / "fivebar.sdf")
        _start(serve.StartArgs(urdf=str(folder / "fivebar.sdf"), out=str(folder / "lockwire.yaml")))
        pages["fivebar"] = _page(folder, "lockwire.yaml")
    # the free-engine proof
    assert not [m for m in sys.modules if m.split(".")[0].endswith("_pro")], "a paid module loaded"
    assert not (plugins.SERVE_COMMANDS or plugins.PAGE_EXTRAS or plugins.OVERRIDES), (
        "a plugin loaded"
    )
    for name, page in pages.items():
        assert set(page) <= set(PagePayload.model_fields), (
            name,
            set(page) - set(PagePayload.model_fields),
        )
        assert not set(page["command_modes"]) & plugins.PRO_COMMANDS, (
            name,
            set(page["command_modes"]) & plugins.PRO_COMMANDS,
        )
    return pages


def render(name: str, page: dict) -> str:
    return json.dumps(page, **FILES[name][1]) + FILES[name][2]


def differences(a, b, path: str = "") -> list[str]:
    """Where two JSON values differ; numbers within 1e-9 (arm64 and x86_64 differ in the last bit)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return [f"{path}/{k}" for k in a.keys() ^ b.keys()] + [
            d for k in a.keys() & b.keys() for d in differences(a[k], b[k], f"{path}/{k}")
        ]
    if isinstance(a, list) and isinstance(b, list):
        return (
            [f"{path}[len]"]
            if len(a) != len(b)
            else [
                d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, f"{path}[{i}]")
            ]
        )
    numbers = (int, float)
    if (
        isinstance(a, numbers)
        and isinstance(b, numbers)
        and not isinstance(a, bool)
        and not isinstance(b, bool)
    ):
        return [] if math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12) else [path]
    return [] if a == b and type(a) is type(b) else [path]


def main() -> int:
    pages = record()
    if "--check" in sys.argv:
        stale = {
            name: differences(json.loads(FILES[name][0].read_text()), page)
            for name, page in pages.items()
        }
        for name, paths in stale.items():
            if paths:
                print(
                    f"STALE {FILES[name][0].relative_to(REPO)}: {len(paths)} values differ, e.g. {paths[:5]}"
                )
        if any(stale.values()):
            print("re-record: uv run python scripts/record_page_fixtures.py")
            return 1
        return 0
    for name, page in pages.items():
        FILES[name][0].write_text(render(name, page))
        print("wrote", FILES[name][0].relative_to(REPO))
    return 0


if __name__ == "__main__":
    sys.exit(main())
