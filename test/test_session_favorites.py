"""``dashboard.session_favorites`` and the reasoning effort a new chat starts on.

A favorite is a saved way to start a chat from the Sessions create menu. These
tests pin the three places it passes through: the load-time coercer, the settings
PUT/GET, and the create route that turns its effort into the new slot's level.
"""

from __future__ import annotations

import dataclasses
import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app_with_agent_routes, _make_state
from dashboard_owner_helpers import as_owner

from conftest import host_abs
from kiro_crew.config.sections import (
    SESSION_FAVORITE_AGENT_MAX_LEN,
    SESSION_FAVORITE_EFFORTS,
    SESSION_FAVORITE_LABEL_MAX_LEN,
    SESSION_FAVORITE_MEMORY_MODES,
    SESSION_FAVORITE_MODEL_MAX_LEN,
    SESSION_FAVORITE_PROJECT_MAX_LEN,
    SESSION_FAVORITES_MAX,
    SESSION_FAVORITES_MAX_JSON_BYTES,
    SessionFavorite,
    _coerce_session_favorites,
    session_favorite_from_raw,
    session_favorite_key,
)
from kiro_crew.dashboard.handlers import files as files_mod

BOT = {
    "agent": "kirocrew-bot",
    "agent_kind": "member",
    "model": "m-large",
    "reasoning_effort": "high",
}
TEMPORARY = {
    "agent": "kirocrew-agent",
    "agent_kind": "template",
    "model": "m-small",
    "memory_mode": "temporary",
}
# This host's filesystem root, so a project fixture is absolute on every platform.
ROOT = host_abs()
REPO = host_abs("repo")


def _full(entry: dict) -> dict:
    """*entry* as GET serializes it: every field, defaults filled in."""
    return {
        "label": "",
        "agent": "",
        "agent_kind": "",
        "model": "",
        "reasoning_effort": "",
        "memory_mode": "",
        "project": "",
        **entry,
    }


def _largest_favorites() -> list[dict]:
    """A full list at every cap, in the character with the longest JSON spelling.

    An emoji is outside the Basic Multilingual Plane, so ``json.dumps`` escapes it
    as a surrogate pair: 12 bytes for what the validator counts as one character.
    """
    wide = "\U0001f600"
    return [
        {
            "label": wide * (SESSION_FAVORITE_LABEL_MAX_LEN - 2) + f"{i:02d}",
            "agent": wide * SESSION_FAVORITE_AGENT_MAX_LEN,
            "agent_kind": "template",
            "model": wide * SESSION_FAVORITE_MODEL_MAX_LEN,
            "reasoning_effort": max(SESSION_FAVORITE_EFFORTS, key=len),
            "memory_mode": max(SESSION_FAVORITE_MEMORY_MODES, key=len),
            "project": ROOT + wide * (SESSION_FAVORITE_PROJECT_MAX_LEN - len(ROOT)),
        }
        for i in range(SESSION_FAVORITES_MAX)
    ]


def _coercer_overflow_lines(caplog) -> list[str]:
    """The coercer's own over-cap lines; another logger's mention of the key is not one."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.config.loader"
        and r.getMessage().startswith("dashboard.session_favorites holds ")
    ]


class TestSessionFavoriteFromRaw:
    def test_a_complete_favorite_round_trips(self):
        favorite, failed = session_favorite_from_raw({**BOT, "label": "Bot, high"})
        assert failed == ""
        assert favorite == SessionFavorite(
            label="Bot, high",
            agent="kirocrew-bot",
            agent_kind="member",
            model="m-large",
            reasoning_effort="high",
            memory_mode="",
        )

    def test_edges_are_trimmed_and_null_reads_as_empty(self):
        favorite, failed = session_favorite_from_raw(
            {
                "agent": "  research-agent ",
                "agent_kind": "template",
                "model": None,
                "memory_mode": None,
            }
        )
        assert failed == ""
        assert favorite is not None
        assert (favorite.agent, favorite.model, favorite.memory_mode) == (
            "research-agent",
            "",
            "",
        )

    def test_a_template_keeps_the_project_it_is_read_from(self, tmp_path):
        favorite, failed = session_favorite_from_raw(
            {"agent": "repo-agent", "agent_kind": "template", "project": str(tmp_path)}
        )
        assert failed == ""
        assert favorite is not None and favorite.project == str(tmp_path)

    def test_a_project_is_kept_as_written_even_when_it_ends_in_a_space(self, tmp_path):
        # A directory's name may end in a space; trimming it would name another one.
        spaced = f"{tmp_path}/repo "
        favorite, failed = session_favorite_from_raw(
            {"agent": "repo-agent", "agent_kind": "template", "project": spaced}
        )
        assert failed == ""
        assert favorite is not None and favorite.project == spaced

    @pytest.mark.parametrize(
        "model",
        ['["deepseek-official","deepseek-v4-flash"]', "openai/o4-mini", "m-large", "auto"],
    )
    def test_a_favorite_keeps_any_model_id_the_list_advertises(self, model):
        favorite, failed = session_favorite_from_raw({"model": model})
        assert failed == ""
        assert favorite is not None and favorite.model == model

    @pytest.mark.parametrize(
        "entry",
        [
            # Only a template is read from a project.
            {"agent": "kirocrew-bot", "agent_kind": "member", "project": REPO},
            {"agent": "repo-agent", "project": REPO},
            {"model": "m-large", "project": REPO},
            # The create takes an absolute directory and nothing a line reader splits.
            {"agent": "repo-agent", "agent_kind": "template", "project": "repo"},
            {"agent": "repo-agent", "agent_kind": "template", "project": host_abs("re\npo")},
            {
                "agent": "repo-agent",
                "agent_kind": "template",
                "project": ROOT + "a" * SESSION_FAVORITE_PROJECT_MAX_LEN,
            },
            {"agent": "repo-agent", "agent_kind": "template", "project": [REPO]},
        ],
    )
    def test_a_project_off_a_template_or_not_an_absolute_path_is_refused(self, entry):
        assert session_favorite_from_raw(entry) == (None, "project")

    def test_the_largest_list_accepted_fits_its_stated_json_size(self):
        largest = _largest_favorites()
        assert all(session_favorite_from_raw(entry)[1] == "" for entry in largest)
        assert len(json.dumps(largest).encode()) <= SESSION_FAVORITES_MAX_JSON_BYTES

    def test_two_favorites_apart_only_in_project_are_two(self):
        one = {"agent": "repo-agent", "agent_kind": "template", "project": host_abs("a")}
        a, _ = session_favorite_from_raw(one)
        b, _ = session_favorite_from_raw({**one, "project": host_abs("b")})
        assert a is not None and b is not None
        assert session_favorite_key(a) != session_favorite_key(b)

    @pytest.mark.parametrize("mode", [None, ""])
    def test_no_mode_follows_the_default(self, mode):
        favorite, failed = session_favorite_from_raw({**BOT, "memory_mode": mode})
        assert failed == ""
        assert favorite is not None and favorite.memory_mode == ""

    @pytest.mark.parametrize("mode", ["incognito", "temporary"])
    def test_an_explicit_ephemeral_mode_is_kept(self, mode):
        favorite, failed = session_favorite_from_raw({"memory_mode": mode})
        assert failed == ""
        assert favorite is not None and favorite.memory_mode == mode

    def test_an_agent_without_a_kind_keeps_name_only_resolution(self):
        favorite, failed = session_favorite_from_raw({"agent": "kirocrew-agent"})
        assert failed == ""
        assert favorite is not None and favorite.agent_kind == ""

    @pytest.mark.parametrize(
        ("entry", "field"),
        [
            ("not-a-dict", "entry"),
            ({}, "entry"),
            ({"memory_mode": "persistent"}, "memory_mode"),
            ({**BOT, "memory_mode": "persistent"}, "memory_mode"),
            ({"memory_mode": ""}, "entry"),
            ({"memory_mode": None, "label": "only a label"}, "entry"),
            ({**BOT, "label": "x" * 81}, "label"),
            ({**BOT, "label": "line\nbreak"}, "label"),
            ({**BOT, "agent": "../escape"}, "agent"),
            ({**BOT, "agent": 5}, "agent"),
            ({"agent_kind": "member", "model": "m"}, "agent_kind"),
            ({**BOT, "agent_kind": "crew"}, "agent_kind"),
            ({**BOT, "model": "line\nbreak"}, "model"),
            ({**BOT, "model": "m" * 256}, "model"),
            ({**BOT, "model": 5}, "model"),
            ({**BOT, "reasoning_effort": "minimal"}, "reasoning_effort"),
            ({**BOT, "memory_mode": "forever"}, "memory_mode"),
            ({**BOT, "memory_mode": "Temporary"}, "memory_mode"),
            ({**BOT, "memory_mode": 1}, "memory_mode"),
            ({**BOT, "memory_mode": ["temporary"]}, "memory_mode"),
        ],
    )
    def test_a_malformed_favorite_names_the_field(self, entry, field):
        favorite, failed = session_favorite_from_raw(entry)
        assert favorite is None
        assert failed == field

    def test_memory_modes_match_the_session_layer(self):
        from kiro_crew.execution_context import MEMORY_MODES

        # Every mode a favorite can name is a session mode; persistent is not
        # one of them, since only Incognito or Temporary overrides the default,
        # and "" (follow the default) is listed.
        assert "" in SESSION_FAVORITE_MEMORY_MODES
        assert set(SESSION_FAVORITE_MEMORY_MODES) - {""} == set(MEMORY_MODES) - {"persistent"}


class TestCoerceSessionFavorites:
    def test_malformed_rows_are_dropped_and_the_rest_kept_in_order(self):
        got = _coerce_session_favorites([BOT, {"agent_kind": "member"}, "x", TEMPORARY])
        assert [f.agent for f in got] == ["kirocrew-bot", "kirocrew-agent"]

    def test_a_persistent_row_and_one_that_sets_nothing_drop(self):
        got = _coerce_session_favorites(
            [{**BOT, "memory_mode": "persistent"}, {"memory_mode": ""}, TEMPORARY]
        )
        assert [(f.agent, f.memory_mode) for f in got] == [("kirocrew-agent", "temporary")]

    def test_the_key_names_every_field(self):
        values = {f.name: f"v-{i}" for i, f in enumerate(dataclasses.fields(SessionFavorite))}
        assert session_favorite_key(SessionFavorite(**values)) == tuple(values.values())

    def test_a_repeated_favorite_keeps_its_first_copy(self):
        got = _coerce_session_favorites([BOT, TEMPORARY, dict(BOT), {**BOT, "label": "Named"}])
        assert [(f.agent, f.label) for f in got] == [
            ("kirocrew-bot", ""),
            ("kirocrew-agent", ""),
            ("kirocrew-bot", "Named"),
        ]

    def test_a_non_list_is_empty(self):
        assert _coerce_session_favorites({"agent": "x"}) == []

    def test_the_count_is_capped_and_the_rest_said_once(self, caplog):
        rows = [{"model": f"m-{i}"} for i in range(SESSION_FAVORITES_MAX + 5)]
        with caplog.at_level("WARNING", logger="kiro_crew.config.loader"):
            got = _coerce_session_favorites(rows)
            _coerce_session_favorites(rows)
        assert [f.model for f in got] == [f"m-{i}" for i in range(SESSION_FAVORITES_MAX)]
        said = _coercer_overflow_lines(caplog)
        assert len(said) == 1
        assert f"holds 5 favorites past the {SESSION_FAVORITES_MAX} kept" in said[0]

    def test_another_over_long_list_with_the_same_count_is_said_again(self, caplog):
        first = [{"model": f"m-{i}"} for i in range(SESSION_FAVORITES_MAX + 3)]
        second = first[:SESSION_FAVORITES_MAX] + [{"model": f"n-{i}"} for i in range(3)]
        with caplog.at_level("WARNING", logger="kiro_crew.config.loader"):
            _coerce_session_favorites(first)
            _coerce_session_favorites(second)
        assert len(_coercer_overflow_lines(caplog)) == 2

    def test_the_warning_state_holds_one_list_and_only_kept_keys_are_tracked(self, monkeypatch):
        from kiro_crew.config import sections_dashboard_favorites as owner

        # The coercer's duplicate tracker is the module's only ``set()`` call, so a
        # recording subclass bound there sees every key it keeps.
        sizes: list[int] = []

        class _Seen(set):
            def add(self, item):
                super().add(item)
                sizes.append(len(self))

        monkeypatch.setattr(owner, "set", _Seen, raising=False)
        rows = [{"model": f"m-{i}"} for i in range(SESSION_FAVORITES_MAX * 50)]
        _coerce_session_favorites(rows)
        assert sizes and max(sizes) <= SESSION_FAVORITES_MAX
        for n in range(1, 6):
            _coerce_session_favorites(rows[: SESSION_FAVORITES_MAX + n])
        assert len(owner._OVERFLOW_WARNED) == 1
        assert max(sizes) <= SESSION_FAVORITES_MAX

    def test_a_list_within_the_cap_says_nothing(self, caplog):
        with caplog.at_level("WARNING", logger="kiro_crew.config.loader"):
            _coerce_session_favorites([BOT, "x"] * SESSION_FAVORITES_MAX)
        assert not _coercer_overflow_lines(caplog)

    def test_the_loader_reads_the_dashboard_section(self, tmp_path):
        from kiro_crew.config.loader import KiroCrewConfig

        path = tmp_path / "config.json"
        path.write_text(
            '{"dashboard": {"session_favorites": [{"model": "m-small", "memory_mode": "temporary"}, 7]}}',
            encoding="utf-8",
        )
        with patch("kiro_crew.config.loader.config_path", return_value=path):
            cfg = KiroCrewConfig.load()
        assert cfg.dashboard.session_favorites == [
            SessionFavorite(model="m-small", memory_mode="temporary")
        ]


@pytest.fixture()
def config_app(tmp_path):
    """``/api/dashboard/config`` on a throwaway config file, defaulting to the owner."""
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")

    app = as_owner(web.Application())
    app.router.add_get("/api/dashboard/config", files_mod.api_dashboard_config)
    app.router.add_put("/api/dashboard/config", files_mod.api_dashboard_config)
    with (
        patch("kiro_crew.config.loader.config_path", return_value=path),
        patch("kiro_crew.dashboard.handlers.files._sel", return_value=MagicMock()),
    ):
        yield app


class TestDashboardConfigSessionFavorites:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("reader", ["owner", "app", "relayed-pane", "owner-patch"])
    async def test_general_config_omits_favorites(self, config_app, reader):
        from kiro_crew.dashboard.handlers import api_kirocrew_config, api_kirocrew_config_patch
        from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

        path = "/api/config/kirocrew"
        config_app.router.add_get(path, api_kirocrew_config)
        config_app.router.add_patch(path, api_kirocrew_config_patch)
        headers = {"app": {"X-Test-App": "notes"}, "relayed-pane": {PANE_RELAY_MARKER: "1"}}
        favorite = {**TEMPORARY, "project": REPO}
        async with TestClient(TestServer(config_app)) as client:
            saved = await client.put(
                "/api/dashboard/config", json={"session_favorites": [favorite]}
            )
            assert saved.status == 200
            if reader == "owner-patch":
                response = await client.patch(path, json={"path": "auto_update", "value": False})
            else:
                response = await client.get(path, headers=headers.get(reader, {}))
            assert response.status == 200
            assert "session_favorites" not in (await response.json())["dashboard"]
            stored = await (await client.get("/api/dashboard/config")).json()
            assert stored["session_favorites"] == [_full(favorite)]

    @pytest.mark.asyncio
    async def test_a_saved_list_reads_back_in_order(self, config_app):
        async with TestClient(TestServer(config_app)) as client:
            resp = await client.put(
                "/api/dashboard/config", json={"session_favorites": [TEMPORARY, BOT]}
            )
            assert resp.status == 200
            assert await resp.json() == {"ok": True}
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["session_favorites"] == [_full(TEMPORARY), _full(BOT)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reader", ["app", "relayed-pane", "teammate"])
    async def test_favorites_are_visible_only_to_the_dashboard_readers(
        self, config_app, monkeypatch, reader
    ):
        from teammate_caller import enable_teammates, publish_teammate

        from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

        headers = {}
        if reader == "teammate":
            enable_teammates(monkeypatch)

            @web.middleware
            async def teammate_read(request, handler):
                if request.method == "GET":
                    publish_teammate(request)
                return await handler(request)

            config_app.middlewares.append(teammate_read)
        elif reader == "app":
            headers["X-Test-App"] = "notes"
        else:
            headers[PANE_RELAY_MARKER] = "1"

        favorite = {**TEMPORARY, "project": REPO, "label": "Project review"}
        async with TestClient(TestServer(config_app)) as client:
            saved = await client.put(
                "/api/dashboard/config", json={"session_favorites": [favorite]}
            )
            assert saved.status == 200
            response = await client.get("/api/dashboard/config", headers=headers)
            assert response.status == 200
            assert (await response.json())["session_favorites"] == (
                [_full(favorite)] if reader == "teammate" else []
            )

    @pytest.mark.asyncio
    async def test_the_app_and_pane_write_gates_protect_favorites(self, config_app):
        from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

        path = "/api/dashboard/config"
        assert classify(config_app.router, "GET", path) is PaneRouteClass.ALLOW
        assert classify(config_app.router, "PUT", path) is not PaneRouteClass.ALLOW
        async with TestClient(TestServer(config_app)) as client:
            saved = await client.put(path, json={"session_favorites": [BOT]})
            assert saved.status == 200
            refused = await client.put(
                path, headers={"X-Test-App": "notes"}, json={"session_favorites": []}
            )
            assert refused.status == 403
            assert (await refused.json())["code"] == "owner_only"
            assert (await (await client.get(path)).json())["session_favorites"] == [_full(BOT)]

    @pytest.mark.asyncio
    async def test_a_write_on_the_list_as_saved_lands(self, config_app):
        async with TestClient(TestServer(config_app)) as client:
            await client.put("/api/dashboard/config", json={"session_favorites": [BOT]})
            base = (await (await client.get("/api/dashboard/config")).json())["session_favorites"]
            resp = await client.put(
                "/api/dashboard/config",
                json={"session_favorites": [BOT, TEMPORARY], "session_favorites_base": base},
            )
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["session_favorites"] == [_full(BOT), _full(TEMPORARY)]

    @pytest.mark.asyncio
    async def test_a_write_on_a_list_another_save_changed_is_refused(self, config_app):
        async with TestClient(TestServer(config_app)) as client:
            await client.put("/api/dashboard/config", json={"session_favorites": [BOT]})
            base = (await (await client.get("/api/dashboard/config")).json())["session_favorites"]
            # Another tab adds a favorite after this one read the list.
            await client.put("/api/dashboard/config", json={"session_favorites": [BOT, TEMPORARY]})
            resp = await client.put(
                "/api/dashboard/config",
                json={"session_favorites": [], "session_favorites_base": base},
            )
            assert resp.status == 409
            assert (await resp.json())["code"] == "session_favorites_changed"
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["session_favorites"] == [_full(BOT), _full(TEMPORARY)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [{"session_favorites_base": []}, {"session_favorites": [], "session_favorites_base": "x"}],
    )
    async def test_a_base_needs_a_list_and_the_favorites_it_was_for(self, config_app, body):
        async with TestClient(TestServer(config_app)) as client:
            resp = await client.put("/api/dashboard/config", json=body)
            assert resp.status == 400
            assert (await resp.json())["field"] == "base"

    @pytest.mark.asyncio
    async def test_an_empty_list_clears_them(self, config_app):
        async with TestClient(TestServer(config_app)) as client:
            await client.put("/api/dashboard/config", json={"session_favorites": [BOT]})
            resp = await client.put("/api/dashboard/config", json={"session_favorites": []})
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["session_favorites"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("value", "field"),
        [
            ("not-a-list", "list"),
            ([BOT] * (SESSION_FAVORITES_MAX + 1), "list"),
            ([BOT, {**BOT, "reasoning_effort": "turbo"}], "1.reasoning_effort"),
            ([{"agent_kind": "member"}], "0.agent_kind"),
            ([BOT, {"memory_mode": ""}], "1.entry"),
            ([{**BOT, "memory_mode": "forever"}], "0.memory_mode"),
            ([{**BOT, "memory_mode": "persistent"}], "0.memory_mode"),
            ([BOT, TEMPORARY, {**BOT, "agent": " kirocrew-bot "}], "2.duplicate"),
        ],
    )
    async def test_a_malformed_list_is_refused_and_nothing_is_written(
        self, config_app, value, field
    ):
        async with TestClient(TestServer(config_app)) as client:
            resp = await client.put("/api/dashboard/config", json={"session_favorites": value})
            assert resp.status == 400
            body = await resp.json()
            assert body["code"] == "invalid_session_favorites"
            assert body["field"] == field
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["session_favorites"] == []

    @pytest.mark.asyncio
    async def test_a_full_list_of_long_projects_saves_on_the_list_it_was_built_on(self, config_app):
        # Twenty template favorites at the longest project path, sent with the
        # same list as its base: well past the shared 64 KB request cap.
        prefix_len = len(host_abs("00")) + 1
        tail = "p" * (SESSION_FAVORITE_PROJECT_MAX_LEN - prefix_len)
        full = [
            {"agent": "repo-agent", "agent_kind": "template", "project": host_abs(f"{i:02d}", tail)}
            for i in range(SESSION_FAVORITES_MAX)
        ]
        async with TestClient(TestServer(config_app)) as client:
            first = await client.put("/api/dashboard/config", json={"session_favorites": full})
            assert first.status == 200
            base = (await (await client.get("/api/dashboard/config")).json())["session_favorites"]
            resp = await client.put(
                "/api/dashboard/config",
                json={"session_favorites": full[::-1], "session_favorites_base": base},
            )
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["session_favorites"] == [_full(entry) for entry in full[::-1]]

    @pytest.mark.asyncio
    async def test_the_largest_list_saves_from_a_client_that_escapes_every_character(
        self, config_app
    ):
        # aiohttp's `json=` encodes with `json.dumps`, which escapes every
        # character outside ASCII: the emoji take 12 bytes each on the wire.
        largest = _largest_favorites()
        async with TestClient(TestServer(config_app)) as client:
            first = await client.put("/api/dashboard/config", json={"session_favorites": largest})
            assert first.status == 200
            base = (await (await client.get("/api/dashboard/config")).json())["session_favorites"]
            resp = await client.put(
                "/api/dashboard/config",
                json={"session_favorites": largest[::-1], "session_favorites_base": base},
            )
            assert resp.status == 200
            got = await (await client.get("/api/dashboard/config")).json()
        assert got["session_favorites"] == [_full(entry) for entry in largest[::-1]]

    @pytest.mark.asyncio
    async def test_a_list_config_local_json_sets_is_refused_as_overlay_owned(
        self, config_app, tmp_path
    ):
        # The GET shows the overlay's list, and the editor sends it as its base.
        # The PUT names the overlay, which a retry cannot fix, rather than
        # `session_favorites_changed`, which the editor retries.
        from kiro_crew.config.loader import config_local_path

        overlay = config_local_path()
        overlay.write_text(json.dumps({"dashboard": {"session_favorites": [BOT]}}), "utf-8")
        try:
            async with TestClient(TestServer(config_app)) as client:
                base = (await (await client.get("/api/dashboard/config")).json())[
                    "session_favorites"
                ]
                assert base == [_full(BOT)]
                resp = await client.put(
                    "/api/dashboard/config",
                    json={"session_favorites": [BOT, TEMPORARY], "session_favorites_base": base},
                )
                assert resp.status == 409
                assert (await resp.json())["code"] == "config_overlay_owned"
        finally:
            overlay.unlink()
        stored = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert "session_favorites" not in stored.get("dashboard", {})


class TestCreateTakesAReasoningEffort:
    @pytest.mark.asyncio
    async def test_a_new_chat_starts_on_the_named_level(self, tmp_path):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
            resp = await client.post(
                "/api/chat/slots", json={"name": "fav-high", "reasoning_effort": "high"}
            )
            assert resp.status in (200, 201)
        assert state._slots["fav-high"].reasoning_effort == "high"

    @pytest.mark.asyncio
    async def test_omitted_keeps_the_default(self, tmp_path):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
            resp = await client.post("/api/chat/slots", json={"name": "fav-plain"})
            assert resp.status in (200, 201)
        assert state._slots["fav-plain"].reasoning_effort == ""

    @pytest.mark.asyncio
    async def test_a_tab_onto_an_existing_chat_keeps_that_chats_level(self, tmp_path):
        # Constructor-only, like the model: naming a live slot opens a tab onto
        # it, and its own level is not overwritten by the create's.
        state = _make_state(tmp_path)
        state.get_or_create_slot("fav-live").reasoning_effort = "low"
        async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
            resp = await client.post(
                "/api/chat/slots", json={"name": "fav-live", "reasoning_effort": "high"}
            )
            assert resp.status in (200, 201)
        assert state._slots["fav-live"].reasoning_effort == "low"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("level", ["turbo", 3, "HIGH", None])
    async def test_an_unknown_level_is_refused_before_anything_is_made(self, tmp_path, level):
        state = _make_state(tmp_path)
        async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
            resp = await client.post(
                "/api/chat/slots", json={"name": "fav-bad", "reasoning_effort": level}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "effort_rejected"
        assert "fav-bad" not in state._slots

    @pytest.mark.asyncio
    async def test_a_level_only_a_backend_advertised_is_refused(self, tmp_path, monkeypatch):
        # A runtime-advertised level gets no restore marker on this path, so a
        # restart would silently drop it; the create accepts canonical levels only.
        from kiro_crew.dashboard import chat_persistence

        monkeypatch.setattr(
            chat_persistence,
            "_reasoning_effort_values",
            chat_persistence.get_reasoning_effort_values() | {"ultra"},
        )
        state = _make_state(tmp_path)
        async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
            resp = await client.post(
                "/api/chat/slots", json={"name": "fav-ultra", "reasoning_effort": "ultra"}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "effort_rejected"
        assert "fav-ultra" not in state._slots
