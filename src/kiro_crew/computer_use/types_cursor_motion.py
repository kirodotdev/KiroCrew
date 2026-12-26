"""The numbers that shape the cosmetic agent cursor: its path, its settle spring and its sampling.

``cursor_motion`` builds the path from them and the overlay draws it. ``types``
re-exports every name defined here and stays the import path callers use. This module
imports nothing, so it loads the same way on every platform.
"""

from __future__ import annotations

# ── Cursor Motion: the path model (``computer_use.cursor_motion``) ──
# A PURELY COSMETIC fake-cursor animation. It exists so a human watching the
# screen can see WHERE the agent is acting, which is the only affordance that
# makes an unattended desktop action reviewable in real time. It is never on the
# path of a tool's success: every number below shapes pixels and nothing else.
#
# The path is one cubic Bezier from start to end, bowed sideways by a
# perpendicular arc. The arc amount reproduces the reference implementation's
# clamp exactly — ``clamp(distance * 0.22, 28, 110) * curve_scale`` — because the
# feel of the motion is the whole point and those three numbers ARE the feel:
# proportional for a mid-length move, floored so a 20px nudge still visibly
# curves, ceilinged so a cross-screen sweep does not balloon into a semicircle.
CURVE_DISTANCE_RATIO = 0.22
CURVE_AMOUNT_MIN = 28.0
CURVE_AMOUNT_MAX = 110.0
DEFAULT_CURVE_SCALE = 1.0
MAX_CURVE_SCALE = 4.0
# Control-point placement along the chord. The curved form front-loads the first
# handle (0.18/0.10) and pushes the second one nearly to the end (0.80/0.96),
# which is what makes the cursor leave fast and arrive settling rather than
# sweeping a symmetric bow. ``curve_scale == 0`` degenerates to the classic
# thirds placement, i.e. an exactly straight line.
CURVE_C1_ALONG = 0.18
CURVE_C1_ACROSS = 0.10
CURVE_C2_ALONG = 0.80
CURVE_C2_ACROSS = 0.96
STRAIGHT_C1_FRACTION = 1.0 / 3.0
STRAIGHT_C2_FRACTION = 2.0 / 3.0
# The second handle gets less than half the arc offset of the first: the bow
# decays toward the target so the final approach is nearly along the chord.
CURVE_C2_OFFSET_RATIO = 0.48
# Degenerate-input floor. A zero-length delta has no direction and no normal, so
# a naive normalize would divide by zero and every sample would be NaN.
MOTION_EPSILON = 1e-9
MIN_MOTION_DISTANCE = 1.0

# ── Cursor Motion: the settle spring ──
# A critically-ish damped spring on PROGRESS (not on position): progress is
# integrated 0 -> 1 by the spring and then fed through the Bezier, so the cursor
# eases in, coasts, and settles without overshooting its target POSITION even
# though the progress value itself may exceed 1 by a hair.
#
# ``response``/``damping`` are the reference's published pair; stiffness and drag
# are DERIVED (``(2*pi/response)**2``, ``2*damping*sqrt(stiffness)``) rather than
# hardcoded so the two knobs stay the only tunables. The velocity-Verlet
# integrator runs at a fixed 1/240s so a slow frame cannot change the shape of
# the motion — it only changes how many samples are drawn.
SPRING_RESPONSE = 1.4
SPRING_DAMPING_FRACTION = 0.9
SPRING_DT = 1.0 / 240.0
# Ceiling on derived stiffness, so a hand-passed ``response`` near zero cannot
# produce an effectively infinite spring constant (and a NaN on the first step).
SPRING_MAX_STIFFNESS = 28800.0
# Settle test: progress must have REACHED the target and be within this distance
# of it. Both halves matter — the first rejects the rising edge, the second the
# overshoot ring-down. Measured settle time for the constants above is ~1.429s.
SPRING_SETTLE_DISTANCE = 0.01
# Hard bound on the integrator loop, so a pathological configuration terminates.
# 4096 steps at 1/240s is ~17s of simulated time, an order of magnitude past the
# real settle point.
SPRING_MAX_STEPS = 4096
SPRING_FALLBACK_SETTLE_SECS = 1.43

# ── Cursor Motion: sampling ──
# The path is handed to the overlay as a fixed list of points, not as a live
# callback: the overlay is a separate process, so a pre-sampled path means the
# supervisor sends ONE message and the overlay never has to evaluate a Bezier.
DEFAULT_PATH_SAMPLES = 96
MIN_PATH_SAMPLES = 2
MAX_PATH_SAMPLES = 600
# Total travel time. Derived from the spring's own settle time so the visual
# duration and the easing curve cannot drift apart, then clamped: a sub-100ms
# move reads as a teleport, and nothing cosmetic may hold a caller for a second
# and a half beyond the settle point.
MIN_MOVE_DURATION_MS = 100
MAX_MOVE_DURATION_MS = 2000
#: Distance (px) at or above which a move gets the spring's FULL settle time.
#: Below it the duration scales down linearly, because the spring's settle point
#: is distance-INDEPENDENT: without this a 1px nudge animated for the same ~1.4s
#: as a 600px sweep, which reads as a hang rather than as motion. Scaling by
#: distance is what makes a short hop look short.
FULL_SPEED_DISTANCE = 400.0
#: Below this distance the arc is dropped entirely (a straight, brief hop). The
#: arc floor is 28px, so a 1-3px nudge would otherwise loop ~28px out and back —
#: a visible curlicue for a move the eye reads as "it barely went anywhere".
STRAIGHT_MOVE_DISTANCE = 24.0
# Click pulse: one sine half-period per click, matching the reference's 0.16s.
CLICK_PULSE_MS = 160
CLICK_PULSE_GAP_MS = 50
MAX_CLICK_COUNT = 3
# Alpha floor at the peak of a click pulse (1.0 - depth). A dip rather than a
# scale change: scaling the window would re-place the tip anchor every frame.
CLICK_PULSE_DEPTH = 0.55
#: Largest share of a pulse one frame may advance. The dip IS the click, and it
#: is drawn as ``sin(progress * pi)`` -- which is 0 at BOTH progress 0.0 and 1.0.
#: So a frame gap wide enough to jump the whole pulse (a loaded machine, a GC
#: pause, a descheduled thread -- routinely a full pulse on a busy CI runner)
#: renders alpha 1.0 twice and no dip at all: the click silently does not appear.
#: Capping the per-frame advance guarantees at least one sample near the peak,
#: i.e. at least ``ceil(1 / step)`` frames per pulse.
CLICK_PULSE_MAX_STEP = 0.25
