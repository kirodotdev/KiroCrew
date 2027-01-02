"""Settings -> Advanced: which config keys the page lists, and the generic PATCH rule."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cli_config_settings_checks import settings_value_error
from kiro_crew.config.loader_pipeline import ConfigDocument, build_config
from kiro_crew.config.schema import SCHEMA_REGISTRY
from kiro_crew.dashboard import config_all_settings as all_settings
from kiro_crew.dashboard.core_config_schema import _EDITABLE_CONFIG, _editable_config_spec

_BY_PATH = {e.path: e for e in SCHEMA_REGISTRY}

pytestmark = pytest.mark.asyncio


@web.middleware
async def _owner_identity(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    request.app["state"].owner_id = ""
    return await handler(request)


def _make_app() -> web.Application:
    from kiro_crew.dashboard.handlers import api_config_schema, api_kirocrew_config_patch

    app = web.Application(middlewares=[_owner_identity])
    app["state"] = MagicMock()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    app.router.add_get("/api/config/schema", api_config_schema)
    return app


@pytest.fixture(autouse=True)
def _fresh_resource_limit_warnings(_floor_monkeypatch):
    """The resource-limit refusal log is once per key per process: each test gets its own
    record, so a case's warning does not depend on which case ran first on the worker.
    Patched through the facade, which writes every module holding the name."""
    from kiro_crew.config import sections

    _floor_monkeypatch.setattr(sections, "_WARNED_RESOURCE_LIMIT_KEYS", set())


@pytest.fixture
def tmp_config(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"mcp_gateway": {"idle_timeout_secs": 120}}), encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=cfg_path):
        yield cfg_path


def _stored(cfg_path) -> dict:
    return json.loads(cfg_path.read_text(encoding="utf-8"))


async def _send(body: dict) -> tuple[int, dict]:
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.patch("/api/config/kirocrew", json=body)
        return resp.status, await resp.json()


# ── Which keys are listed, and how ──


def test_a_secret_a_section_and_a_map_are_not_listed() -> None:
    sensitive = next(e for e in SCHEMA_REGISTRY if e.sensitive)
    assert all_settings.descriptor(sensitive) is None
    assert all_settings.descriptor(_BY_PATH["mcp_gateway"]) is None
    assert all_settings.descriptor(_BY_PATH["agent.env"]) is None


def test_the_motivating_list_key_is_editable_and_resettable() -> None:
    record = all_settings.descriptor(_BY_PATH["mcp_gateway.keep_alive_servers"])
    assert record is not None
    assert record["mode"] == "edit"
    assert record["control"] == "str_list"
    assert record["resettable"] is True


@pytest.mark.parametrize(
    "path",
    [
        "agent.dangerously_skip_permissions",
        "agent.sandbox",
        "tunnel.enabled",
        "slack.show_thinking",
    ],
)
def test_a_security_or_channel_key_is_never_edited_here(path: str) -> None:
    assert all_settings.descriptor(_BY_PATH[path])["mode"] in ("readonly", "control")
    assert _editable_config_spec(path) == _EDITABLE_CONFIG.get(path)


@pytest.mark.parametrize(
    "path,page",
    [
        ("agent.sandbox", {"tab": "developer", "sub": "config"}),
        ("slack.show_thinking", {"tab": "channels", "sub": "slack"}),
        ("slack.command", {"tab": "channels", "sub": "slack"}),
        ("memory.embedding_dim", {"tab": "memory", "params": {"focus": "settings"}}),
        ("memory.embed_model_path", {"tab": "memory", "params": {"focus": "settings"}}),
        ("stt.transcribe_region", {"tab": "voice", "highlight": "voice.aws-region-transcribe"}),
    ],
)
def test_a_key_with_its_own_control_elsewhere_links_there(path: str, page: dict) -> None:
    assert all_settings.descriptor(_BY_PATH[path]) == {"mode": "control", "page": page}


#: Keys a Settings panel saves through PATCH /api/config/kirocrew, with that panel's tab.
_PANEL_WRITTEN_LINKS = {
    # Settings -> Remote Crew, the default-destination picker.
    "instances.default_destination": {"tab": "instances"},
}


@pytest.mark.parametrize("path", sorted(_PANEL_WRITTEN_LINKS))
def test_a_key_a_settings_panel_writes_is_a_link_row(path: str) -> None:
    assert all_settings.descriptor(_BY_PATH[path]) == {
        "mode": "control",
        "page": _PANEL_WRITTEN_LINKS[path],
    }
    assert all_settings.generic_spec(path) is None


async def test_the_role_efforts_settings_chat_writes_are_not_listed() -> None:
    """Settings -> Chat owns them; the schema has only the ``agent.role_efforts.*`` map."""
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/config/schema")
        entries = (await resp.json())["entries"]
    listed = [e["path"] for e in entries if "allSettings" in e]
    assert [p for p in listed if p.startswith("agent.role_efforts")] == []


def test_the_repeated_failures_note_switch_links_to_its_row() -> None:
    assert all_settings.descriptor(_BY_PATH["memory.repeated_failures_notice"]) == {
        "mode": "control",
        "settingId": "memory.weekly-note-in-the-bell",
    }


#: Keys whose Settings control now names its configKey, with that control's search id.
_CONTROL_ROW_LINKS = {
    "agent.strands_provider": "agent.provider-strands",
    "agent.strands_model": "agent.model-strands",
    "decisions.nudge_wake.provider": "developer.which-judge-answers",
    "decisions.nudge_wake.llm_model": "developer.model-for-the-small-model-judge",
    "instances.warm_set_cap": "instances.crews-kept-loaded",
    "dashboard.crewmate_threads": "chat.reply-threads-on-bot-chat-messages",
    "dashboard.feature_previews.link_peeks": "chat.link-peeks",
    "dashboard.feature_previews.installed_app_crew_api": "security.let-installed-apps-chat-with-your-bots",
    "dashboard.feature_previews.app_browser_sdk": "security.app-browser-access",
}


@pytest.mark.parametrize("path", sorted(_CONTROL_ROW_LINKS))
def test_a_key_whose_control_names_it_links_to_that_row(path: str) -> None:
    assert all_settings.descriptor(_BY_PATH[path]) == {
        "mode": "control",
        "settingId": _CONTROL_ROW_LINKS[path],
    }


def test_the_mcp_sign_ins_switch_is_a_link_row() -> None:
    assert all_settings.descriptor(_BY_PATH["agent.kas_persist_mcp_sign_in"]) == {
        "mode": "control",
        "settingId": "connections.remember-mcp-sign-ins-across-sessions",
    }


def test_a_key_with_no_control_says_why_it_is_read_only() -> None:
    assert all_settings.descriptor(_BY_PATH["agent.kas_refuse_plain_http_mcp_headers"]) == {
        "mode": "readonly",
        "reason": all_settings.WHY_SIGN_IN,
    }
    reasons = {
        all_settings.WHY_SAFETY, all_settings.WHY_SIGN_IN, all_settings.WHY_REACH,
        all_settings.WHY_SHARE, all_settings.WHY_OWNED, all_settings.WHY_MARKER,
        all_settings.WHY_ALIAS, all_settings.WHY_TEXT, all_settings.WHY_LOCKED,
        all_settings.WHY_COMPOUND,
    }  # fmt: skip
    for entry in SCHEMA_REGISTRY:
        record = all_settings.descriptor(entry)
        if record and record["mode"] == "readonly":
            assert record.get("reason") in reasons, entry.path


@pytest.mark.parametrize(
    "path,tag,reason",
    [
        ("publish.allowed_destinations", "publish", all_settings.WHY_TEXT),
        ("publish.relocate_roots", "artifacts", all_settings.WHY_TEXT),
        ("wakatime.api_base_url", "wakatime", all_settings.WHY_SHARE),
        ("wakatime.oauth_client_id", "wakatime", all_settings.WHY_SIGN_IN),
    ],
)
async def test_tagged_readonly_keys_have_an_accurate_reason(path, tag, reason) -> None:
    entry = _BY_PATH[path]
    assert entry.tags == [tag]
    assert all_settings.descriptor(entry) == {"mode": "readonly", "reason": reason}
    assert all_settings.generic_spec(path) is None


def test_every_owning_page_link_names_a_real_tab_and_control() -> None:
    import json
    from pathlib import Path

    import kiro_crew

    registry = Path(kiro_crew.__file__).parent / "docs" / "settings-registry.generated.json"
    rows = json.loads(registry.read_text(encoding="utf-8"))["settings"]
    tabs = {r["tab"] for r in rows} | {"agent", "people", "developer", "memory"}
    ids = {r["id"] for r in rows}
    for path, page in all_settings._OWNING_PAGES.items():
        assert path in _BY_PATH, path
        assert page["tab"] in tabs, path
        if "highlight" in page:
            assert page["highlight"] in ids, path


def test_a_registry_configkey_is_a_link_row_never_read_only() -> None:
    """Every key a Settings control names (its configKey) links to that control."""
    for path in all_settings._registry_setting_ids():
        entry = _BY_PATH.get(path)
        record = all_settings.descriptor(entry) if entry else None
        assert record is None or record["mode"] == "control", path


def test_free_text_stays_read_only_unless_named() -> None:
    assert all_settings.descriptor(_BY_PATH["agent.kas_bundle_url"]) == {
        "mode": "readonly",
        "reason": all_settings.WHY_TEXT,
    }
    assert _editable_config_spec("agent.kas_bundle_url") is None


def test_every_readonly_and_text_path_names_a_real_key() -> None:
    for path in all_settings.READONLY_PATHS | all_settings.TEXT_EDIT_PATHS:
        assert path in _BY_PATH, path


def test_no_generic_rule_reaches_the_change_card_table() -> None:
    from kiro_crew.change_card_catalog import CardCatalogError
    from kiro_crew.dashboard.change_cards_settings import resolve_setting

    assert "mcp_gateway.keep_alive_servers" not in _EDITABLE_CONFIG
    with pytest.raises(CardCatalogError):
        resolve_setting({"path": "mcp_gateway.keep_alive_servers"})


#: Words that suggest a key decides who may reach the agent or what it may do.
_SECURITY_WORDS = (
    "sandbox", "jail", "approv", "permission", "trust", "allow", "auth", "exec",
    "danger", "unsafe", "insecure", "verify", "tls", "bind", "public", "expose",
    "token", "secret", "credential", "egress", "relay", "tunnel", "tailscale",
    "tailnet", "admission", "governance", "security", "redact", "hook", "skip",
    "isolation", "origin", "quarantine", "policy", "sign_in", "owner", "share",
    "sharing", "forward", "plain_http", "shell", "command", "trace", "telemetry",
    "otlp", "export",
)  # fmt: skip

#: Keys whose names match a word above, read and judged safe to edit here.
_REVIEWED_EDITABLE = frozenset(
    {
        "agent.mcp_quarantine_after_failures",
        "agent.tool_search_min_tokens",
        "agent.max_stop_hook_nudges",
        "agent.admission_gate",
        "mcp_gateway.host_budget_max_procs",
        "mcp_gateway.host_budget_max_rss_mb",
        "mcp_gateway.host_budget_max_fds",
        "instances.tunnel_base_port",
        "dashboard.tailscale.keep_awake",
        "dashboard.shared_crew.principal_concurrency",
        "dashboard.shared_crew.crew_concurrency",
        "dashboard.shared_crew.typing_idle_seconds",
        # The port of the direct tailnet listener's HTTPS site. It takes effect on a
        # restart, the change card classifies turning it on or moving it as widening,
        # and it serves the same gated routes as the plain listener.
        "dashboard.shared_crew.tailnet_direct_https_port",
        # Which tier a lesson from a turn no person sent lands in; an enum whose
        # opt-in values only tighten that, so it is not a reach or run boundary.
        "memory.lesson_origin_gate",
        # Whether a webhook message is kept on disk until its turn: durability only;
        # every check a message takes is the same with it on or off.
        "channel_servers.webhook_inbox",
        "channel_servers.webhook_wake_inbox",
        # Whether a pref.* / user.* fact from a turn no person sent is written; an
        # enum whose opt-in values only hold writes back.
        "memory.fact_origin_gate",
        # Which tier a lesson from consolidation is stored in, and the order the
        # session-start rule block lists rules in: memory previews, not a reach or
        # run boundary.
        "memory.lesson_tier_policy",
        "memory.rule_authority_order",
        # How many chat sessions one shared agent process serves before another
        # starts: a pooling size, not sharing with another person.
        "agent.chat_runtime_sharing_max_sessions",
        # Whether one harness's chats may pool into one agent process: the same
        # pooling, per harness, still under the preview. Not sharing with a person.
        "agent.chat_runtime_sharing_harnesses.kas",
        "agent.chat_runtime_sharing_harnesses.codex",
        "agent.chat_runtime_sharing_harnesses.claude",
        "agent.chat_runtime_sharing_harnesses.goose",
        "agent.chat_runtime_sharing_harnesses.deepseek",
        # Local trace and metric sizes and ages: how much a cron run's trace field
        # keeps, how long and how large the on-disk shards grow. They send nothing.
        "cron_history.cron_trace_cap_kb",
        "telemetry.retention_days",
        "telemetry.max_total_mb",
        # How often metrics flush; it also paces an OTLP export the config file
        # already turned on (metrics/provider.py:1575), and never turns one on.
        "telemetry.export_interval_seconds",
        # Whether a conductor-mode round is one trace or one per turn: the shape of
        # spans that Traces Enabled (read only here) already exports, never a switch.
        "telemetry.traces_conductor_mode",
        # Whether an authenticated caller's traceparent header parents the turn it
        # starts. It adds no listener, route or credential and needs Traces Enabled.
        "telemetry.accept_traceparent",
        # A threshold for one local bell notice about the user's own credit use. It
        # sends nothing out and reads no credential.
        "telemetry.day_spike_factor",
        # Whether a scheduled run held for the host's own sign-in tells anyone. It
        # changes no sign-in, credential or hold, only whether a notice is sent.
        "cron.sign_in_notice",
    }
)


def test_a_security_sounding_key_is_editable_only_after_review() -> None:
    """A new key whose name sounds like security fails here until someone decides."""
    unreviewed = []
    for entry in SCHEMA_REGISTRY:
        record = all_settings.descriptor(entry)
        if not record or record["mode"] != "edit":
            continue
        if any(word in entry.path.lower() for word in _SECURITY_WORDS):
            if entry.path not in _REVIEWED_EDITABLE:
                unreviewed.append(entry.path)
    assert unreviewed == [], (
        "add each to READONLY_PATHS, or to _REVIEWED_EDITABLE after checking it: " f"{unreviewed}"
    )


def test_every_reviewed_editable_key_is_a_real_key() -> None:
    assert sorted(_REVIEWED_EDITABLE - set(_BY_PATH)) == []


@pytest.mark.parametrize(
    "path",
    [
        "agent.conductor_own_child_verbs",
        "browser.live.mask_passwords",
        "messaging.dm_scope",
        # On, a deny-ruled command can be allowed from a card, and session
        # overrides granted earlier apply again (`deny_override.deny_override_enabled`).
        "agent.deny_override",
        # Off, an unapplied web_fetch.blocked entry refuses no fetch
        # (`kas_unread_commands.fails_closed_on_uncarried_blocked`).
        "agent.kas_fail_closed_web_fetch_blocked",
    ],
)
async def test_an_approval_or_reach_key_is_read_only_on_the_page(tmp_config, path) -> None:
    """Approval skips, the password cover and DM sharing keep their own pages or none.

    `mask_passwords` has a curated rule, so the page's read-only list has to win over it.
    """
    record = all_settings.descriptor(_BY_PATH[path])
    assert record is not None and record["mode"] == "readonly", record
    if _editable_config_spec(path) is None:
        status, body = await _send({"path": path, "value": True})
        assert status == 400, body


async def test_trace_export_is_read_only_and_patch_refuses_it(tmp_config) -> None:
    """On, `tracing.otlp.resolve` sends each turn's spans to the collector the
    environment or config names; the route refuses the same for `telemetry.enabled`."""
    assert all_settings.descriptor(_BY_PATH["telemetry.traces_enabled"]) == {
        "mode": "readonly",
        "reason": all_settings.WHY_SHARE,
    }
    status, body = await _send({"path": "telemetry.traces_enabled", "value": True})
    assert status == 400, body
    assert "telemetry" not in _stored(tmp_config)


async def test_the_entry_port_is_read_only_and_patch_refuses_it(tmp_config) -> None:
    """It opens a listener for a proxy that forwards other machines, as the tunnel
    switches open a way in, so the config file or `kirocrew config set` sets it."""
    assert all_settings.generic_spec("dashboard.entry_port") is None
    assert _editable_config_spec("dashboard.entry_port") is None
    assert all_settings.descriptor(_BY_PATH["dashboard.entry_port"]) == {
        "mode": "readonly",
        "reason": all_settings.WHY_REACH,
    }
    status, body = await _send({"path": "dashboard.entry_port", "value": 8443})
    assert status == 400, body
    assert "entry_port" not in _stored(tmp_config).get("dashboard", {})


@pytest.mark.parametrize("path", ["agent.kas_api_key_sign_in", "agent.kas_api_key_first"])
async def test_a_kiro_api_key_switch_is_read_only_and_patch_refuses_it(tmp_config, path) -> None:
    """Which credential the chats run on is the owner's call: Settings -> Kiro
    account's key form writes both, so a Shared Crew teammate's generic PATCH cannot."""
    assert all_settings.generic_spec(path) is None
    assert all_settings.descriptor(_BY_PATH[path]) == {
        "mode": "readonly",
        "reason": all_settings.WHY_SIGN_IN,
    }
    status, body = await _send({"path": path, "value": True})
    assert status == 400, body
    assert "not editable" in body["error"]
    assert "agent" not in _stored(tmp_config)


def _dashboard_route_keys() -> set[str]:
    """The keys `PUT /api/dashboard/config` writes, read from its `_allowed` set."""
    import ast
    from pathlib import Path

    import kiro_crew

    path = Path(kiro_crew.__file__).parent / "dashboard" / "file_api" / "dashboard_config.py"
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", "") == "_allowed" for t in node.targets
        ):
            return {ast.literal_eval(e) for e in node.value.elts}  # type: ignore[attr-defined]
    raise AssertionError("no _allowed set in dashboard_config.py")


def test_no_key_the_dashboard_route_writes_gets_a_second_writer_here() -> None:
    """A save here refreshes only the kirocrewConfig query, so the owning page's
    dashboardConfig copy would show the old value until reload."""
    keys = _dashboard_route_keys()
    assert "topic_tags_enabled" in keys and len(keys) > 10
    edit = [
        f"dashboard.{key}"
        for key in sorted(keys)
        if f"dashboard.{key}" in _BY_PATH
        and (all_settings.descriptor(_BY_PATH[f"dashboard.{key}"]) or {}).get("mode") == "edit"
    ]
    assert edit == []


def test_a_security_bounded_key_takes_only_the_loader_range() -> None:
    """A save the loader would clamp also logs possible tampering, so none may pass."""
    from kiro_crew.config.loader_builders import _SECURITY_BOUNDED_FIELDS

    checked = 0
    for section, key, lo, hi in _SECURITY_BOUNDED_FIELDS:
        path = f"{section}.{key}"
        spec = _editable_config_spec(path)
        record = all_settings.descriptor(_BY_PATH[path])
        for rule in (spec, record if record and record.get("mode") == "edit" else None):
            if rule is None or "min" not in rule:
                continue
            checked += 1
            assert lo <= rule["min"] and rule["max"] <= hi, (path, rule, (lo, hi))
    assert checked, "no bounded key has a write rule, so this test checks nothing"


async def test_patch_refuses_a_security_bounded_value_outside_the_loader_range(tmp_config) -> None:
    status, body = await _send({"path": "session.reconcile_max_kills", "value": 8})
    assert status == 400, body
    assert "reconcile_max_kills" not in _stored(tmp_config).get("session", {})

    status, body = await _send({"path": "session.reconcile_max_kills", "value": 5})
    assert status == 200, body
    assert _stored(tmp_config)["session"]["reconcile_max_kills"] == 5


def _loaded(path: str, value: object) -> object:
    """What the loader runs for *path* when ``config.json`` holds *value* there."""
    names = path.split(".")
    data: dict[str, object] = {names[-1]: value}
    for name in reversed(names[:-1]):
        data = {name: data}
    doc = ConfigDocument(
        ticket=0,
        path=Path("config.json"),
        data=data,
        loaded=True,
        content_digest=None,
    )
    loaded: object = build_config(doc)
    for name in names:
        # A section the loader keeps as a plain mapping is read by key.
        loaded = loaded[name] if isinstance(loaded, dict) else getattr(loaded, name)
    return loaded


async def _assert_refused(tmp_config, path: str, value: object) -> None:
    section = path.split(".")[0]
    before = _stored(tmp_config).get(section)
    status, body = await _send({"path": path, "value": value})
    assert status == 400, f"{path}={value} answered {status}; it runs {_loaded(path, value)}"
    assert body["error"].startswith("must be between ")
    assert settings_value_error(path, value) == body["error"]
    assert _stored(tmp_config).get(section) == before


#: Saves reported to answer 200 and then run as another value, because the key's
#: loader replaces the value rather than clamp it: a 35-day ceiling runs as the
#: shipped 7 days, a 100% notice and an hour of 24 as off, a port of 0 as 7778, and a
#: CPU weight or a cgroup percent outside its range as unset.
_REPLACED_SAVES = [
    ("monitoring.max_runtime_secs", 35 * 86400),
    ("monitoring.budget_notice_pct", 100),
    ("work_ledger.max_depth", 11),
    ("messaging.daily_reset_hour", 24),
    ("instances.tunnel_base_port", 0),
    ("instances.tunnel_base_port", 65536),
    ("instances.max_recovery_attempts", 0),
    ("instances.probe_failure_threshold", 0),
    ("instances.connect_timeout_secs", 0.5),
    ("instances.mint_timeout_secs", 5.0),
    ("skills.auto_similarity_threshold", 1.5),
    ("resource_limits.cpu_weight", 0),
    ("resource_limits.cpu_weight", 10001),
    ("resource_limits.max_processes", 2**32),
    ("resource_limits.max_memory_mb", 2**44),
    ("resource_limits.scope_memory_high_pct", 101),
    ("resource_limits.slice_reclaim_trigger_pct", 100),
]


@pytest.mark.parametrize(
    ("path", "value"), [(p, v) for p, v in _REPLACED_SAVES if p.startswith("resource_limits.")]
)
def test_each_resource_limit_case_sees_its_own_refusal_warning(path, value, caplog) -> None:
    """A case that runs after another on the same worker still gets the loader's warning."""
    caplog.set_level("WARNING", logger="kiro_crew.config.loader")
    assert _loaded(path, value) is None
    key = path.split(".")[1]
    assert any(f"resource_limits.{key} = {value!r}" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(("path", "value"), _REPLACED_SAVES)
async def test_patch_refuses_a_value_the_loader_would_replace(tmp_config, path, value) -> None:
    """A 200 for one would read back as the loader's replacement, not the saved value.

    ``kirocrew config set`` asks the same rule (``settings_value_error``)."""
    assert _loaded(path, value) != value
    await _assert_refused(tmp_config, path, value)


async def test_each_declared_bound_is_the_last_value_its_loader_keeps(tmp_config) -> None:
    """Every field that declares ``min``/``max`` saves and runs its bound as given, and
    the rule refuses the value just past it, which its loader replaces."""
    declared = all_settings._declared_bounds()
    assert {path for path, _ in _REPLACED_SAVES} <= set(declared)
    for path, (low, high) in sorted(declared.items()):
        step = 1 if _BY_PATH[path].type == "integer" else 0.5
        for bound, past in [(b, b + d) for b, d in ((low, -step), (high, step)) if b is not None]:
            assert _loaded(path, bound) == bound, path
            assert _loaded(path, past) != past, path
            await _assert_refused(tmp_config, path, past)
            status, body = await _send({"path": path, "value": bound})
            assert status == 200, body
            saved = _stored(tmp_config)
            for name in path.split("."):
                saved = saved[name]
            assert saved == bound, path


def test_no_number_rule_accepts_a_save_the_loader_reads_as_no_value() -> None:
    """A loader that ignores a number outside its range hands back no value, so a rule
    that accepts one answers 200 for a key that then runs unset. Every number key with
    a save rule is tried at the rule's own bounds, and at 0 and 1 where it takes them."""
    checked = 0
    for entry in SCHEMA_REGISTRY:
        spec = _editable_config_spec(entry.path)
        if entry.type not in ("integer", "number") or spec is None:
            continue
        if spec["type"] not in ("int", "float") or spec.get("clamp_fn"):
            continue
        step = 1 if entry.type == "integer" else 0.5
        edges = [spec.get("min"), spec.get("max"), 0, 1]
        if "exclusive_min" in spec:
            edges.append(spec["exclusive_min"] + step)
        for edge in (e for e in edges if e is not None):
            value = int(edge) if entry.type == "integer" else float(edge)
            if settings_value_error(entry.path, value) is not None:
                continue
            checked += 1
            ran = _loaded(entry.path, value)
            is_number = isinstance(ran, (int, float)) and not isinstance(ran, bool)
            assert is_number, f"{entry.path}={value} saves and then runs as {ran!r}"
    assert checked, "no number key has a save rule, so this test checks nothing"


#: Numbers whose loader runs ``0`` or less as the default but keeps a small value above it.
_POSITIVE_ONLY = [
    "work_ledger.remote_dispatch_memory_gb",
    "work_ledger.remote_dispatch_disk_gb",
    "work_ledger.remote_dispatch_retire_minutes",
    "instances.recover_backoff_max_secs",
]


@pytest.mark.parametrize("path", _POSITIVE_ONLY)
async def test_patch_refuses_zero_where_the_loader_runs_it_as_the_default(tmp_config, path) -> None:
    """A 200 for ``0`` read back as the default (kirodotdev/KiroCrew#52832); a value just
    above it saves and runs as given. ``kirocrew config set`` gives the same refusal."""
    section = path.split(".")[0]
    for value in (0, -1):
        assert _loaded(path, value) != value
        before = _stored(tmp_config).get(section)
        status, body = await _send({"path": path, "value": value})
        assert status == 400, f"{path}={value} answered {status}; it runs {_loaded(path, value)}"
        assert body["error"].startswith("must be more than 0.0 and at most "), body
        assert settings_value_error(path, value) == body["error"]
        assert _stored(tmp_config).get(section) == before
    assert _loaded(path, 0.5) == 0.5
    status, body = await _send({"path": path, "value": 0.5})
    assert status == 200, body
    assert _stored(tmp_config)[section][path.split(".")[1]] == 0.5


@pytest.mark.parametrize("path", _POSITIVE_ONLY)
def test_the_record_publishes_the_exclusive_bound_the_save_enforces(path) -> None:
    """An inclusive ``min`` of 0.0 in ``allSettings`` would offer the one value refused."""
    record = all_settings.descriptor(_BY_PATH[path])
    assert record is not None and record["mode"] == "edit", record
    assert record["exclusive_min"] == 0.0 and "min" not in record, record


_RECLAIM_TRIGGER = "resource_limits.slice_reclaim_trigger_pct"


async def test_the_reclaim_trigger_saves_its_off_switch_and_refuses_below_its_range(
    tmp_config,
) -> None:
    """It runs ``0`` as off and 50..99 as written; 1..49 saved and read back as written
    while the reclaim ran 95 (kirodotdev/KiroCrew#55125). Its bounds are checked by
    ``test_each_declared_bound_is_the_last_value_its_loader_keeps``."""
    for value in (1, 30):
        assert _loaded(_RECLAIM_TRIGGER, value) is None
        await _assert_refused(tmp_config, _RECLAIM_TRIGGER, value)
        assert settings_value_error(_RECLAIM_TRIGGER, value) == "must be between 50 and 99, or 0"
    for raw, runs in ((0, 0), (0.0, 0), (False, None), (0.5, None), (49.5, None), (50.5, 50)):
        assert _loaded(_RECLAIM_TRIGGER, raw) == runs, raw
    assert settings_value_error(_RECLAIM_TRIGGER, 0) is None
    status, body = await _send({"path": _RECLAIM_TRIGGER, "value": 0})
    assert status == 200, body
    assert _stored(tmp_config)["resource_limits"]["slice_reclaim_trigger_pct"] == 0
    record = all_settings.descriptor(_BY_PATH[_RECLAIM_TRIGGER])
    assert record is not None and (record["min"], record["max"], record["off_value"]) == (50, 99, 0)


@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        # The page has no range for "0 or at least SUBAGENT_TIMEOUT_MIN"; a lower non-zero value is raised.
        ("agent.subagent_timeout_secs", 30, all_settings.WHY_SAFETY),
        # In the table range, but above chat_turn_timeout_secs less the margin.
        ("agent.tool_approval_timeout_secs", 7200, all_settings.WHY_COMPOUND),
    ],
)
async def test_a_key_the_loader_clamps_past_its_table_range_is_read_only(
    tmp_config, path: str, value: int, reason: str
) -> None:
    """`_clamp_security_bounds` has extra cases for these, so a save could read back
    different and log a false tamper event."""
    tmp_config.write_text(json.dumps({"agent": {"chat_turn_timeout_secs": 300}}), encoding="utf-8")
    assert all_settings.descriptor(_BY_PATH[path]) == {"mode": "readonly", "reason": reason}
    assert all_settings.generic_spec(path) is None
    status, body = await _send({"path": path, "value": value})
    assert status == 400, body
    assert path.split(".")[1] not in _stored(tmp_config)["agent"]


async def test_patch_refuses_an_unset_that_is_not_a_boolean(tmp_config) -> None:
    status, body = await _send({"path": "mcp_gateway.keep_alive_servers", "unset": "yes"})
    assert (status, body.get("error")) == (400, "unset must be a boolean")


async def test_patch_refuses_unset_together_with_if_unset(tmp_config) -> None:
    status, body = await _send(
        {"path": "mcp_gateway.keep_alive_servers", "unset": True, "if_unset": True}
    )
    assert status == 400, body
    assert "unset is not allowed" in body["error"]


def _bare_entry(path: str, tags: tuple[str, ...] = ()) -> SimpleNamespace:
    """A schema entry no table names, so only the clause under test can block it."""
    return SimpleNamespace(path=path, tags=tags, type="boolean")


def test_a_tagged_key_gets_no_generic_rule() -> None:
    """Every tagged key also links to its channel page today; the tag alone must block too."""
    assert not all_settings._blocked(_bare_entry("zzq.plain"))
    assert all_settings._blocked(_bare_entry("zzq.plain", tags=("channel",)))


def test_a_moved_key_gets_no_generic_rule(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers.core import _MOVED_CONFIG_FIELDS

    monkeypatch.setitem(_MOVED_CONFIG_FIELDS, "zzq.moved", "use its own endpoint")
    assert all_settings._blocked(_bare_entry("zzq.moved"))


def test_a_key_an_edition_locks_is_read_only_and_says_so(monkeypatch) -> None:
    import kiro_crew.edition_locks as edition_locks

    monkeypatch.setattr(edition_locks, "config_path_locked", lambda path: path == "zzq.locked")
    entry = _bare_entry("zzq.locked")
    assert all_settings._blocked(entry)
    assert all_settings._readonly_reason(entry) == all_settings.WHY_LOCKED


# ── The PATCH route ──


async def test_patch_writes_warm_set_cap_and_refuses_negative(tmp_config) -> None:
    path = "instances.warm_set_cap"
    assert all_settings.generic_spec(path) is None
    for value in (0, 30):
        status, body = await _send({"path": path, "value": value})
        assert status == 200, body
        assert _stored(tmp_config)["instances"]["warm_set_cap"] == value

    assert _editable_config_spec(path) == {"type": "int", "min": 0}
    status, body = await _send({"path": path, "value": -1})
    assert (status, body.get("error")) == (400, "must be between 0 and 999999")
    assert _stored(tmp_config)["instances"]["warm_set_cap"] == 30


async def test_patch_writes_and_unsets_a_generic_list(tmp_config) -> None:
    status, _ = await _send({"path": "mcp_gateway.keep_alive_servers", "value": ["github"]})
    assert status == 200
    assert _stored(tmp_config)["mcp_gateway"]["keep_alive_servers"] == ["github"]

    status, _ = await _send({"path": "mcp_gateway.keep_alive_servers", "unset": True})
    assert status == 200
    stored = _stored(tmp_config)["mcp_gateway"]
    assert "keep_alive_servers" not in stored
    assert stored["idle_timeout_secs"] == 120


async def test_a_generic_write_reply_carries_no_previous_value(tmp_config) -> None:
    status, body = await _send({"path": "mcp_gateway.idle_timeout_secs", "value": 300})
    assert status == 200, body
    assert "previous" not in body

    status, body = await _send({"path": "mcp_gateway.idle_timeout_secs", "unset": True})
    assert status == 200, body
    assert "previous" not in body


@pytest.mark.parametrize(
    "path", ["resource_limits.max_open_files", "session.archive_retention_days"]
)
async def test_patch_stores_a_null_on_a_nullable_int(tmp_config, path) -> None:
    """A config saved from the defaults holds null here; the route stores it as written."""
    section, leaf = path.split(".")
    status, body = await _send({"path": path, "value": None})
    assert status == 200, body
    assert _stored(tmp_config)[section][leaf] is None


async def test_patch_writes_a_generic_enum_and_refuses_a_value_outside_it(tmp_config) -> None:
    assert _editable_config_spec("memory.kind_routing")["generic"] is True
    status, body = await _send({"path": "memory.kind_routing", "value": "off"})
    assert status == 200, body
    assert _stored(tmp_config)["memory"]["kind_routing"] == "off"

    status, body = await _send({"path": "memory.kind_routing", "value": "loud"})
    assert status == 400, body
    assert _stored(tmp_config)["memory"]["kind_routing"] == "off"


@pytest.mark.parametrize("value", [True, "300", 1.5, None])
async def test_patch_refuses_a_generic_int_of_the_wrong_type(tmp_config, value) -> None:
    status, body = await _send({"path": "mcp_gateway.idle_timeout_secs", "value": value})
    assert status == 400, body
    assert _stored(tmp_config)["mcp_gateway"]["idle_timeout_secs"] == 120


@pytest.mark.parametrize("value", ["Europe/Lodnon", "PST", "../etc"])
async def test_patch_refuses_a_timezone_the_scheduler_cannot_load(tmp_config, value) -> None:
    status, body = await _send({"path": "timezone", "value": value})
    assert status == 400, body
    assert "timezone" not in _stored(tmp_config)


@pytest.mark.parametrize("value", ["Europe/London", "local", ""])
async def test_patch_stores_a_loadable_timezone(tmp_config, value) -> None:
    status, body = await _send({"path": "timezone", "value": value})
    assert status == 200, body
    assert _stored(tmp_config)["timezone"] == value


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("agent.kas_sso_start_url", "http://example-org.awsapps.com/start"),
        ("agent.kas_sso_start_url", "https://example-org.awsapps.com/start?x=1"),
        ("agent.kas_sso_region", "evil.com/"),
        ("agent.kas_sso_region", "us-east-1\n"),
    ],
)
async def test_patch_refuses_a_company_sign_in_value_sign_in_would_refuse(
    tmp_config, path, value
) -> None:
    status, body = await _send({"path": path, "value": value})
    assert status == 400, body
    assert path.split(".")[1] not in _stored(tmp_config).get("agent", {})


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("agent.kas_sso_start_url", "https://example-org.awsapps.com/start"),
        ("agent.kas_sso_start_url", ""),
        ("agent.kas_sso_region", "us-east-1"),
    ],
)
async def test_patch_stores_a_company_sign_in_value(tmp_config, path, value) -> None:
    status, body = await _send({"path": path, "value": value})
    assert status == 200, body
    assert _stored(tmp_config)["agent"][path.split(".")[1]] == value


def test_a_key_another_action_owns_is_read_only() -> None:
    """A field whose help says a plain config write must not set it stays read-only."""
    owned = [
        e.path
        for e in SCHEMA_REGISTRY
        if "plain config write" in e.help
        and (all_settings.descriptor(e) or {}).get("mode") == "edit"
    ]
    assert owned == []
    # Its own control is the embedding-model card, so the row links there.
    assert all_settings.descriptor(_BY_PATH["memory.embedding_dim"])["mode"] == "control"
    assert _editable_config_spec("memory.embedding_dim") is None


def test_every_editable_top_level_key_is_saved_at_the_top_level() -> None:
    """A field saved under another section (an alias) would take a write that changes nothing."""
    from kiro_crew.config.loader import KiroCrewConfig

    saved = KiroCrewConfig().to_dict()
    misplaced = [
        e.path
        for e in SCHEMA_REGISTRY
        if "." not in e.path
        and (all_settings.descriptor(e) or {}).get("mode") == "edit"
        and e.path not in saved
    ]
    assert misplaced == []


async def test_patch_refuses_a_generic_bool_given_a_string(tmp_config) -> None:
    status, _ = await _send({"path": "agent.streaming", "value": "true"})
    assert status == 400
    assert "streaming" not in _stored(tmp_config).get("agent", {})


async def test_patch_refuses_a_read_only_key(tmp_config) -> None:
    status, body = await _send({"path": "agent.dangerously_skip_permissions", "value": True})
    assert status == 400
    assert "not editable" in body["error"]
    assert "agent" not in _stored(tmp_config)


async def test_patch_refuses_unset_on_a_curated_key(tmp_config) -> None:
    status, body = await _send({"path": "session.timeout_secs", "unset": True})
    assert status == 400
    assert "unset is not allowed" in body["error"]


def test_only_the_keys_that_had_a_generic_reset_are_resettable_curated_keys() -> None:
    # Each was schema-derived, and so took ``unset``, before a Settings switch got
    # it a curated rule: pinned memory, and the Developer page's event and wake switches.
    from kiro_crew.dashboard.dev_switches_at_start import DEV_SWITCH_KEYS

    resettable = {path for path, spec in _EDITABLE_CONFIG.items() if spec.get("resettable")}
    assert resettable == {"memory.pinned_memory", *DEV_SWITCH_KEYS}


async def test_the_curated_pinned_memory_key_keeps_its_reset(tmp_config) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    path = "memory.pinned_memory"
    # The Memory page's switch owns the key, so its Advanced row is a link to it.
    assert all_settings.descriptor(_BY_PATH[path]) == {
        "mode": "control",
        "settingId": "memory.pinned-memory",
    }
    status, body = await _send({"path": path, "value": "off"})
    assert status == 200, body
    assert _stored(tmp_config)["memory"]["pinned_memory"] == "off"

    status, body = await _send({"path": path, "unset": True})
    assert status == 200, body
    assert "pinned_memory" not in _stored(tmp_config)["memory"]
    assert KiroCrewConfig.load().memory.pinned_memory == "enforce"
    # Unset together with if_unset stays refused, as for a schema-derived key.
    status, body = await _send({"path": path, "unset": True, "if_unset": True})
    assert status == 400 and "unset is not allowed" in body["error"]


async def test_schema_route_carries_the_descriptor() -> None:
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/config/schema")
        entries = {e["path"]: e for e in (await resp.json())["entries"]}
    assert entries["mcp_gateway.keep_alive_servers"]["allSettings"]["mode"] == "edit"
    assert entries["agent.dangerously_skip_permissions"]["allSettings"] == {
        "mode": "readonly",
        "reason": all_settings.WHY_SAFETY,
    }
    assert "allSettings" not in entries["mcp_gateway"]


def test_a_dashboard_route_key_links_to_its_control() -> None:
    record = all_settings.descriptor(_BY_PATH["dashboard.quick_send"])
    assert record is not None and record["mode"] == "control"
    assert isinstance(record["settingId"], str) and record["settingId"]


@pytest.mark.parametrize(
    "path",
    [
        "dashboard.theme_mode",
        "dashboard.translucent_panels",
        "dashboard.language",
        "dashboard.theme_color",
        "dashboard.privacy_ack_version",
        "dashboard.kiro_telemetry_ack_version",
    ],
)
def test_a_key_the_theme_route_writes_is_never_edited_here(path: str) -> None:
    """The browser's theme state refreshes only on PUT /api/config/theme."""
    record = all_settings.descriptor(_BY_PATH[path])
    assert record is not None and record["mode"] != "edit"
    assert _editable_config_spec(path) is None or path in _EDITABLE_CONFIG


def test_a_theme_route_link_names_a_real_settings_control() -> None:
    import json
    from pathlib import Path

    import kiro_crew

    registry = Path(kiro_crew.__file__).parent / "docs" / "settings-registry.generated.json"
    ids = {s["id"] for s in json.loads(registry.read_text(encoding="utf-8"))["settings"]}
    for path in ("dashboard.theme_mode", "dashboard.translucent_panels", "dashboard.language"):
        record = all_settings.descriptor(_BY_PATH[path])
        assert record is not None and record["mode"] == "control"
        assert record["settingId"] in ids


def test_a_preview_flag_links_to_feature_previews() -> None:
    assert all_settings.descriptor(_BY_PATH["dashboard.feature_previews.artifact_deploy"]) == {
        "mode": "control",
        "page": {"tab": "developer", "sub": "feature-previews"},
    }
    # Its curated rule (the Feature Previews toggle's writer) stays; no generic one is added.
    assert all_settings.generic_spec("dashboard.feature_previews.artifact_deploy") is None


@pytest.mark.parametrize(
    "path", ["session.archive_retention_days", "resource_limits.xdist_auto_cap"]
)
async def test_a_loader_sentinel_saves_and_one_below_it_does_not(tmp_config, path) -> None:
    """``-1`` is a mode these loaders accept (no cleanup / sized from memory)."""
    section, key = path.split(".")
    status, body = await _send({"path": path, "value": -1})
    assert status == 200, body
    assert _stored(tmp_config)[section][key] == -1

    status, body = await _send({"path": path, "value": -2})
    assert status == 400, body
    assert _stored(tmp_config)[section][key] == -1


def test_every_sentinel_floor_names_an_editable_integer_key() -> None:
    """A floor for a key that left the page, or was never an integer, is a stale row."""
    for path, floor in all_settings._SENTINEL_FLOORS.items():
        spec = all_settings.generic_spec(path)
        assert spec is not None and spec["type"] == "int", path
        assert spec["min"] == floor, path


def test_no_key_drawn_as_a_link_row_gets_a_generic_write_rule() -> None:
    """Its own page's writer holds the checks; a second, looser writer must not exist."""
    linked = [
        e.path
        for e in SCHEMA_REGISTRY
        if (all_settings.descriptor(e) or {}).get("mode") == "control"
    ]
    assert "stt.provider" in linked
    assert [p for p in linked if all_settings.generic_spec(p) is not None] == []


async def test_patch_refuses_a_key_whose_control_lives_on_another_page(tmp_config) -> None:
    status, body = await _send({"path": "stt.provider", "value": "apple"})
    assert status == 400, body
    assert "provider" not in _stored(tmp_config).get("stt", {})


#: Keys another dashboard route writes with its own rule, and the page that owns
#: that route's control. A generic write here would skip the route's rule.
_ROUTE_OWNED_LINKS = {
    # PUT /api/memory/settings floors these at 7 days and 0.5 hours.
    "memory.history_max_days": {"tab": "memory", "params": {"focus": "settings"}},
    "memory.history_idle_hours": {"tab": "memory", "params": {"focus": "settings"}},
    # POST /api/logs/level, from Settings -> Developer -> Logs.
    "agent.log_level": {"tab": "developer", "sub": "logs"},
}


@pytest.mark.parametrize("path", sorted(_ROUTE_OWNED_LINKS))
def test_a_key_another_route_writes_links_to_that_routes_page(path: str) -> None:
    assert all_settings.descriptor(_BY_PATH[path]) == {
        "mode": "control",
        "page": _ROUTE_OWNED_LINKS[path],
    }
    assert all_settings.generic_spec(path) is None


def test_the_embedding_provider_is_read_only_because_the_memory_setup_owns_it() -> None:
    """The memory setup writes the provider together with the vector width."""
    assert all_settings.descriptor(_BY_PATH["memory.embedding_provider"]) == {
        "mode": "readonly",
        "reason": all_settings.WHY_OWNED,
    }
    assert all_settings.generic_spec("memory.embedding_provider") is None


#: The MCP safety switches: written only by the owner-gated
#: ``/api/security/safety-switches`` route, from Settings -> Security -> Safety switches.
_SAFETY_SWITCH_LINKS = {
    "mcp.protect_kiro_permission_rules": "security.stop-the-agent-from-editing-its-own-permission-rules",
    "mcp.honour_auto_approve": "security.ask-me-before-running-tools-set-to-auto-approve-in-a-tool-server-s-settings",
}


@pytest.mark.parametrize("path", sorted(_SAFETY_SWITCH_LINKS))
def test_a_safety_switch_links_to_its_security_control(path: str) -> None:
    assert all_settings.descriptor(_BY_PATH[path]) == {
        "mode": "control",
        "settingId": _SAFETY_SWITCH_LINKS[path],
    }
    # Still a safety key: no generic write rule, and no change-card rule either.
    assert all_settings.READONLY_REASONS[path] == all_settings.WHY_SAFETY
    assert all_settings.generic_spec(path) is None
    assert _editable_config_spec(path) is None


@pytest.mark.parametrize(
    "path,value",
    [
        # 0 days would prune every past day's history on the next heartbeat.
        ("memory.history_max_days", 0),
        ("memory.history_max_days", 6),
        ("memory.history_idle_hours", 0.0),
        ("agent.log_level", "DEBUG"),
        ("memory.embedding_provider", "ollama_http"),
        # A safety switch is written only by its owner-gated security route.
        *[(path, value) for path in sorted(_SAFETY_SWITCH_LINKS) for value in (True, False)],
    ],
)
async def test_patch_refuses_a_key_another_route_writes(tmp_config, path, value) -> None:
    section, key = path.split(".")
    status, body = await _send({"path": path, "value": value})
    assert status == 400, body
    assert key not in _stored(tmp_config).get(section, {})


async def test_the_idle_unload_row_takes_a_number_or_auto(tmp_config) -> None:
    """The field is ``int | str``; the row stays an editable number box that also takes "auto"."""
    record = all_settings.descriptor(_BY_PATH["memory.embedding_idle_evict_secs"])
    assert record is not None and record["mode"] == "edit" and record["control"] == "int"

    status, body = await _send({"path": "memory.embedding_idle_evict_secs", "value": 900})
    assert status == 200, body
    assert _stored(tmp_config)["memory"]["embedding_idle_evict_secs"] == 900

    status, body = await _send({"path": "memory.embedding_idle_evict_secs", "value": "auto"})
    assert status == 200, body
    assert _stored(tmp_config)["memory"]["embedding_idle_evict_secs"] == "auto"

    for bad in ("soon", -1, 365 * 24 * 3600 + 1):
        status, body = await _send({"path": "memory.embedding_idle_evict_secs", "value": bad})
        assert status == 400, (bad, body)
    assert _stored(tmp_config)["memory"]["embedding_idle_evict_secs"] == "auto"
