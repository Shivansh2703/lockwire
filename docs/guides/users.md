---
title: Using Lockwire
description: Check a robot model, compare it with a datasheet, lock it, read the verdict and exit codes, and check a sim file against the lock.
---

# Using Lockwire

Every command here works with `uvx lockwire ...` (nothing installed) or `lockwire ...`
after `pip install lockwire`.

## Check a model file

```bash
lockwire check robot.urdf
```

`check` takes a URDF, xacro, SDF, MuJoCo (`.xml`, `.mjcf`) or Webots (`.wbt`, `.proto`) file as well as a lockfile. On a model file it
locks it in a temporary place, runs the model checks and prints the verdict. Nothing is
written next to your model. Pass `--lock path/to/lockwire.yaml` to keep that lock instead.

No model file handy? Install the extra (`pip install 'lockwire[robots]'`), then run
`lockwire start ur5e` to lock a public robot by name from `robot_descriptions` (`go2`, `panda`, ...)
and `lockwire check ur5e` to check it; a real file of that name always wins. With nothing installed,
`uvx --from "lockwire[robots]" lockwire check ur5e` does the same.

## Compare with a datasheet

```bash
lockwire check robot.urdf --mass "20.6 kg" --source "https://vendor.example/datasheet.pdf" --tolerance-pct 5
```

- `--mass`: the datasheet's total mass, with its unit.
- `--source`: where that figure comes from: a URL or a cited title.
- `--tolerance-pct`: how far the model may differ, in percent (default 5).
- `--witness`: the name of the person who stands behind the figure. Leave it out and `start`
  records the default witness set on this machine, or your login name when none is set. The word "you" is refused, here and in every command that takes a witness.

`start` takes the same four flags, so the figure goes into the lockfile with its source.

### The robot catalog

Lockwire ships the datasheet figures of popular robots, each with its source:

```bash
lockwire catalog robots
```

`check` recognises a catalog robot by its name or its link names and compares the model with
the vendor's figure. If it does not recognise yours, name it: `--model ur5e`.

## Lock it

```bash
lockwire start robot.urdf
```

This writes `lockwire.yaml` and then runs the check (`--no-check` skips it). An existing
lockfile is kept; `--force` updates it from the model and keeps what was declared in it, and
`--force --fresh` starts over from the model alone. `--out` writes the lockfile somewhere else. `lockwire start --example drone` writes
a ready example instead (also `rover`, `arm`, `quadruped`, `humanoid`, `arm-power`, `servo-bench`, `hexapod-param`, `rover-param`).

Then check the lockfile, locally and in CI:

```bash
lockwire check lockwire.yaml
```

A mass, centre of mass or inertia edited in the model after locking is a NO-GO that names
both values, for example "observed model file has mass 0.8 kg, expected locked mass 0.5 kg".
A joint limit edited in the model is a NO-GO that names the joint, not the values: "observed
joint moved: elbow (limits changed)".

Re-running `lockwire start --force` after the model changed takes the change into the lock and
keeps what you declared: battery, rails, devices, wires, budgets, accepted findings, the facts
on single links and joints, and the robot's name. It says in one line each what it could not
keep. One Undo puts the old lock back. `lockwire start --force --fresh` writes a fresh lock
from the model and keeps nothing.

A lockfile whose `schema_version` this lockwire does not recognise is refused before any check
runs: `check` prints `REFUSED: lockfile declares schema_version '0.99'; this lockwire supports 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8; the file comes from a newer Lockwire: upgrade with pip install -U lockwire`
and exits 2. A lockfile at an older supported version is read as it is: reading or checking never changes it.
Any write by this version (an edit, `declare`, `add`, `start --force`) saves it as format 0.8. The one exception is a 0.2 to 0.4 lock whose model has a joint with an empty `<axis/>` (newer Lockwire reads it as 1 0 0, not 0 0 1): that write is refused, with the `lockwire upgrade` command to run first.

A 0.8 lock ends with the line `lockfile_end: complete`. A 0.8 file without that line as its
last line is refused as cut short (exit 2, no verdict): "lockwire.yaml looks cut short: its last
line, lockfile_end: complete, is missing. Restore it from git. If you removed that line yourself,
put it back as the last line." Older locks have no such line, so a cut one cannot be told apart.

A 0.8 lock can also record a part's own name on its model, an optional `name:` under `device_models`
("Raspberry Pi 5"). It is written when a part is picked from the catalog and is only shown: no check reads
it, and no verdict changes. A lock that says an older version and carries `name:` is refused with a pointer to
`lockwire upgrade`.

## Xacro templates

A `.xacro` file, or a `.urdf` that is really a xacro template, is expanded first. Pass its
arguments with `--xacro-arg`, once per argument:

```bash
lockwire check arm.urdf.xacro --xacro-arg name=myarm --xacro-arg arm_type=ur5e
lockwire start arm.urdf.xacro --xacro-arg name=myarm --xacro-arg arm_type=ur5e
```

Lockwire does not run code from robot files: `$(eval ...)`, `$(env)` and `$(optenv)` are
refused, and includes or YAML loads may only reach files inside the robot's package (the nearest
folder above the file that holds a `package.xml`, else the file's own folder). A file built to
waste memory can still make a check slow or fail; open files from people you trust.

## Read the verdict

- **GO**: everything that could be compared adds up.
- **GO with notes**: nothing failed, but there are warnings (a link with no mass, say).
- **NO-GO**: something does not add up. Each violation shows the value observed, the value
  expected and what to do.
- **NOT SCORED**: nothing could be compared, so nothing is claimed.

`check` prints the violations in full and counts the warnings; `--all` prints every finding
and the checks that passed.

Under every verdict, **Not scored** lists the checks that had nothing to judge, with
the reason. A check Lockwire could not run is never counted as
passed.

Many findings end with a `run:` line: the exact command to run next. A missing input prints its
command once, after `How:` under **Missing inputs**. In JSON (`--json -` prints one JSON document on stdout, the human
report goes to stderr) the same command is the finding's `next_command`.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | GO, or GO with notes |
| 1 | NO-GO |
| 2 | the file could not be found, read or parsed |
| 3 | NOT SCORED: nothing could be compared |

To make unjudged checks count:

- `--max-not-scored N` exits 3 when more than N checks went unjudged.
- `--strict` treats warnings as failures (GO with notes exits 1) and exits 3 on any unjudged
  check.

## Check a sim file against the lock

Your MuJoCo or Gazebo file can drift from the URDF you locked: a vendor updates the URDF and
the sim file keeps the old masses. `check-sim` reads a MuJoCo (MJCF) or SDF file beside the
lock and compares it value by value: masses, centres of mass, inertia, joint limits, effort,
and damping, friction and armature where the lock holds them.

```bash
lockwire check-sim robot.xml
```

Without `--lock` it uses the `lockwire.yaml` beside the sim file, else the one in the current
folder. When the sim file agrees it prints one line, such as
`lockwire: robot.xml agrees with lockwire.yaml (18 values compared, 2 not scored; --verbose lists them)`,
and exits 0. When it
disagrees it names each mismatch and exits 1. A joint the lock limits that the sim file leaves free
(no range, or limits turned off; a revolute or prismatic joint, not a fixed or continuous one) reads GO with notes, one line per joint, and still exits 0. A scene file
that `<include>`s the robot is read too, for files inside the scene's own folder. `--verbose` prints every detail even when it agrees,
including values the lock holds but the sim format has no field for (a battery, MJCF joint
velocity limits), listed under "Sim cannot express". Exit codes are the same as `check`.
It never runs a simulation, and agreement does not mean the sim behaves like the real robot.

**Check before every sim launch.** Put it in front of the launch command, so a drifted sim file
stops the launch:

```bash
lockwire check-sim robot.xml && python -m mujoco.viewer --mjcf robot.xml   # MuJoCo
lockwire check-sim robot.sdf && ros2 launch my_robot sim.launch.py          # ROS 2 / Gazebo
```

Swap in your own launch command for the two launch lines.

## Plan a motion

Before a robot (or an agent) moves, write the motion as a plan and check it:

```bash
lockwire start --example servo-bench
echo 'steps: [{kind: joint_target, joint: wrist, effort: 3.0}]' > plan.yaml
lockwire plan lockwire.yaml plan.yaml
```

A plan that asks a joint for more than its limit is a NO-GO, before anything executes. This one
asks the wrist for 3.0 and prints `VIOLATION ... observed 3.0 N*m, expected <= 0.4 N*m`. The joint name
must exist in your lockfile; an unknown joint is "NOT SCORED" (exit 3).

## More commands

`lockwire --help` lists the everyday commands. These also work but are not listed there:
`init`, `upgrade`, `check-sim`, `describe`, `export`, `scan`, `hw`, `review`, `place`,
`mount-shape`, `move`, `rotate`, `reparent`, `apply`, `add`, `delete`, `rename`, `gearbox`,
`log`, `blame`, `diff`, `scene`, `catalog`, `materials`, `swap`, `plan`, `what-if`, `from-parts`,
`record-servos`, `declare`, `undo`, `redo`, `hook-check`, `serve`, `report`, and `import`
(refused, with the reason). These are for developers: `bench` (its default test corpus ships
only in the source repo; pass your own with `--corpus`), and for the app `api-schema`,
`api-types` and `api-args-schema`. `lockwire help --all` lists every command except `api-schema`, `api-types` and `api-args-schema`. Run `lockwire <command> --help` for any of them.

See also: [every check](checks.md), [CI](ci.md), [AI agents](agents.md).
