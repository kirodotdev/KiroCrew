"""A local-folder ``theme.install`` preview passes install admission first."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from theme_install_helpers import _make_theme

import kiro_crew.dashboard.handlers.themes as theme_handlers
import kiro_crew.platform.governance_profiles as gov_mod
import kiro_crew.sel as sel_mod
from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard import change_cards_readers as readers
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import change_cards_propose
from kiro_crew.dashboard.state import _ChatSlot

KIND = "theme.install"
SLOT = "chat-1"
SK = f"dashboard:{SLOT}"

_DENY = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {"theme_install": {"enabled": False}},
}
_SILENT = {"version": 1, "boot": {"fail_closed": True}}
_SOURCE_READERS = (
    "preview_theme_install",
    "_read_theme_card_manifest",
    "_resolve_local_source",
    "safe_read_file_bytes_nolink",
)


class _State:
    """The slice of ``DashboardState`` a proposal needs before storage."""

    def __init__(self) -> None:
        self._slots = {SLOT: _ChatSlot(SLOT)}
        self._change_card_store = CardStore(None)

    def get_slot(self, name: str):
        return self._slots.get(name)


@pytest.fixture
def decisions(monkeypatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    class _Recorder:
        def log_governance_decision(self, **kw: Any) -> None:
            rows.append(kw)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Recorder())
    return rows


@pytest.fixture
def themes_root(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "themes"
    root.mkdir()
    monkeypatch.setattr(theme_handlers, "_themes_dir", lambda: root)
    monkeypatch.setattr(theme_handlers, "_installed_theme_dir", lambda slug: root / slug)
    return root


def _no_source_reads(monkeypatch) -> list[str]:
    called: list[str] = []

    def _trap(name: str):
        def _fail(*_a: Any, **_k: Any):
            called.append(name)
            raise AssertionError(f"{name} ran for a proposal policy refuses")

        return _fail

    for name in _SOURCE_READERS:
        monkeypatch.setattr(theme_handlers, name, _trap(name))
    return called


def _source(tmp_path: Path) -> dict[str, str]:
    src = _make_theme(tmp_path / "src", name="Governed Pack")
    return {"type": "local", "path": str(src)}


def _build(source: dict[str, str], state: Any = None):
    return asyncio.run(
        readers.build(
            KIND,
            catalog.validate_params(KIND, {"source": source}),
            state=state,
            app=None,
            session_key=SK,
        )
    )


def _dashboard_denies() -> None:
    """A profile bound to the dashboard surface that turns theme installs off."""
    assert gov_mod._PROFILES_DIR is not None
    (gov_mod._PROFILES_DIR / "dash.json").write_text(
        json.dumps(
            {
                "name": "dash",
                "bind": {"type": "surface", "id": "dashboard"},
                "capabilities": {"theme_install": {"enabled": False}},
            }
        ),
        encoding="utf-8",
    )
    gov_mod.reset_store()


def _stored_card(
    state: _State,
    source: dict[str, str],
    session_key: str,
    agents: tuple[str, ...] | None = (),
) -> dict[str, Any]:
    """A pending card as its preview stored it, without running admission here.

    *agents* are the proposing agents the preview recorded; ``None`` stores a
    context with no record of them, as a card from an earlier build has.
    """
    params = catalog.validate_params(KIND, {"source": source})
    context = theme_handlers.preview_theme_install(source, lambda _path: True)
    if agents is not None:
        context["proposer_agents"] = list(agents)
    return state._change_card_store.propose(
        slot_key=SLOT,
        session_key=session_key,
        kind=KIND,
        params=params,
        reason="a nicer look",
        preview=catalog.build_preview(KIND, params, {}, context),
        before={},
        context=context,
    )


def _press(state: _State, card_id: str, monkeypatch) -> web.Response:
    """The install route as the card middleware hands it an admitted press."""

    async def _no_write_refusal(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(theme_handlers, "_theme_write_refusal", _no_write_refusal)
    app = web.Application()
    app["state"] = state
    request = make_mocked_request(
        "POST", "/api/themes/install", headers={routes.HEADER_CARD_ID: card_id}, app=app
    )
    request[routes._REQ_CARD_STEP_RAN] = True
    return asyncio.run(theme_handlers.api_themes_install(request))


def test_a_denying_policy_refuses_the_card_before_any_source_is_read(
    tmp_path, monkeypatch, decisions, themes_root
):
    _install(_DENY)
    called = _no_source_reads(monkeypatch)

    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(_source(tmp_path), _State())

    assert exc.value.code == "theme_install_denied"
    assert exc.value.message == (
        "theme installation disabled by policy (policy denies: capability disabled)"
    )
    assert called == []
    assert list(themes_root.iterdir()) == []
    assert [(d["scope"], d["outcome"], d["layer"]) for d in decisions] == [
        ("capabilities.theme_install", "denied", "policy")
    ]


def test_the_refusal_is_the_install_routes_own_decision_and_record(
    tmp_path, monkeypatch, decisions
):
    _install(_DENY)
    _no_source_reads(monkeypatch)

    refused = theme_handlers._theme_install_admission()
    assert refused is not None and refused.status == 403
    route_error = json.loads(refused.text)["error"]
    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(_source(tmp_path))

    assert route_error in exc.value.message
    route_record, card_record = decisions
    # One decision, two audit operations: a preview is never read as an install.
    assert route_record["tool_name"] == "api_themes_install"
    assert card_record["tool_name"] == "theme_install_preview"
    # The card asks for its proposing session; a Settings install asks for none.
    assert (card_record["session_key"], route_record["session_key"]) == (SK, "")
    differ = {"tool_name", "session_key"}
    assert {k: v for k, v in card_record.items() if k not in differ} == {
        k: v for k, v in route_record.items() if k not in differ
    }


def test_the_agents_proposal_is_refused_and_no_card_is_stored(
    tmp_path, monkeypatch, decisions, themes_root
):
    _install(_DENY)
    called = _no_source_reads(monkeypatch)
    state = _State()

    with pytest.raises(catalog.CardCatalogError) as exc:
        asyncio.run(
            change_cards_propose.propose_in_slot(
                state,
                SLOT,
                SK,
                kind=KIND,
                params={"source": _source(tmp_path)},
                reason="a nicer look",
            )
        )

    assert exc.value.code == "theme_install_denied"
    assert "disabled by policy" in exc.value.message
    assert called == []
    assert state._change_card_store.pending(SLOT) == []
    assert [d["outcome"] for d in decisions] == ["denied"]


def test_a_governance_error_fails_closed(tmp_path, monkeypatch, decisions):
    _install(_SILENT)
    called = _no_source_reads(monkeypatch)

    def _boom(*_a: Any, **_k: Any):
        raise RuntimeError("governance backend down")

    monkeypatch.setattr(gov_mod, "governance_permits", _boom)
    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(_source(tmp_path))

    assert exc.value.code == "theme_install_denied"
    assert exc.value.message == "theme installation blocked (governance unavailable)"
    assert called == []
    assert [(d["outcome"], d["reason"]) for d in decisions] == [
        ("denied", "governance unavailable (fail-closed)")
    ]


def test_an_evaluation_error_inside_governance_denies_too(tmp_path, monkeypatch, decisions):
    _install(_SILENT)
    called = _no_source_reads(monkeypatch)
    monkeypatch.setattr(
        gov_mod,
        "resolve_active_scope",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(_source(tmp_path))

    assert exc.value.code == "theme_install_denied"
    assert exc.value.message.startswith("theme installation disabled by policy (")
    assert called == []
    assert [d["outcome"] for d in decisions][-1] == "denied"


@pytest.mark.parametrize("policy", [None, _SILENT], ids=["ungoverned", "policy_silent"])
def test_a_permitting_policy_previews_as_before(policy, tmp_path, decisions, themes_root):
    _install(policy)

    preview, before, context = _build(_source(tmp_path), _State())

    assert before == {}
    assert context["name"] == "Governed Pack"
    assert context["slug"] == "lcars"
    assert context["level"] == 0
    assert "replaces" not in context
    assert "selected_theme" not in context
    assert context["action"] == "install"
    assert preview
    assert list(themes_root.iterdir()) == []
    assert [
        (d["scope"], d["outcome"]) for d in decisions if d["scope"] == "capabilities.theme_install"
    ] == [("capabilities.theme_install", "allowed")]
    # The manifest read itself was asked too, before the open and of the opened file.
    assert {(d["scope"], d["outcome"], d["tool_name"]) for d in decisions} >= {
        ("filesystem.read", "allowed", "theme_install_preview")
    }


def test_the_gate_runs_before_the_preview_on_a_permit(tmp_path, monkeypatch, themes_root):
    _install(None)
    order: list[str] = []
    real_admission = theme_handlers._theme_install_admission
    real_preview = theme_handlers.preview_theme_install

    def _admission(**kwargs: Any):
        order.append("admission")
        return real_admission(**kwargs)

    def _preview(source: Any, read_allowed: Any):
        order.append("preview")
        return real_preview(source, read_allowed)

    monkeypatch.setattr(theme_handlers, "_theme_install_admission", _admission)
    monkeypatch.setattr(theme_handlers, "preview_theme_install", _preview)

    _build(_source(tmp_path))

    assert order == ["admission", "preview"]


def test_a_dashboard_profile_that_denies_refuses_the_agents_proposal(
    tmp_path, monkeypatch, decisions, themes_root
):
    # The policy permits; the profile bound to the proposing session does not.
    _install(_SILENT)
    _dashboard_denies()
    called = _no_source_reads(monkeypatch)
    state = _State()

    with pytest.raises(catalog.CardCatalogError) as exc:
        asyncio.run(
            change_cards_propose.propose_in_slot(
                state,
                SLOT,
                SK,
                kind=KIND,
                params={"source": _source(tmp_path)},
                reason="a nicer look",
            )
        )

    assert exc.value.code == "theme_install_denied"
    assert "profile denies: capability disabled" in exc.value.message
    assert called == []
    assert state._change_card_store.pending(SLOT) == []
    assert [(d["outcome"], d["layer"], d["session_key"]) for d in decisions] == [
        ("denied", "profile", SK)
    ]


def test_the_press_rechecks_the_proposing_sessions_profile(
    tmp_path, monkeypatch, decisions, themes_root
):
    # Previewed while permitted; the profile turns installs off before the press.
    _install(_SILENT)
    state = _State()
    rec = _stored_card(state, _source(tmp_path), SK)
    _dashboard_denies()

    resp = _press(state, rec["id"], monkeypatch)

    assert resp.status == 403
    assert "profile denies: capability disabled" in json.loads(resp.text)["error"]
    assert list(themes_root.iterdir()) == []
    assert [(d["outcome"], d["layer"], d["session_key"], d["tool_name"]) for d in decisions] == [
        ("denied", "profile", SK, "api_themes_install")
    ]


def test_a_card_press_with_no_proposing_session_fails_closed(
    tmp_path, monkeypatch, decisions, themes_root
):
    _install(_SILENT)
    state = _State()
    rec = _stored_card(state, _source(tmp_path), "")
    asked: list[Any] = []
    monkeypatch.setattr(gov_mod, "governance_permits", lambda *a, **k: asked.append((a, k)))

    resp = _press(state, rec["id"], monkeypatch)

    assert resp.status == 403
    assert json.loads(resp.text) == {
        "error": "theme installation blocked (card has no proposing session)",
        "code": "theme_install_no_proposer",
    }
    assert asked == []
    assert list(themes_root.iterdir()) == []
    assert [(d["outcome"], d["reason"]) for d in decisions] == [
        ("denied", "card has no proposing session (fail-closed)")
    ]


AGENT = "theme-agent"


def _agent_denies() -> None:
    """A ``task`` profile on the proposing chat's agent that turns theme installs off."""
    assert gov_mod._PROFILES_DIR is not None
    (gov_mod._PROFILES_DIR / "agent.json").write_text(
        json.dumps(
            {
                "name": "agent",
                "bind": {"type": "task", "id": AGENT},
                "capabilities": {"theme_install": {"enabled": False}},
            }
        ),
        encoding="utf-8",
    )
    gov_mod.reset_store()


def test_the_proposing_agents_profile_refuses_the_proposal(
    tmp_path, monkeypatch, decisions, themes_root
):
    # The policy and the session permit; the agent the chat runs as does not.
    _install(_SILENT)
    _agent_denies()
    called = _no_source_reads(monkeypatch)
    state = _State()
    state._slots[SLOT].agent = AGENT

    with pytest.raises(catalog.CardCatalogError) as exc:
        asyncio.run(
            change_cards_propose.propose_in_slot(
                state,
                SLOT,
                SK,
                kind=KIND,
                params={"source": _source(tmp_path)},
                reason="a nicer look",
            )
        )

    assert exc.value.code == "theme_install_denied"
    assert "profile denies: capability disabled" in exc.value.message
    assert called == []
    assert state._change_card_store.pending(SLOT) == []
    assert [(d["outcome"], d["session_key"], d.get("agent")) for d in decisions][-1] == (
        "denied",
        SK,
        AGENT,
    )


def test_the_press_rechecks_the_proposing_agents_profile(
    tmp_path, monkeypatch, decisions, themes_root
):
    _install(_SILENT)
    state = _State()
    state._slots[SLOT].agent = AGENT
    rec = _stored_card(state, _source(tmp_path), SK)
    _agent_denies()

    resp = _press(state, rec["id"], monkeypatch)

    assert resp.status == 403
    assert "profile denies: capability disabled" in json.loads(resp.text)["error"]
    assert list(themes_root.iterdir()) == []
    assert [(d["outcome"], d.get("agent"), d["tool_name"]) for d in decisions][-1] == (
        "denied",
        AGENT,
        "api_themes_install",
    )


def test_settings_installs_keep_the_policy_only_admission(decisions):
    # A Settings install has no proposing session: the owner asks for it directly.
    _install(_SILENT)
    _dashboard_denies()

    assert theme_handlers._theme_install_admission() is None
    assert [(d["outcome"], d["session_key"]) for d in decisions] == [("allowed", "")]


def _read_denied_under(root: Path) -> None:
    """A policy that permits theme installs but denies reading anything under *root*."""
    _install(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "filesystem": {"read": {"mode": "deny", "deny": [f"{root.resolve()}/**"]}},
        }
    )


def _read_rows(decisions: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [
        (d["outcome"], d.get("agent"), d["tool_name"])
        for d in decisions
        if d["scope"] == "filesystem.read"
    ]


def test_a_read_ceiling_that_denies_the_manifest_refuses_the_preview(
    tmp_path, decisions, themes_root
):
    # Theme installs are permitted; reading the pack's folder is not.
    src = _make_theme(tmp_path / "src", name="Governed Pack")
    _read_denied_under(src)

    with pytest.raises(catalog.CardCatalogError) as exc:
        _build({"type": "local", "path": str(src)}, _State())

    assert exc.value.code == "invalid_theme"
    assert "Governed Pack" not in exc.value.message
    assert ("denied", "kirocrew", "theme_install_preview") in _read_rows(decisions)
    assert list(themes_root.iterdir()) == []


def test_a_folder_link_to_a_denied_pack_is_refused(tmp_path, decisions, themes_root):
    from kiro_crew.testing.links import make_dir_link

    denied = tmp_path / "denied"
    _make_theme(denied / "pack", name="Linked Pack")
    make_dir_link(tmp_path / "ok", denied)
    _read_denied_under(denied)

    with pytest.raises(catalog.CardCatalogError) as exc:
        _build({"type": "local", "path": str(tmp_path / "ok" / "pack" / "theme")}, _State())

    assert exc.value.code == "invalid_theme"
    assert "Linked Pack" not in exc.value.message
    assert ("denied", "kirocrew", "theme_install_preview") in _read_rows(decisions)


def test_the_proposing_agents_read_ceiling_refuses_the_preview(tmp_path, decisions, themes_root):
    # The session may read the pack; the agent the chat runs as may not, by a
    # real ``task`` profile rule (a profile parses ``filesystem.read`` as a policy does).
    _install(_SILENT)
    source = _source(tmp_path)
    (gov_mod._PROFILES_DIR / "agent.json").write_text(
        json.dumps(
            {
                "name": "agent",
                "bind": {"type": "task", "id": AGENT},
                "filesystem": {
                    "read": {"mode": "deny", "deny": [f"{Path(source['path']).resolve()}/**"]}
                },
            }
        ),
        encoding="utf-8",
    )
    gov_mod.reset_store()
    state = _State()
    state._slots[SLOT].agent = AGENT

    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(source, state)

    assert exc.value.code == "invalid_theme"
    rows = _read_rows(decisions)
    assert ("allowed", "kirocrew", "theme_install_preview") in rows
    assert ("denied", AGENT, "theme_install_preview") in rows


def test_the_press_asks_the_agent_that_proposed_the_card_after_a_switch(
    tmp_path, monkeypatch, decisions, themes_root
):
    # Agent A proposed; A's profile then turns installs off and the chat moves to B.
    _install(_SILENT)
    state = _State()
    state._slots[SLOT].agent = AGENT
    rec = _stored_card(state, _source(tmp_path), SK, (AGENT,))
    _agent_denies()
    state._slots[SLOT].agent = "other-agent"

    resp = _press(state, rec["id"], monkeypatch)

    assert resp.status == 403
    assert "profile denies: capability disabled" in json.loads(resp.text)["error"]
    assert list(themes_root.iterdir()) == []
    assert ("denied", AGENT, "api_themes_install") in [
        (d["outcome"], d.get("agent"), d["tool_name"]) for d in decisions
    ]


def test_a_theme_card_with_no_recorded_proposer_agents_fails_closed(
    tmp_path, monkeypatch, decisions, themes_root
):
    _install(_SILENT)
    state = _State()
    rec = _stored_card(state, _source(tmp_path), SK, None)
    asked: list[Any] = []
    monkeypatch.setattr(gov_mod, "governance_permits", lambda *a, **k: asked.append((a, k)))

    resp = _press(state, rec["id"], monkeypatch)

    assert resp.status == 403
    assert json.loads(resp.text) == {
        "error": "theme installation blocked (card has no proposing session)",
        "code": "theme_install_no_proposer",
    }
    assert asked == []
    assert list(themes_root.iterdir()) == []


def test_a_re_preview_keeps_the_proposers_agents(tmp_path, decisions, themes_root):
    # The owner's re-preview after a switch still asks the agent that proposed.
    _install(_SILENT)
    _agent_denies()
    state = _State()
    state._slots[SLOT].agent = "other-agent"
    source = _source(tmp_path)

    with pytest.raises(catalog.CardCatalogError) as exc:
        asyncio.run(
            readers.build(
                KIND,
                catalog.validate_params(KIND, {"source": source}),
                state=state,
                app=None,
                session_key=SK,
                agents=(AGENT,),
            )
        )

    assert exc.value.code == "theme_install_denied"
    assert ("denied", AGENT) in [(d["outcome"], d.get("agent")) for d in decisions]


def test_the_press_asks_admission_off_the_event_loop(tmp_path, monkeypatch, themes_root):
    # Admission reads the profile store (a directory scan) for each agent, so a
    # card press must not run it on the gateway's event loop.
    import threading

    _install(_SILENT)
    state = _State()
    state._slots[SLOT].agent = AGENT
    rec = _stored_card(state, _source(tmp_path), SK, (AGENT,))
    on_loop: list[bool] = []

    def _admission(**_k: Any) -> web.Response:
        on_loop.append(threading.current_thread() is threading.main_thread())
        return web.json_response({"error": "stop here", "code": "test_stop"}, status=403)

    monkeypatch.setattr(theme_handlers, "_theme_install_admission", _admission)

    resp = _press(state, rec["id"], monkeypatch)

    assert resp.status == 403
    assert on_loop == [False]


def test_theme_card_proposer_reads_the_stored_record():
    rec = {"session_key": SK, "context": {"proposer_agents": [AGENT, 3, ""]}}
    assert theme_handlers.theme_card_proposer(rec) == ("", ())
    rec["context"]["proposer_agents"] = [AGENT]
    assert theme_handlers.theme_card_proposer(rec) == (SK, (AGENT,))
    assert theme_handlers.theme_card_proposer({"session_key": SK, "context": {}}) == ("", ())
