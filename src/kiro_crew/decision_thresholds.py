"""The thresholds and budgets every decision-model loop reads, in one place.

A loop that asks the decision model while something waits (the browser's step loop
in ``browser_harness.decide`` and ``browser_harness.reflex``, and the desktop
agent's checks as they arrive) asks the same kinds of question: a Noul read through
the yes and no bands, a Choice pick that must carry a least probability, a risk
Noul that stops a move, and a budget on a run. Each band is a judgment about the
model's answers, not about one caller, so it has one value here, and each caller
imports it rather than keeping a copy that could drift.

Pure constants: this module imports nothing, so any caller can import it without
pulling another caller's graph in.
"""

from __future__ import annotations

#: Per-call ceilings on a decision wait. Measured p95 was 177-201 ms for text and
#: 345-363 ms for an image request; each is also capped by ``provider.timeout_ms``.
TEXT_WAIT_S = 0.5
IMAGE_WAIT_S = 0.8
#: What a desktop run may take, from the ask on, to know that the request is one for it. It has
#: room for a connection that has to be opened first.
START_S = 1.2

#: The declared typical answer time a provider must fit to serve a loop that waits
#: :data:`TEXT_WAIT_S` for each answer. Read from the provider's declared
#: ``latency_ms`` (``decisions.provider.Capabilities``), never from its name.
REALTIME_LATENCY_MS = int(TEXT_WAIT_S * 1000)

#: Noul bands: above YES is yes, below NO is no, between is unsure.
YES = 0.7
NO = 0.3
#: The least probability a Choice pick and a Box confidence must carry to be used.
PICK_P_MIN = 0.6
BOX_CONFIDENCE_MIN = 0.6

#: A risk Noul at or above this stops the loop before the action runs.
RISK_STOP = 0.5

#: Budgets on one loop call: steps, wall-clock seconds and decision requests, each
#: as a default and a ceiling. The decisions budget is the hard bound on spend.
MAX_STEPS = 300
DEFAULT_STEPS = 60
MAX_SECONDS = 45.0
DEFAULT_SECONDS = 20.0
DEFAULT_DECISIONS = 600
MAX_DECISIONS = 2000
