---
title: The desktop app
description: Open a robot in the Lockwire app, read its verdict, fix what it finds, and go from the first catch to plans, parts and saved versions.
---

# The desktop app

The Lockwire app shows what `lockwire check` finds, on your robot, in 3D. It runs on your computer. Checks,
edits and exports need no internet. Only the Assistant does, with your own key, and Help > Documentation, which opens a web page.

The app is for macOS (Apple silicon) and Linux. There is no Windows app yet; on Windows, use the command line
([Using Lockwire](users.md)).

## Your first catch, in a minute

You need no robot file for this.

1. Start from the start screen. It shows on a first run, and after File > Close Robot. Once you have opened a robot,
   the app reopens it at launch, so you may land on a robot page instead: use File > Close Robot to get the start
   screen back.
2. Under "OR TRY AN EXAMPLE", click "Servo bench · built to fail". (The other one built to fail is "Desk arm · built
   to fail".)
3. The app lands on Check. The verdict reads NO-GO with two findings: a wrist servo too weak for its limit, and a 5 V
   rail overloaded. The first problem opens by itself.
4. Read the open finding. Observed is what your robot has, Expected is what it needs, and Fix says what to change.
5. Open the wrist finding. Click "Swap", pick a servo from the "fit" group, and press "Use this". The app re-checks
   by itself, and the count drops from two findings to one: the rail is still over. (After a hand edit of your own,
   press Re-check.)

That is the whole idea: Lockwire finds a mismatch before you would have found it on the bench. The rest of this
page is how to do the same on your own robot.

The start screen also has "Start from blank", "Ask the Assistant to design one" and a list of recent robots.

An example is a copy. A line at the top says "This is an example. Save a copy to keep your changes." and offers
"Save a copy…".

## Open your robot

Click "Open robot", or drop a file on the window. It takes a URDF, SDF, xacro, MuJoCo or Webots file, or a
lockfile. File > Open Robot… (Cmd+O, or Ctrl+O) does the same, and File > Open Recent lists the last ones.

Open a model file with no lockfile and the app writes a new `lockwire.yaml` beside it. The count line on Check then
says "saved beside your model". (When the model's meshes live in another folder, the app asks for it and saves the
lock there.) Next time you start the app, it reopens the last robot.

If the model file changes outside the app, the app checks again and says: "Checked again after the file changed
outside the app", with the new verdict and the old one. A bar at the bottom offers "Update from model file" when the
lock is behind the model. What you declared is kept.

On a robot page, a pill at the bottom left says "Engine running", "Engine starting" or "Engine not running". The
engine is the Lockwire program on your computer, not an internet connection. On the start screen the pill shows only
while the engine is starting or down, and the buttons wait until it is ready.

## Read your first Check

The panel opens with a Verdict:

- GO: nothing disagrees.
- GO with notes: nothing is wrong, but read the notes.
- NO-GO: something will not work as built.
- REFUSED: the app could not read the robot. The panel says why.
- Not scored: Lockwire had nothing to compare. These rows are folded under "Not scored", and are not failures.

Under the verdict, each finding is a row. Click one to open it. You see Observed, Expected and Fix. "Show the exact
finding" opens the raw numbers, the path, the source and who checked it. The parts a finding names light up in the
3D view, and clicking a part name jumps to it.

When a finding is about a joint, "Show this pose" turns the 3D robot to the pose where that joint is worst, and "Back
to drawn pose" returns it. The pose is for viewing only and is not saved.

When there is more than one finding, filters appear under Findings. They narrow the list by kind (Violations, Warnings, Not scored, and Advice or Passed torques when the robot has them) and by part.
Findings you accepted earlier sit under "Accepted", never hidden. Every check is explained in
[Every check](checks.md).

## Give it a number to check against

A robot can come back GO and still be unchecked. If so, the count line says: "Locked. Nothing physical compared
yet. Declare the robot's mass or a part's datasheet figure to compare it."

- "Compare with datasheet" (on the verdict) asks for one thing: the "Datasheet weight (kg)" and its Source, a link
  or a few words. Press Compare. The app checks your model against it.
- More > Declare is for anything else. Pick a row, type the Value, say where it came from (Source), say who checked
  it (Checked by), and press Declare. A number with no source is not accepted: the point is that someone can see
  where it came from.

Rows marked "Declare it" on Check take you to the right row. The command-line way is in
[Using Lockwire](users.md).

## Look at your robot

Drag to turn, scroll with two fingers to move, pinch to zoom. If the page looks empty, the bottom right control may say "Show panels": press it. "Hide panels" does the reverse, leaving only the robot. "Fit view" frames the robot. The View menu next to it
hides or isolates the selected part, sees through, shows wireframe or frames and axes, turns to a side (front, left
side, right side and so on), switches Units, and has "Save picture". Cmd+F (or Ctrl+F) opens "Find a part": type the
name of a link, joint, part or wire.

"Graph" at the top right shows the robot as a graph instead. Once a check is chosen, "Only what this check uses"
keeps just the parts that check reads.

## Fix what it found

Design is the tab for changing the robot. The list on the left holds the Parts. "Add part" and "Add shape" put
something new on the robot, "Named sizes" keeps sizes you reuse, and a part can be dropped on a link to place it
(or use "Place on…" and "Edit placement"). "Mass and balance" shows total mass and centre of mass. "Compare
materials" shows what another material would do to mass and torque margin.

The "Pose" fold moves joints with sliders. It is for looking: "Posed for
viewing only. Not saved." Mass, torque and tip-over figures stay at the zero pose, and "Back to zero" resets it.

If a finding is a servo too weak for its joint, the finding offers "Swap" and "Set limit to servo's stall". Swap
opens a list of servos grouped as fit, tight or too weak for the load. Pick one to see the joints above it, and "Use this" writes it. "Set limit to servo's stall" only shows the edit to make in
your model file; the app never writes it. More on this in [Part swap](part-swap.md) and [The parts list](parts.md).

Mistake? Edit > Undo and Edit > Redo (Cmd+Z, or Ctrl+Z) step your edits. They grey out with "Not while the robot
cannot be read" while only a refusal is on screen.

## Plan a move

The Plan tab checks a plan file against the robot: a list of the moves you want, step by step. Click "Choose plan"
to pick one, or "Start a plan" to write one with a single example step to edit. The result says "Plan passes", "Plan
passes with notes" or "Plan fails", and each step reads Pass, Fails or Not scored. The file format is in
[Plan validation](../plan_validation.md).

## The Assistant and the Terminal

The "Assistant" button opens a drawer with two tabs, Assistant and Terminal.

The Assistant is off until you turn it on. It needs your own Anthropic key (the app points to console.anthropic.com to get one). Paste it into "Paste your Anthropic key" and press "Save key and allow for this robot"; later the button just reads "Allow for this robot". The key is kept encrypted on your computer and sent only to Anthropic. Your robot's lockfile is sent to Anthropic with your key.
"Ask about this robot" sends a question. When it suggests a change, you see the exact change, and nothing happens
until you press "Apply"; "Dismiss" drops it. "Turn off for this robot" and "Forget key" undo the setup. Numbers it
could not verify are underlined with dots.

The Terminal tab is a real shell: "This is a real shell on your computer. Commands run as you."

## The data panels

When your robot has the data, a "Panels" button opens more views in the same drawer: Wiring, Overlaps, Controls, Parts
and Power. Parts has "Save CSV". Wiring lets you click one pin, then another, to add a wire. Power shows the load on
each rail, light, typical and worst case.

## Save, export and history

- File > Save a Copy… (Cmd+Shift+S, or Ctrl+Shift+S) keeps a copy of the robot.
- File > Export writes URDF, SDF, MJCF, STL, OBJ, COLLADA, a parts list, a power budget or a report (HTML or PDF).
- More > Docs has three views: Sheets (what each part is and where its numbers came from), Ways (ways to use
  Lockwire) and History.
- History lists saved versions. Write a note under "What changed", press "Save version", and it is kept. Open "Undo or
  go back" to use "Undo the last saved change" or "Go back to an older version".
- File > Reveal Logs shows the app's log file.

## Menus and shortcuts

Help > Lockwire Guides opens the guides written for people, this page among them, with no key and no robot needed.
Help > Keyboard Shortcuts (or the ? key) lists every shortcut. Cmd+K (or Ctrl+K) opens a box: type a command, such as
a screen name, and run it. Cmd+1, 2 and 3 (Ctrl off a Mac) switch between Design, Check and Plan. Shift+A adds a part.

## Test and Run (Lockwire Pro)

Two more tabs, Test and Run, appear only in Lockwire Pro. Test checks numbers recorded from your robot against the
model. Run compares what your robot reports with the model. The free app does not show them.

## What the app cannot do

- It has no Windows version yet.
- It does not compare against one catalog robot by name. That takes a terminal: `lockwire check robot.urdf --model
  ur5e` ([Using Lockwire](users.md)).
- It does not write your plan file for you beyond one example step.
- Running Lockwire in CI, or giving an AI agent the same checks, happens outside the app: see [CI](ci.md) and
  [AI coding agents](agents.md).
- Moving to a newer version: [Upgrading Lockwire](upgrading.md) lists what changes between versions and what to do before you upgrade.
