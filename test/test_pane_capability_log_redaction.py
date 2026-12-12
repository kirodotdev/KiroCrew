"""The pane-relay capability never reaches a log handler.

The remote-crew pane relay (RFC rfc-remote-crew-pane-relay) carries a bearer
capability as the first path segment under ``/instance-pane/``. Every layer in the
request chain logs a path at some point -- the slowloris header guard, the
relay-header strip, the entry gate, the kiro_relay ingress, and the token gate's
own audit lines (``resources=<path>``). Rather than redact at each of those sinks,
:mod:`kiro_crew.log_redaction` masks the capability once in the record-factory shape
pass that wraps every handler, so a sink added later is covered without a change.

Each test here installs the real redacting factory, attaches a capturing handler to
the ACTUAL logger one of those layers uses, logs a capability-bearing line, and
asserts the handler renders ``<pane-capability>`` and never the capability itself.
Every one fails on main by assertion: before this change the factory had no
capability pass, so the raw capability reached the handler.
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew.log_redaction import (
    install_log_redaction,
    redact_log_shapes,
    uninstall_log_redaction,
)

#: A ``token_urlsafe``-shaped capability: the charset the relay mints and the one the
#: mask bounds (``[A-Za-z0-9_-]``). Distinctive enough that a leak is unmistakable.
_CAP = "Zf3_Qk7-pR9sT1uV2wX4yA6bC8dE0gH-iJ_kLmN"
_MASK = "<pane-capability>"

#: The loggers the relay's request path writes through. Names are the module paths
#: each layer passes to ``getLogger(__name__)`` (``token_auth`` names itself the same
#: value). The record factory wraps them all, so the capability mask reaches each.
_SINK_LOGGERS = [
    "kiro_crew.dashboard.slowloris",
    "kiro_crew.dashboard.relay_headers",
    "kiro_crew.dashboard.entry_gate",
    "kiro_crew.dashboard.kiro_relay.ingress",
    "kiro_crew.dashboard.token_auth",
    # aiohttp's HTTP access log: the relay has no access logger of its own, so the
    # floor is what keeps the capability out of the request line it writes.
    "aiohttp.access",
]


class _Capture(logging.Handler):
    """Stores the rendered output of every record it is handed."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@pytest.fixture(autouse=True)
def _redaction_installed():
    """Install the real redacting factory for the test and tear it down after.

    The factory is one process-global slot; ``conftest._restore_log_record_factory``
    restores it after every test, and uninstalling on both sides keeps these tests
    independent of whatever ran before on the worker.
    """
    uninstall_log_redaction()
    install_log_redaction([])
    yield
    uninstall_log_redaction()


def _emit(logger_name: str, msg: str, *args: object) -> str:
    """Log ``msg`` through ``logger_name`` and return the handler's rendered line.

    The line goes through the live record factory at creation, so what the capturing
    handler renders is exactly what any real handler on that logger would write.
    """
    logger = logging.getLogger(logger_name)
    handler = _Capture()
    handler.setFormatter(logging.Formatter("%(message)s"))
    prior_level, prior_prop = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    try:
        logger.info(msg, *args)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(prior_level)
        logger.propagate = prior_prop
    assert handler.lines, "the record never reached the handler"
    return handler.lines[0]


@pytest.mark.parametrize("logger_name", _SINK_LOGGERS)
def test_capability_in_a_path_is_masked_through_each_sink(logger_name: str) -> None:
    """A capability-bearing path logged through any relay sink is masked at the handler."""
    line = _emit(logger_name, "proxying %s to the forward", f"/instance-pane/{_CAP}/index.html")
    assert _CAP not in line
    assert _MASK in line


def test_token_auth_resources_path_line_is_masked() -> None:
    """The token gate's ``resources=<path>`` audit line never carries the capability.

    This is the exact shape ``token_auth`` writes when it denies a request: the
    capability sits in the ``resources=`` value, which the factory must mask.
    """
    line = _emit(
        "kiro_crew.dashboard.token_auth",
        "auth denied method=GET resources=/instance-pane/%s/ reason=expired",
        _CAP,
    )
    assert _CAP not in line
    assert f"resources=/instance-pane/{_MASK}/" in line


def test_capability_with_no_path_tail_is_masked() -> None:
    """A bare ``/instance-pane/<cap>`` with nothing after it still masks.

    The entry gate and the relay route both log the request target before any tail is
    appended, so the end-of-string case must be covered, not only the trailing slash.
    """
    line = _emit("kiro_crew.dashboard.entry_gate", "reached %s", f"/instance-pane/{_CAP}")
    assert _CAP not in line
    assert line.endswith(f"/instance-pane/{_MASK}")


def test_dashboard_log_stream_sink_masks_the_capability() -> None:
    """The dashboard's live log stream calls ``redact_log_shapes`` directly, not the
    filter, so the capability floor must run there too -- a viewer of that stream is
    not the hub owner and must never see the capability."""
    out = redact_log_shapes(f"GET /instance-pane/{_CAP}/x HTTP/1.1")
    assert _CAP not in out
    assert _MASK in out


def test_capability_masks_even_with_shape_redaction_off() -> None:
    """The capability floor runs even when the owner published shape-redaction OFF.

    With ``published_off()`` true the filter returns before the shape passes, so a
    JWT stays visible -- but the capability is a floor that runs BEFORE that early
    return and must still mask. This proves the mask is a floor, not part of the
    LOGS output seam, and it fails on main by assertion (main masks neither).
    """
    from kiro_crew import redaction_seams

    filt = install_log_redaction([])
    token = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln"
    prior = redaction_seams._redaction_off
    redaction_seams._redaction_off = True
    try:
        out = filt.redact(f"path=/instance-pane/{_CAP}/x jwt={token}")
    finally:
        redaction_seams._redaction_off = prior
    assert _CAP not in out
    assert _MASK in out
    # The shape passes are off, so the unrelated JWT is left as written -- the
    # capability mask changed nothing else.
    assert token in out


def test_mask_leaves_a_non_relay_path_unchanged() -> None:
    """A path that only looks adjacent (``/instance-panel/``, ``/instance-pane-x``)
    is not under the relay prefix and must pass through untouched."""
    for path in ("/api/instance-panel/x", "/instance-pane-other/y", "/api/status"):
        assert redact_log_shapes(path) == path


def test_mask_is_idempotent() -> None:
    """Masking an already-masked line is a no-op: the record factory and a direct
    sink both run the pass, so running it twice must not corrupt the line."""
    once = redact_log_shapes(f"/instance-pane/{_CAP}/x")
    assert _CAP not in once
    assert redact_log_shapes(once) == once


def test_a_capability_ending_in_dash_is_fully_masked() -> None:
    """A token_urlsafe capability can end in ``-``; the whole segment must mask with
    no dangling character. A charset-consuming pattern left a trailing ``-`` behind."""
    out = redact_log_shapes("/instance-pane/abcDEF-/app.js")
    assert out == f"/instance-pane/{_MASK}/app.js"
