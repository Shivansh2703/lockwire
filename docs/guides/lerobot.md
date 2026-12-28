---
title: Lockwire with LeRobot arms
description: Check and lock the model of a LeRobot arm, and read its servos with the servo recorder.
---

# Lockwire with LeRobot arms

```bash
lockwire check arm.urdf   # exit 0, GO
```

This page describes Lockwire 0.5.5. About LeRobot it says only what the research note of
2026-12-14 records: LeRobot 0.7.1, read by a helper on 2026-12-14.

## Check the arm's model, then lock it

Use the URDF of your arm. Lockwire checks that its masses, inertias and joint limits add up:

```bash
lockwire start arm.urdf   # exit 0, GO
```

That writes `lockwire.yaml` beside the model. Check it before you record or train, so a
changed mass or joint limit is caught before it reaches the data:

```bash
lockwire check lockwire.yaml && python your_script.py   # exit 0, GO
```

Swap in your own command. After someone edits the model:

```bash
lockwire check lockwire.yaml   # after the mass changes: exit 1, NO-GO
```

## The servos

Lockwire can also read the same Feetech and Dynamixel servos the arm uses, read-only, and
record their settings and readings. That needs a real bus and is its own guide, not repeated
here: [Servo recorder](servo-recorder.md).

## What Lockwire cannot see here

- LeRobot's own files. It reads no calibration file, robot settings file or recorded dataset.
- Whether the calibration on the arm matches the model. Only the model file is checked.
- The servos, unless you run the servo recorder on the arm, which needs the hardware.
