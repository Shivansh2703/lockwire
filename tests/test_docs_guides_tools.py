"""The MuJoCo, Isaac and LeRobot guide pages: every `lockwire` command in their bash blocks is run
on small fixtures and must give the exit code and verdict word the page writes after it.

A command line carries its verdict as a trailing comment: `# exit 0, GO`. A comment that starts
`after the mass changes:` runs on files whose base mass was changed first.
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

GUIDES = Path(__file__).resolve().parents[1] / "docs" / "guides"
PAGES = ["mujoco.md", "isaac.md", "lerobot.md"]
# Commands that need hardware: named here, linked to their own guide, never run.
HARDWARE = ("lockwire record-servos",)

URDF = """<?xml version="1.0"?>
<robot name="arm">
  <link name="base"><inertial><origin xyz="0 0 0"/><mass value="2"/>
    <inertia ixx="0.012" iyy="0.013" izz="0.015" ixy="0" ixz="0" iyz="0"/></inertial></link>
  <link name="link1"><inertial><origin xyz="0 0 0.1"/><mass value="0.5"/>
    <inertia ixx="0.002" iyy="0.0021" izz="0.0005" ixy="0" ixz="0" iyz="0"/></inertial></link>
  <joint name="shoulder" type="revolute">
    <parent link="base"/><child link="link1"/><origin xyz="0 0 0.1"/><axis xyz="0 1 0"/>
    <limit lower="-1.5708" upper="1.5708" effort="3" velocity="2"/>
  </joint>
</robot>
"""
MJCF = """<mujoco model="arm">
  <worldbody>
    <body name="base">
      <inertial pos="0 0 0" mass="2" diaginertia="0.012 0.013 0.015"/>
      <geom type="box" size="0.1 0.1 0.05"/>
      <body name="link1" pos="0 0 0.1">
        <inertial pos="0 0 0.1" mass="0.5" diaginertia="0.002 0.0021 0.0005"/>
        <joint name="shoulder" type="hinge" axis="0 1 0" range="-90 90"/>
        <geom type="capsule" size="0.03 0.1"/>
      </body>
    </body>
  </worldbody>
  <actuator><motor name="m1" joint="shoulder" ctrlrange="-3 3" forcerange="-3 3"/></actuator>
</mujoco>
"""
FILES = {"robot.xml": MJCF, "robot.urdf": URDF, "arm.urdf": URDF}
VERDICT = re.compile(r"^(after [^:]+: )?exit (\d), (.+)$")


def commands(page):
    """(command, comment) for each `lockwire ...` line in the page's bash blocks."""
    text = (GUIDES / page).read_text()
    for block in re.findall(r"```bash\n(.*?)```", text, re.S):
        for line in block.splitlines():
            if line.startswith("lockwire "):
                cmd, _, comment = line.partition("  # ")
                yield cmd.split(" && ")[0].strip(), comment.strip()


def drift(cwd):
    for name in ("robot.xml", "robot.urdf", "arm.urdf"):
        path = cwd / name
        path.write_text(
            path.read_text()
            .replace('mass="2"', 'mass="2.6"')
            .replace('mass value="2"', 'mass value="2.6"')
        )


@pytest.mark.parametrize("page", PAGES)
def test_page_is_one_screen_with_the_command_first(page):
    lines = (GUIDES / page).read_text().splitlines()
    assert len(lines) <= 60
    assert any(line.startswith("lockwire ") for line in lines[:10])


@pytest.mark.parametrize("page", PAGES)
def test_page_commands_give_the_stated_verdict(page, tmp_path):
    for name, text in FILES.items():
        (tmp_path / name).write_text(text)
    ran = 0
    for cmd, comment in commands(page):
        if cmd.startswith(HARDWARE):
            continue
        m = VERDICT.match(comment)
        assert m, f"{page}: no 'exit N, VERDICT' comment on: {cmd}"
        if m[1]:
            drift(tmp_path)
        out = subprocess.run(
            [sys.executable, "-m", "lockwire", *cmd.split()[1:]],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=120,
        )
        text = out.stdout + out.stderr
        assert out.returncode == int(m[2]), f"{page}: {cmd}\n{text}"
        assert re.search(rf"(?<![-\w]){re.escape(m[3])}(?![-\w])", text), (
            f"{page}: {cmd} did not say {m[3]!r}\n{text}"
        )
        if m[1]:
            for name, original in FILES.items():
                (tmp_path / name).write_text(original)
        ran += 1
    assert ran >= 2


def test_hardware_command_is_only_linked():
    text = (GUIDES / "lerobot.md").read_text()
    assert "servo-recorder.md" in text and "lockwire record-servos" not in text
