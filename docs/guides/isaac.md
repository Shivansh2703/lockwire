---
title: Lockwire with Isaac Sim and Isaac Lab
description: Lock the URDF or MuJoCo file your USD robot is made from, and check it before every import.
---

# Lockwire with Isaac Sim and Isaac Lab

```bash
lockwire check robot.urdf   # exit 0, GO
```

This page describes Lockwire 0.5.5. About NVIDIA's tools it says only what the research note of
2026-12-14 records: Isaac Sim 6.2.0 and Isaac Lab 3.0.0, read by a helper on 2026-12-14.

## Lockwire does not read your USD

Lockwire reads neither the USD file nor the Python code. Isaac imports a robot from a URDF
or a MuJoCo file; Lockwire checks that source file. It cannot see what the importer, or the
settings that override it, did afterwards.

## Lock the source, check it before every import

```bash
lockwire start robot.urdf   # exit 0, GO
```

That writes `lockwire.yaml` beside the file. Put the check in front of your import command:

```bash
lockwire check lockwire.yaml && <your import command>   # exit 0, GO
```

Replace `<your import command>` with the one you already run. A changed mass in the source
file stops the import and names the link and both numbers (base, 2.6 kg against the locked 2 kg);
a changed torque limit or joint range names the joint:

```bash
lockwire check lockwire.yaml   # after the mass changes: exit 1, NO-GO
```

A MuJoCo file works the same way: `lockwire start robot.xml`. See [MuJoCo](mujoco.md).

## What Lockwire cannot see here

- The USD file. A number changed only in the USD, or by hand in Isaac Sim, is invisible.
- The Python settings, on a plain `lockwire check`. Isaac Lab keeps actuator settings (such as torque
  and gains) in Python, and those override the USD. After a training run, `lockwire check-sim FOLDER`
  reads the settings the run saved and compares its torque limits with the lock: see
  [Using Lockwire](users.md).
- What the importer did to the file. The check covers the file before the import, not after.
- Whether a policy trained in Isaac behaves the same on another simulator or the robot.
