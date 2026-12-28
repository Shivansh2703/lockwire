---
title: Lockwire with MuJoCo
description: Check a MuJoCo model file, lock it, and stop a training or sim run when a mass, range or torque limit has changed.
---

# Lockwire with MuJoCo

```bash
lockwire check robot.xml   # exit 0, GO
```

Lockwire reads a MuJoCo (MJCF) model file directly. It prints a verdict and exits 0 on GO.
This page describes Lockwire 0.5.5. About MuJoCo it says only what the research note of
2026-12-14 records: MuJoCo 4.1.0 and mjlab 1.6.1, read on 2026-12-14.

## Lock it, then check before every run

```bash
lockwire start robot.xml   # exit 0, GO
```

That writes `lockwire.yaml` beside the model. Put the check in front of your training or sim
command, so a changed file stops the run:

```bash
lockwire check lockwire.yaml && python train.py   # exit 0, GO
```

Swap in your own command for `python train.py`. If someone edits a mass, the check names the
link and both numbers (base, 2.6 kg against the locked 2 kg), and the run never starts. A changed
torque limit or joint range names the joint:

```bash
lockwire check lockwire.yaml   # after the mass changes: exit 1, NO-GO
```

## When you also keep a URDF

If the maker's URDF is the source of truth, lock the URDF and compare the MuJoCo file with it,
value by value (masses, inertia, joint ranges, torque limits):

```bash
lockwire start robot.urdf --out urdf.lock.yaml   # exit 0, GO
lockwire check-sim robot.xml --lock urdf.lock.yaml   # exit 0, agrees
```

A file that disagrees exits 1 and names each value. To have every `lockwire check` compare the MuJoCo file with the lock, list it as a copy: `lockwire start robot.urdf --force --add-copy=robot.xml`. See [Using Lockwire](users.md).

## Other tools that load the same file

mjlab 1.6.1 and Newton 1.9.0 load a MuJoCo file too, so the same lock covers the file
they read. The versions are those read on 2026-12-14.

## What Lockwire cannot see here

- Python settings. mjlab keeps actuator settings in Python; Lockwire reads none of them.
- Tendons, sensors, equality constraints, geoms, sites, contacts and meshes. `lockwire check` names
  these as "not scored" so you know they were skipped. Actuator gains and order are compared.
- Whether the sim behaves like the real robot. Agreement of two files is not that.
- A changed MuJoCo version. The lock records the file, not the simulator.
