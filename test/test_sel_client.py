"""The app backend's client for the gateway's ``_sel`` route, end to end.

``test_sel_routes.py`` pins the route with real app tokens. These tests put the
backend side on the other end of it: a client that holds only the per-app secret
reaches the log through the real route and the real token exchange, and no SEL key
is read or created in the backend.
"""

# flake8: noqa: F811  -- ``rec`` is a fixture imported from test_sel_routes
from __future__ import annotations

import asyncio
import http.client
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_sel_routes import (  # noqa: F401  (``rec`` is the route tests' fixture)
    _A,
    _CLOCK,
    _SECRET_OPERATIONS,
    no_part_of,
    rec,
)

from kiro_crew.apps import protected_app_state, sel_routes
from kiro_crew.dashboard import token_auth
from kiro_crew.dashboard.handlers.core import api_app_token
from kiro_crew.sel import sel as _real_sel  # the ``rec`` fixture replaces ``kiro_crew.sel.sel``
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_SETTLE_SECS = 30.0
_LOGGER = "kiro_crew.apps.sel_client"


def settle(backend: Any) -> None:
    """Wait, bounded, until the sender has finished every queued row; fail by name if not."""
    backend._wait_for_queue(_SETTLE_SECS)
    assert not backend._queue.unfinished_tasks, "the route client's sender did not finish its rows"


def _joined(thread: Any) -> None:
    """Join *thread* within a bound and assert it ended: a hang is a failure, not a timeout."""
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert not thread.is_alive(), "the thread did not exit"


@pytest.fixture
def gateway(rec, tmp_path, monkeypatch):
    """The real route and token exchange; the owner-enable marker is faked."""
    _CLOCK.now += 1.0  # the exchange mints under ``rec``'s clock, strictly after the app record
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    protected_app_state.write_secret(_A, "per-app-secret")
    monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", lambda _n: True)
    app = web.Application(middlewares=[token_auth.token_auth_middleware()])
    sel_routes.register_sel_routes(app)
    app.router.add_post("/api/apps/{name}/token", api_app_token)
    return app


@pytest.mark.asyncio
async def test_selclient_writes_through_the_route_with_no_key_in_the_backend(
    gateway, rec, tmp_path
) -> None:
    from kiro_crew.apps import sel_client  # imported here: the module is new in this change

    async with TestClient(TestServer(gateway)) as client:
        origin = str(client.make_url("")).rstrip("/")
        backend = sel_client.SelClient(_A, origin, "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access, operation="x.y", outcome="ok", critical=True
        )
        with pytest.raises(sel_client.SelClientError):
            bad = sel_client.SelClient(_A, origin, "wrong-secret")
            await asyncio.to_thread(bad.log_api_access, operation="x", outcome="ok", critical=True)
    ours = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x.y"]
    assert [kw["caller"] for kw in ours] == [f"app:{_A}"]
    assert not [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x"]  # wrong secret
    assert not (tmp_path / "home" / "trust" / "sel_hmac.key").exists()
    source = Path(sel_client.__file__).read_text(encoding="utf-8")
    assert "sel_hmac" not in source and "SecurityEventLog" not in source


@pytest.mark.asyncio
async def test_a_spawned_backends_sel_write_reaches_the_log_with_no_key_in_the_process(
    gateway, rec, monkeypatch
) -> None:
    """What a builtin backend does: ``sel().log_api_access(caller=..., source=...)``."""
    key_holder_calls: list[str] = []

    class _KeyHolder:
        """Stands in for ``SecurityEventLog``: any use means the process holds the key."""

        def __init__(self) -> None:
            key_holder_calls.append("built")

        def log_api_access(self, **_kw: Any) -> None:
            key_holder_calls.append("wrote")

    monkeypatch.setattr("kiro_crew.sel.SecurityEventLog", _KeyHolder)
    async with TestClient(TestServer(gateway)) as client:
        monkeypatch.setenv("KIROCREW_SPAWNED", "1")
        monkeypatch.setenv("KIROCREW_APP_NAME", _A)
        monkeypatch.setenv("KIROCREW_GATEWAY_ORIGIN", str(client.make_url("")).rstrip("/"))
        monkeypatch.setenv("KIROCREW_PROXY_SECRET", "per-app-secret")
        monkeypatch.setenv("KIROCREW_SEL_ROUTE", "1")
        await asyncio.to_thread(
            _real_sel().log_api_access,
            caller="core:somebody-else",
            source="dashboard",
            operation="x.y",
            outcome="ok",
            critical=True,
        )
    assert key_holder_calls == []
    # The token exchange writes its own app rows (first mint), so pick this write out.
    ours = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x.y"]
    assert [(kw["caller"], kw["source"]) for kw in ours] == [(f"app:{_A}", "app")]


@pytest.mark.asyncio
async def test_a_backends_tool_invocation_becomes_an_app_tool_row(gateway, rec) -> None:
    """The call the builtin backends make today; every gateway-only field is dropped."""
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_tool_invocation,
            session_key="someone-elses-session",
            agent="kirocrew",
            source="dashboard",
            tool_name="Git Push!",
            tool_kind="subprocess",
            outcome="failure",
            request_id=7,
            downstream_service="x",
            error="boom",
            metadata={"rc": 1},
            critical=True,
        )
    ours = [kw for _n, kw in rec.app_rows() if kw["operation"].startswith(f"{_A}.tool.")]
    assert [
        (kw["caller"], kw["source"], kw["operation"], kw["outcome"], kw["error"]) for kw in ours
    ] == [(f"app:{_A}", "app", f"{_A}.tool.git_push_", "failure", "boom")]
    # The request id, downstream service, tool kind and metadata survive as redacted
    # resource details: the classification the local writer records is not lost.
    assert ours[0]["resources"] == "request_id=7 downstream_service=x tool_kind=subprocess rc=1"
    assert not [name for name, _kw in rec.rows if name != "log_api_access"]


_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop"
_PAT = (
    "github_pat_11ABCDEFG0aBcDeFgHiJkL_"
    "aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789aBcDeFgHiJkLmNoPqRsTuVw"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("secret", [_JWT, _PAT])
async def test_client_tool_name_is_redacted_before_lowercase(gateway, rec, secret) -> None:
    """Lower-casing first would turn ``eyJ`` into ``eyj`` and hide the token from redaction."""
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import async_wait_until

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_tool_invocation, tool_name=f"deploy {secret}", outcome="ok", critical=True
        )
        await async_wait_until(lambda: bool(rec.app_rows()))
    (row,) = rec.app_rows()
    stored = row[1]["operation"]
    assert stored.startswith(f"{_A}.tool.deploy_") and "\n" not in stored
    assert secret.lower() not in stored.lower()
    assert secret[:16].lower() not in stored.lower()


@pytest.mark.asyncio
async def test_a_builtins_existing_mixed_case_operation_lands_with_a_critical_write(
    gateway, rec
) -> None:
    """md-notebook's auto-sync audit row is ``critical``: refusing it would block the setting."""
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access,
            operation="md_notebook.settings.autoSync",
            outcome="enabled",
            critical=True,
        )
    assert [kw["operation"] for _n, kw in rec.app_rows() if "autoSync" in kw["operation"]] == [
        f"{_A}.md_notebook.settings.autoSync"
    ]


@pytest.mark.asyncio
async def test_the_client_does_not_use_a_system_proxy(gateway, rec, monkeypatch) -> None:
    """The secret and the token go to the gateway, never to a proxy from the environment."""
    from kiro_crew.apps import sel_client

    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:1")  # nothing listens: a proxied call fails
    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access, operation="x.proxy", outcome="ok", critical=True
        )
    assert [kw["caller"] for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x.proxy"] == [
        f"app:{_A}"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("critical", [False, True])
@pytest.mark.parametrize("field", ["resources", "error", "outcome"])
async def test_an_oversized_field_is_redacted_then_clipped_and_the_row_is_not_dropped(
    gateway, rec, field, critical
) -> None:
    """20,000 characters would pass the route's 16 KiB body cap (a 413, row lost)."""
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import async_wait_until

    # A key straddling the clip point: clipping before redaction would leave its prefix.
    huge = "x" * 489 + " AKIAIOSFODNN7EXAMPLE " + "y" * 20_000
    kwargs: dict[str, Any] = {"operation": "x.big", "outcome": "ok", "critical": critical}
    kwargs[field] = huge
    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(lambda: backend.log_api_access(**kwargs))
        await async_wait_until(
            lambda: any(kw["operation"] == f"{_A}.x.big" for _n, kw in rec.app_rows())
        )
        await asyncio.to_thread(settle, backend)
    (row,) = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x.big"]
    assert len(row[field]) <= 500
    assert "AKIA" not in row[field]


@pytest.mark.asyncio
async def test_a_critical_row_lands_after_the_rows_queued_before_it(
    gateway, rec, monkeypatch
) -> None:
    """A queued row still being sent must not be overtaken by a later critical write."""
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        real_send = backend._send
        real_wait_for_queue = backend._wait_for_queue
        release = threading.Event()

        def held_first(body: dict[str, Any]) -> None:
            if body["kwargs"]["operation"] == "x.first":
                # the queued row is still in flight when the critical one starts
                assert release.wait(5), "the critical write never started"
            real_send(body)

        def release_first_then_wait(budget: float, **kwargs: Any) -> bool:
            release.set()
            return real_wait_for_queue(budget, **kwargs)

        monkeypatch.setattr(backend, "_send", held_first)
        monkeypatch.setattr(backend, "_wait_for_queue", release_first_then_wait)
        await asyncio.to_thread(backend.log_api_access, operation="x.first", outcome="ok")
        await asyncio.to_thread(
            backend.log_api_access, operation="x.second", outcome="ok", critical=True
        )
    assert [kw["operation"] for _n, kw in rec.app_rows()] == [f"{_A}.x.first", f"{_A}.x.second"]


@pytest.mark.asyncio
async def test_a_row_of_astral_characters_fits_the_routes_body_cap(gateway, rec) -> None:
    """Three 500-character fields are 18 KiB as ``\\uXXXX`` escapes but 6 KiB as UTF-8."""
    from kiro_crew.apps import sel_client

    astral = "\U0001f600" * 500
    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        # critical: a refused row (a 413 from the cap) would raise here
        await asyncio.to_thread(
            backend.log_api_access,
            operation="x.astral",
            outcome=astral,
            resources=astral,
            error=astral,
            critical=True,
        )
    (row,) = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x.astral"]
    assert (row["outcome"], row["resources"], row["error"]) == (astral, astral, astral)


@pytest.mark.asyncio
async def test_a_lone_surrogate_in_a_field_lands_and_does_not_raise(gateway, rec) -> None:
    """A path read with surrogateescape holds one; it is replaced, never an encode error."""
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access,
            operation="x.surrogate",
            outcome="ok",
            resources="a\udc80b",
            critical=True,
        )
    (row,) = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x.surrogate"]
    assert row["resources"] == "a?b"


@pytest.mark.asyncio
@pytest.mark.parametrize("critical", [False, True])
@pytest.mark.parametrize(
    ("operation", "stored"),
    [
        ("Publish Doc", "Publish_Doc"),
        ("a\nb\x00c\x1b[31md", "a_b_c__31md"),
        ("x" * 300, "x" * 64),
        ("", "unnamed"),
    ],
)
async def test_an_operation_is_normalized_and_the_row_is_kept(
    gateway, rec, critical, operation, stored
) -> None:
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import async_wait_until

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access, operation=operation, outcome="ok", critical=critical
        )
        await async_wait_until(lambda: bool(rec.app_rows()))
        await asyncio.to_thread(settle, backend)
    assert [kw["operation"] for _n, kw in rec.app_rows()] == [f"{_A}.{stored}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("critical", [False, True])
@pytest.mark.parametrize(("operation", "secret"), _SECRET_OPERATIONS)
async def test_a_credential_in_the_operation_is_redacted_before_it_is_normalized(
    gateway, rec, critical, operation, secret
) -> None:
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import async_wait_until

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access, operation=operation, outcome="ok", critical=critical
        )
        await async_wait_until(lambda: bool(rec.app_rows()))
        await asyncio.to_thread(settle, backend)
    (row,) = rec.app_rows()
    stored = row[1]["operation"]
    assert no_part_of(secret, stored)
    assert stored.startswith(f"{_A}.") and "\n" not in stored


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("Publish Doc", "Publish_Doc"),
        ("a\nb\tc\x7fd", "a_b_c_d"),
        ("keep.this-1_ok", "keep.this-1_ok"),
        ("y" * 65, "y" * 64),
        ("", "unnamed"),
    ],
)
def test_normalize_operation(raw, stored) -> None:
    from kiro_crew.apps import sel_client

    assert sel_client.normalize_operation(raw) == stored


def test_an_unsupported_method_warns_once_and_does_not_raise(caplog) -> None:
    """A gateway-only writer (not decision/degraded): say so, never an AttributeError."""
    from kiro_crew.apps import sel_client

    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    for _ in range(3):
        backend.log_sel_rotation(segment="a")
    backend.log_something_else(reason="y")
    warned = [
        r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and r.name == _LOGGER
    ]
    assert len(warned) == 2
    assert "log_sel_rotation" in warned[0] and "log_something_else" in warned[1]
    with pytest.raises(AttributeError):
        backend._private  # noqa: B018 -- only public writer names are swallowed


def _spy_critical_flags(backend: Any) -> list[bool]:
    """The ``critical`` flag the client puts on each row it posts (the route may add its own)."""
    sent: list[bool] = []
    real_post = backend._post

    def spy(path: str, body: Any, headers: Any, **kwargs: Any) -> Any:
        if path.startswith("/_sel"):
            sent.append(bool(body["kwargs"].get("critical", False)))
        return real_post(path, body, headers, **kwargs)

    backend._post = spy
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize("critical", [False, True])
async def test_a_governance_decision_becomes_an_app_attributed_api_access_row(
    gateway, rec, critical
) -> None:
    """The boot permission decisions of Dev Fleet / File Explorer / Workflows leave a row."""
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import async_wait_until

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        sent = _spy_critical_flags(backend)
        await asyncio.to_thread(
            lambda: backend.log_governance_decision(
                session_key="someone-elses",
                agent="kirocrew",
                tool_name="app_select",
                scope="app",
                item="/x/ AKIAIOSFODNN7EXAMPLE ",
                outcome="denied",
                rule="r1",
                layer="L2",
                reason="not selectable",
                critical=critical,
            )
        )
        await async_wait_until(
            lambda: any(kw["operation"] == f"{_A}.governance.decision" for _n, kw in rec.app_rows())
        )
        await asyncio.to_thread(settle, backend)
    name, row = [
        (n, kw) for n, kw in rec.app_rows() if kw["operation"] == f"{_A}.governance.decision"
    ][0]
    assert name == "log_api_access" and row["caller"] == f"app:{_A}" and row["outcome"] == "denied"
    assert all(part in row["resources"] for part in ("app_select", "r1", "L2", "not selectable"))
    assert "AKIA" not in row["resources"]  # the details go through the writer's redactor
    assert sent == [critical]
    assert not [n for n, _kw in rec.rows if n != "log_api_access"]  # no new event kind


@pytest.mark.asyncio
async def test_a_governance_degraded_becomes_an_app_attributed_api_access_row(gateway, rec) -> None:
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import async_wait_until

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            lambda: backend.log_governance_degraded(
                session_key="s", chokepoint="spawn_gate", scope="app", reason="boom"
            )
        )
        await async_wait_until(
            lambda: any(kw["operation"] == f"{_A}.governance.degraded" for _n, kw in rec.app_rows())
        )
        await asyncio.to_thread(settle, backend)
    (row,) = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.governance.degraded"]
    assert row["outcome"] == "failed_open" and "spawn_gate" in row["resources"]


@pytest.mark.asyncio
async def test_a_governance_decision_is_redacted_by_the_platform_redactor(gateway, rec) -> None:
    """The tool name, item and reason pass the redactor the caller supplies, then the writer's."""
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            lambda: backend.log_governance_decision(
                session_key="s",
                tool_name="run tool-secret-1",
                item="item tool-secret-2",
                outcome="denied",
                reason="why tool-secret-3",
                redact=lambda text: text.replace("tool-secret", "[R]"),
                critical=True,
            )
        )
    (row,) = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.governance.decision"]
    assert "tool-secret" not in row["resources"] and row["resources"].count("[R]") == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_closed", [False, True])
async def test_only_a_fail_closed_degraded_event_is_a_critical_row(
    gateway, rec, failed_closed
) -> None:
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        sent = _spy_critical_flags(backend)
        await asyncio.to_thread(
            lambda: backend.log_governance_degraded(
                chokepoint="admission_policy_load", failed_closed=failed_closed
            )
        )
        await asyncio.to_thread(settle, backend)
    (row,) = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.governance.degraded"]
    assert sent == [failed_closed]


@pytest.mark.asyncio
async def test_a_retried_row_is_written_once(gateway, rec) -> None:
    """The response is lost after the gateway wrote the row: the retry is dropped by id."""
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        real_post = backend._post
        lost: list[int] = []

        def post_then_lose_the_first_answer(path, body, headers, **kw):
            result = real_post(path, body, headers, **kw)
            if path.startswith("/_sel") and not lost:
                lost.append(1)
                raise sel_client.SelClientError("connection closed before the answer")
            return result

        backend._post = post_then_lose_the_first_answer  # type: ignore[method-assign]
        await asyncio.to_thread(backend.log_api_access, operation="x.once", outcome="ok")
        await asyncio.to_thread(settle, backend)
    assert lost == [1]
    assert len([kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x.once"]) == 1


@pytest.mark.asyncio
async def test_log_api_access_takes_the_app_keyword_and_ignores_it(gateway, rec) -> None:
    """Shared code passes ``app=``; the gateway names the app from the token, not the body."""
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access, operation="x.app", outcome="ok", app="someone-else"
        )
        await asyncio.to_thread(settle, backend)
    (row,) = [kw for _n, kw in rec.app_rows() if kw["operation"] == f"{_A}.x.app"]
    assert row["caller"] == f"app:{_A}"


@pytest.mark.parametrize("category", ["tool", "security", "governance"])
def test_only_the_sdk_prefixed_entry_loses_the_app_prefix(category) -> None:
    """In an app named like a category, the category of an internal row is not stripped."""
    from kiro_crew.apps import sel_client

    backend = sel_client.SelClient(category, "http://127.0.0.1:1", "per-app-secret")
    sent: list[str] = []
    backend._submit = lambda _m, kwargs, *_a: sent.append(kwargs["operation"])  # type: ignore[method-assign]

    backend.log_api_access(operation=f"{category}.publish", outcome="ok")  # the SDK's own name
    backend.log_tool_invocation(tool_name="publish", outcome="ok")
    backend.log(
        sel_client.SecurityEvent(
            event_id="e",
            timestamp="t",
            event_type="x",
            caller_identity="",
            agent="a",
            source="s",
            operation="",
            outcome="ok",
        )
    )
    backend.log_governance_decision(session_key="s", tool_name="t", outcome="denied")

    assert sent == ["publish", "tool.publish", "security.x", "governance.decision"]


def test_close_sends_stops_and_unregisters_the_sender(monkeypatch) -> None:
    from kiro_crew.apps import sel_client

    hooks: list[tuple[str, Any]] = []
    monkeypatch.setattr(sel_client.atexit, "register", lambda fn: hooks.append(("on", fn)))
    monkeypatch.setattr(sel_client.atexit, "unregister", lambda fn: hooks.append(("off", fn)))
    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    sent: list[Any] = []
    backend._send = sent.append  # type: ignore[method-assign]
    backend.log_api_access(operation="x.one", outcome="ok")
    worker = None
    wait_until(lambda: backend._worker is not None)
    worker = backend._worker

    backend.close()

    assert len(sent) == 1  # drained first
    assert worker is not None and not worker.is_alive()
    assert backend._worker is None
    assert hooks == [("on", backend.flush_at_exit), ("off", backend.flush_at_exit)]


def test_the_test_reset_stops_the_senders_of_clients_it_never_cached(monkeypatch) -> None:
    from conftest_resets_sel_client import _settle_and_forget_sel_route_clients

    from kiro_crew.apps import sel_client

    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    backend._send = lambda _body: None  # type: ignore[method-assign]
    backend.log_api_access(operation="x.one", outcome="ok")
    wait_until(lambda: backend._worker is not None)
    worker = backend._worker

    _settle_and_forget_sel_route_clients()

    assert worker is not None and not worker.is_alive()


@pytest.mark.asyncio
async def test_many_rows_create_one_gateway_session(gateway, rec, monkeypatch) -> None:
    """The first row's link token is exchanged for a session; later rows ride that session."""
    from kiro_crew.apps import sel_client
    from kiro_crew.dashboard import token_auth

    sessions: list[str] = []
    real_bind = token_auth.bind_token_peer
    monkeypatch.setattr(
        token_auth,
        "bind_token_peer",
        lambda token, *a, **kw: (sessions.append(token), real_bind(token, *a, **kw))[1],
    )
    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        for i in range(5):
            await asyncio.to_thread(
                backend.log_api_access, operation=f"x.row{i}", outcome="ok", critical=True
            )
    rows = [kw["operation"] for _n, kw in rec.app_rows() if kw["operation"].startswith(f"{_A}.x.")]
    assert rows == [f"{_A}.x.row{i}" for i in range(5)]
    assert len(sessions) == 1


@pytest.mark.asyncio
async def test_a_refused_session_is_dropped_and_the_row_is_sent_again_once(gateway, rec) -> None:
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access, operation="x.first", outcome="ok", critical=True
        )
        assert backend._cookie
        backend._cookie = "mc_token_1=not-a-session"  # a session the gateway does not accept
        await asyncio.to_thread(
            backend.log_api_access, operation="x.second", outcome="ok", critical=True
        )
        assert backend._cookie and backend._cookie != "mc_token_1=not-a-session"
    rows = [kw["operation"] for _n, kw in rec.app_rows() if kw["operation"].startswith(f"{_A}.x.")]
    assert rows == [f"{_A}.x.first", f"{_A}.x.second"]


@pytest.mark.asyncio
async def test_a_valid_session_is_used_before_the_link_is_minted_again(gateway, rec) -> None:
    """A token older than its cache age costs no mint while the session cookie still works."""
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        await asyncio.to_thread(
            backend.log_api_access, operation="x.first", outcome="ok", critical=True
        )
        cookie, token = backend._cookie, backend._token
        assert cookie and token
        backend._minted -= sel_client._TOKEN_MAX_AGE + 1  # the cached link is now too old
        paths: list[str] = []
        real_post = backend._post

        def _spy(path: str, *args: Any, **kwargs: Any) -> Any:
            paths.append(path.split("?")[0])
            return real_post(path, *args, **kwargs)

        backend._post = _spy  # type: ignore[method-assign]
        await asyncio.to_thread(
            backend.log_api_access, operation="x.second", outcome="ok", critical=True
        )
    assert paths == ["/_sel"]  # no /token mint
    assert backend._cookie == cookie and backend._token == token
    rows = [kw["operation"] for _n, kw in rec.app_rows() if kw["operation"].startswith(f"{_A}.x.")]
    assert rows == [f"{_A}.x.first", f"{_A}.x.second"]


def test_the_sender_registers_an_exit_drain_once(monkeypatch) -> None:
    from kiro_crew.apps import sel_client

    registered: list[Any] = []
    monkeypatch.setattr(sel_client.atexit, "register", registered.append)
    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    backend._send = lambda _body: None  # type: ignore[method-assign]  # nothing is sent
    backend._enqueue({"method": "log_api_access", "kwargs": {"operation": "x", "outcome": "ok"}})
    backend._enqueue({"method": "log_api_access", "kwargs": {"operation": "y", "outcome": "ok"}})
    assert registered == [backend.flush_at_exit]
    settle(backend)  # settle: no worker work outlives the test


def test_a_sender_that_failed_to_start_is_started_by_the_next_row(monkeypatch) -> None:
    """A ``start()`` that raises (no thread left) must not leave every later row unsent."""
    from kiro_crew.apps import sel_client

    real_start, starts = threading.Thread.start, [0]

    def _start_once_failing(thread: threading.Thread) -> None:
        starts[0] += 1
        if starts[0] == 1:
            raise RuntimeError("can't start new thread")
        real_start(thread)

    monkeypatch.setattr(sel_client.atexit, "register", lambda _fn: None)
    monkeypatch.setattr(sel_client.threading.Thread, "start", _start_once_failing)
    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    sent: list[Any] = []
    backend._send = sent.append  # type: ignore[method-assign]
    row = {"method": "log_api_access", "kwargs": {"operation": "x", "outcome": "ok"}}
    with pytest.raises(RuntimeError):
        backend._enqueue(row)
    assert backend._worker is None
    backend._enqueue(row)
    settle(backend)  # both rows are sent by the sender the second row started
    assert starts[0] == 2 and len(sent) == 2


@pytest.mark.asyncio
async def test_the_exit_drain_sends_what_is_queued(gateway, rec, caplog) -> None:
    from kiro_crew.apps import sel_client

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        backend.log_api_access(operation="x.queued", outcome="ok")  # queued, not critical
        await asyncio.to_thread(backend.flush_at_exit, 5.0)
    assert [kw["operation"] for _n, kw in rec.app_rows() if kw["operation"].endswith("queued")] == [
        f"{_A}.x.queued"
    ]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING and r.name == _LOGGER]


def test_the_exit_drain_is_bounded_and_counts_what_it_could_not_send(caplog) -> None:
    from kiro_crew.apps import sel_client

    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    gate = threading.Event()
    backend._send = lambda _body: wait_until(gate.is_set)  # type: ignore[method-assign]
    for i in range(3):  # the worker holds the first inside _send, two wait: exactly 3 pending
        backend.log_api_access(operation=f"x.lost{i}", outcome="ok")
    backend.flush_at_exit(0.3)
    warned = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    gate.set()
    settle(backend)  # settle: the worker finishes before the test (and its caplog) ends
    assert [m for m in warned if "not sent at exit" in m] == [
        f"app {_A}: 3 audit row(s) not sent at exit"
    ]


@pytest.mark.asyncio
async def test_a_truncated_token_response_does_not_kill_the_sender(gateway, rec, monkeypatch):
    """``IncompleteRead`` is an ``HTTPException``, not an ``OSError``: it must be a retry."""
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import async_wait_until

    real, calls = sel_client.loopback_urlopen, [0]

    class _Cut:
        status = 200

        def __enter__(self) -> _Cut:
            return self

        def __exit__(self, *_a: object) -> bool:
            return False

        def read(self) -> bytes:
            raise http.client.IncompleteRead(b"par")

    def _flaky(req: Any, timeout: float) -> Any:
        calls[0] += 1
        return _Cut() if calls[0] == 1 else real(req, timeout=timeout)

    monkeypatch.setattr(sel_client, "loopback_urlopen", _flaky)
    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        backend.log_api_access(operation="x.first", outcome="ok")
        await async_wait_until(
            lambda: any(kw["operation"] == f"{_A}.x.first" for _n, kw in rec.app_rows())
        )
        backend.log_api_access(operation="x.later", outcome="ok")  # the sender is still alive
        await async_wait_until(
            lambda: any(kw["operation"] == f"{_A}.x.later" for _n, kw in rec.app_rows())
        )
        await asyncio.to_thread(settle, backend)  # the sender is done before the server closes


@pytest.mark.asyncio
async def test_an_unexpected_error_on_one_row_does_not_end_the_sender(gateway, rec, caplog):
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import async_wait_until

    async with TestClient(TestServer(gateway)) as client:
        backend = sel_client.SelClient(_A, str(client.make_url("")).rstrip("/"), "per-app-secret")
        real, first = backend._send, [True]

        def _send(body: dict[str, object]) -> None:
            if first:
                first.pop()
                raise RuntimeError("not a transport error")
            real(body)

        backend._send = _send  # type: ignore[method-assign]
        backend.log_api_access(operation="x.bad", outcome="ok")
        backend.log_api_access(operation="x.good", outcome="ok")
        await async_wait_until(
            lambda: any(kw["operation"] == f"{_A}.x.good" for _n, kw in rec.app_rows())
        )
        await asyncio.to_thread(settle, backend)  # the sender is done before the server closes
    assert any(r.levelno >= logging.WARNING and _A in r.getMessage() for r in caplog.records)


_FORK_PROBE = r"""
import json, os, subprocess, sys

from kiro_crew.apps import sel_client

seen = []


class _Resp:
    status = 204
    headers = None

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return b'{"token": "link-token"}'


def fake_urlopen(req, timeout=None):
    seen.append((os.getpid(), req.full_url.split("/api/apps/")[1].split("?")[0]))
    return _Resp(req.full_url)


sel_client.loopback_urlopen = fake_urlopen
parent = sel_client.from_env()
assert parent is not None
parent._token, parent._cookie = "parent-token", "mc_token_1=parent-session"
parent._minted = __import__("time").monotonic()

out = {}
r, w = os.pipe()
pid = os.fork()
if pid == 0:
    os.close(r)
    client = sel_client.from_env()
    fresh = client is not None and client is not parent
    state = client is not None and client._token == "" and client._cookie == ""
    wrote = False
    if client is not None:
        client.log_api_access(operation="x.worker", outcome="ok", critical=True)
        wrote = any(p == os.getpid() and path.endswith("/_sel") for p, path in seen)
    os.write(w, json.dumps({"client": client is not None, "fresh": fresh, "state": state,
                            "wrote": wrote}).encode())
    os._exit(0)
os.close(w)
os.waitpid(pid, 0)
out["fork"] = json.loads(os.read(r, 4096))
child = subprocess.run(
    [sys.executable, "-c", "from kiro_crew.apps import sel_client; print(sel_client.from_env() is not None)"],
    capture_output=True, text=True, env=os.environ.copy(), check=True, timeout=30,
)
out["exec"] = child.stdout.strip()
print(json.dumps(out))
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_a_forked_worker_gets_a_fresh_client_and_an_exec_child_gets_none(tmp_path) -> None:
    import json
    import subprocess
    import sys
    from pathlib import Path

    from kiro_crew.apps import sel_client

    src = str(Path(sel_client.__file__).resolve().parents[2])
    env = {
        **os.environ,
        "PYTHONPATH": src,
        "KIROCREW_SPAWNED": "1",
        "KIROCREW_APP_NAME": _A,
        "KIROCREW_GATEWAY_ORIGIN": "http://127.0.0.1:9",
        "KIROCREW_PROXY_SECRET": "per-app-secret",
        "KIROCREW_SEL_ROUTE": "1",
    }
    env.pop("KIROCREW_SEL_CLIENT_PID", None)
    done = subprocess.run(
        [sys.executable, "-c", _FORK_PROBE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout.strip().splitlines()[-1])
    # A Python fork of the backend writes its row through a client of its own: nothing of
    # the parent's token or session, and the row went out from the worker's own process.
    assert out["fork"] == {"client": True, "fresh": True, "state": True, "wrote": True}
    # A child that is exec'd (npm, a script) is not the backend: it still gets no client.
    assert out["exec"] == "False"


@pytest.mark.parametrize("critical", [True, False])
def test_the_client_marks_the_operation_relative_to_the_app(critical) -> None:
    """The client strips the app prefix, so the route must always put it back."""
    from kiro_crew.apps import sel_client

    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    sent: list[Any] = []

    def fake_post(path: str, body: Any, headers: dict[str, str], *, want_body: bool = False) -> Any:
        if path == "/token":
            return {"token": "link-token"}
        sent.append(body)
        return 204

    backend._post = fake_post  # type: ignore[method-assign]
    backend.log_api_access(operation=f"{_A}.publish", outcome="ok", critical=critical)
    settle(backend)  # a queued row is sent by the sender thread

    assert [body["relative"] for body in sent] == [True]
    assert sent[0]["kwargs"]["operation"] == "publish"  # the app's own prefix was stripped


def _held_sender(backend: Any, hold_ops: set[str]) -> tuple[list[str], threading.Event]:
    """``_send`` that parks on rows named in *hold_ops* until the returned event is set."""
    sent: list[str] = []
    release = threading.Event()

    def send(body: dict[str, Any]) -> None:
        op = body["kwargs"]["operation"]
        if op in hold_ops:
            release.wait(FALLBACK_TIMEOUT_SECS)
        sent.append(op)

    backend._send = send
    return sent, release


def _row(op: str) -> dict[str, Any]:
    return {"method": "log_api_access", "kwargs": {"operation": op, "outcome": "ok"}}


def test_a_critical_write_is_refused_while_an_earlier_row_is_still_in_flight(monkeypatch) -> None:
    """It is never sent ahead of a row accepted before it: the caller refuses the action."""
    from kiro_crew.apps import sel_client

    monkeypatch.setattr(sel_client, "_EXIT_DRAIN_SECS", 0)  # check once: do not wait
    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    sent, release = _held_sender(backend, {"x.early"})
    backend._enqueue(_row("x.early"))  # accepted before the critical write, and stuck

    try:
        with pytest.raises(sel_client.SelClientError, match="still queued"):
            backend.log_api_access(operation="x.crit", outcome="ok", critical=True)
        assert sent == []  # nothing went out ahead of the earlier row
    finally:
        release.set()
    settle(backend)
    backend.log_api_access(operation="x.crit", outcome="ok", critical=True)  # drained: sent
    assert sent == ["x.early", "x.crit"]


def test_rows_that_arrive_after_a_critical_write_do_not_make_it_wait(monkeypatch) -> None:
    """It waits for the rows queued before it, not for a queue that later traffic keeps busy."""
    from kiro_crew.apps import sel_client

    monkeypatch.setattr(sel_client, "_EXIT_DRAIN_SECS", 0)
    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    sent, release = _held_sender(backend, {"x.later"})
    backend._enqueue(_row("x.early"))
    settle(backend)  # the earlier row has landed
    real_wait = backend._wait_for_queue

    def later_traffic_then_wait(budget: float, **kwargs: Any) -> bool:
        backend._enqueue(_row("x.later"))  # arrives after the critical write asked, and stalls
        return real_wait(budget, **kwargs)

    monkeypatch.setattr(backend, "_wait_for_queue", later_traffic_then_wait)
    try:
        backend.log_api_access(operation="x.crit", outcome="ok", critical=True)
    finally:
        release.set()
    settle(backend)
    assert sent[:2] == ["x.early", "x.crit"]  # the critical row went out at once


def test_overlapping_first_writes_exchange_the_link_once(monkeypatch) -> None:
    """The first exchange runs alone; the writer that waited for it sends the cookie it set."""
    from kiro_crew.apps import sel_client
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    hold, entered = threading.Event(), threading.Event()
    posts: list[tuple[str, str]] = []

    def fake_post(path: str, body: Any, headers: dict[str, str], *, want_body: bool = False) -> Any:
        if path == "/token":
            return {"token": "link-token"}
        posts.append((path.split("?")[0], headers.get("Cookie", "")))
        if "?token=" in path:
            entered.set()
            hold.wait(FALLBACK_TIMEOUT_SECS)  # the exchange is in flight: no cookie yet
            backend._cookie = "mc_token_1=session"
        return 204

    backend._post = fake_post  # type: ignore[method-assign]

    class _Watched:
        """The exchange lock, counting the writers parked on it."""

        def __init__(self) -> None:
            self._lock, self._count, self.waiting = threading.Lock(), threading.Lock(), 0

        def __enter__(self) -> None:
            with self._count:
                self.waiting += 1
            self._lock.acquire()
            with self._count:
                self.waiting -= 1

        def __exit__(self, *_exc: object) -> None:
            self._lock.release()

    watched = _Watched()
    backend._exchange_lock = watched  # type: ignore[assignment]
    first = threading.Thread(target=backend._send, args=({"n": 1},))
    second = threading.Thread(target=backend._send, args=({"n": 2},))
    first.start()
    wait_until(entered.is_set)
    second.start()
    # The second writer is observed parked on the exchange (or, without the lock, finished).
    wait_until(lambda: watched.waiting == 1 or not second.is_alive())
    hold.set()
    _joined(first)
    _joined(second)
    link_posts = [p for p in posts if p[0] == "/_sel" and p[1] == ""]
    assert len(link_posts) == 1  # one gateway session for two overlapping first writes
    assert ("/_sel", "mc_token_1=session") in posts  # the second row rode that session


class _Ticking:
    """The module's ``time``, with a ``sleep`` that only counts (no global patch)."""

    def __init__(self) -> None:
        self.slept: list[float] = []
        self.sleep = self.slept.append

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


def _failing_sender(backend: Any, fail: int) -> list[int]:
    """Make ``_send`` raise ``SelClientError`` *fail* times, then take the row."""
    from kiro_crew.apps import sel_client

    attempts: list[int] = []

    def send(_body: Any) -> None:
        attempts.append(1)
        if len(attempts) <= fail:
            raise sel_client.SelClientError("gateway unreachable: TimeoutError")

    backend._send = send
    return attempts


def test_a_queued_row_is_retried_through_the_boot_window_until_the_gateway_serves(
    monkeypatch,
) -> None:
    """The gateway serves HTTP after the backends are up: a row sent early is not lost."""
    from kiro_crew.apps import sel_client

    ticking = _Ticking()
    monkeypatch.setattr(sel_client, "time", ticking)
    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    attempts = _failing_sender(backend, fail=7)  # more than the ordinary two retries

    backend._send_with_retries({"n": 1})

    assert len(attempts) == 8  # kept trying until the gateway took it
    assert ticking.slept == [sel_client._BOOT_RETRY_SECS] * 7


def test_a_queued_row_is_dropped_after_two_retries_once_the_boot_window_is_over(
    monkeypatch, caplog
) -> None:
    from kiro_crew.apps import sel_client

    ticking = _Ticking()
    monkeypatch.setattr(sel_client, "time", ticking)
    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    backend._born -= sel_client._BOOT_WINDOW_SECS + 1
    attempts = _failing_sender(backend, fail=99)
    caplog.set_level(logging.WARNING, logger=_LOGGER)

    backend._send_with_retries({"n": 1})

    assert len(attempts) == 3  # the first try and the two retries
    assert ticking.slept == list(sel_client._RETRY_DELAYS)
    assert any("audit row dropped" in r.getMessage() for r in caplog.records)


def test_a_critical_write_is_not_retried_through_the_boot_window() -> None:
    from kiro_crew.apps import sel_client

    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    attempts = _failing_sender(backend, fail=99)

    with pytest.raises(sel_client.SelClientError):
        backend.log_api_access(operation="x.y", outcome="ok", critical=True)

    assert len(attempts) == 1  # refused at once: the action it guards waits for the gateway


def test_a_row_the_queue_refused_is_never_counted_for_a_critical_write(monkeypatch) -> None:
    """With the queue full a refused row must not leave a critical write waiting for it."""
    import queue as queue_module

    from kiro_crew.apps import sel_client

    monkeypatch.setattr(sel_client, "_EXIT_DRAIN_SECS", 0)
    backend = sel_client.SelClient(_A, "http://127.0.0.1:1", "per-app-secret")
    sent, _release = _held_sender(backend, set())
    backend._queue = queue_module.Queue(1)
    backend._queue.put_nowait(_row("x.fills.the.queue"))  # full; no sender runs
    counts: list[int] = []
    real_put = backend._queue.put_nowait

    def watched_put(body: Any) -> None:
        counts.append(backend._accepted)  # what a critical writer would read during the put
        real_put(body)

    backend._queue.put_nowait = watched_put  # type: ignore[method-assign]
    backend._enqueue(_row("x.refused"))  # dropped: the queue is full

    assert counts == [0]  # not counted before the put
    assert backend._accepted == 0  # and not counted after it failed
    backend.log_api_access(operation="x.crit", outcome="ok", critical=True)
    assert sent == ["x.crit"]  # no wait for a row the queue never took
