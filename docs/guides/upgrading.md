---
title: Upgrading Lockwire
description: What to do with your lockfiles when you move from Lockwire 0.5.1, and what changes in 0.5.4 and 0.5.5: the commands that clear each one.
---

# Upgrading Lockwire

## From 0.5.1

Upgrade with `pip install -U lockwire`, and run `lockwire --version` to see what you have. Then
run `lockwire check lockwire.yaml` on each robot. Most locks stay green. Four kinds can
turn red or ask for a fix with no change to your model. This page says which, and what to run.

Do these two things first:

1. **Upgrade everyone together.** See "A team upgrades together" below.
2. **Keep a copy of the old lock.** Run `cp lockwire.yaml lockwire.yaml.bak`. Re-locking
   (below) rewrites the file; it keeps what you declared, and the copy lets you compare.

### Which locks need a fix

| Your robot | What you see | Why | The fix |
| --- | --- | --- | --- |
| An SDF file with a joint that has its own `<pose>` | `NO-GO`, a violation on a link below that joint, and a note "this lock may come from Lockwire before 0.5.3" | 0.5.1 read the links below a posed joint wrongly. 0.5.3 reads them right, so they look changed. | Re-lock |
| A URDF with a mimic joint (a joint that copies another, like the second finger of a gripper; the copying joint is the follower) | The note "this lock was written before follower joints kept their limits; re-lock to record them", with the command. The verdict stays `GO with notes` when nothing else changed, and the note also shows beside real changes | 0.5.1 did not record a follower's limits. 0.5.3 does. | Re-lock |
| A closed-loop robot (parts that form a loop, like a five-bar leg, in an SDF file) where you accepted a holding-torque finding (accepted means you marked it as known and fine with `lockwire accept`) | The finding is back, as a violation | The search for the worst pose is finer now. The pose and the wording changed, so the old accept no longer matches. | Accept it again |
| A URDF whose meshes live in a sibling ROS package | The note "1 mesh file in a sibling package was not recorded at lock (this lock predates recording them); its bytes are not compared" (with more files: "N mesh files ... were ... their bytes"). The count is the number of such files. The verdict stays `GO with notes`. | 0.5.1 did not record those meshes. | Re-lock |

### Re-lock

Re-locking reads the model again and keeps what you declared by hand in the old lock: the
battery, rails, devices, budgets and accepted findings. It says in one line each what it could
not keep. One Undo puts the old lock back; keeping a copy of the old lock still does no harm.

Re-lock from the model file. `check` prints this command for you, so you can copy it from its
output:

```bash
lockwire start robot.sdf --out lockwire.yaml --force
lockwire check lockwire.yaml
```

Use your own model path in place of `robot.sdf`. If the robot comes from xacro, the lock's
recorded `--xacro-arg` values are used again; arguments you give replace them.

Afterwards `check` no longer shows the posed-joint violation, the mimic note or the mesh note.
The verdict line is `GO` or `GO with notes: ...`. If it says `NO-GO`, read the finding: it is
about something else in the robot.

To compare with your copy:

```bash
diff lockwire.yaml.bak lockwire.yaml
```

### Accept a closed-loop finding again

Run `lockwire check lockwire.yaml`. Each finding prints its name on its first line, after the
word VIOLATION, for example `model/joints/a/limits/effort`. Accept it once more with the same
reason you gave before:

```bash
lockwire accept model/joints/a/limits/effort lockwire.yaml --reason "why this is fine" --witness "your name"
```

If the old accept is still in the file, `accept` replaces it and tells you so:

```
replaced the accepted entry for model/joints/a/limits/effort: its recorded words no longer matched the finding
added accepted model/joints/a/limits/effort (...)
```

Then `check` shows the line `accepted: model/joints/a/limits/effort: ...` and the violation is
gone. There is nothing to delete by hand. If the finding is still accepted as it stands, `accept`
says it is already accepted and changes nothing.

### A team upgrades together

Lockwire 0.5.1 cannot read a lock that uses fields added in 0.5.3. It stops with "unknown key"
and exit 2. Two things add such fields: a per-part mass tolerance, and a robot with meshes in
a sibling ROS package. A lock with neither is unchanged.

0.5.1 also does not recognise an accept written by 0.5.3: it reopens that finding.

So upgrade every place that reads the lock before you re-lock or accept: your teammates,
your CI, and the version pinned in `.pre-commit-config.yaml` (set `rev:` to the tag of the version you installed, for example `v0.5.4`).

### Check the result

```bash
lockwire check lockwire.yaml
```

Expect a verdict line that starts with `GO`. Commit the new lock.

## From 0.5.3

Upgrade with `pip install -U lockwire`. Most locks check the same as before. This section lists what can turn red, what is refused, and the command that clears each.

### The lock format is now 0.8

A lock saved by 0.5.4 says `schema_version: 0.8` and ends with the line `lockfile_end: complete`. The end line is there so a lock cut short by a bad copy, a crashed editor or a merge is refused instead of read as GO.

- Reading and checking never change a file. A lock from 0.2 to 0.7 loads and gives the same verdict as before until something writes to it.
- The first write by 0.5.4 (an edit, `declare`, `add`, `start --force`) saves the lock as 0.8 and changes no other line.
- Lockwire 0.5.3 and earlier refuse a 0.8 lock and say "the file comes from a newer Lockwire: upgrade with pip install -U lockwire". So upgrade every place that reads the lock before the first write: teammates, CI, and the `rev:` pinned in `.pre-commit-config.yaml`.

### A lock that looks cut short

A 0.8 lock whose last line is not `lockfile_end: complete` is refused, with exit 2 and no verdict:

```
lockwire.yaml looks cut short: its last line, lockfile_end: complete, is missing. Restore it from git. If you removed that line yourself, put it back as the last line.
```

Restore the file from git. If you removed the line yourself, put it back as the last line. A section typed after it is refused with "Move `lockfile_end: complete` to the end of the file."

### One write is refused: an older lock with an empty axis

A 0.2 to 0.4 lock whose model has a joint with an empty `<axis/>` is not moved by an edit. Lockwire 0.5 and later read that axis as 1 0 0, where earlier versions read 0 0 1, so moving the lock would change the check. Lockwire says so, writes nothing and prints a command like this:

```bash
lockwire upgrade lockwire.yaml --out lockwire.0.9.yaml --expected-revision <sha256 of the file>
```

It writes a 0.9 copy beside the old file, never over it, and prints what changes. Read that, then make your edit on the copy. `lockwire upgrade` also takes a 0.7 or 0.8 lock. The sha256 is printed in the refusal; `shasum -a 256 lockwire.yaml` gives it too.

In the desktop app the same refusal has an "Upgrade a copy" button that does this for you: it saves the 0.9 copy beside the lock, shows what changes and offers to open the copy.

This refusal needs the model file. An older lock edited while its model file is missing is saved as 0.9 with no refusal, so put the model back before the first edit.

### A lock whose model file is missing

A lock that names a model file which is missing, a folder or unreadable is refused. `lockwire check`, `report`, `accept`, the app and the Assistant stop with exit 2 and no verdict:

```
check failed: the model file g.urdf is missing, so there is no verdict; put it back, or re-lock from the model you have with lockwire start <your model> --force
```

Before, such a lock was scored without its model. Put the file back next to the lock, or re-lock from the model you have (see "Re-lock" above; keep a copy of the old lock first). Add `--out` naming the lockfile when it is not `lockwire.yaml` in the current folder. `lockwire plan` still answers. A `lockwire declare` that would point the lock at such a file is refused too. A lock that never named a model file, such as one you designed with `lockwire add`, is unchanged.

### `start --force` keeps what you declared

`lockwire start --force` now updates the lock from the model and keeps what you declared: battery, rails, devices, wires, budgets, accepted findings, link and joint facts, and the robot's name. For the old behaviour, a fresh lock and nothing kept, run `lockwire start --force --fresh`. A script that relied on the full overwrite needs `--fresh`. `--force` now stops, and asks for `--fresh`, over a lock Lockwire cannot read and over a robot designed in Lockwire that has parts. `lockwire start MODEL --force --mass X` on a lock that already has a mass budget sets the budget to X and says so. One `lockwire undo` puts the old lock back.

A lock that holds a declared "enforced by" on a joint limit and structural inputs added after it stops loading with "structural model binding does not match". Run `lockwire start MODEL --force`: it keeps what you declared, removes the structural inputs and says so. Then add them again.

### Scripts and agents

- A witness that is the name of an AI assistant or model is refused whenever anything is written: exit 2 from `add`, `declare`, `accept` and `review`, exit 1 from `lockwire start`, and an error naming `witness` from an agent tool. A default witness set to such a name in your config stops `add`, `declare`, `accept` and `review` when they take the default, until you change it or pass `--witness` with a person's name; `lockwire start --mass` does not take such a default and records the computer's user name as the witness. An empty `--witness ""` on `start MODEL --mass X` is refused too. Names already in a lock still load.
- Adding or changing a shape whose size, radius or length is zero or negative, or a moving joint whose axis is all zero, is refused with exit 2. Before, it was written and `check` said GO.
- An output file named `.yaml` or `.yml` is refused with exit 2 on `check --write-baseline` and on `--out` of `export`. Use another name, for example `baseline.json`. `export` into a folder and `record-servos` exit 2 when the folder holds a lockfile under a name they write.
- A lockfile set read-only is no longer replaced by an edit; the command stops and says to make it writable.
- Under `--baseline`, `--strict` or `--max-not-scored`, the JSON of `lockwire check` changes `headline`, and with `--baseline` also `verdict` (`GO` instead of `GO_WITH_NOTES` when nothing is new). `counts` and the findings are unchanged.
- Messages and finding texts say "lockfile" where they said "contract". A finding you accepted stays accepted and an older baseline shows nothing new, but a script that matches on such text must change.
- The MCP tools `check_contract` and `check_model` no longer return the `forces` block by default (about 5,000 to 35,000 characters on the example robots). An agent that read it passes `include_forces: true`. The agent tools that change a lock (`add_link`, `add_joint`, `add_shape`, `add_param`, `set_dimension`, `attach_part`, `add_device`, `delete_part`, `rename`) refuse `apply=true` without `expected_revision`; call the tool without `apply` first and use the `revision` in its reply. `review_value` without it only previews.
- The served `check` reply (the app, or a script on the engine) says exit 2, a refusal, for a lock that is missing, garbled or from a newer Lockwire. It said 1, the NO-GO code. A script that tests for 1 must change.

### Verdicts that can move

These change a verdict or an exit code on some robots, with no change to your model:

- A device's declared mass now counts at its mount point (a device with a mass and a mount frame that is a link) in tip-over, the standing-load and hold-torque lines, the wheel-slip line, the mass total and support reactions of a lock with no mass budget, Compare materials and the plan motion chart. A heavy device mounted out past the wheels can turn GO into NO-GO; a low one can turn NO-GO into GO. A device with no mass, or a mount frame that is not a link, changes nothing.
- A robot drawn with its legs pointing up has one more not-scored line ("standing load not checked"), so under `--strict` or `--max-not-scored` a check that got through can exit 3.
- A robot whose only warning was "joint torque limit is unset" on a fixed joint now reads GO and, under `--strict`, exits 0 where it exited 1. Remove an accepted row for that warning.
- An MJCF model whose only unread extra is an actuator block now reads plain GO where it read GO with notes, and under `--strict` ends NOT SCORED (exit 3) where it ended GO with notes (exit 1). `--max-not-scored 1` lets it through.
- `lockwire check-sim`: a sim file that leaves a joint the lock limits free now reads GO with notes, one line per joint, exit code unchanged, so a script that matched the old one-line "agrees" output must change; with `autolimits="false"` a joint `range` counts only when the joint says `limited="true"`.
- `lockwire log` exits 2 when the newest lock's model file is missing or is a folder, as `check` does; 0.5.3 exited 0. An older entry whose model can no longer be read is marked as skipped.
- The tip-over check counts a link named "castor" as a ground contact, as it did "caster", so a wheeled base spelled that way now gets a tip margin and can get a tip-over finding.
- Commands that edit a lock stop with one line when the shared lock folder in the temp directory is a link or belongs to another user (exit 1 from `lockwire start`). Remove the link, or point `TMPDIR` at a folder of your own.

### Check after the upgrade

```bash
lockwire check lockwire.yaml
```

Expect a verdict line that starts with `GO`. Commit the new lock, and the upgraded `rev:` in `.pre-commit-config.yaml`.

## From 0.5.4

**Before you upgrade.** Upgrade every machine and CI job that reads the lock before anyone re-locks. A lock made by this version says `schema_version: 0.9`, and Lockwire 0.5.4 and older refuse it: `lockwire check` prints `REFUSED: lockfile declares schema_version '0.9'; this lockwire supports 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8; the file comes from a newer Lockwire: upgrade with pip install -U lockwire` and exits 2 with no verdict. This holds for MuJoCo and URDF locks alike. A lock made by 0.5.4 still reads fine in the new version. There is nothing to undo: upgrade the reader and the same lock checks again.

Upgrade with `pip install -U lockwire`. Re-lock once to record the new values (for a MuJoCo file: actuator order and gains, saved poses, joint stiffness and spring values; for a URDF: acceleration, deceleration and jerk limits):

```bash
lockwire start robot.xml --out lockwire.yaml --force
lockwire check lockwire.yaml
```

Re-locking keeps what you declared. If you do not re-lock, the missing values change no verdict and `check` says so in one "not scored" line that names the values it does not hold and ends with the re-lock command. Nothing turns red because a value is missing.

### More robots are recognised

The library grew from 16 robots to 290. `check` compares a robot it recognises with the maker's published weight and joint count, so a robot 0.5.4 did not know can turn from `GO` to `NO-GO` with no change to your files, when its model and the maker's sheet disagree. The finding is named `datasheet/<robot>/mass_total` or `datasheet/<robot>/dof`, shows both numbers and links the sheet.

- If the sheet is right, fix the model.
- If the gap is known (the maker's sheet counts a cable or a battery your model leaves out), run the `lockwire accept` command that `check` prints under the finding, with your reason.
- To see what the library holds for the robot, and where each number was read: `lockwire catalog show ID`.

### A model file over 1 MiB is refused

A model file over 1 MiB (1,048,576 bytes) is now refused with exit 2 and no verdict; 0.5.4 read it. There is no option to raise the limit. It counts the file you name, not the files it includes, so moving part of the model into an included file (MuJoCo `<include>`, xacro) or deleting comments gets it under. A plain URDF has no include: make it a xacro file first.

### The lock format is now 0.9

A lock made or re-locked by 0.5.5 says `schema_version: 0.9`. The format gained entries for the new values (joint motion limits, joint dynamics and springs, actuators, saved poses, other files), and a lock that holds them says 0.9 so an older Lockwire does not misread it.

- Lockwire 0.5.4 and earlier stop on a 0.9 lock and say "the file comes from a newer Lockwire: upgrade with pip install -U lockwire". Upgrade every place that reads the lock (teammates, CI, the `rev:` pinned in `.pre-commit-config.yaml`) before the first write by 0.5.5.
- Reading and checking never change a file. A lock from 0.2 to 0.8 loads in 0.5.5 as it is, with one "not scored" line for the values it does not hold, until something writes to it. Its verdict stays the same unless the robot is newly recognised (above) or one of the readers changed (see the changelog's "Before you upgrade").
- A write by 0.5.5 (an edit, `declare`, `add`, a part swap, `start --force`) saves the lock as 0.9 and changes no other line. It says so once, after the write: `format moved to 0.9: Lockwire 0.5.4 and older will refuse this file; everyone who checks it needs 0.5.5 or later` (a lock older than 0.8 also hears that the end line was added). It does not ask first. A lock that is already 0.9 prints nothing. A lock of format 0.9 keeps an empty entry (`joint_motion_limits: {}`) to say "recorded, and the file sets none", which is not the same as an older lock.
- `lockwire upgrade lockwire.yaml --out lockwire.0.9.yaml --expected-revision <sha256 of the file>` takes a 0.8 lock to a 0.9 copy beside it. It records no new values; only `lockwire start MODEL --force` reads the model again.

### A lock can list other model files of the robot

A lock gains an optional list of copies (`other_files`): the robot's other model files, such as a MuJoCo file beside the URDF. A lock without the list is checked as before. An older lock gains the list the next time it is written from its model with `lockwire start MODEL --force`, which looks for copies and lists the ones that agree. A plain `check` of an existing lock never looks for copies and never changes the lock.

This is not what makes 0.5.4 stop. Lockwire 0.5.4 refuses any 0.9 lock, with or without the list, with the `REFUSED: lockfile declares schema_version '0.9'; ...` line quoted above (run on a lock made by 0.5.5 with no copies, and on one with a copy: exit code 2 both times). See "More than one model file of the same robot" in [Using Lockwire](users.md) to add or remove a copy.
