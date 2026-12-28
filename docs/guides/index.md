---
title: Lockwire documentation
description: "Guides for Lockwire, the physics lockfile for robots: check a model, lock it, run it in CI, and give AI agents the same checks."
---

# Lockwire documentation

```bash
uvx lockwire check robot.urdf
```

That checks your robot's model and prints a verdict. Lockwire checks that a robot's physical
facts add up: masses, inertias, joint limits, power, torque, buses. It locks them in
`lockwire.yaml` next to your model and checks every change against that lock, on your
machine, in CI and inside your AI coding agent.

## Guides, in the order you will need them

- [Quick start](../QUICKSTART.md): check a model, lock it, add CI, add your agent.
- [The desktop app](app.md): open a robot, read its verdict, fix what it finds, and go from the first catch to plans and saved versions.
- [Using Lockwire](users.md): every flag of `check` and `start`, datasheets, verdicts, exit
  codes, xacro, the robot catalog, and checking a sim file against the lock.
- [CI](ci.md): the GitHub Action and every input, adopt mode, pre-commit.
- [AI coding agents](agents.md): MCP setup for each agent, the edit hook, the plugin, the rules.
- [Every check](checks.md): what each check compares, generated from the code.
- [The parts list](parts.md): cited and unverified parts, your own parts, looking a row up, exporting the library, adding a part.
- [Closed loops](closed-loops.md): which linkages are scored and which are not yet.
- [Part swap](part-swap.md): which servo can replace the one on a joint, and what it does to the joints above.
- [From Onshape](onshape.md): get an Onshape robot into a URDF, check it, and export it back out.
- [With MuJoCo](mujoco.md): lock a MuJoCo file and stop a run when it changes; mjlab and Newton load the same file.
- [With Isaac Sim and Isaac Lab](isaac.md): lock the URDF or MuJoCo file the USD is made from; Lockwire does not read the USD.
- [With LeRobot arms](lerobot.md): check and lock your arm's model, and read its servos.
- [Upgrading Lockwire](upgrading.md): what to re-lock or accept again when you move from 0.5.1, and what changes in 0.5.4.
- [Servo recorder](servo-recorder.md): record Feetech and Dynamixel servos, read-only.
- [The MCP server](../mcp_server.md): the tools an agent can call.
- [Plan validation](../plan_validation.md): score an agent's plan against the lockfile before it runs.
- [Device pages](../describe.md): `lockwire describe` writes one plain page per device, for you or an agent.
- [Words](../words.md): what each verdict, severity and exit code means.
- [The blind-agent demo](../blind-agent-demo.md): an agent that reads the lockfile over MCP and checks its plan first.

The powered-on preflight gate, recording checks, baselines, health, ROS 2 bags, fleet drift and the other Pro
commands (`lockwire help --all` lists them) are Lockwire Pro, waitlist only:
https://lockwirerobotics.com.

## Reference

- [Reference robot specs](../reference_robot_specs.md): the published figures behind the `drone` example.
- [Webots robot masses](../reports/webots-masses.md): the masses in Webots' robot models against their makers' figures.
