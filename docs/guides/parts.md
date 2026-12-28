---
title: The parts list
description: What cited and unverified mean on a catalog part, how to look a row up and export the library, how to keep private parts on your own machine, and how to contribute a part.
---

# The parts list

Lockwire ships a catalog of parts you might build a robot from: servos, computers, batteries,
sensors. `lockwire from-parts` matches a list you paste against it. Every part carries a label
that says how far to trust its numbers.

## Cited and unverified

- **cited**: every number on the part comes from the maker's own datasheet, and each one names
  the `https://` URL it was read from.
- **unverified**: anything else. A number from a retail listing counts as unverified, so does a
  number read from a file, an assumed placeholder, or a datasheet figure with no URL.

The label is worked out from the numbers, never typed in. Fix a source and the label follows.

## Where you see it

Browse the catalog first: `lockwire catalog parts raspberry` lists matching parts with their numbers.

Add one part to your lockfile by its id, with no number typed:

```bash
lockwire start --example rover
lockwire add device lockwire.yaml --part rpi.pi5 --rail rail.controller-5v
lockwire check lockwire.yaml
```

A part picked this way keeps its catalog name: the new model in your lock records `name: Raspberry Pi 5`,
and `describe`, the report and the app say "Raspberry Pi 5" where the id alone would say "Pi 5". The name is only
shown; no check reads it. For a part you type yourself, `lockwire add model --name "Raspberry Pi 5"` or
`lockwire add device --model-name "Raspberry Pi 5"` records it (`add device --name` still names the family).
Two devices of one model keep their own names ("Servo elbow", "Servo wrist"); the model shows the part's name.

`add` prints the change as a diff. The new device has no `witness:` line: with `--part` and no
`--witness`, nobody is named yet, unless a default witness is set on this machine, which
writes `witness: <that name> (default)`. Pass `--witness "Your Name"` to name the person who stands behind it. Other values in the example
carry a stored witness code such as `w0` ([what each code means](../words.md#stored-witness-codes)).

This check ends in `NO-GO` (exit 1), and that is the point: the Pi 5 pushes the 5 V controller rail over its limit.
The lines that matter:

```text
VIOLATION rail.controller-5v subsystem: 2 members affected: budgets/bud.power.controller-5v, topology/rails/rail.controller-5v/current_limit
    observed 21.55 W (draw mode: nominal), expected <= 20.00 W (off by +1.55 W, +8%)
    observed 4.47 A computed draw on rail 'rail.controller-5v' (mode: start-up), expected <= 4.00 A published current_limit (off by +0.47 A, +12%)
NO-GO: 2 violation(s), 1 warning(s) · 1 advice (not yet sourced, outside the verdict)
```

Moving the Pi to the other 5 V rail does not clear it: `rail.jetson-header-5v` is fed from
`rail.controller-5v`, so its draw still counts there. What clears it here is taking load off the rail.
If the Pi replaces the rover's Jetson, delete the Jetson. Every edit names a witness: the person who
stands behind it, recorded next to the change and its source. Use your own name:

```bash
lockwire delete device lockwire.yaml --id dev.jetson-nano-computer --source "the Pi 5 replaces it" --witness "Your Name"
lockwire check lockwire.yaml
```

```text
GO with notes: 1 warning(s) · 1 advice (not yet sourced, outside the verdict)
```

`--part` fills the model, mass, draw and source from the catalog. A part with a draw goes on a rail:
if only one rail fits its voltage it is picked for you, and if several fit, `add` lists them and
you pass `--rail`. Your lockfile needs rails, so start from `lockwire start --example <robot>`.
A `--rail` the part cannot run on (say the 11.1 V battery for a 5 V part) is refused, and the message lists the rails that fit. A part with only a nominal voltage fits rails within ±5% of it. A part the catalog marks `unverified` is written with a source that starts "unverified catalog entry:", and `add` says so; check its numbers against the datasheet.

Write one part per line (a count like `x6` or `6x` is read), then match the list:

```bash
lockwire from-parts parts.txt
lockwire from-parts parts.txt --out lockwire.yaml   # also write a draft lockfile
```

```text
┏━━━━━━┳━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━┓
┃ line ┃ qty ┃ part                    ┃ result  ┃ catalog id                     ┃ match ┃ label      ┃
┡━━━━━━╇━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━┩
│ 1    │ 6   │ SO-101 servo STS3215 x6 │ MATCHED │ feetech.sts3215                │ 0.95  │ unverified │
│ 2    │ 1   │ Jetson Orin Nano        │ MATCHED │ nvidia.jetson-orin-nano-devkit │ 0.95  │ cited      │
└──────┴─────┴─────────────────────────┴─────────┴────────────────────────────────┴───────┴────────────┘
```

On a narrow terminal the columns wrap and long catalog ids split across lines.

A number you wrote that disagrees with the catalog (a mass, a voltage) is printed as a
`MISMATCH` line. It is information; a successful run exits 0.

## Your own parts

Put parts the public catalog does not have in `~/.lockwire/parts.yaml`. It is a list, with the
same shape as the bundled catalog's entries:

```yaml
- id: acme.servo.a100
  family: fam.servo
  name: Acme A100 servo
  numbers:
    mass:
      value: 55
      unit: g
      kind: datasheet
      source: https://acme.example/a100.pdf, "Weight 55 g"
```

- The file stays on your machine. Lockwire never uploads or publishes it; it is merged in
  when it is there.
- An `id` that is already in the public catalog is refused, so a private part cannot
  quietly change a public one.
- If the file is broken (not valid YAML, not a list, an entry with no `id`, a bad number),
  every command that reads the catalog stops with one plain line naming the file and the
  problem.

## Look a row up

`lockwire catalog show <id>` prints one part or one robot with every number, where it was read, and the
words the maker printed. Use the id from `lockwire catalog parts`.

```bash
lockwire catalog show feetech.sts3215
```

```text
Feetech STS3215 smart servo (7.4 V class)  [feetech.sts3215]
  rotation range: 360 deg, datasheet
    https://www.feetechrc.com/74v-19-kgcm-plastic-case-metal-tooth-magnetic-code-double-axis-ttl-series-steering-gear.html
    (Feetech STS3215 spec: "Running degree: 360° (when 0~4096); Limit angle: NO limit"; running degree at 0-4096 position values; the page states no mechanical limit ('Limit angle: No limit')), read 2026-11-13
  mass: 55 g, datasheet
    https://www.feetechrc.com/74v-19-kgcm-plastic-case-metal-tooth-magnetic-code-double-axis-ttl-series-steering-gear.html
    (Feetech ST-3215-C001, 7.4 V 19 kg*cm page: Weight 55 +/- 1 g), read 2026-11-13
  input voltage min: 6 V, datasheet
    https://core-electronics.com.au/feetech-sts3215-smart-servo.html
    (retail distributor listing, not the maker: 6V - 7.4V; a wowrobo.com listing says 4-7.4V), read 2026-11-09
...
  note: The 7.4 V STS3215 (SO-100/SO-101 arms). The 12 V, 30 kg*cm part is feetech.st3215.
A part's number is corrected by a pull request to the Lockwire repository that changes its row in src/lockwire/catalog_seed.yaml and cites the maker's page.
```

What each line means:

- The first line is the part's name and its id in brackets.
- Each number has one line: what it is, its value and unit, and its kind (`datasheet` or another
  kind from [cited and unverified](#cited-and-unverified)). A robot's weight also says what the sheet's
  weight includes. Most part numbers have none.
- Under it, the link the number was read from, then the words quoted from that page, then the date it was read.
  A link is never cut. Notes and conversions the row carries are on the same line as the quote.
- `note:` is a comment on the row as a whole.
- The last line says how to say a number is wrong. For a shipped part it is a pull request.
  See [Add a part](../../CONTRIBUTING.md#add-a-part).

The id can be written in any letter case. A part from your own parts file shows too, marked
"from your own parts file", and its last line says to edit it there.

A wrong id prints one line and exits 1. When ids are close, it suggests them:

```bash
lockwire catalog show ur5ee
```

```text
no robot or part has the id 'ur5ee'. Did you mean ur5e?
```

A robot works the same way, and a robot's alias finds it: see
[The robot catalog](users.md#the-robot-catalog).

## Take the whole library out

Two commands write the shipped library as a file for a script or a spreadsheet:

```bash
lockwire catalog parts --json > parts.json
lockwire catalog parts --csv > parts.csv
lockwire catalog robots --json > robots.json
lockwire catalog robots --csv > robots.csv
```

`--json` writes one JSON list of every row with every number and its source, and nothing else, so it
pipes into a JSON reader. This library has 477 parts and 291 robots (the installed version's counts):

```bash
lockwire catalog robots --json | python3 -c "import json,sys; print(len(json.load(sys.stdin)))"
```

```text
291
```

`--csv` writes one header, then one line per number:

```text
id,quantity,value,unit,kind,scope,source,retrieved
ur3e,mass_total,11.2,kg,datasheet,with_cable,"https://www.universal-robots.com/media/1807464/ur3e_e-series_datasheets_web.pdf - Weight including cable 11,2 kg",2026-11-04
```

So a row with six numbers is six lines. `scope` is filled for a robot's weight and empty otherwise. `retrieved`
is the day a robot's number was read; for a part the date is written inside `source`
("read 2026-12-15"), so that column can be empty.

- `--json` and `--csv` together are refused in one line (exit 2).
- With words after `parts` (`lockwire catalog parts raspberry --csv`), the file holds only the rows
  that list would show.
- Rows from your own parts file are left out. The file is the shipped library only, so you can share
  it without sharing anything private.
- It is a snapshot of the installed version. A newer Lockwire may have more rows or changed numbers,
  so keep the version with the file.
- Plain `lockwire catalog parts` and `lockwire catalog robots` print what they always did.

## Add a part to the public catalog

Open a pull request. [CONTRIBUTING.md](../../CONTRIBUTING.md#add-a-part) lists what a part
needs and how to test it.

See also: [Part swap](part-swap.md), which ranks these parts for one joint of your robot.
