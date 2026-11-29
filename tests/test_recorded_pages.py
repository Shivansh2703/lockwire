"""The app's three recorded page replies match a fresh free-engine recording (box 054-175).

The recorder runs in its own process: a plugin loaded earlier in this one would put paid fields
in the reply. Floats compare within 1e-9 (arm64 and x86_64 differ in the last bit), so this
asserts values, not bytes. Stale? `uv run python scripts/record_page_fixtures.py`.
"""

import os
import subprocess
import sys

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# the recording is pinned to one date: the local zone (hence the calendar day) must not matter
@pytest.mark.parametrize("tz", [None, "America/Los_Angeles", "Pacific/Kiritimati"])
def test_recorded_pages_are_what_a_free_engine_sends_now(tz):
    env = {**os.environ, **({"TZ": tz} if tz else {})}
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/record_page_fixtures.py"), "--check"],
        cwd=ROOT, capture_output=True, text=True, timeout=300, env=env,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
