"""JSON object contract for the cron and lesson mutation handlers.

``await request.json()`` returns whatever the body parsed to, and a scalar,
an array, or ``null`` is perfectly valid JSON. The handlers below then read
fields off it. There is no ``.get`` on a list and no string key lookup on a
list or an int, so the read raises out of the handler and aiohttp answers
**500** -- an internal-server error for a request the caller malformed, and one
that reports nothing a client can act on.

The handlers route through ``read_bounded_json``, which owns
both the parse guard and the object-shape guard:

* ``api_cron_update`` and ``api_lessons_delete`` refuse an unparseable body
  with the helper's 400 ``invalid_json`` and a non-object with 400
  ``body_not_object``.
* ``api_cron_enable`` and ``api_cron_ack`` keep their defaults only for an
  ABSENT body (``allow_absent``): "the client sent nothing" and "the client
  sent garbage" are different facts, so a body that is present but not an
  object is a 400; only an absent body defaults.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.cron import CronService
from kiro_crew.dashboard.handlers.cron import (
    api_cron_ack,
    api_cron_enable,
    api_cron_update,
    api_crons_create,
    api_lessons_delete,
)

pytestmark = pytest.mark.asyncio

# Bodies that parse cleanly and then have no fields to read. The string is not
# arbitrary: ``api_cron_update`` probes membership with ``"model" in body``
# before subscripting, and that is true of any string containing the substring.
# Sent as raw bytes rather than through the client's ``json=`` helper: a literal
# ``null`` body is a real request an HTTP client can make, and ``json=None``
# would send no body at all -- which is the already-handled unreadable case, not
# this one.
NON_OBJECT_BODIES = ["[]", '["name"]', '"model"', "5", "null"]
JSON_HEADERS = {"Content-Type": "application/json"}


def _cron_app(handler, route: str, **store) -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(
        crons=SimpleNamespace(**store),
        push_refresh=MagicMock(),
        ack_notification=AsyncMock(),
        _notification_log=[],
    )
    app.router.add_route("*", route, handler)
    return as_owner(app)


@pytest.mark.parametrize("payload", NON_OBJECT_BODIES)
async def test_cron_update_refuses_a_non_object_body(payload) -> None:
    """The reject-shaped contract: 400 with a code, and the store is untouched."""
    update = AsyncMock()
    app = _cron_app(api_cron_update, "/api/crons/{job_id}", update_job_async=update)

    async with TestClient(TestServer(app)) as client:
        response = await client.patch("/api/crons/job-1", data=payload, headers=JSON_HEADERS)
        body = await response.json()

    assert response.status == 400
    assert body == {"error": "body must be a JSON object", "code": "body_not_object"}
    update.assert_not_awaited()


async def test_cron_update_keeps_the_object_path() -> None:
    """The guard must refuse only non-objects: a real patch still reaches the store."""
    job = SimpleNamespace(id="job-1", agent_id="", to_dict=lambda: {"id": "job-1"})
    update = AsyncMock(return_value=job)
    app = _cron_app(api_cron_update, "/api/crons/{job_id}", update_job_async=update)

    async with TestClient(TestServer(app)) as client:
        response = await client.patch("/api/crons/job-1", json={"name": "renamed"})

    assert response.status == 200
    update.assert_awaited_once()
    assert update.await_args.kwargs["name"] == "renamed"


async def test_cron_create_refuses_an_invalid_cron_expression(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    app = _cron_app(api_crons_create, "/api/crons", add_job_async=svc.add_job_async)

    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/crons", json={"name": "bad dow", "message": "m", "cron": "0 9 * * 8"}
        )
        body = await response.json()

    assert response.status == 400
    assert body == {"error": "Invalid cron expression: 0 9 * * 8", "code": "invalid_cron"}
    assert svc.list_jobs(include_disabled=True) == []


@pytest.mark.parametrize("payload", NON_OBJECT_BODIES)
async def test_cron_enable_refuses_a_non_object_body(payload) -> None:
    """A present non-object body is a 400, not a silent default: only an
    ABSENT body keeps the route's tolerance (``allow_absent``)."""
    enable = AsyncMock(return_value=True)
    app = _cron_app(api_cron_enable, "/api/crons/{job_id}/enable", enable_job_async=enable)

    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/crons/job-1/enable", data=payload, headers=JSON_HEADERS)
        body = await response.json()

    assert response.status == 400
    assert body == {"error": "body must be a JSON object", "code": "body_not_object"}
    enable.assert_not_awaited()


async def test_cron_enable_treats_an_absent_body_as_defaults() -> None:
    """No body at all still means the route's defaults -- the tolerant half
    of the old contract that ``allow_absent`` preserves."""
    enable = AsyncMock(return_value=True)
    app = _cron_app(api_cron_enable, "/api/crons/{job_id}/enable", enable_job_async=enable)

    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/crons/job-1/enable")

    assert response.status == 200
    enable.assert_awaited_once_with("job-1", enabled=True)


async def test_cron_enable_still_reads_an_object_body() -> None:
    enable = AsyncMock(return_value=True)
    app = _cron_app(api_cron_enable, "/api/crons/{job_id}/enable", enable_job_async=enable)

    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/crons/job-1/enable", json={"enabled": False})

    assert response.status == 200
    enable.assert_awaited_once_with("job-1", enabled=False)


@pytest.mark.parametrize("payload", NON_OBJECT_BODIES)
async def test_cron_ack_refuses_a_non_object_body(payload) -> None:
    ack = AsyncMock(return_value=True)
    app = _cron_app(api_cron_ack, "/api/crons/{job_id}/ack", ack_job_async=ack)

    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/crons/job-1/ack", data=payload, headers=JSON_HEADERS)
        body = await response.json()

    assert response.status == 400
    assert body == {"error": "body must be a JSON object", "code": "body_not_object"}
    ack.assert_not_awaited()
    app["state"].ack_notification.assert_not_awaited()


async def test_cron_ack_treats_an_absent_body_as_defaults() -> None:
    ack = AsyncMock(return_value=True)
    app = _cron_app(api_cron_ack, "/api/crons/{job_id}/ack", ack_job_async=ack)

    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/crons/job-1/ack")

    assert response.status == 200
    ack.assert_awaited_once_with("job-1", "acknowledged")
    # The notification half of the route reads a second field off the same body;
    # with no body there is no timestamp to acknowledge.
    app["state"].ack_notification.assert_not_awaited()


async def test_cron_ack_still_reads_an_object_body() -> None:
    ack = AsyncMock(return_value=True)
    app = _cron_app(api_cron_ack, "/api/crons/{job_id}/ack", ack_job_async=ack)

    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/crons/job-1/ack", json={"summary": "seen", "ts": "2026-05-13T00:00:00Z"}
        )

    assert response.status == 200
    # The note's ack also names its entry with a fresh id (cron_note_ack).
    ack.assert_awaited_once()
    assert ack.await_args.args[:2] == ("job-1", "seen")
    app["state"].ack_notification.assert_awaited_once_with("2026-05-13T00:00:00Z")


def _lessons_app() -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(lessons=SimpleNamespace(remove=MagicMock(return_value=0)))
    app.router.add_route("*", "/api/lessons", api_lessons_delete)
    return app


@pytest.mark.parametrize("payload", NON_OBJECT_BODIES)
async def test_lessons_delete_refuses_a_non_object_body(payload) -> None:
    """Reject-shaped, like its create sibling, and reached only after the
    session gate -- so the guard is proven on the path a real caller takes."""
    app = _lessons_app()

    with (
        patch("kiro_crew.dashboard.handlers.cron._recognize_session", AsyncMock(return_value=None)),
        patch("kiro_crew.dashboard.handlers.cron._blocks_reads_session", return_value=False),
        patch("kiro_crew.dashboard.handlers.cron._sel"),
    ):
        async with TestClient(TestServer(app)) as client:
            response = await client.delete(
                "/api/lessons",
                data=payload,
                headers={"X-Session-Key": "dashboard:ui", **JSON_HEADERS},
            )
            body = await response.json()

    assert response.status == 400
    assert body == {"error": "body must be a JSON object", "code": "body_not_object"}
    app["state"].lessons.remove.assert_not_called()


async def test_lessons_delete_keeps_the_object_path() -> None:
    """A missing rule is still the 400 it was; the new guard sits above it and
    does not swallow the field-level contract."""
    app = _lessons_app()

    with (
        patch("kiro_crew.dashboard.handlers.cron._recognize_session", AsyncMock(return_value=None)),
        patch("kiro_crew.dashboard.handlers.cron._blocks_reads_session", return_value=False),
        patch("kiro_crew.dashboard.handlers.cron._sel"),
    ):
        async with TestClient(TestServer(app)) as client:
            response = await client.delete(
                "/api/lessons", json={}, headers={"X-Session-Key": "dashboard:ui"}
            )
            body = await response.json()

    assert response.status == 400
    assert body == {"error": "rule substring required"}


async def test_lessons_delete_threads_repo_scope_to_the_store() -> None:
    """A ``repo_scope`` in the body reaches the store, so a scoped and a
    global lesson sharing rule text can be deleted independently. Absent it,
    the store receives None -- the every-scope match."""
    app = _lessons_app()
    # context_builder present with a falsy vector_store routes the delete to the
    # JSONL store (state.lessons), whose remove() is the mock we assert on.
    app["state"].context_builder = SimpleNamespace(memory=SimpleNamespace(vector_store=None))

    guards = (
        patch("kiro_crew.dashboard.handlers.cron._recognize_session", AsyncMock(return_value=None)),
        patch("kiro_crew.dashboard.handlers.cron._blocks_reads_session", return_value=False),
        patch("kiro_crew.dashboard.handlers.cron._sel"),
        # No named binding: the caller uses the global lessons contract, so the
        # delete reaches state.lessons rather than a per-silo store.
        patch(
            "kiro_crew.dashboard.handlers.cron.resolve_lesson_memory_store",
            AsyncMock(return_value=("", None)),
        ),
    )
    with guards[0], guards[1], guards[2], guards[3]:
        async with TestClient(TestServer(app)) as client:
            with_scope = await client.delete(
                "/api/lessons",
                json={"rule": "run the gate", "repo_scope": "src/pkg"},
                headers={"X-Session-Key": "dashboard:ui"},
            )
            assert with_scope.status == 200
            app["state"].lessons.remove.assert_called_once_with(
                "run the gate", "src/pkg", exact=False, keep_one=False
            )

            app["state"].lessons.remove.reset_mock()
            no_scope = await client.delete(
                "/api/lessons",
                json={"rule": "run the gate"},
                headers={"X-Session-Key": "dashboard:ui"},
            )
            assert no_scope.status == 200
            app["state"].lessons.remove.assert_called_once_with(
                "run the gate", None, exact=False, keep_one=False
            )


async def test_lessons_delete_refuses_selector_shapes_that_collide_with_global() -> None:
    """The selector has exactly three meanings -- absent (every scope), empty or
    whitespace-only (the global rows), a fragment (that scope) -- and the two
    body shapes that collapse into a DIFFERENT meaning after coercion are
    refused with 400 before any store call. A JSON null is not a string, so
    coercing it to "" would turn "no selector" into "delete the global rows";
    a bare "/" is nonempty but canonicalises to the global selector, so it
    would land on rows the caller never named."""
    app = _lessons_app()
    app["state"].context_builder = SimpleNamespace(memory=SimpleNamespace(vector_store=None))

    guards = (
        patch("kiro_crew.dashboard.handlers.cron._recognize_session", AsyncMock(return_value=None)),
        patch("kiro_crew.dashboard.handlers.cron._blocks_reads_session", return_value=False),
        patch("kiro_crew.dashboard.handlers.cron._sel"),
        # No named binding: the caller uses the global lessons contract, so the
        # accepted whitespace selector reaches state.lessons.
        patch(
            "kiro_crew.dashboard.handlers.cron.resolve_lesson_memory_store",
            AsyncMock(return_value=("", None)),
        ),
    )
    with guards[0], guards[1], guards[2], guards[3]:
        async with TestClient(TestServer(app)) as client:
            null_selector = await client.delete(
                "/api/lessons",
                json={"rule": "run the gate", "repo_scope": None},
                headers={"X-Session-Key": "dashboard:ui"},
            )
            assert null_selector.status == 400
            assert (await null_selector.json()) == {
                "error": "repo_scope must be a string",
                "code": "repo_scope_not_string",
            }

            numeric_selector = await client.delete(
                "/api/lessons",
                json={"rule": "run the gate", "repo_scope": 7},
                headers={"X-Session-Key": "dashboard:ui"},
            )
            assert numeric_selector.status == 400

            slash_selector = await client.delete(
                "/api/lessons",
                json={"rule": "run the gate", "repo_scope": "/"},
                headers={"X-Session-Key": "dashboard:ui"},
            )
            assert slash_selector.status == 400
            assert (await slash_selector.json()) == {
                "error": "repo_scope does not name a usable scope",
                "code": "repo_scope_inadmissible",
            }

            # An absolute path folds onto the stored relative fragment under
            # canonical comparison ("/src/pkg" -> "src/pkg"), so accepting it
            # would delete rows the caller never admissibly named. The write
            # surface refuses the spelling; the delete surface matches it.
            absolute_selector = await client.delete(
                "/api/lessons",
                json={"rule": "run the gate", "repo_scope": "/src/pkg"},
                headers={"X-Session-Key": "dashboard:ui"},
            )
            assert absolute_selector.status == 400
            app["state"].lessons.remove.assert_not_called()

            # Whitespace-only IS the explicit global selector: it reaches the
            # store verbatim, where canonicalisation folds it to None and the
            # match targets the unscoped rows.
            whitespace_selector = await client.delete(
                "/api/lessons",
                json={"rule": "run the gate", "repo_scope": "   "},
                headers={"X-Session-Key": "dashboard:ui"},
            )
            assert whitespace_selector.status == 200
            app["state"].lessons.remove.assert_called_once_with(
                "run the gate", "   ", exact=False, keep_one=False
            )


# ── A damaged member store answers 503, not 500 ─────────────────────────────


async def test_a_damaged_member_store_answers_503_with_its_reason(tmp_path, monkeypatch) -> None:
    """The lesson handlers' member-store check catches the store's own SQLite errors.

    A member database is opened through ``kiro_crew._sqlite_compat`` (the bundled
    pysqlite3 where installed), whose exception classes are not the stdlib's. A member
    file that is not a database answers the check's 503 ``store_unavailable`` with the
    reason, instead of escaping and making list, create and delete answer a 500.
    """
    from kiro_crew import memory_stores
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard.handlers import cron as cron_handlers
    from kiro_crew.vector_memory import read_member_database_identity

    damaged = tmp_path / "memory.db"
    damaged.write_bytes(b"synthetic bytes that are not a sqlite database " * 64)
    with pytest.raises(Exception) as opened:
        read_member_database_identity(damaged)

    async def _ensure_store(_store):
        raise opened.value  # what ensure_store's V2 arm re-raises

    monkeypatch.setattr(memory_stores, "memory_store_version", lambda _store: 2)
    monkeypatch.setattr(ContextBuilder, "ensure_store", staticmethod(_ensure_store))

    try:
        response = await cron_handlers._prepare_member_lesson_store("member-synthetic")
    except Exception as exc:  # noqa: BLE001 - the escape is what this test pins
        pytest.fail(f"the store check let {type(exc).__module__}.{type(exc).__name__} escape")
    assert response is not None and response.status == 503
    body = json.loads(response.body)
    assert body == {"error": str(opened.value), "code": "store_unavailable"}


@pytest.mark.asyncio
async def test_member_lesson_check_prepares_a_cold_v1_store(monkeypatch) -> None:
    """A V1 named store is opened before the lesson readers borrow its handle.

    After a restart no caller has opened it, so ``get_memory_for`` would lend a
    ``None`` vector store and ``learn_list`` would answer "No lessons saved." from
    the empty JSONL tier until some turn of that member opened it.
    """
    from kiro_crew import memory_stores
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard.handlers import cron as cron_handlers

    prepared: list[str] = []

    async def _ensure_store(store):
        prepared.append(store)
        return object()

    monkeypatch.setattr(memory_stores, "memory_store_version", lambda _store: 1)
    monkeypatch.setattr(ContextBuilder, "ensure_store", staticmethod(_ensure_store))

    assert await cron_handlers._prepare_member_lesson_store("member-v1") is None
    assert prepared == ["member-v1"]


@pytest.mark.asyncio
async def test_member_lesson_check_keeps_a_v1_store_it_could_not_prepare(monkeypatch) -> None:
    """``ensure_store`` answers None for a V1 store it could not open (and logs why);
    the route keeps that store's fallback rather than refusing, as before."""
    from kiro_crew import memory_stores
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard.handlers import cron as cron_handlers

    async def _ensure_store(_store):
        return None

    monkeypatch.setattr(memory_stores, "memory_store_version", lambda _store: 1)
    monkeypatch.setattr(ContextBuilder, "ensure_store", staticmethod(_ensure_store))

    assert await cron_handlers._prepare_member_lesson_store("member-v1") is None


@pytest.mark.asyncio
async def test_member_lesson_check_still_refuses_an_unopenable_v2_store(monkeypatch) -> None:
    from kiro_crew import memory_stores
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard.handlers import cron as cron_handlers

    async def _ensure_store(_store):
        return None

    monkeypatch.setattr(memory_stores, "memory_store_version", lambda _store: 2)
    monkeypatch.setattr(ContextBuilder, "ensure_store", staticmethod(_ensure_store))

    response = await cron_handlers._prepare_member_lesson_store("member-v2")
    assert response is not None and response.status == 503
    assert json.loads(response.body)["code"] == "store_unavailable"


@pytest.mark.asyncio
async def test_member_lesson_check_skips_an_unnamed_store(monkeypatch) -> None:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard.handlers import cron as cron_handlers

    async def _ensure_store(_store):
        raise AssertionError("an unnamed (global) store is prepared at startup")

    monkeypatch.setattr(ContextBuilder, "ensure_store", staticmethod(_ensure_store))

    assert await cron_handlers._prepare_member_lesson_store("") is None


@pytest.mark.parametrize("rule", [5, ["a"], {"a": 1}, True, None], ids=repr)
async def test_lessons_delete_refuses_a_non_string_rule(rule) -> None:
    """A non-string rule has no ``.strip()``, so it is a coded 400 and nothing is
    removed."""
    app = _lessons_app()

    with (
        patch("kiro_crew.dashboard.handlers.cron._recognize_session", AsyncMock(return_value=None)),
        patch("kiro_crew.dashboard.handlers.cron._blocks_reads_session", return_value=False),
        patch("kiro_crew.dashboard.handlers.cron._sel"),
    ):
        async with TestClient(TestServer(app)) as client:
            response = await client.delete(
                "/api/lessons", json={"rule": rule}, headers={"X-Session-Key": "dashboard:ui"}
            )
            body = await response.json()

    assert response.status == 400
    assert body == {"error": "rule must be a string", "code": "invalid_field_type"}
    app["state"].lessons.remove.assert_not_called()
