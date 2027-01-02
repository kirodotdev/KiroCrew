"""A backend spawned with no gateway origin must not silently lose its audit rows.

The spawn omits ``KIROCREW_GATEWAY_ORIGIN`` when no valid port is bound or the gateway
is bound to a specific interface (``apps/gateway_origin.py``). The key mask is applied
to every backend. So a backend is in one of two states, and ``audit_log()`` must land
the row as ``api_access`` in both:

* it has the route origin: ``sel()`` is the route client; or
* it has no origin: the key must not be masked, so the real writer still works.

The key's mask is emulated by a ``SecurityEventLog`` that fails to build, as the real
one does when ``trust/sel_hmac.key`` is hidden.
"""

from __future__ import annotations

from typing import Any

import pytest
from app_backend_helpers import app_env_fixture  # noqa: F401
from test_sel_backend_switch import _install_plain, _spy_spawn

from kiro_crew.apps.audit_sdk import AuditSDK
from kiro_crew.dashboard.token_auth import write_app_secret
from kiro_crew.sel import sel_hmac_key_path

_APP = "plain-app"


class _Writer:
    rows: list[dict[str, Any]] = []

    def __init__(self) -> None:
        pass

    def log_api_access(self, **kw: Any) -> None:
        type(self).rows.append(kw)


class _KeyMasked(_Writer):
    def __init__(self) -> None:
        raise RuntimeError("SEL key too short: trust/sel_hmac.key is masked")


def test_a_failed_key_migration_gives_no_route_and_masks_no_stale_path(
    app_env, tmp_path, monkeypatch
) -> None:
    """A legacy key that did not move stays at the legacy path, and a sibling can move it later.

    The mask would then name a path the key leaves, so the spawn gets neither the route nor a
    mask: the backend keeps the writer and the key it has always had.
    """
    import os

    import kiro_crew.apps.backend as bmod
    from kiro_crew.sel import SecurityEventLog

    _install_plain(tmp_path, _APP)
    write_app_secret(_APP, "per-app-secret")
    legacy = tmp_path / "sel-home" / "sel_hmac.key"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"K" * 32)
    real_replace = os.replace

    def _refuse_the_key_move(src: Any, dst: Any, *a: Any, **kw: Any) -> None:
        if str(src).endswith("sel_hmac.key"):
            raise OSError("read-only file system")
        real_replace(src, dst, *a, **kw)

    monkeypatch.setattr(os, "replace", _refuse_the_key_move)
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    monkeypatch.setattr(SecurityEventLog, "_initialized", False)
    SecurityEventLog(base_dir=legacy.parent, sync=True)  # the migration fails: the key stays put
    assert sel_hmac_key_path() == legacy, "setup: the migration must have failed"
    seen = _spy_spawn(bmod, monkeypatch)  # marker, origin and secret are all present
    captured: dict[str, dict[str, str]] = {}

    def _popen(*_a: Any, **kw: Any) -> None:
        captured["env"] = dict(kw.get("env") or {})
        raise OSError("stop before the real spawn")

    monkeypatch.setattr(bmod.subprocess, "Popen", _popen)
    bmod.start_app_backend(_APP)

    assert captured["env"].get("KIROCREW_GATEWAY_ORIGIN"), "the origin still goes to the app"
    assert "KIROCREW_SEL_ROUTE" not in captured["env"]
    assert str(legacy) not in seen["hidden"] and str(sel_hmac_key_path()) not in seen["hidden"]


def test_audit_log_from_a_backend_with_a_route_but_no_owner_marker_lands_as_a_row(
    app_env, tmp_path, monkeypatch
) -> None:
    """Origin and secret are set, but the token exchange needs the owner-enable marker.

    ``token_auth_tokens.validate_app_secret`` refuses a secret without
    ``host_exec_granted(app)``, so the route is NOT usable. The child still gets the origin
    and its proof as on main, but not ``KIROCREW_SEL_ROUTE``. Masking the key would lose every
    row (and refuse every ``critical`` write), so the key must stay and the row must land.
    """
    import kiro_crew.apps.backend as bmod

    _install_plain(tmp_path, _APP)
    write_app_secret(_APP, "per-app-secret")
    seen = _spy_spawn(bmod, monkeypatch)  # the route's origin and secret would be present
    monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", lambda _n: False)
    captured: dict[str, dict[str, str]] = {}

    def _popen(*_a: Any, **kw: Any) -> None:
        captured["env"] = dict(kw.get("env") or {})
        raise OSError("stop before the real spawn")

    monkeypatch.setattr(bmod.subprocess, "Popen", _popen)
    bmod.start_app_backend(_APP)
    child, masked = captured["env"], str(sel_hmac_key_path()) in seen["hidden"]
    # No marker: no app token, so no route. The child keeps its origin and secret.
    assert child.get("KIROCREW_GATEWAY_ORIGIN") and child.get("KIROCREW_PROXY_SECRET")
    assert "KIROCREW_SEL_ROUTE" not in child and not masked

    for k in (
        "KIROCREW_SPAWNED",
        "KIROCREW_APP_NAME",
        "KIROCREW_PROXY_SECRET",
        "KIROCREW_GATEWAY_ORIGIN",
    ):
        monkeypatch.setenv(k, child[k])
    monkeypatch.delenv("KIROCREW_SEL_ROUTE", raising=False)
    _Writer.rows = []
    monkeypatch.setattr("kiro_crew.sel.SecurityEventLog", _KeyMasked if masked else _Writer)

    AuditSDK(_APP).record("publish", "ok")

    assert [r["operation"] for r in _Writer.rows] == [f"{_APP}.publish"], (
        "audit row lost: key masked=%s, route unusable (no owner-enable marker)" % masked
    )


@pytest.mark.parametrize(
    "bound",
    [
        pytest.param({}, id="no-bound-port"),
        pytest.param(
            {"KIROCREW_BOUND_PORT": "8123", "KIROCREW_BOUND_HOST": "10.1.2.3"},
            id="non-loopback-bound-host",
        ),
    ],
)
def test_audit_log_from_a_backend_with_no_origin_lands_as_an_api_access_row(
    app_env, tmp_path, monkeypatch, bound
) -> None:
    import kiro_crew.apps.backend as bmod

    for var in ("KIROCREW_BOUND_PORT", "KIROCREW_BOUND_HOST"):
        monkeypatch.delenv(var, raising=False)
    for var, value in bound.items():
        monkeypatch.setenv(var, value)
    _install_plain(tmp_path, _APP)
    write_app_secret(_APP, "per-app-secret")
    seen = _spy_spawn(bmod, monkeypatch, route=False)
    captured: dict[str, dict[str, str]] = {}

    def _popen(*_a: Any, **kw: Any) -> None:
        captured["env"] = dict(kw.get("env") or {})
        raise OSError("stop before the real spawn")

    monkeypatch.setattr(bmod.subprocess, "Popen", _popen)
    bmod.start_app_backend(_APP)
    child, masked = captured["env"], str(sel_hmac_key_path()) in seen["hidden"]
    assert "KIROCREW_GATEWAY_ORIGIN" not in child  # the configs under test

    # Become the child: its env, and a log that fails to build when the key is masked.
    for k in ("KIROCREW_SPAWNED", "KIROCREW_APP_NAME", "KIROCREW_PROXY_SECRET"):
        if k in child:
            monkeypatch.setenv(k, child[k])
    monkeypatch.delenv("KIROCREW_GATEWAY_ORIGIN", raising=False)
    _Writer.rows = []
    monkeypatch.setattr("kiro_crew.sel.SecurityEventLog", _KeyMasked if masked else _Writer)

    AuditSDK(_APP).record("publish", "ok")

    assert [r["operation"] for r in _Writer.rows] == [f"{_APP}.publish"], (
        "audit row lost: key masked=%s, no gateway origin" % masked
    )
