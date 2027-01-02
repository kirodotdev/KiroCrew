"""The origins this gateway is served on, as the managed browser's gate reads them.

Read through ``browser_ops._own_origins``, the name the routes and the app SDK use.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.browser_harness import url_gate


def _own_origins(caller: Any) -> tuple[str, ...]:
    """The origins this gateway is served on, copied for the worker-thread gate: the
    route request's live ``app["allowed_origins"]`` and the trusted front's origins,
    which are kept out of that set and are this dashboard all the same.

    A ``browser_ops.GatewayCaller`` (an app's trusted in-gateway code) has none of
    the first. It is held to the trusted front's origins when it names the gateway's
    Application (``http_app``), and to none when it does not. No listed local
    preview stands for a front origin (:class:`url_gate.NeverLocal`).
    """
    app = getattr(caller, "app", None)
    if app is None:
        app = getattr(caller, "http_app", None)
        return _front_origins(app) if callable(getattr(app, "get", None)) else ()
    return (*(app.get("allowed_origins") or ()), *_front_origins(app))


def _front_origins(app: Any) -> tuple[str, ...]:
    from kiro_crew.dashboard.origin import trusted_front_origins

    return tuple(url_gate.NeverLocal(origin) for origin in trusted_front_origins(app))
