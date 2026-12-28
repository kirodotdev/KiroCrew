"""The process recorder for a caller that must neither build it nor wait for it.

The first ``provider.get_recorder()`` of a process builds the recorder on the caller's
thread and holds the provider's lock for the whole build: a config load, the OpenTelemetry
import and the exporters, about 0.1 s on a quiet host. The gateway's latency middleware
runs on the event loop before each response goes out, so the first request of a start
would pay that build, or wait on the lock while another thread pays it.

:func:`recorder_if_built` takes no lock until a build has landed. Before that it answers a
recorder that records nothing and has one worker thread run the ordinary first build, which
reads consent before it writes anything. Every other caller keeps ``get_recorder()``: it
blocks until the recorder exists, which a caller that decides something once from it needs.
"""

from __future__ import annotations

import logging
import threading

from kiro_crew.config.paths import data_home, run_with_data_home
from kiro_crew.metrics import consent_pins, provider, provider_flush
from kiro_crew.metrics.recorder import MetricsRecorder

logger = logging.getLogger(__name__)

#: What a caller records into until the first build lands: nothing.
_NOTHING = MetricsRecorder(None)
#: Held from the start of the worker until its build returned, so one runs at a time.
_first_build = threading.Lock()


def recorder_if_built() -> MetricsRecorder:
    """The live recorder, or one that records nothing while the first build is not done."""
    if provider._ever_built:
        # A recorder exists, or was dropped: neither case builds on this thread.
        return provider.get_recorder()
    if _first_build.acquire(blocking=False):
        # The worker reads the home and the pins seen here, never the environment.
        started = provider_flush.start_tracked(
            threading.Thread(
                target=run_with_data_home,
                args=(data_home(), consent_pins.bind_env_pins(_build)),
                name="kirocrew-telemetry-first-build",
                daemon=True,
            )
        )
        if not started:
            _first_build.release()
    return _NOTHING


def _build() -> None:
    try:
        provider.get_recorder()
    except Exception:  # noqa: BLE001 -- telemetry must never take the process down
        logger.debug("first telemetry build failed; the next request retries", exc_info=True)
    finally:
        _first_build.release()
