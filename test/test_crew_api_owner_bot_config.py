"""The Owner routes of one Bot's configuration: ``/v1/crew/owner/bots/{slug}``.

Each route wraps the handler of the Bot profile's route under ``/api``. These tests
serve both on one app over one data home: a read is the Bot's ``GET /api/members`` row,
a ``PATCH`` lands as the profile's ``PUT`` does, and a refusal keeps the twin's code in
the contract body. They also pin what the twin does not do: a field the route does not
know is ``400`` and writes nothing, every changed field files an audit row with the
caller, the Bot and the values before and after, and a change that gives the Bot more
trust is recorded before it is made. And who is refused before anything is written: an
app credential, a Shared Crew teammate and a loopback internal caller.
"""

from __future__ import annotations

import asyncio
import functools
import json
import sys
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from guide_route_helpers import FakeState, run_guide_app
from member_goals_helpers import ORDINARY, _seed, _slug
from stray_line_helpers import cyclic_gc_quiesced  # noqa: F401 - fixture
from stray_line_helpers import too_deep_to_decode
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish

from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.dashboard import crew_api_owner_bot_config as bot_config
from kiro_crew.dashboard import handlers, route_access
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard.crew_api_scopes import OWNER, ROUTES
from kiro_crew.dashboard.handlers.core import _SENSITIVE_MASK

BASE = "/v1/crew/owner/bots/{slug}"
TWINS = [
    ("GET", "/api/members", handlers.api_members),
    ("PUT", "/api/agents/{name}", handlers.api_kirocrew_agent_update),
    ("DELETE", "/api/agents/{name}", handlers.api_kirocrew_agent_delete),
]


@functools.cache
def _owner_routes() -> tuple[tuple[str, str, Any], ...]:
    """The routes the gateway registers for one Bot's configuration, with their handlers."""
    app = web.Application()
    routes_pkg.register_all(app)
    return tuple(
        (route.method, route.resource.canonical, route.handler)
        for route in app.router.routes()
        if route.resource is not None
        and route.method != "HEAD"
        and route.resource.canonical in (BASE, BASE + "/avatar")
    )


class _Log:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.fail_critical = False

    def log_api_access(self, **kw: Any) -> None:
        if kw.get("critical") and self.fail_critical:
            raise OSError("disk full")
        self.rows.append(kw)

    def ours(self) -> list[dict[str, Any]]:
        return [
            {**r, "resources": json.loads(r["resources"])}
            for r in self.rows
            if str(r.get("operation", "")).startswith("crew_api.owner_bots.")
        ]


@pytest.fixture
def audit(monkeypatch) -> _Log:
    import kiro_crew.sel as sel_mod

    log = _Log()
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: True)
    return log


@pytest.fixture
def bot(audit) -> dict[str, Any]:
    _seed()
    state = FakeState()
    state.conversation_log = None  # type: ignore[attr-defined]  # the roster's usage sort
    return {"state": state, "slug": _slug(ORDINARY)}


def _send(bot: dict[str, Any], method: str, path: str, body: Any = None, who: str = "owner"):
    async def go(client):
        r = await client.request(method, path, json=body, headers={"X-Test-Auth": who})
        return r.status, await r.json()

    return run_guide_app(go, bot["state"], extra_routes=[*TWINS, *_owner_routes()])


def _path(bot: dict[str, Any], suffix: str = "") -> str:
    return BASE.format(slug=bot["slug"]) + suffix


def _stored(name: str = ORDINARY) -> Any:
    _invalidate_config_cache()
    return KiroCrewConfig.load().agents.get(name)


# ── the same handlers as the twins ───────────────────────────────────────────


def test_each_route_is_an_owner_row_with_a_label() -> None:
    served = {(m, p) for m, p, _ in _owner_routes()}
    assert served == {
        ("GET", BASE),
        ("PUT", BASE),
        ("PATCH", BASE),
        ("DELETE", BASE),
        ("POST", BASE + "/avatar"),
    }
    for key in served:
        assert ROUTES[key].api_tier == OWNER, key
        assert key in route_access.ROUTES, key


def test_the_read_is_the_bots_row_of_the_roster(bot) -> None:
    status, roster = _send(bot, "GET", "/api/members")
    assert status == 200
    row = next(r for r in roster["members"] if r["name"] == ORDINARY)
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].session_color = "#336699"
    cfg.save()
    _invalidate_config_cache()
    status, served = _send(bot, "GET", _path(bot))
    assert status == 200, served
    # The roster row, plus the two settings PATCH writes that the row leaves out, and
    # the stored source in place of the row's display category.
    stored_source = _stored().source or ""
    assert served == {
        **row,
        "acp_backend": "",
        "session_color": "#336699",
        "source": stored_source,
    }
    # Every field a PATCH can change reads back, the compare fields' values included.
    assert {"model", "approval_mode", "worker_conducts", "kiro_agent", "workspace"} <= set(served)


def test_a_read_then_patch_keeps_an_app_bots_stored_source(bot) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].source = "app:example-app"
    cfg.save()
    _invalidate_config_cache()
    status, roster = _send(bot, "GET", "/api/members")
    row = next(r for r in roster["members"] if r["name"] == ORDINARY)
    assert row["source"] == "package"  # the roster's category is unchanged
    status, served = _send(bot, "GET", _path(bot))
    assert status == 200, served
    assert served["source"] == "app:example-app"
    status, saved = _send(
        bot, "PATCH", _path(bot), {"source": served["source"], "description": "edited"}
    )
    assert status == 200, saved
    stored = _stored()
    assert (stored.source, stored.description) == ("app:example-app", "edited")


def test_a_patch_lands_as_the_profiles_put_does(bot) -> None:
    status, served = _send(
        bot, "PATCH", _path(bot), {"model": "claude-sonnet-4", "description": "d"}
    )
    assert status == 200, served
    assert served["ok"] is True and served["name"] == ORDINARY
    stored = _stored()
    assert (stored.model, stored.description) == ("claude-sonnet-4", "d")


def test_a_field_the_route_does_not_know_is_400_and_nothing_is_written(bot, audit) -> None:
    status, served = _send(
        bot, "PATCH", _path(bot), {"modle": "claude-sonnet-4", "description": "x"}
    )
    assert status == 400
    assert (served["error"]["code"], served["error"]["param"]) == ("invalid_request", "modle")
    assert _stored().description == ""
    assert audit.ours() == []


@pytest.mark.parametrize("body", [[1, 2], "text"])
def test_a_body_that_is_not_an_object_is_400(bot, body) -> None:
    status, served = _send(bot, "PATCH", _path(bot), body)
    assert (status, served["error"]["code"]) == (400, "invalid_request")


def _deep(levels: int) -> str:
    return "[" * levels + "]" * levels


# Past the interpreter's limit, so a Python walk of it overflows whatever the limit is.
_PAST_THE_WALK = sys.getrecursionlimit() + 100


@pytest.mark.parametrize(
    ("data", "message"),
    [
        # Built in the test, under the fixture, on the stack that decodes it.
        (None, "the body is not JSON"),
        # Past the mask walk.
        ('{"starters": ' + _deep(_PAST_THE_WALK) + "}", "the body is nested too deeply"),
        # A masked value ahead of the deep one: a walk that stops at it would miss it.
        (
            json.dumps({"description": _SENSITIVE_MASK, "expected_kiro_agent": "x"})[:-1]
            + ', "kiro_agent": '
            + _deep(_PAST_THE_WALK)
            + "}",
            "the body is nested too deeply",
        ),
    ],
    # The payloads are huge: kept out of the node id.
    ids=("decoder", "field-mask", "compare-mask"),
)
@pytest.mark.usefixtures("cyclic_gc_quiesced")
def test_a_body_nested_too_deeply_is_400_and_nothing_is_written(bot, audit, data, message) -> None:
    body = too_deep_to_decode() if data is None else data

    async def go(client):
        r = await client.patch(
            _path(bot),
            data=body,
            headers={"X-Test-Auth": "owner", "Content-Type": "application/json"},
        )
        return r.status, await r.json()

    status, served = run_guide_app(go, bot["state"], extra_routes=[*TWINS, *_owner_routes()])
    assert (status, served["error"]["code"]) == (400, "invalid_request")
    assert served["error"]["message"] == message
    assert audit.ours() == []


def test_a_stale_approval_mode_keeps_the_twins_conflict_code(bot) -> None:
    body = {"approval_mode": "normal", "expected_approval_mode": "trust_reads"}
    status, served = _send(bot, "PATCH", _path(bot), body)
    assert (status, served["error"]["code"]) == (409, "approval_mode_conflict")
    assert _stored().approval_mode == ""


def test_a_bot_no_one_has_is_404(bot) -> None:
    status, served = _send(bot, "PATCH", BASE.format(slug="nobody"), {"description": "x"})
    assert (status, served["error"]["code"], served["error"]["param"]) == (
        404,
        "not_found",
        "slug",
    )


def test_a_member_that_is_not_the_slugs_bot_is_404(bot) -> None:
    status, served = _send(bot, "GET", _path(bot) + "?member=kirocrew")
    assert (status, served["error"]["code"]) == (404, "not_found")


def test_a_delete_removes_the_bot_and_a_second_one_is_404(bot, audit) -> None:
    status, served = _send(bot, "DELETE", _path(bot))
    assert status == 200, served
    assert _stored() is None
    status, served = _send(bot, "DELETE", _path(bot))
    assert (status, served["error"]["code"]) == (404, "not_found")
    (row,) = audit.ours()
    assert row["operation"] == "crew_api.owner_bots.delete"
    assert row["resources"] == {"bot": ORDINARY, "field": "bot", "before": "Scout", "after": ""}


def _overlay(entry: dict[str, Any], name: str = ORDINARY) -> None:
    from kiro_crew.config.loader_locations import config_local_path

    config_local_path().write_text(json.dumps({"agents": {name: entry}}))
    _invalidate_config_cache()


def _write_each(bot: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    """A PATCH of a field the overlay leaves alone, an avatar POST and a DELETE."""
    from aiohttp import FormData

    async def go(client):
        out = []
        auth = {"X-Test-Auth": "owner"}
        r = await client.patch(_path(bot), json={"model": "m"}, headers=auth)
        out.append((r.status, await r.json()))
        form = FormData()
        form.add_field("file", _AVATAR_PNG, filename="face.bin")
        r = await client.post(_path(bot, "/avatar"), data=form, headers=auth)
        out.append((r.status, await r.json()))
        r = await client.delete(_path(bot), headers=auth)
        out.append((r.status, await r.json()))
        return out

    return run_guide_app(go, bot["state"], extra_routes=[*TWINS, *_owner_routes()])


def _assert_overlay_owned(answers: list[tuple[int, dict[str, Any]]]) -> None:
    for status, served in answers:
        assert (status, served["error"]["code"]) == (409, "config_overlay_owned"), served
        assert "config.local.json" in served["error"]["message"]
        assert served["error"].get("param") is None


def test_every_write_of_a_bot_the_local_overlay_sets_is_409_and_nothing_is_written(
    bot, audit
) -> None:
    # The routes write config.json alone, and config.local.json merges over it. A
    # save of a field the overlay leaves alone would still land beside a Bot the
    # owner keeps in that file, so every write of such a Bot is refused.
    from kiro_crew.dashboard.handlers.agents import _pending_avatar_path

    _overlay({"description": "pinned"})
    _assert_overlay_owned(_write_each(bot))
    stored = _stored()
    assert stored is not None and stored.model != "m"
    assert _pending_avatar_path(ORDINARY) is None
    assert audit.ours() == []


def test_every_write_of_a_bot_only_the_local_overlay_defines_is_409(bot, audit) -> None:
    # Not in config.json at all: a write there has no Bot to change.
    _overlay({"display_name": "Local only"}, name="local-only")
    assert _stored("local-only") is not None
    local = {**bot, "slug": _slug("local-only")}
    _assert_overlay_owned(_write_each(local))
    assert _stored("local-only") is not None
    assert audit.ours() == []


def test_the_read_of_a_bot_the_local_overlay_sets_still_answers(bot) -> None:
    _overlay({"description": "pinned"})
    status, served = _send(bot, "GET", _path(bot))
    assert status == 200, served
    assert served["description"] == "pinned"


# ── what a write records ─────────────────────────────────────────────────────


def test_unstarring_audits_the_dock_position_it_clears(bot, audit) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].starred = True
    cfg.agents[ORDINARY].star_order = 3
    cfg.save()
    _invalidate_config_cache()
    status, served = _send(bot, "PATCH", _path(bot), {"starred": False})
    assert status == 200, served
    assert (_stored().starred, _stored().star_order) == (False, 0)
    rows = {r["resources"]["field"]: r["resources"] for r in audit.ours()}
    assert rows["star_order"] == {
        "bot": ORDINARY,
        "field": "star_order",
        "before": "3",
        "after": "0",
    }
    assert rows["starred"]["after"] == "false"


def test_each_changed_field_files_a_row_with_the_caller_and_both_values(bot, audit) -> None:
    body = {"model": "claude-sonnet-4", "display_name": "Scout", "max_workers": 3}
    status, _ = _send(bot, "PATCH", _path(bot), body)
    assert status == 200
    rows = audit.ours()
    # display_name did not change, so it files no row.
    assert [r["resources"]["field"] for r in rows] == ["max_workers", "model"]
    model = rows[1]
    assert model["caller"] == "local-app" and model["outcome"] == "ok"
    assert model["resources"] == {
        "bot": ORDINARY,
        "field": "model",
        "before": "",
        "after": "claude-sonnet-4",
    }


@pytest.mark.parametrize(
    ("body", "widened"),
    [
        ({"approval_mode": "trust"}, ["approval_mode"]),
        ({"worker_conducts": True}, ["worker_conducts"]),
    ],
)
def test_a_trust_change_is_recorded_before_it_is_made(bot, audit, body, widened) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].approval_mode = "normal"
    cfg.save()
    _invalidate_config_cache()
    status, _ = _send(bot, "PATCH", _path(bot), body)
    assert status == 200
    first = audit.ours()[0]
    assert (first["outcome"], first["critical"]) == ("requested", True)
    assert first["resources"]["trust"] == widened


def test_a_trust_change_is_not_made_when_its_record_cannot_be_written(bot, audit) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].approval_mode = "normal"
    cfg.save()
    _invalidate_config_cache()
    audit.fail_critical = True
    status, served = _send(bot, "PATCH", _path(bot), {"approval_mode": "trust"})
    assert (status, served["error"]["code"]) == (503, "audit_unavailable")
    assert _stored().approval_mode == "normal"


@pytest.mark.parametrize(
    ("body", "widened"),
    [
        ({"approval_mode": "trust_reads"}, ["approval_mode"]),
        ({"approval_mode": "trust"}, ["approval_mode"]),
        ({"approval_mode": "normal"}, []),
        ({"approval_mode": "yolo"}, []),
        ({"worker_conducts": False}, []),
        ({"worker_conducts": True, "approval_mode": "trust"}, ["approval_mode", "worker_conducts"]),
    ],
)
def test_a_mode_above_normal_or_conducting_workers_counts_as_trust(body, widened) -> None:
    # From the request alone: the Bot's value may change before the twin writes.
    assert bot_config.trust_fields(body) == widened


def test_a_template_compare_beside_another_field_is_400(bot) -> None:
    body = {"kiro_agent": "kirocrew", "expected_kiro_agent": "other", "description": "x"}
    status, served = _send(bot, "PATCH", _path(bot), body)
    assert (status, served["error"]["param"]) == (400, "expected_kiro_agent")
    assert _stored().description == ""


def test_a_long_audit_value_is_never_cut_through() -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic(seed=7)
    long_value = "x" * 150 + token
    # Kept whole or not at all, so no fragment of a credential outlives redaction.
    assert bot_config._shown(long_value) == f"<{len(long_value)} characters>"
    assert bot_config._shown("short") == "short"


def _send_with(bot: dict[str, Any], path: str, headers: dict[str, str]):
    async def go(client):
        r = await client.get(path, headers={"X-Test-Auth": "owner", **headers})
        return r.status, await r.json()

    return run_guide_app(go, bot["state"], extra_routes=[*TWINS, *_owner_routes()])


def test_the_read_answers_the_row_whatever_the_callers_cache_and_encoding(bot, monkeypatch) -> None:
    from kiro_crew.dashboard import conditional_get

    monkeypatch.setattr(conditional_get, "GZIP_MIN_BYTES", 1)
    status, served = _send_with(bot, _path(bot), {"If-None-Match": "*", "Accept-Encoding": "gzip"})
    assert status == 200, served
    assert served["name"] == ORDINARY


# ── who is refused, before anything is written ───────────────────────────────


def _calls(bot: dict[str, Any]) -> list[tuple[str, str, Any]]:
    return [
        ("GET", _path(bot), None),
        ("PATCH", _path(bot), {"description": "taken over"}),
        ("DELETE", _path(bot), None),
        ("POST", _path(bot, "/avatar"), None),
    ]


@pytest.mark.parametrize("who", ["app", "internal"])
def test_an_app_or_internal_caller_is_refused_on_every_route(bot, who) -> None:
    for method, path, body in _calls(bot):
        status, served = _send(bot, method, path, body, who=who)
        assert (status, served["error"]["code"]) == (403, "owner_only"), (method, who)
    stored = _stored()
    assert stored is not None and stored.description == ""


@pytest.mark.parametrize("who", TEAMMATES)
def test_a_shared_crew_teammate_is_refused_and_nothing_is_written(bot, monkeypatch, who) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    served = {(m, p): h for m, p, h in _owner_routes()}
    for method in ("GET", "PATCH", "DELETE"):
        app = web.Application()
        state = FakeState()
        state.owner_id = "U_HOST_OWNER"  # type: ignore[attr-defined]
        app["state"] = state
        request = make_mocked_request(method, _path(bot), app=app, match_info={"slug": bot["slug"]})
        _publish(request, who)
        response = asyncio.run(served[(method, BASE)](request))
        assert isinstance(response, web.Response)
        body = json.loads(response.body)
        assert (response.status, body["error"]["code"]) == (403, "owner_only"), (method, who)
    assert _stored() is not None


def test_a_save_and_a_removal_write_the_memory_line_their_api_twins_write(bot, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import change_cards

    lines: list[tuple[Any, ...]] = []
    monkeypatch.setattr(change_cards, "_record_memory", lambda *a: lines.append(a))
    _send(bot, "PATCH", _path(bot), {"model": "claude-sonnet-4"})
    _send(bot, "DELETE", _path(bot))
    assert [(route, info, via) for route, info, _b, _before, via in lines] == [
        (("PUT", "/api/agents/{name}"), {"name": ORDINARY}, "via the Crew API"),
        (("DELETE", "/api/agents/{name}"), {"name": ORDINARY}, "via the Crew API"),
    ]
    assert lines[1][3] == "Scout"


def test_a_delete_keeps_a_bot_re_made_under_the_same_name(bot, monkeypatch) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].member_id = "m-new"
    cfg.save()
    _invalidate_config_cache()
    resolve = bot_config._resolve_bot

    async def resolved_before_the_remake(request):
        name, seen = await resolve(request)
        seen.agents[name].member_id = "m-old"
        return name, seen

    monkeypatch.setattr(bot_config, "_resolve_bot", resolved_before_the_remake)
    bot["slug"] = _slug(ORDINARY)  # a member id is the slug
    status, served = _send(bot, "DELETE", _path(bot))
    assert (status, served["error"]["code"]) == (409, "changed_since_apply")
    assert _stored() is not None


def test_an_approval_compare_without_a_mode_is_400(bot) -> None:
    body = {"description": "x", "expected_approval_mode": "normal"}
    status, served = _send(bot, "PATCH", _path(bot), body)
    assert (status, served["error"]["param"]) == (400, "expected_approval_mode")
    assert _stored().description == ""


def test_a_charset_python_does_not_know_is_400(bot) -> None:
    async def go(client):
        r = await client.patch(
            _path(bot),
            data=b'{"description": "x"}',
            headers={"X-Test-Auth": "owner", "Content-Type": "application/json; charset=no-such"},
        )
        return r.status, await r.json()

    status, served = run_guide_app(go, bot["state"], extra_routes=[*TWINS, *_owner_routes()])
    assert (status, served["error"]["code"]) == (400, "invalid_request")


def test_an_audit_record_fits_the_log_line_whole() -> None:
    quoted = '"\n' * 80
    text = bot_config._encoded(
        {"before": quoted, "after": quoted, "bot": "scout", "field": "description"}
    )
    assert len(text) <= 480
    record = json.loads(text)
    assert list(record)[:2] == ["bot", "field"]
    assert record["field"] == "description"


def test_a_template_compare_without_a_template_is_400(bot) -> None:
    status, served = _send(bot, "PATCH", _path(bot), {"expected_kiro_agent": "kirocrew"})
    assert (status, served["error"]["param"]) == (400, "expected_kiro_agent")


def test_a_patch_leaves_a_bot_re_made_under_the_same_name(bot, monkeypatch) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].member_id = "m-new"
    cfg.save()
    _invalidate_config_cache()
    resolve = bot_config._resolve_bot

    async def resolved_before_the_remake(request):
        name, seen = await resolve(request)
        seen.agents[name].member_id = "m-old"
        return name, seen

    monkeypatch.setattr(bot_config, "_resolve_bot", resolved_before_the_remake)
    bot["slug"] = _slug(ORDINARY)
    status, served = _send(bot, "PATCH", _path(bot), {"description": "taken over"})
    assert (status, served["error"]["code"]) == (409, "changed_since_apply")
    assert _stored().description == ""


@pytest.mark.parametrize("method", ["PATCH", "DELETE", "POST"])
def test_a_write_leaves_a_bot_re_made_with_an_id_after_a_legacy_bot_was_read(
    bot, monkeypatch, method
) -> None:
    from aiohttp import FormData

    from kiro_crew.dashboard.handlers.agents import _pending_avatar_path

    assert not _stored().member_id  # the seeded Bot is a legacy one, with no id
    resolve = bot_config._resolve_bot

    async def remade_after_the_read(request):
        resolved = await resolve(request)
        cfg = KiroCrewConfig.load()
        cfg.agents[ORDINARY].member_id = "m-new"  # a create stamps the new Bot an id
        cfg.save()
        _invalidate_config_cache()
        return resolved

    monkeypatch.setattr(bot_config, "_resolve_bot", remade_after_the_read)
    path = _path(bot, "/avatar" if method == "POST" else "")

    async def go(client):
        if method == "POST":
            form = FormData()
            form.add_field("file", _AVATAR_PNG, filename="face.bin")
            kwargs: dict[str, Any] = {"data": form}
        else:
            kwargs = {"json": {"description": "taken over"} if method == "PATCH" else None}
        r = await client.request(method, path, headers={"X-Test-Auth": "owner"}, **kwargs)
        return r.status, await r.json()

    status, served = run_guide_app(go, bot["state"], extra_routes=[*TWINS, *_owner_routes()])
    assert (status, served["error"]["code"]) == (409, "changed_since_apply")
    kept = _stored()
    assert kept is not None and kept.member_id == "m-new" and kept.description == ""
    assert _pending_avatar_path(ORDINARY) is None


_AVATAR_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64 + b"\x00\x00\x00\x00IEND\xaeB`\x82"


def test_a_legacy_bot_with_no_id_still_takes_a_picture(bot) -> None:
    from aiohttp import FormData

    from kiro_crew.dashboard.handlers.agents import _pending_avatar_path

    async def go(client):
        form = FormData()
        form.add_field("file", _AVATAR_PNG, filename="face.bin")
        r = await client.post(_path(bot, "/avatar"), data=form, headers={"X-Test-Auth": "owner"})
        return r.status

    assert run_guide_app(go, bot["state"], extra_routes=[*TWINS, *_owner_routes()]) == 200
    assert _pending_avatar_path(ORDINARY) is not None


def _starts_on_first_call(monkeypatch, audit: _Log, warm: bool, where: list[str]) -> None:
    """A log that is cold until ``sel()`` is first called, recording where each call ran."""
    import kiro_crew.sel as sel_mod

    started = {"warm": warm}

    def start() -> _Log:
        try:
            asyncio.get_running_loop()
            where.append("loop")
        except RuntimeError:
            where.append("thread")
        started["warm"] = True
        return audit

    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: started["warm"])
    monkeypatch.setattr(sel_mod, "sel", start)


@pytest.mark.parametrize("warm", [True, False])
def test_the_audit_rows_land_whether_or_not_the_log_has_started(bot, audit, monkeypatch, warm):
    _starts_on_first_call(monkeypatch, audit, warm, [])
    status, _ = _send(bot, "PATCH", _path(bot), {"model": "claude-sonnet-4"})
    assert status == 200
    assert [r["resources"]["field"] for r in audit.ours()] == ["model"]


@pytest.mark.parametrize(
    "body",
    [
        {"kiro_agent": "kirocrew", "expected_kiro_agent": None},
        {"approval_mode": "normal", "expected_approval_mode": None},
    ],
)
def test_a_compare_field_that_is_not_a_string_is_400(bot, body) -> None:
    status, served = _send(bot, "PATCH", _path(bot), body)
    assert (status, served["error"]["code"]) == (400, "invalid_request")
    assert served["error"]["param"].startswith("expected_")


def test_a_masked_compare_value_is_400(bot) -> None:
    from kiro_crew.dashboard.handlers.core_config_view import _SENSITIVE_MASK

    body = {"kiro_agent": "kirocrew", "expected_kiro_agent": _SENSITIVE_MASK}
    status, served = _send(bot, "PATCH", _path(bot), body)
    assert (status, served["error"]["param"]) == (400, "expected_kiro_agent")


def test_a_blank_workspace_is_400(bot) -> None:
    status, served = _send(bot, "PATCH", _path(bot), {"workspace": "  "})
    assert (status, served["error"]["param"]) == (400, "workspace")


def test_an_audit_record_for_a_very_long_name_still_parses() -> None:
    text = bot_config._encoded({"bot": "b" * 600, "field": "f" * 300, "before": "x", "after": "y"})
    assert len(text) <= 480
    assert set(json.loads(text)) == {"bot", "field", "before", "after"}


def test_a_template_switch_leaves_a_bot_re_made_under_the_same_name(bot, monkeypatch) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].member_id = "m-new"
    cfg.save()
    _invalidate_config_cache()
    resolve = bot_config._resolve_bot

    async def resolved_before_the_remake(request):
        name, seen = await resolve(request)
        seen.agents[name].member_id = "m-old"
        return name, seen

    monkeypatch.setattr(bot_config, "_resolve_bot", resolved_before_the_remake)
    bot["slug"] = _slug(ORDINARY)
    status, served = _send(bot, "PATCH", _path(bot), {"kiro_agent": "other-template"})
    assert (status, served["error"]["code"]) == (409, "changed_since_apply")
    assert _stored().kiro_agent == "kirocrew"


# ── masked values: the read never invites a write that loses data ────────────


def _store(**fields: Any) -> None:
    cfg = KiroCrewConfig.load()
    for key, value in fields.items():
        setattr(cfg.agents[ORDINARY], key, value)
    cfg.save()
    _invalidate_config_cache()


def test_a_masked_starter_leaves_the_list_out_and_a_starters_patch_is_409(bot) -> None:
    from member_goals_helpers import TOKEN

    _store(starters=["Plan my day", f"Use {TOKEN}"])
    status, served = _send(bot, "GET", _path(bot))
    assert status == 200, served
    assert "starters" not in served and served["starters_masked"] is True
    status, refused = _send(bot, "PATCH", _path(bot), {"starters": ["Plan my day", "New one"]})
    assert (status, refused["error"]["code"], refused["error"]["param"]) == (
        409,
        "starters_masked",
        "starters",
    )
    assert _stored().starters == ["Plan my day", f"Use {TOKEN}"]


def test_visible_starters_read_and_patch_as_before(bot) -> None:
    _store(starters=["Plan my day"])
    status, served = _send(bot, "GET", _path(bot))
    assert (served["starters"], "starters_masked" in served) == (["Plan my day"], False)
    status, saved = _send(bot, "PATCH", _path(bot), {"starters": ["Plan my day", "Next"]})
    assert status == 200, saved
    assert _stored().starters == ["Plan my day", "Next"]


def test_an_edited_masked_value_is_400_and_the_unchanged_one_is_kept(bot) -> None:
    from member_goals_helpers import TOKEN

    _store(description=f"key {TOKEN}")
    status, served = _send(bot, "GET", _path(bot))
    masked = served["description"]
    assert masked != f"key {TOKEN}"
    status, refused = _send(bot, "PATCH", _path(bot), {"description": masked + " and more"})
    assert (status, refused["error"]["code"], refused["error"]["param"]) == (
        400,
        "invalid_request",
        "description",
    )
    assert _stored().description == f"key {TOKEN}"
    status, saved = _send(bot, "PATCH", _path(bot), {"description": masked, "model": "m-1"})
    assert status == 200, saved
    assert (_stored().description, _stored().model) == (f"key {TOKEN}", "m-1")


def test_a_cold_log_is_started_off_the_event_loop(bot, audit, monkeypatch) -> None:
    where: list[str] = []
    _starts_on_first_call(monkeypatch, audit, False, where)
    status, _ = _send(bot, "GET", _path(bot))
    assert status == 200
    assert where[0] == "thread"


@pytest.mark.parametrize("who", ["owner", "app", "internal"])
def test_a_log_that_will_not_start_refuses_every_route_before_its_twin(
    bot, audit, monkeypatch, who
) -> None:
    # The warm-up fails: the owner gate's refusal audit and the twin's own audit calls
    # would retry the start on the event loop, and neither a refusal nor an Owner
    # change may go unrecorded, so neither the gate nor the twin runs, for any caller.
    import kiro_crew.sel as sel_mod
    from kiro_crew.dashboard import crew_api_owner

    gated: list[str] = []

    async def gate(request, operation):
        gated.append(operation)

    monkeypatch.setattr(crew_api_owner, "require_owner_dashboard_request", gate)

    where: list[str] = []

    def cannot_start() -> _Log:
        try:
            asyncio.get_running_loop()
            where.append("loop")
        except RuntimeError:
            where.append("thread")
        raise OSError("log directory unreadable")

    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: False)
    monkeypatch.setattr(sel_mod, "sel", cannot_start)
    for method, path, body in _calls(bot):
        status, served = _send(bot, method, path, body, who=who)
        assert (status, served["error"]["code"]) == (503, "audit_unavailable"), method
    stored = _stored()
    assert stored is not None and stored.description == ""
    assert where and "loop" not in where
    assert gated == []


@pytest.mark.parametrize("starters", [None, "x", {"0": "x"}])
def test_starters_that_are_not_a_list_are_400_and_nothing_is_written(
    bot, monkeypatch, starters
) -> None:
    from kiro_crew.dashboard.handlers import change_cards

    lines: list[Any] = []
    monkeypatch.setattr(change_cards, "_record_memory", lambda *a: lines.append(a))
    _store(starters=["Plan my day"])
    status, served = _send(bot, "PATCH", _path(bot), {"starters": starters})
    assert (status, served["error"]["code"], served["error"]["param"]) == (
        400,
        "invalid_request",
        "starters",
    )
    assert _stored().starters == ["Plan my day"]
    assert lines == []


@pytest.mark.parametrize("field", ["display_name", "description"])
def test_the_audit_names_a_write_another_process_made_before_the_lock(
    bot, audit, monkeypatch, field
) -> None:
    # The handler took its snapshot, then another process (the CLI) writes the field
    # before the save takes the cross-process lock: the save still lands (last write
    # wins) and the audit's "before" is the value it replaced on disk.
    # The handler runs with the facade's globals, so its persist is the facade's.
    from kiro_crew.dashboard.handlers import agents as facade

    persist = facade.persist_member_config

    def another_process_writes_first(*args: Any, **kwargs: Any) -> None:
        _store(**{field: "written by the CLI"})
        persist(*args, **kwargs)

    monkeypatch.setattr(facade, "persist_member_config", another_process_writes_first)
    status, saved = _send(bot, "PATCH", _path(bot), {field: "sent here"})
    assert status == 200, saved
    assert getattr(_stored(), field) == "sent here"
    rows = [r["resources"] for r in audit.ours() if r["resources"].get("field") == field]
    assert rows == [
        {"bot": ORDINARY, "field": field, "before": "written by the CLI", "after": "sent here"}
    ]


def test_the_audit_names_the_raw_stored_value_the_loader_normalizes(bot, audit) -> None:
    # The loader reads a stored star_order of -1 as 0; the save replaced -1.
    from kiro_crew.config.loader_document import update_config_locked

    def raw(data: dict) -> dict:
        data["agents"][ORDINARY].update(starred=True, star_order=-1)
        return data

    update_config_locked(mutate=raw)
    _invalidate_config_cache()
    assert _stored().star_order == 0
    status, saved = _send(bot, "PATCH", _path(bot), {"star_order": 2})
    assert status == 200, saved
    assert _stored().star_order == 2
    rows = [r["resources"] for r in audit.ours() if r["resources"].get("field") == "star_order"]
    assert rows == [{"bot": ORDINARY, "field": "star_order", "before": "-1", "after": "2"}]


@pytest.mark.parametrize("field", ["dashboard_card_send", "show_sessions_in_list"])
def test_a_switch_stored_as_a_number_audits_its_change_to_a_boolean(bot, audit, field) -> None:
    # A hand-edited config stores the switch as 1; Python holds 1 == True, JSON does not.
    from kiro_crew.config.loader_document import update_config_locked

    def raw(data: dict) -> dict:
        data["agents"][ORDINARY][field] = 1
        return data

    update_config_locked(mutate=raw)
    _invalidate_config_cache()
    status, saved = _send(bot, "PATCH", _path(bot), {field: True})
    assert status == 200, saved
    rows = [r["resources"] for r in audit.ours() if r["resources"].get("field") == field]
    assert rows == [{"bot": ORDINARY, "field": field, "before": "1", "after": "true"}]


def test_a_masked_starter_saved_after_the_route_read_is_still_409(bot, monkeypatch) -> None:
    # A profile save adds a masked starter after the route resolved the Bot but before
    # the twin takes its lock: the twin's own locked read must refuse the list.
    from member_goals_helpers import TOKEN

    _store(starters=["Plan my day"])
    resolve = bot_config._resolve_bot

    async def a_profile_save_lands_after_the_read(request):
        resolved = await resolve(request)
        _store(starters=["Plan my day", f"Use {TOKEN}"])
        return resolved

    monkeypatch.setattr(bot_config, "_resolve_bot", a_profile_save_lands_after_the_read)
    status, refused = _send(bot, "PATCH", _path(bot), {"starters": ["Plan my day", "New one"]})
    assert (status, refused["error"]["code"], refused["error"]["param"]) == (
        409,
        "starters_masked",
        "starters",
    )
    assert _stored().starters == ["Plan my day", f"Use {TOKEN}"]


@pytest.mark.parametrize("value", [None, 7])
def test_a_model_that_is_not_a_string_is_400_and_keeps_the_pin(bot, value) -> None:
    _store(model="claude-sonnet-4")
    status, refused = _send(bot, "PATCH", _path(bot), {"model": value})
    assert (status, refused["error"]["code"], refused["error"]["param"]) == (
        400,
        "invalid_request",
        "model",
    )
    assert _stored().model == "claude-sonnet-4"


def test_an_empty_model_still_clears_the_pin(bot) -> None:
    _store(model="claude-sonnet-4")
    status, saved = _send(bot, "PATCH", _path(bot), {"model": ""})
    assert status == 200, saved
    assert _stored().model == ""


def test_a_null_avatar_is_400_and_an_empty_one_resets(bot) -> None:
    face = {"kind": "ghost", "traits": {"eyes": "wink", "mouth": "smile"}}
    status, saved = _send(bot, "PATCH", _path(bot), {"avatar": face})
    assert status == 200, saved
    kept = _stored().avatar
    assert kept.get("kind") == "ghost"
    status, refused = _send(bot, "PATCH", _path(bot), {"avatar": None})
    assert (status, refused["error"]["code"], refused["error"]["param"]) == (
        400,
        "invalid_request",
        "avatar",
    )
    assert _stored().avatar == kept
    status, saved = _send(bot, "PATCH", _path(bot), {"avatar": {}})
    assert status == 200, saved
    assert _stored().avatar == {}


def _model_rows(audit: _Log) -> list[dict[str, Any]]:
    return [r["resources"] for r in audit.ours() if r["resources"].get("field") == "model"]


def test_the_audit_names_the_value_a_save_before_the_lock_left(bot, audit, monkeypatch) -> None:
    # Another save lands after the route read the Bot but before the twin's lock:
    # the value this request replaced is that save's, not the route's earlier read.
    _store(model="m-old")
    resolve = bot_config._resolve_bot

    async def a_save_lands_after_the_read(request):
        resolved = await resolve(request)
        _store(model="m-between")
        return resolved

    monkeypatch.setattr(bot_config, "_resolve_bot", a_save_lands_after_the_read)
    status, saved = _send(bot, "PATCH", _path(bot), {"model": "m-new"})
    assert status == 200, saved
    assert _model_rows(audit) == [
        {"bot": ORDINARY, "field": "model", "before": "m-between", "after": "m-new"}
    ]


def test_the_audit_names_the_value_stored_not_one_written_after(bot, audit, monkeypatch) -> None:
    # Another save lands after the twin committed, before the route writes its rows.
    _store(model="m-old")
    memory_line = bot_config._memory_line

    def a_save_lands_after_the_commit(*args: Any) -> None:
        memory_line(*args)
        _store(model="m-later", description="written later")

    monkeypatch.setattr(bot_config, "_memory_line", a_save_lands_after_the_commit)
    status, saved = _send(bot, "PATCH", _path(bot), {"model": "m-new"})
    assert status == 200, saved
    assert _stored().model == "m-later"
    rows = [r["resources"] for r in audit.ours()]
    assert rows == [{"bot": ORDINARY, "field": "model", "before": "m-old", "after": "m-new"}]


def test_a_template_switch_audits_the_binding_it_replaced(bot, audit, monkeypatch) -> None:
    resolve = bot_config._resolve_bot

    async def a_switch_lands_after_the_read(request):
        resolved = await resolve(request)
        _store(kiro_agent="between-template")
        return resolved

    monkeypatch.setattr(bot_config, "_resolve_bot", a_switch_lands_after_the_read)
    status, saved = _send(bot, "PATCH", _path(bot), {"kiro_agent": "other-template"})
    assert status == 200, saved
    assert [r["resources"] for r in audit.ours()] == [
        {
            "bot": ORDINARY,
            "field": "kiro_agent",
            "before": "between-template",
            "after": "other-template",
        }
    ]


@pytest.mark.parametrize("compare", [True, False])
def test_a_template_switch_from_a_bot_with_no_stored_template_takes_the_value_read(
    bot, audit, compare
) -> None:
    # The loader reads an absent ``kiro_agent`` as "", so the read shows "": that value,
    # echoed as the compare (or as an unchanged template), is the binding on disk, and
    # the audit row's before value is that same "".
    from kiro_crew.config.loader_document import update_config_locked

    def no_template(data: dict) -> dict:
        data["agents"][ORDINARY].pop("kiro_agent", None)
        return data

    update_config_locked(mutate=no_template)
    _invalidate_config_cache()
    status, served = _send(bot, "GET", _path(bot))
    assert (status, served["kiro_agent"]) == (200, "")
    body = (
        {"kiro_agent": "other-template", "expected_kiro_agent": ""}
        if compare
        else {"kiro_agent": ""}
    )
    status, saved = _send(bot, "PATCH", _path(bot), body)
    assert status == 200, saved
    assert _stored().kiro_agent == ("other-template" if compare else "")
    rows = [r["resources"] for r in audit.ours() if r["resources"]["field"] == "kiro_agent"]
    assert rows == (
        [{"bot": ORDINARY, "field": "kiro_agent", "before": "", "after": "other-template"}]
        if compare
        else []
    )
