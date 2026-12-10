"""Write a toy notch notebook for trying the reader without touching a real one.

Usage: python demo/make_toy_notebook.py DIR

DIR is wiped and rebuilt. Entries are made up, dated relative to today (UTC),
and written in the same file format notch uses: entries/<machine>/YYYY-MM-DD.txt.
The folder is not a git repository, so nothing written there can ever sync.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

MARKER = "A toy notch notebook."
SAM = "sam-laptop-3f2a"
JO = "jo-desk-91c7"

# key, days ago, time (UTC), machine, author, project, type, tags, extra metadata lines, body.
# "@@key" in a body becomes that entry's ID.
# s2 and s4 keep two types that have since merged into others (result, question),
# as the old entries of a real notebook do; they read as finding and todo.
ENTRIES = [
    # sourdough: a person and a small agent keeping a bread log
    ("s1", 17, "09:12", SAM, "sam", "sourdough", "note", "starter, setup", "",
     "Started a new rye starter and named him Clint. 50 g dark rye + 50 g water at 24 °C.\n"
     "Jar marked with tape at the starting level."),
    ("s2", 16, "08:40", SAM, "claude-haiku-5-5", "sourdough", "result", "starter, rise", "",
     "Day 1 rise: +18% in 24 h at 24.1 °C (tape mark to top of dome). Smell: faintly sweet.\n"
     "Follows @@s1"),
    ("s3", 15, "08:55", SAM, "claude-haiku-5-5", "sourdough", "finding", "starter, rise", "",
     "Day 2 rise: +140% in 12 h, collapsed by hour 20. Hooch layer about 3 mm.\n"
     "Probably a bacterial bloom, not yeast yet: the classic false start.\n"
     "Follows @@s2"),
    ("s4", 14, "19:30", SAM, "sam", "sourdough", "question", "starter, feeding", "",
     "Should I switch to 1:2:2 feeds now, or wait out the lull? The internet disagrees with itself."),
    ("s5", 13, "08:10", SAM, "claude-haiku-5-5", "sourdough", "finding", "starter, feeding", "",
     "Answering @@s4 from the log: rise fell to +5% on days 3 and 4, the usual lull after a false start. "
     "Bigger feeds now would dilute the acidity the yeast needs to take over.\n"
     "Recommendation: stay at 1:1:1 twice a day until rise is back above +50%."),
    ("s6", 10, "08:30", SAM, "claude-haiku-5-5", "sourdough", "finding", "starter, rise", "",
     "Day 7: +210% peak at 6 h, holds the dome for 2 h. The starter is active.\n"
     "Follows @@s5"),
    ("s7", 10, "18:02", SAM, "sam", "sourdough", "note", "bake, loaf-1", "",
     "Loaf 1: 75% hydration, 2% salt, 20% starter, 4 h bulk at 25 °C, overnight in the fridge.\n"
     "Dense crumb at the bottom, big holes on top. Tastes great anyway."),
    ("s8", 9, "10:15", SAM, "claude-haiku-5-5", "sourdough", "finding", "bake, crumb", "",
     "Loaf 1 crumb (crumb-1.jpg): big holes under the crust over a dense base usually means "
     "underproofed, not overproofed. Bulk ended at about +30% rise; the usual target is +50 to +75%.\n"
     "Follows @@s7"),
    ("s9", 8, "21:40", SAM, "sam", "sourdough", "todo", "bake, tools", "",
     "Buy a straight-sided container so bulk rise can be measured instead of guessed."),
    ("sd", 6, "09:00", SAM, "claude-haiku-5-5", "sourdough", "digest", "", "covers: {week}",
     "Digest sourdough {week}: the starter works; loaf 1 was underproofed.\n"
     "State:\n"
     "- Starter 'Clint' active since day 7: +210% peak at 6 h (@@s6).\n"
     "Open:\n"
     "- Measure bulk rise in a straight-sided container (@@s9).\n"
     "This week:\n"
     "- The day 3-4 lull was the normal post-bloom dip, not a dead starter (@@s5).\n"
     "- Loaf 1's dense base means underproofed: bulk ended near +30% against a +50-75% target (@@s8)."),
    ("s10", 5, "17:45", SAM, "sam", "sourdough", "finding", "bake, loaf-2", "",
     "Loaf 2: bulk to +60% (measured!) in 5 h 40 min at 24 °C. Open, even crumb, an ear on one side. "
     "Best bread I've made.\n"
     "Follows @@s8"),
    ("s11", 1, "15:20", SAM, "claude-haiku-5-5", "sourdough", "todo", "flour", "",
     "Sam wants to try 20% whole wheat next. It needs about +3% water, since whole wheat absorbs more; "
     "keep the bulk target at +60%."),
    ("s12", 0, "07:50", SAM, "sam", "sourdough", "note", "starter", "",
     "Clint survived a week in the fridge. Two feeds and he's doubling in 7 h again. Resilient guy."),

    # rover: a person and an agent building a small robot
    ("r1", 18, "16:05", JO, "jo", "rover", "note", "motors, setup", "",
     "Chassis assembled: two DC motors on an L298N, an ESP32, a 2S LiPo. "
     "It drives straight for about 40 cm, then veers left."),
    ("r2", 17, "10:30", JO, "claude-sonnet-5-5", "rover", "finding", "motors, calibration",
     "git: rover main@a1c03f2",
     "The left veer is motor mismatch, not wiring: at PWM 180 the left wheel turns 162 rpm and the right 171 rpm "
     "(encoder counts over 10 s). A fixed trim won't hold, because the gap grows from 3% at PWM 120 to 7% at 255.\n"
     "Follows @@r1"),
    ("r3", 16, "11:12", JO, "claude-sonnet-5-5", "rover", "status", "motors, pid",
     "git: rover speed-pid@4d90e1b",
     "Closed-loop wheel speed control (one PI loop per wheel, 50 Hz) is on branch speed-pid. "
     "Tuned on the bench only (kp 0.8, ki 2.0); not tried on the floor yet."),
    ("r4", 15, "18:40", JO, "jo", "rover", "finding", "motors, pid", "",
     "Floor test with speed-pid: a 3 m straight run drifts 4 cm left (was 38 cm). "
     "Slight wobble at the start that settles in about half a second."),
    ("r5", 14, "09:25", JO, "claude-sonnet-5-5", "rover", "finding", "pid", "",
     "The start-up wobble in @@r4 is integral windup while the wheels sit stalled below PWM 60. "
     "Clamping the integrator at ±40 removes it in the bench sim; floor test pending."),
    ("r6", 12, "19:02", JO, "jo", "rover", "finding", "pid", "git: rover main@7be2d10",
     "The clamp works: no wobble, and 3 m drift is down to 3 cm. Merged speed-pid.\n"
     "Follows @@r5"),
    ("r7", 9, "13:30", JO, "claude-sonnet-5-5", "rover", "todo", "sensors", "",
     "Ultrasonic (HC-SR04) or time-of-flight (VL53L1X) for the obstacle stop?\n"
     "- HC-SR04: cheap, wide beam, misreads soft things like the couch.\n"
     "- VL53L1X: narrow beam, 4 m range, I2C, about 4x the price.\n"
     "Jo to decide."),
    ("r8", 8, "20:15", JO, "jo", "rover", "decision", "sensors", "",
     "Going with the VL53L1X; ordered two. Answers @@r7"),
    ("r9", 6, "14:50", JO, "claude-sonnet-5-5", "rover", "finding", "sensors", "git: rover main@c2f81aa",
     "VL53L1X bench test: within 2 cm to 1.5 m on cardboard, within 5 cm on the couch, 33 ms per reading in short mode. "
     "An obstacle stop set at 25 cm halts the rover 21-24 cm from the wall at 0.5 m/s.\n"
     "Follows @@r8"),
    ("r10", 3, "21:05", JO, "jo", "rover", "todo", "battery", "",
     "Add a low-battery cutoff. The LiPo got down to 6.1 V yesterday, which is too low for a 2S pack."),
    ("r11", 2, "10:40", JO, "claude-sonnet-5-5", "rover", "status", "battery", "git: rover battery-cutoff@19ab3e0",
     "Battery cutoff written and unit-tested: stop at 6.6 V, warn at 7.0 V by blinking the LED. "
     "It needs a divider on GPIO 34 before it can run on the rover.\n"
     "For @@r10"),
    ("r12", 0, "18:30", JO, "jo", "rover", "note", "field-test, sensors, battery", "",
     "Hallway run notes (long, sorry).\n"
     "\n"
     "Setup: full pack (8.3 V), speed 0.5 m/s, obstacle stop at 25 cm, battery cutoff wired in with a 10k/3.3k divider.\n"
     "\n"
     "Run 1: straight down the hallway, 9 m. Stopped 23 cm from the end wall. Perfect.\n"
     "Run 2: same, but with the bathroom door half open. It saw the door edge late and stopped at 12 cm. "
     "The narrow beam is the catch: thin edges at an angle barely register.\n"
     "Run 3: carpet runner halfway down. Drift jumped to about 10 cm over 9 m. The PI loop holds speed, "
     "but the carpet adds slip that the encoders can't see.\n"
     "Run 4: the cat. Rover stopped at 24 cm. The cat did not stop. No damage to either party.\n"
     "Run 5: long loop around the living room, about 6 minutes. Battery 8.3 V to 7.4 V. "
     "No warning blink yet, which is right.\n"
     "\n"
     "Things I learned:\n"
     "- One narrow sensor isn't enough for door edges. Maybe a second one angled 20° out on each side?\n"
     "- Carpet drift might need a gyro (we have an MPU-6050 in the drawer).\n"
     "- The divider reads 0.1 V low compared to the multimeter. Calibrate it in firmware?\n"
     "\n"
     "Open questions for next session:\n"
     "1. Two more sensors or a cheap servo sweep?\n"
     "2. Is heading control worth it before the chassis gets a real bumper?\n"
     "3. What should the rover do at low battery: stop where it is, or back up first?\n"
     "\n"
     "Overall: it's starting to feel like a little creature and less like a science project. Follows @@r9 and @@r11"),

    # orbits: a person and an agent playing with an n-body simulation
    ("o1", 18, "20:30", SAM, "sam", "orbits", "note", "setup", "",
     "Starting a small n-body playground: Python, numpy, 2D for now. "
     "Goal: a stable three-body figure-eight to watch."),
    ("o2", 16, "22:10", SAM, "claude-opus-5-5", "orbits", "finding", "integrators", "git: orbits main@0e5d7c4",
     "Energy drift over 100 orbits of a circular two-body test, dt = 0.01:\n"
     "- explicit Euler: +41%\n"
     "- RK4: -0.003%, steady downward trend\n"
     "- leapfrog: ±0.0004%, bounded (oscillates, no trend)\n"
     "Recommend leapfrog: it is symplectic, so the error stays bounded over long runs."),
    ("o3", 15, "21:00", SAM, "sam", "orbits", "decision", "figure-eight", "",
     "Switched to leapfrog. The figure-eight runs! Initial conditions from Chenciner & Montgomery (2000)."),
    ("o4", 12, "11:45", SAM, "claude-opus-5-5", "orbits", "finding", "figure-eight, chaos", "",
     "The figure-eight falls apart after about 140 periods at dt = 0.001. It isn't the integrator: "
     "nudging one initial velocity by 1e-9 moves the breakup by 30 periods. "
     "The orbit is just very sensitive to its starting point.\n"
     "Follows @@o3"),
    ("o5", 11, "22:30", SAM, "sam", "orbits", "todo", "figure-eight", "",
     "Is the figure-eight actually stable, or only stable enough? If it's truly stable, 140 periods feels short."),
    ("o6", 9, "09:05", SAM, "claude-opus-5-5", "orbits", "finding", "figure-eight, chaos", "",
     "On @@o5: the equal-mass figure-eight is linearly stable, but the stable region around it is tiny. "
     "Roundoff alone (about 1e-16 per step) is enough to walk it out of that region over a few hundred periods, "
     "so 140 periods is plausible rather than a bug."),
    ("o7", 7, "16:20", SAM, "claude-opus-5-5", "orbits", "finding", "performance", "git: orbits main@5b2a9f0",
     "Vectorized the force computation with numpy broadcasting: one step with 1,000 bodies went from 410 ms to 9 ms. "
     "Cost: O(n²) memory, 24 MB at n = 1,000."),
    ("o8", 4, "20:50", SAM, "sam", "orbits", "todo", "viz", "",
     "Make the trails fade. After a few orbits they're a permanent spaghetti mess."),
    ("o9", 0, "10:15", SAM, "claude-opus-5-5", "orbits", "status", "viz", "git: orbits main@9c4e1d2",
     "Fading trails are done: alpha decays over 300 steps. Next is 3D, if Sam wants it.\n"
     "Follows @@o8"),
]


def build(root: Path, today: dt.date) -> int:
    if root.exists():
        readme = root / "README.md"
        is_toy = readme.exists() and readme.read_text(encoding="utf-8", errors="replace").startswith(MARKER)
        if any(root.iterdir()) and not is_toy:
            sys.exit(f"{root} is not empty and is not a toy notebook; refusing to replace it")
        shutil.rmtree(root)
    (root / "entries").mkdir(parents=True)
    (root / ".machine-id").write_text(SAM + "\n", encoding="utf-8")
    (root / "README.md").write_text(f"{MARKER} Made by demo/make_toy_notebook.py; safe to delete.\n", encoding="utf-8")

    ids: dict[str, str] = {}
    counters: dict[tuple, int] = defaultdict(int)
    ordered = sorted(ENTRIES, key=lambda entry: (-entry[1], entry[2]))
    for key, days_ago, _time, machine, _author, project, *_rest in ordered:
        date = today - dt.timedelta(days=days_ago)
        counters[(project, date, machine)] += 1
        ids[key] = f"{project}-{date:%Y%m%d}-{machine}-{counters[(project, date, machine)]:03d}"

    files: dict[Path, list[str]] = defaultdict(list)
    for key, days_ago, time, machine, author, project, entry_type, tags, extra, body in ordered:
        date = today - dt.timedelta(days=days_ago)
        week = (date - dt.timedelta(days=7)).strftime("%G-W%V")
        body = re.sub(r"@@(\w+)", lambda match: ids[match.group(1)], body.replace("{week}", week))
        extra = extra.replace("{week}", week)
        lines = ["---", f"[{time}] {author} | {ids[key]} | {project} | {entry_type} | {tags}"]
        if extra:
            lines.append(extra)
        lines.append(body)
        files[root / "entries" / machine / f"{date:%Y-%m-%d}.txt"].append("\n".join(lines) + "\n")

    for path, chunks in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(chunks), encoding="utf-8")
    return len(ordered)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    count = build(Path(sys.argv[1]).expanduser(), dt.datetime.now(dt.timezone.utc).date())
    print(f"wrote {count} toy entries to {sys.argv[1]}")
