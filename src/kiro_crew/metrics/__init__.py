"""KiroCrew telemetry metrics — public API.

OSS-CLEAN: No internal-only dependencies.
"""

from kiro_crew.metrics.schema import (
    MAX_ATTR_COUNT,
    MAX_ATTR_VALUE_LEN,
    NS_APP_PREFIX,
    NS_CORE,
    NS_GENAI,
    redact,
    validate_attrs,
    validate_name,
)


def start_app_event_drain() -> None:
    """Start the app-event drain (``app_events.start``). Never raises, its import included,
    so app telemetry cannot stop the gateway boot that calls it past KIROCREW_READY."""
    try:
        from kiro_crew.metrics import app_events

        app_events.start()
    except Exception:
        import logging

        logging.getLogger(__name__).debug("App telemetry drain not started", exc_info=True)


__all__ = [
    "start_app_event_drain",
    "NS_CORE",
    "NS_GENAI",
    "NS_APP_PREFIX",
    "MAX_ATTR_COUNT",
    "MAX_ATTR_VALUE_LEN",
    "redact",
    "validate_name",
    "validate_attrs",
]
