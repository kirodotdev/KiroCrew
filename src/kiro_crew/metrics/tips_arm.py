"""The daily ``kirocrew.tips.arm`` point: which arm of the tip rotation this install is in.

The daily app-presence pass (``metrics/app_present.py``) calls :func:`record` beside its
app rows, so the point rides the same export confirmation and day stamp. One point per
install per UTC day says how many installs are in each arm, whether or not they were
shown a tip, so the tip reactions can be divided by the installs of their arm
(``tips_rotation`` assigns the arm). The arm is fixed for an install, so any one point
in a window classifies it.
"""

from __future__ import annotations

import logging

from kiro_crew.metrics import feature_usage

logger = logging.getLogger(__name__)


def record() -> bool:
    """Record this install's arm point; whether it was emitted. Never raises.

    Reads config and the install id: call off the event loop.
    """
    try:
        from kiro_crew import tips_rotation
        from kiro_crew.config.loader import KiroCrewConfig

        rotation_on = KiroCrewConfig.load().dashboard.tips_rotation is True
        feature_usage.record_tips_arm(tips_rotation.current_arm(rotation_on))
        return True
    except Exception:
        logger.debug("tips arm point failed", exc_info=True)
        return False
