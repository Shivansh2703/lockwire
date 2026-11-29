#!/usr/bin/env bash
# Runs inside the sim-jazzy CI container only. Host isolation (--network none,
# --read-only /ws) is owned by .github/workflows/ci.yml, not this script.
#
# Expects:
#   /ws   the repo, read-only bind mount
#   /out  a writable bind mount for traces and JSON verdicts
#
# Produces in /out: network.json, assets_verify.json,
# x500_idle_pose.jsonl (no motion), x500_thrust_pose.jsonl,
# anymal_joint_states.raw, anymal_controller_state.raw (motion).
set -euo pipefail

test -r /opt/ros/jazzy/setup.bash || { echo "sim run: the Jazzy ROS setup is missing from this image; rebuild it from packaging/sim_jazzy/Dockerfile" >&2; exit 78; }
set +u
source /opt/ros/jazzy/setup.bash
set -u

exec python3 -u /ws/packaging/sim_jazzy/run_sim_traces.py
