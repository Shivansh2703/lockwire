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

One robot, with every number, its source link and the words quoted from the datasheet:

```bash
lockwire catalog show ur5e
```

```text
Universal Robots UR5e  [ur5e]
  total mass: 20.6 kg, datasheet, includes the cable, read 2026-11-04
    https://www.universal-robots.com/media/1807465/ur5e_e-series_datasheets_web.pdf
    "Weight including cable 20,6 kg"
  joints: 6 count, datasheet, read 2026-11-04
    https://www.universal-robots.com/media/1807465/ur5e_e-series_datasheets_web.pdf
    "Degrees of freedom 6 rotating joints"
...
To say a number is wrong, open a "Dispute a robot row" issue naming which number and which published source says otherwise (see CONTRIBUTING.md in the Lockwire repository).
```

The id can be written in any letter case, and a robot's alias finds it too. `lockwire catalog robots --json` and `--csv` write the
whole library as a file. [The parts list](parts.md#look-a-row-up) explains both.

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
runs: `check` prints `REFUSED: lockfile declares schema_version '0.99'; this lockwire supports 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9; the file comes from a newer Lockwire: upgrade with pip install -U lockwire`
and exits 2. A lockfile at an older supported version is read as it is: reading or checking never changes it.
Any write by this version (an edit, `declare`, `add`, a part swap, `start --force`) saves it as format 0.9 and prints one line after the write: "format moved to 0.9: Lockwire 0.5.4 and older will refuse this file; everyone who checks it needs 0.5.5 or later". The one exception is a 0.2 to 0.4 lock whose model has a joint with an empty `<axis/>` (newer Lockwire reads it as 1 0 0, not 0 0 1): that write is refused, with the `lockwire upgrade` command to run first.

A 0.8 or 0.9 lock ends with the line `lockfile_end: complete`. A 0.8 or 0.9 file without that line as its
last line is refused as cut short (exit 2, no verdict): "lockwire.yaml looks cut short: its last
line, lockfile_end: complete, is missing. Restore it from git. If you removed that line yourself,
put it back as the last line." Older locks have no such line, so a cut one cannot be told apart.

A 0.8 or 0.9 lock can also record a part's own name on its model, an optional `name:` under `device_models`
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

## More than one model file of the same robot

A robot often lives in more than one file: a URDF for ROS, a MuJoCo file for training, an SDF for
Gazebo. One lock can list the other files as **copies**. Every `lockwire check` then compares each
copy with the lock, value by value, and a difference is a NO-GO that names the copy.

The examples below use a small hand-written `arm.urdf` and `arm.xml` (a MuJoCo file) with the same
two joint names, `shoulder` and `elbow`.

### Start: an agreeing copy is listed for you

```bash
lockwire start arm.urdf
```

`start` looks for other model files of the same robot. A file that agrees with the lock is added
to the lock's list. `start` says so, and says how to stop:

```
wrote lockwire.yaml: 3 links from arm.urdf
Listed a copy of this robot: arm.xml agrees with the lock, so every check compares it. To stop: lockwire start arm.urdf --force --remove-copy=arm.xml
scored 24: 23 add up, 0 do not, 1 model check (links and joints unchanged since the lock) · 0 not scored

GO: records agree (24 scored), no findings
arm.xml agrees with the lock (21 values compared)
```

The lock now has this entry (shown as it is written; trimmed to the two lines that matter):

```yaml
  other_files:
    - arm.xml
```

A later check prints the same two lines at the end and exits 0 (the `Passed:` line is the last line of
the report):

```
GO: records agree (24 scored), no findings
arm.xml agrees with the lock (21 values compared)
Passed: 23 checks
```

### Start: a differing copy is shown, not listed

If the other file has the same joints but different values, `start` names the file and its
largest differences (at most three lines) under the verdict, and does not list it. The verdict
and the exit code do not change. The last line says what to run to list it anyway. Here
`arm_old.xml` has an older mass for the upper link and a lower elbow torque limit:

```
wrote lockwire.yaml: 3 links from arm.urdf
scored 3: 2 add up, 0 do not, 1 model check (links and joints unchanged since the lock) · 0 not scored

GO: records agree (3 scored), no findings
arm_old.xml differs from the lock (it looks like this robot; not listed, so it changes no verdict):
  MJCF <body name='upper'>: arm_old.xml says 1.8 kg, the lock says 1.5 kg
  MJCF <joint name='elbow'>: arm_old.xml says 4 N*m, the lock says 6 N*m
  To hold it to the lock: lockwire start arm.urdf --force --add-copy=arm_old.xml
```

At most three differing files are named; more are counted.

### Add and remove a copy by name

`--add-copy=PATH` lists a file whether it agrees or not, and `--remove-copy=PATH` takes one off the
list. Both can be repeated. On a lock that already exists they need `--force`; without it
`start` changes nothing and says so. `--force` keeps what you declared in the lock.

```bash
lockwire start arm.urdf --force --add-copy=arm_old.xml
lockwire start arm.urdf --force --remove-copy=arm_old.xml
```

Naming a differing file lists it, because you asked for it to be held to the lock. You can also
remove a copy by deleting its line under `other_files` in the lockfile.

### What a check prints for a copy

For an agreeing copy, one line, as above, and exit 0. For a differing copy, a violation per
differing value. Each finding is named `copies/` and the copy's file, then the joint or link and the
value. It shows the copy's number and the lock's number. A difference of more than 1 % counts:

```
VIOLATION copies/arm_old.xml/model/links/upper/mass: observed MJCF <body name='upper'>: arm_old.xml says 1.8 kg, expected the lock says 1.5 kg
  source: arm_old.xml
  action: the lock and arm_old.xml disagree by more than 1 %; fix whichever is stale
  run: lockwire check lockwire.yaml
```

The report ends `NO-GO: 2 violation(s), 0 warning(s)` and the exit code is 1. Fix the value or the
lock, then run the check again.

The GitHub output (`lockwire check --format github`) puts one annotation on each such finding, with
`file=arm_old.xml` as the file, so it lands on the copy and not on the lockfile.

With more than three agreeing copies, the text report prints the first three and then one line.
With five copies, a check prints:

```
GO: records agree (108 scored), no findings
arm.xml agrees with the lock (21 values compared)
arm_v2.xml agrees with the lock (21 values compared)
arm_v3.xml agrees with the lock (21 values compared)
2 more copies agree with the lock (42 values compared)
```

`--json` keeps every copy. A copy that differs or could not be
compared is always printed in full.

A listed copy that is missing (say CI checked out only one repository) is not an error. The check
gives one "not scored" line and exits 0:

```
Not scored (1):
  copies/arm_old.xml: not compared: arm_old.xml was not found
```

With `--strict` that line makes the check exit 3.

### What the finder does and does not do

- **Where it looks.** Inside the repository the model is in: from the model's folder it walks up
  to the nearest folder holding a `.git` entry, then looks down from there. With no `.git` entry it
  looks only in the model's own folder tree. It never looks above that.
- **Which files.** Files ending `.urdf`, `.sdf` and `.xml`. An `.xml` file counts only when it is a
  MuJoCo model. It does not look at xacro, `.mjcf`, Webots or USD files, and it skips files over
  1 MiB (1,048,576 bytes), the model size limit, and the lock's own model.
- **Which folders it skips.** Hidden folders (a name starting with a dot), symlinked folders, and
  `node_modules`, `.venv`, `venv`, `build`, `install`, `log`, `dist`, `__pycache__`,
  `site-packages` and `target`.
- **Only regular files.** It opens nothing but a regular file: not a pipe, a socket, a device, a
  folder or a symlink.
- **A cap.** It looks at no more than 1,000 files, nearest to the model first. At the cap it stops
  and prints one line, from a run on a folder with 1,100 small `.xml` files:

  ```
  Looked at 1000 model files and stopped; copies further away were not checked. Name one with --add-copy.
  ```

- **What makes a copy.** A file is a copy of the lock's robot only when it has exactly the same
  set of moving joint names. Fixed joints and mimic followers are not counted. A file with extra
  joints, or fewer, is not a copy and is not mentioned.
- **It never changes a lock on a plain `check`.** `check` of an existing lock opens only the files
  the lock lists. The finder runs on `start`, on `start --force`, and on `check MODEL` when there
  is no lock; that last one writes nothing, and says so:

  ```
  Found a copy of this robot that agrees: arm.xml. lockwire start arm.urdf lists it, so every check compares it.
  ```

- **A file name that starts with a dash** works: the printed command writes it as `--add-copy=-name.xml`,
  so keep the `=` when you type one yourself.

### What is not compared

- A copy whose joints carry other names (a file with `j1` and `j2` for `shoulder` and `elbow`)
  is not recognised as a copy by `start`, and nothing is printed for it. If you list it anyway with
  `--add-copy`, the next check is a NO-GO that says the file has no joint `shoulder` and no joint
  `elbow`, with a "not scored" line that names `j1` and `j2` as joints the lock does not have. The
  values of such a file are not compared.
- A copy you remove stays removed on a check, but the next `lockwire start --force` looks again. If
  the file still agrees, it is listed again and `start` says so. To keep a file off the list for
  good, keep it out of the places the finder looks, or change it so it no longer agrees.

### Copies or `check-sim`

Use a listed copy for a file that stays with the robot: every check, CI and the app compare it.
Use `check-sim`, below, for a one-off comparison of any file against any lock, such as right
before you launch a simulator.

## Check a sim file against the lock

Your MuJoCo or Gazebo file can drift from the URDF you locked: a vendor updates the URDF and
the sim file keeps the old masses. `check-sim` reads a MuJoCo (MJCF) or SDF file beside the
lock and compares it value by value: masses, centres of mass, inertia, joint limits, effort,
and damping, friction and armature where the lock holds them.

```bash
lockwire check-sim robot.xml
```

To have every `check` do this for a file, list it as a copy instead (see "More than one model file
of the same robot" above).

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

### Check a trained policy's settings before it goes on the robot

Point `check-sim` at a training run's folder, the one that holds `params/env.yaml` (the shape Isaac
Lab writes):

```bash
lockwire check-sim run --lock lock.yaml
```

It compares:

- **the training settings with the lock:** joint names the settings use that match no joint in the
  model, the start pose against the joint limits, and each actuator group's torque limit against
  the lock's;
- **the deploy file with the training settings,** joint by joint: gains, default pose, action scale
  and the joint order map. It reads `params/deploy.yaml` when the run wrote one; give a hand-written
  one with `--deploy PATH`. When the settings do not hold the motor-order joint names, values are
  compared as sets (how many joints share each number) and the output says so.

When they agree (exit 0):

```
lockwire: run agrees with lock.yaml (20 values compared)
Not compared: whether the motor order matches the robot's real wiring; the observation order; speed limits.
```

A GO here means the files agree with each other and with the lock. It does not mean the policy is
safe to run. The last line always names what was not compared.

When they do not (exit 1; trimmed to one of its three violations and the verdict):

```
VIOLATION policy/deploy/stiffness/l_knee_pitch: observed l_knee_pitch: stiffness is 35 in the deploy file, expected 30, as the training settings give it (group 'legs')
  source: bad/params/env.yaml
  action: make stiffness for l_knee_pitch the same in both (30 or 35), then export or train again
  run: lockwire check-sim bad --lock lock.yaml
NO-GO: 3 violation(s), 0 warning(s)
```

Lockwire reads simple joint-name patterns, such as `.*_hip_.*`. When it does not read one, the output
names the actuator group whose torque limit it left out:

```
note: the torque limit of actuator group 'hips' was not compared: Lockwire does not read its joint-name pattern '.*_hip_.*.*'. Name its joints one by one, then run this again
```

| Limit on a settings or deploy file | Value |
|---|---|
| File size | 256 KiB |
| Joint-name patterns in one file | 500 |
| Patterns in one list | 200 |
| Wildcards (`.*`) in one pattern | 2 |
| Characters in a joint name | 128 |

Over the file size, the patterns per file or the joint name length, the run is refused (exit 2) and
nothing is reported as agreeing. A list or a pattern over its limit is not compared, and the output
says so.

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
