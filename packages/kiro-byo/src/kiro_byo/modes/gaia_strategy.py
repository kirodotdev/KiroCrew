"""Gaia-only task relevant integration fit; no tool actions or grants."""
from __future__ import annotations

_LEVEL = {"v1": 1, "v2": 2, "sv": 3, "ssv": 4}


def integration_fit(form, model, signals, evidence):
    level = _LEVEL[form]
    need = max(0., min(1., float(signals.breadth)))
    tool = bool(signals.tools_available and signals.tools_required and model.tool_use is True)
    # Verified tool compatibility matters only for actual task needs.
    fit = (0.025 * level * (0.5 + 0.5 * need)) if tool else 0.
    reasons = ["Gaia: task-relevant capability integration"] if tool else []
    if level >= 2 and tool and signals.has_image:
        # The router has already enforced visual eligibility; reward combining both.
        fit += 0.012 * (level - 1)
        reasons.append("Gaia: native visual and tool complement")
    if level >= 3 and getattr(evidence, "samples", 0) and getattr(evidence, "confidence", "none") in {"medium", "high"}:
        reliability = max(0., min(1., float(evidence.reliability)))
        fit += 0.02 * (level - 2) * (reliability - 0.5)
        reasons.append("Gaia: observed execution reliability, not intelligence proof")
    return fit, tuple(reasons)
