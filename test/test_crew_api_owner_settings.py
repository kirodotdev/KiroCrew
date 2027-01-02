"""The read of the gateway-wide settings: ``GET /v1/crew/owner/settings``.

``test_crew_api_owner_settings_change.py`` holds the tests of ``PATCH``. These serve the
route the gateway registers over a real ``config.json``: the closed list, what each field says under each policy, which file sets a value, what waits for a
restart, that a read reads each file once and writes nothing, that a value is the loader's
own, a file that cannot be read, and who is refused.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import io
import json
import operator
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from config_pending_helpers import make_config_json_pending
from guide_route_helpers import FakeState, _fake_auth
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish

from kiro_crew.agent_sdk.backends import (
    apply_selectable_denials,
    backend_to_stored,
    registered_backends,
)
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.component_restart import restarts_component
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache, config_path
from kiro_crew.config.loader_locations import config_local_path
from kiro_crew.config.schema import SCHEMA_REGISTRY, requires_restart
from kiro_crew.dashboard import crew_api_instance as instance
from kiro_crew.dashboard import crew_api_owner_settings as settings_api
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, OWNER, ROUTES, refusal_for

PATH = "/v1/crew/owner/settings"
SEED: dict[str, Any] = {
    "agent": {"acp_backend": "kas", "approval_mode": "interactive", "log_level": "INFO"},
    "dashboard": {"port": 5476},
}


@functools.cache
def _routes() -> dict[str, Any]:
    """The handlers the gateway registers on the path, by method."""
    app = web.Application()
    routes_pkg.register_all(app)
    return {
        route.method: route.handler
        for route in app.router.routes()
        if route.resource is not None
        and route.resource.canonical == PATH
        and route.method != "HEAD"
    }


@pytest.fixture(scope="module", autouse=True)
def routes() -> None:
    """Registering them builds the platform context, which loads the configuration: do it
    before a test has its own, or the first test to read would also take its file over."""
    _routes()


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch) -> None:
    import kiro_crew.sel as sel_mod

    log = SimpleNamespace(log_api_access=lambda **_kw: None)
    _floor_monkeypatch.setattr(sel_mod, "sel", lambda: log)
    _floor_monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: True)


@pytest.fixture(autouse=True)
def config() -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _store(SEED)
    return path


def _store(doc: dict[str, Any]) -> None:
    config_path().write_text(json.dumps(doc), encoding="utf-8")
    _invalidate_config_cache()


def _agent(**fields: Any) -> dict[str, Any]:
    return {**SEED, "agent": {**SEED["agent"], **fields}}


def _get(who: str = "owner") -> tuple[int, Any]:
    async def main() -> tuple[int, Any]:
        app = web.Application(middlewares=[_fake_auth])
        app["state"] = FakeState()
        app.router.add_get(PATH, _routes()["GET"])
        async with TestClient(TestServer(app)) as client:
            r = await client.get(PATH, headers={"X-Test-Auth": who})
            return r.status, await r.json()

    return asyncio.run(main())


def _read() -> dict[str, dict[str, Any]]:
    status, body = _get()
    assert status == 200, body
    assert set(body) == {"version", "settings"}
    return body["settings"]


def _loaded(key: str) -> Any:
    return operator.attrgetter(key)(KiroCrewConfig.load())


def _refused(answer: tuple[int, Any], status: int, code: str) -> None:
    got, body = answer
    assert (got, body["error"]["code"], body["error"]["param"]) == (status, code, None), body


# ── the list and its fields ──────────────────────────────────────────────────


def test_the_owner_reads_the_whole_list_and_nothing_else() -> None:
    settings = _read()
    assert set(settings) == {
        "agent.model",
        "agent.fallback_model",
        "agent.acp_backend",
        "agent.max_subagents",
        "cron.max_workers",
        "agent.log_level",
        "timezone",
    }
    assert settings["agent.log_level"] == {
        "value": "INFO",
        "saved": "INFO",
        "source": "config",
        "writable": True,
        "takes_effect": "now",
        "restart_pending": False,
    }
    default = next(e.default_value for e in SCHEMA_REGISTRY if e.path == "agent.max_subagents")
    assert settings["agent.max_subagents"] == {
        "value": default,
        "saved": None,
        "source": "default",
        "writable": True,
        "takes_effect": "now",
        "restart_pending": False,
    }


def test_no_listed_setting_is_one_the_schema_marks_sensitive() -> None:
    listed = {e.path: e for e in SCHEMA_REGISTRY if e.path in settings_api.SETTINGS}
    assert set(listed) == set(settings_api.SETTINGS)
    assert not [path for path, entry in listed.items() if entry.sensitive]


def test_a_setting_the_local_file_sets_says_so_and_what_config_json_stores() -> None:
    _store({**SEED, "timezone": "UTC"})
    config_local_path().write_text(json.dumps({"timezone": "Asia/Tokyo"}), encoding="utf-8")
    _invalidate_config_cache()
    assert _read()["timezone"] == {
        "value": "Asia/Tokyo",
        "saved": "UTC",
        "source": "local_override",
        "writable": False,
        "takes_effect": "now",
        "restart_pending": False,
    }


@pytest.mark.parametrize("section", [None, 5, "x", []])
@pytest.mark.parametrize("key", ["agent.log_level", "cron.max_workers"])
def test_a_local_file_that_replaces_a_whole_section_is_what_sets_it(key, section) -> None:
    name, leaf = key.split(".")
    default = _read()["cron.max_workers"]["value"] if name == "cron" else None
    saved = "ERROR" if name == "agent" else default + 1
    _store({**SEED, name: {leaf: saved}})
    config_local_path().write_text(json.dumps({name: section}), encoding="utf-8")
    _invalidate_config_cache()
    row = _read()[key]
    assert (row["saved"], row["source"]) == (saved, "local_override")
    assert row["writable"] is False
    assert row["value"] != saved


@pytest.mark.parametrize(
    ("section", "saved"), [(None, None), (5, None), ({"log_level": None}, None)]
)
def test_a_section_config_json_cannot_use_stores_nothing(section, saved) -> None:
    _store({**SEED, "agent": section})
    row = _read()["agent.log_level"]
    assert row["value"] == _loaded("agent.log_level")
    assert row["saved"] is saved
    assert row["source"] == ("config" if isinstance(section, dict) else "default")


@pytest.mark.parametrize(
    ("text", "saved"), [("1e999", "Infinity"), ("NaN", "NaN"), ("[NaN]", "[NaN]")]
)
def test_a_number_json_cannot_carry_is_told_as_text(config, text, saved) -> None:
    config.write_text('{"cron": {"max_workers": %s}}' % text, encoding="utf-8")
    _invalidate_config_cache()
    row = _read()["cron.max_workers"]
    assert (row["value"], row["saved"]) == (_loaded("cron.max_workers"), saved)


def test_a_value_waits_for_a_restart_until_it_is_what_the_process_started_with(
    monkeypatch,
) -> None:
    from kiro_crew import executors

    monkeypatch.setattr(executors, "_MAX_CRON_WORKERS", 4)
    for workers, waits in ((9, True), (4, False)):
        _store({**SEED, "cron": {"max_workers": workers}})
        row = _read()["cron.max_workers"]
        assert (row["value"], row["restart_pending"]) == (workers, waits)


def test_each_setting_says_restart_exactly_when_the_schema_does() -> None:
    told = {key: row["takes_effect"] for key, row in _read().items()}
    assert [k for k, when in told.items() if when == "restart"] == [
        k for k in told if requires_restart(k)
    ]
    # The cron worker pool restarts by itself after a save: no gateway restart.
    assert told["cron.max_workers"] == "now"


def test_a_setting_this_build_fixes_is_said_not_writable(monkeypatch) -> None:
    # No listed setting is one an LTS build fixes today, so the lock is a stand-in.
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "config_path_locked", lambda path: path == "timezone")
    assert [k for k, row in _read().items() if not row["writable"]] == ["timezone"]


def _version() -> str:
    _invalidate_config_cache()
    return _get()[1]["version"]


@pytest.mark.parametrize("name", ["config.json", "config.local.json"])
def test_the_version_moves_with_a_listed_setting_and_with_no_other(config, name) -> None:
    path = config.parent / name
    doc = SEED if name == "config.json" else {}
    seen = [_version()]
    for change in (
        {"timezone": "UTC"},
        {"timezone": "Asia/Tokyo"},
        {"cron": {"max_workers": 7}},
        {"cron": None},
        {"agent": {"model": None}},
    ):
        path.write_text(json.dumps({**doc, **change}), encoding="utf-8")
        seen.append(_version())
    # In config.json a section that is null stores what a missing one does: nothing.
    same = 1 if name == "config.json" else 0
    assert len(set(seen)) == len(seen) - same
    path.write_text(json.dumps({**doc, "dashboard": {"port": 1}}), encoding="utf-8")
    assert _version() == seen[0]


def test_only_the_cron_workers_wait_for_a_restart() -> None:
    waits = [
        k for k in settings_api.SETTINGS if requires_restart(k) or restarts_component(k) is not None
    ]
    assert waits == ["cron.max_workers"]


# ── each field under each policy ─────────────────────────────────────────────
#
# The policy narrows the harnesses once, when the gateway starts. A policy file that cannot
# be read stops the start itself, so "unreadable" is a policy that fails when it is asked:
# the gateway then keeps KAS alone.

_BUILT = sorted(registered_backends())
_AFTER_KAS = next(b for b in _BUILT if b != "kas")
#: The ``agent_backend`` rule, then the harness new sessions run on for each stored one:
#: ``None`` where no session can start. ``""`` is no harness stored.
_POLICIES: dict[str, tuple[Any, dict[str, str | None]]] = {
    "none": (None, {"kas": "kas", "claude": "claude", "": "kas"}),
    "claude-denied": (["claude"], {"kas": "kas", "claude": "kas", "": "kas"}),
    "kas-denied": (["kas"], {"kas": _AFTER_KAS, "claude": "claude", "": _AFTER_KAS}),
    "all-denied": (_BUILT, {"kas": None, "claude": None, "": None}),
    "unreadable": (None, {"kas": "kas", "claude": "kas", "": "kas"}),
}


@contextmanager
def started_under(name: str, monkeypatch) -> Iterator[dict[str, str | None]]:
    """The gateway started under that policy: what each stored harness runs as."""
    from kiro_crew.agent_backend_governance import narrow_selectable_backends
    from kiro_crew.platform import context, governance_profiles
    from kiro_crew.platform.bootstrap import build_default_context
    from kiro_crew.platform.governance import parse_policy

    def unreadable(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("policy store unreadable")

    denied, answers = _POLICIES[name]
    rule = {"mode": "deny", "deny": denied}
    policy = {"version": 1, "boot": {"fail_closed": True}, "agent_backend": rule}
    base = build_default_context(KiroCrewConfig.load())
    context.set_context(
        dataclasses.replace(base, governance=parse_policy(policy) if denied else None)
    )
    if name == "unreadable":
        monkeypatch.setattr(governance_profiles, "governance_permits", unreadable)
    try:
        narrow_selectable_backends()
        _invalidate_config_cache()
        yield answers
    finally:
        apply_selectable_denials(set())
        context.reset_context()
        _invalidate_config_cache()


@pytest.fixture(params=list(_POLICIES))
def runs(request, monkeypatch) -> Iterator[dict[str, str | None]]:
    with started_under(request.param, monkeypatch) as answers:
        yield answers


def test_the_harnesses_to_choose_from_are_those_the_policy_allows(runs) -> None:
    row = _read()["agent.acp_backend"]
    denied = {name for name in ("kas", "claude") if runs[name] != name}
    assert set(row["choices"]) & {"kas", "claude"} == {"kas", "claude"} - denied
    assert row["choices"] == sorted(row["choices"])
    # Every harness denied: no value can be taken, so none is offered.
    assert row["writable"] is bool(row["choices"]) is (runs[""] is not None)


@pytest.mark.parametrize("field", ["value", "saved", "source", "restart_pending"])
@pytest.mark.parametrize("stored", ["kas", "claude", ""], ids=["kas", "claude", "nothing"])
def test_the_harness_is_told_as_it_is_under_each_policy(runs, stored, field) -> None:
    from kiro_crew.agent_sdk.backends import policy_denied_placeholder

    doc = _agent(acp_backend=stored)
    if not stored:
        del doc["agent"]["acp_backend"]
    _store(doc)
    want = {
        "value": runs[stored],
        "saved": stored or None,
        "source": "config" if stored else "default",
        "restart_pending": False,
    }
    assert _read()["agent.acp_backend"][field] == want[field]
    # The table agrees with what a new session gets.
    loaded = KiroCrewConfig.load().agent.acp_backend
    assert runs[stored] == (None if policy_denied_placeholder(loaded) else loaded)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("agent.model", "auto"),
        ("agent.fallback_model", "auto"),
        ("agent.max_subagents", 4),
        ("cron.max_workers", 8),
        ("agent.log_level", "ERROR"),
        ("timezone", "Europe/Paris"),
    ],
)
def test_the_policy_on_harnesses_moves_no_other_setting(runs, monkeypatch, key, value) -> None:
    from kiro_crew import executors

    monkeypatch.setattr(executors, "_MAX_CRON_WORKERS", 4)
    *section, leaf = key.split(".")
    _store(
        {**SEED, section[0]: {**SEED.get(section[0], {}), leaf: value}}
        if section
        else {**SEED, leaf: value}
    )
    assert _read()[key] == {
        "value": value,
        "saved": value,
        "source": "config",
        "writable": True,
        "takes_effect": settings_api.SETTINGS[key],
        "restart_pending": key == "cron.max_workers",
    }


# ── the value is the loader's own ────────────────────────────────────────────

_OLD_FORMAT = {**SEED, "workspaces": {"default": "~/old-format"}}
#: What the two files hold (``None``: no file), each with every setting the loader changes,
#: drops or takes as written.
_FILES: dict[str, tuple[Any, Any]] = {
    "no file": (None, None),
    "an empty object": ({}, None),
    "the local file alone": (None, {"timezone": "Asia/Tokyo", "cron": {"max_workers": 6}}),
    "an old-format workspace": (_OLD_FORMAT, None),
    "every setting": (
        {
            "agent": {
                "model": "a-model",
                "fallback_model": "another-model",
                "acp_backend": "claude",
                "max_subagents": 5,
                "log_level": "debug",
            },
            "cron": {"max_workers": 7},
            "timezone": "Europe/Paris",
        },
        {"agent": {"model": "a-local-model"}},
    ),
    "the kiro harness": ({"agent": {"acp_backend": "kiro"}}, None),
    "an unknown harness": ({"agent": {"acp_backend": "nobody"}}, None),
    **{
        f"the number {n!r}": ({"agent": {"max_subagents": n}, "cron": {"max_workers": n}}, None)
        for n in (-1, 0, 1, 2, 3, 10**6, 2.5, True, "4", None, [])
    },
    **{
        f"the text {t!r}": (
            {"agent": dict.fromkeys(("model", "fallback_model", "log_level"), t), "timezone": t},
            None,
        )
        for t in ("", " x ", "NOPE", 5, None, True, [])
    },
    "sections that are not objects": ({"agent": 5, "cron": "x"}, None),
    "a local file that replaces a section": (
        {"agent": {"log_level": "ERROR"}, "cron": {"max_workers": 7}},
        {"agent": None, "cron": []},
    ),
}


@pytest.mark.parametrize("files", list(_FILES))
def test_the_value_is_the_one_the_loader_gives(config, files) -> None:
    from kiro_crew.agent_sdk.backends import backend_to_stored

    for path, doc in zip((config, config_local_path()), _FILES[files]):
        path.unlink(missing_ok=True)
        if doc is not None:
            path.write_text(json.dumps(doc), encoding="utf-8")
    _invalidate_config_cache()
    told = {key: row["value"] for key, row in _read().items()}
    loaded = {key: _loaded(key) for key in settings_api.SETTINGS}
    loaded["agent.acp_backend"] = backend_to_stored(loaded["agent.acp_backend"])
    assert told == loaded


def test_a_config_saved_with_a_byte_order_mark_is_read(config) -> None:
    config.write_text(json.dumps({"timezone": "Asia/Tokyo"}), encoding="utf-8-sig")
    _invalidate_config_cache()
    assert _read()["timezone"]["value"] == _loaded("timezone") == "Asia/Tokyo"


# ── one read of each file, and no write ──────────────────────────────────────


def test_a_save_and_its_undo_during_a_read_do_not_mix_two_states(config, monkeypatch) -> None:
    config_local_path().write_text("{}", encoding="utf-8")
    KiroCrewConfig.load()  # In today's format, so that a load has nothing to save.
    doc = json.loads(config.read_text(encoding="utf-8"))
    opens = {"config.json": 0, "config.local.json": 0}
    snapshot = settings_api._snapshot.__code__

    def asked_by_the_read() -> bool:
        frame = sys._getframe(1)
        while frame is not None and frame.f_code is not snapshot:
            frame = frame.f_back
        return frame is not None

    def before_each_open(real):
        def opened(path, *args, **kwargs):
            name = Path(path).name if isinstance(path, (str, Path)) else ""
            if name in opens and asked_by_the_read():
                if name == "config.json":
                    zone = ("UTC", "Asia/Tokyo")[opens[name] % 2]
                    with real_open(config, "w", encoding="utf-8") as f:
                        json.dump({**doc, "timezone": zone}, f)
                    _invalidate_config_cache()
                opens[name] += 1
            return real(path, *args, **kwargs)

        return opened

    real_open = io.open
    monkeypatch.setattr(io, "open", before_each_open(io.open))
    monkeypatch.setattr(os, "open", before_each_open(os.open))
    row = _read()["timezone"]
    assert (row["value"], row["saved"], row["source"]) == ("UTC", "UTC", "config")
    assert opens == {"config.json": 1, "config.local.json": 1}


def _tree(home: Path) -> dict[str, Any]:
    """Every file and folder under *home*: its mode, its time and its bytes."""
    return {
        str(p.relative_to(home)): (
            p.stat().st_mode,
            p.stat().st_mtime_ns,
            p.read_bytes() if p.is_file() else None,
        )
        for p in [home, *home.rglob("*")]
    }


@pytest.mark.parametrize(
    "doc",
    [SEED, _OLD_FORMAT, {"agent": {"max_subagents": 10**6}}, {"agent": {"max_subagents": 1}}],
    ids=["as saved today", "old-format workspace", "above the ceiling", "below the floor"],
)
def test_a_read_writes_nothing(config, monkeypatch, doc) -> None:
    import kiro_crew.sel as sel_mod

    events: list[Any] = []
    log = SimpleNamespace(log_api_access=lambda **kw: events.append(kw), log=events.append)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    _store(doc)
    os.utime(config, ns=(10**18, 10**18))
    before = _tree(config.parent)
    _read()
    assert _tree(config.parent) == before
    assert events == []


def test_a_file_an_older_release_saved_is_read_and_not_taken_over(config, monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    lp.record(lp.LEAF_CONFIG, config.read_bytes(), strict=True)
    older = {**SEED, "meta": {"lastTouchedVersion": "0.1.0"}, "dashboard": {**SEED["dashboard"]}}
    older["dashboard"]["theme_mode"] = "dark"
    _store(older)
    before = _tree(config.parent)
    told = _read()
    assert _tree(config.parent) == before
    # The load takes the file over, which moves no setting on the list.
    KiroCrewConfig.load()
    assert _tree(config.parent) != before
    assert _read() == told
    assert not set(settings_api.SETTINGS) & set(lp._OLDER_WRITER_KEYS)


# ── every state of the file, for every setting ───────────────────────────────

#: Two values per setting that are not its default, as ``(before a save, after it)``.
_VALUES: dict[str, tuple[Any, Any]] = {
    "agent.model": ("first-model", "second-model"),
    "agent.fallback_model": ("first-fallback", "second-fallback"),
    "agent.acp_backend": ("claude", "codex"),
    "agent.max_subagents": (7, 9),
    "cron.max_workers": (3, 4),
    "agent.log_level": ("ERROR", "WARNING"),
    "timezone": ("Asia/Tokyo", "Europe/Paris"),
}
each_setting = pytest.mark.parametrize("key", settings_api.SETTINGS)


def _setting(key: str, value: Any) -> dict[str, Any]:
    section, _, leaf = key.partition(".")
    return {section: {leaf: value}} if leaf else {section: value}


def _bytes(key: str, value: Any) -> bytes:
    return json.dumps(_setting(key, value)).encode("utf-8")


def _row(key: str) -> tuple[Any, Any, str]:
    row = _read()[key]
    return row["value"], row["saved"], row["source"]


def _enforce(monkeypatch, config: Path, key: str) -> tuple[bytes, bytes, tuple[Any, Any, str]]:
    """*key* saved and endorsed, the bytes of the next save, and what is answered now."""
    old, new = (_bytes(key, value) for value in _VALUES[key])
    config.write_bytes(old)
    _invalidate_config_cache()
    answered = _row(key)
    assert answered[1:] == (_VALUES[key][0], "config")
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    lp.record(lp.LEAF_CONFIG, old, strict=True)
    return old, new, answered


@each_setting
def test_state_no_file(config, key) -> None:
    config.unlink()
    _invalidate_config_cache()
    assert _row(key)[1:] == (None, "default")


@each_setting
def test_state_broken_file(config, key) -> None:
    config.write_bytes(_bytes(key, _VALUES[key][0])[:-1])
    _invalidate_config_cache()
    _refused(_get(), 500, "config_unreadable")


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16-le", "utf-32-le"])
@pytest.mark.parametrize("local", [False, True], ids=["config", "local"])
@each_setting
def test_state_other_encoding(config, key, local, encoding) -> None:
    value = _VALUES[key][0]
    target = config_local_path() if local else config
    target.write_bytes(json.dumps(_setting(key, value)).encode(encoding))
    _invalidate_config_cache()
    answered = _read()[key]
    assert answered["value"] == _loaded_as_told(key)
    assert answered["source"] == ("local_override" if local else "config")


def _loaded_as_told(key: str) -> Any:
    """The loader's value, as the route words a harness."""
    value = _loaded(key)
    return backend_to_stored(value) if key == "agent.acp_backend" else value


@pytest.mark.parametrize("depth", [65, 600])
@each_setting
def test_state_deeply_nested(config, key, depth) -> None:
    deep = "[" * depth + "]" * depth
    text = json.dumps(_setting(key, "HERE")).replace('"HERE"', deep)
    other = "agent.log_level" if key == "timezone" else "timezone"
    doc = text[:-1] + ", " + json.dumps(_setting(other, _VALUES[other][0]))[1:]
    config.write_text(doc, encoding="utf-8")
    _invalidate_config_cache()
    told = _read()
    assert told[key]["saved"] == "(a value nested too deeply to show)"
    assert told[key]["source"] == "config"
    assert told[other]["saved"] == _VALUES[other][0]


@pytest.mark.parametrize("depth", [600])
def test_a_deep_key_that_is_not_listed_fails_nothing(config, depth) -> None:
    deep = "[" * depth + "]" * depth
    config.write_text('{"timezone": "UTC", "agent": {"not_listed": %s}}' % deep)
    _invalidate_config_cache()
    assert _read()["timezone"]["value"] == "UTC"


@pytest.mark.parametrize("local", [False, True], ids=["config", "local"])
def test_a_depth_one_parser_reads_and_another_does_not_is_answered_as_the_loader_reads_it(
    config, local
) -> None:
    """How deep ``json.loads`` goes differs by interpreter build, and 5000 is past some."""
    text = '{"timezone": "Asia/Tokyo", "agent": {"not_listed": %s}}' % ("[" * 5000 + "]" * 5000)
    if local:
        config.write_text('{"timezone": "UTC"}')
        config_local_path().write_text(text)
    else:
        config.write_text(text)
    _invalidate_config_cache()
    loaded = KiroCrewConfig.load()
    if not local and loaded.degraded_sections:
        _refused(_get(), 500, "config_unreadable")
    else:
        assert _read()["timezone"]["value"] == loaded.timezone


@each_setting
def test_state_being_saved(monkeypatch, config, key) -> None:
    """The copy leads the file during a save, and the answer is what the loader parses."""
    _old, new, _answered = _enforce(monkeypatch, config, key)
    with lp.endorsing(lp.LEAF_CONFIG, new):
        tree = _tree(config.parent)
        assert _row(key)[1] == _VALUES[key][1]
        assert _tree(config.parent) == tree
        config.write_bytes(new)
    _invalidate_config_cache()
    assert _row(key)[1] == _VALUES[key][1]


@each_setting
def test_state_save_failed(monkeypatch, config, key) -> None:
    _old, new, answered = _enforce(monkeypatch, config, key)
    with pytest.raises(OSError), lp.endorsing(lp.LEAF_CONFIG, new):
        raise OSError("the publish failed")
    assert _row(key) == answered


@each_setting
def test_state_hand_edit_waiting_for_review(monkeypatch, config, key) -> None:
    _old, new, answered = _enforce(monkeypatch, config, key)
    config.write_bytes(new)
    _invalidate_config_cache()
    assert _row(key) == answered


@each_setting
def test_state_save_that_was_killed(monkeypatch, config, key) -> None:
    """The loader runs on the copy until the next gateway start takes it back."""
    _old, new, answered = _enforce(monkeypatch, config, key)
    lp._mark_inflight(lp.LEAF_CONFIG, _old)
    lp.record(lp.LEAF_CONFIG, new, strict=True)
    _invalidate_config_cache()
    assert _row(key)[:2] == (_loaded_as_told(key), _VALUES[key][1])
    lp.adopt_interrupted_save()
    _invalidate_config_cache()
    assert _row(key) == answered


either_file = pytest.mark.parametrize("local", [False, True], ids=["config", "local"])


@each_setting
@either_file
@pytest.mark.parametrize("readable", [True, False], ids=["a value", "not text"])
def test_state_hand_edit_over_either_file(monkeypatch, config, key, local, readable) -> None:
    """A waiting edit is in no field, whether or not it can be read."""
    if local:
        _old, other, answered = _local(monkeypatch, config, key)
        path = config_local_path()
    else:
        _old, other, answered = _enforce(monkeypatch, config, key)
        path = config
    path.write_bytes(other if readable else b"\xff\xfe\x00")
    _invalidate_config_cache()
    assert _row(key) == answered


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
@each_setting
@either_file
def test_a_pipe_that_appears_after_the_kind_was_checked_is_not_waited_on(
    monkeypatch, config, key, local
) -> None:
    _old, _new, answered = _local(monkeypatch, config, key)
    target = config_local_path() if local else config
    target.unlink()
    os.mkfifo(target)
    _invalidate_config_cache()
    monkeypatch.setattr(lp, "_refuse_special", lambda _path: None)
    assert _row(key) == answered


@each_setting
@either_file
def test_state_nested_too_deeply_for_the_loader_to_parse(config, key, local) -> None:
    """The loader cannot read such a file either: it runs without it, and this says so."""
    lost, kept = _VALUES[key]  # the first of each pair is no default
    deep = "[" * 200_000 + "]" * 200_000  # Python 3.14 reads 10,000 levels
    text = '{"x": %s, %s' % (deep, _bytes(key, lost).decode().lstrip()[1:])
    if local:
        config.write_bytes(_bytes(key, kept))
        config_local_path().write_text(text)
    else:
        config.write_text(text)
    _invalidate_config_cache()
    assert _loaded(key) != lost
    if local:
        assert _row(key) == (_loaded_as_told(key), kept, "config")
    else:
        _refused(_get(), 500, "config_unreadable")


# ── the same, with a config.local.json that sets the setting ──────────────────


def _local(monkeypatch, config: Path, key: str) -> tuple[bytes, bytes, tuple[Any, Any, str]]:
    """config.json stores one value and the endorsed local file the other."""
    stored, local = _VALUES[key]
    config.write_bytes(_bytes(key, stored))
    config_local_path().write_bytes(_bytes(key, local))
    _invalidate_config_cache()
    answered = _row(key)
    assert answered == (_loaded_as_told(key), stored, "local_override")
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    lp.record(lp.LEAF_CONFIG, config.read_bytes(), strict=True)
    lp.record(lp.LEAF_CONFIG_LOCAL, config_local_path().read_bytes(), strict=True)
    return config_local_path().read_bytes(), _bytes(key, stored), answered


@each_setting
def test_local_no_config_json(config, key) -> None:
    config.unlink()
    config_local_path().write_bytes(_bytes(key, _VALUES[key][1]))
    _invalidate_config_cache()
    assert _row(key) == (_loaded_as_told(key), None, "local_override")


@pytest.mark.parametrize("content", [b"{", b"[]", b"\xff\xfe"], ids=["cut", "array", "bytes"])
@each_setting
def test_local_broken_is_left_out(config, key, content) -> None:
    config.write_bytes(_bytes(key, _VALUES[key][0]))
    config_local_path().write_bytes(content)
    _invalidate_config_cache()
    assert _row(key) == (_loaded_as_told(key), _VALUES[key][0], "config")


@pytest.mark.parametrize("depth", [65, 600])
@each_setting
def test_local_deeply_nested(config, key, depth) -> None:
    config.write_bytes(_bytes(key, _VALUES[key][0]))
    deep = "[" * depth + "]" * depth
    config_local_path().write_text(json.dumps(_setting(key, "HERE")).replace('"HERE"', deep))
    _invalidate_config_cache()
    value, saved, source = _row(key)
    assert (saved, source) == (_VALUES[key][0], "local_override")
    assert value in (_loaded_as_told(key), "(a value nested too deeply to show)")


@each_setting
def test_local_being_saved(monkeypatch, config, key) -> None:
    """The copy leads the file during a save, and the answer is what the loader parses."""
    _old, new, _answered = _local(monkeypatch, config, key)
    with lp.endorsing(lp.LEAF_CONFIG_LOCAL, new):
        _invalidate_config_cache()
        assert _row(key)[0] == _loaded_as_told(key)


@each_setting
def test_local_save_failed_or_killed(monkeypatch, config, key) -> None:
    old, new, answered = _local(monkeypatch, config, key)
    with pytest.raises(OSError), lp.endorsing(lp.LEAF_CONFIG_LOCAL, new):
        raise OSError("the publish failed")
    assert _row(key) == answered
    lp._mark_inflight(lp.LEAF_CONFIG_LOCAL, old)
    lp.record(lp.LEAF_CONFIG_LOCAL, new, strict=True)
    _invalidate_config_cache()
    assert _row(key)[0] == _loaded_as_told(key)


@each_setting
def test_local_hand_edit_waiting_for_review(monkeypatch, config, key) -> None:
    _old, new, answered = _local(monkeypatch, config, key)
    config_local_path().write_bytes(new)
    _invalidate_config_cache()
    assert _row(key) == answered


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
@pytest.mark.parametrize("local", [False, True], ids=["config", "local"])
def test_a_file_replaced_by_a_pipe_answers_the_copy_the_loader_uses(
    monkeypatch, config, local
) -> None:
    """A sealed file swapped for a pipe: the loader serves the endorsed copy, so does this."""
    _old, _new, answered = _local(monkeypatch, config, "timezone")
    target = config_local_path() if local else config
    target.unlink()
    os.mkfifo(target)
    _invalidate_config_cache()
    assert _row("timezone") == answered


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_pipe_with_no_copy_is_not_waited_on(config) -> None:
    config.unlink()
    os.mkfifo(config)
    _invalidate_config_cache()
    _refused(_get(), 500, "config_unreadable")


# ── a read that cannot be answered as asked ──────────────────────────────────


def test_a_hand_edit_that_waits_for_a_review_is_not_told_as_in_use(monkeypatch) -> None:
    before = _read()
    make_config_json_pending(monkeypatch).write_text(json.dumps(_agent(log_level="ERROR")))
    _invalidate_config_cache()
    # The values stay those in use; every change is refused, and writable says so.
    assert _read() == {key: {**row, "writable": False} for key, row in before.items()}


@pytest.mark.parametrize(
    "content", [b"", b'{"agent": ', b"[]", b"\xff\xfe", b"[" * 100_000], ids=range(5)
)
def test_a_config_that_cannot_be_used_is_500_and_left_as_it_is(config, content) -> None:
    config.write_bytes(content)
    _invalidate_config_cache()
    _refused(_get(), 500, "config_unreadable")
    assert config.read_bytes() == content


def test_a_config_that_cannot_be_opened_is_500(config) -> None:
    config.unlink()
    config.mkdir()
    _invalidate_config_cache()
    _refused(_get(), 500, "config_unreadable")


@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"\xff\xfe"], ids=range(4))
def test_a_local_file_that_cannot_be_used_is_left_out_as_the_loader_does(content) -> None:
    config_local_path().write_bytes(content)
    _store({**SEED, "timezone": "UTC"})
    row = _read()["timezone"]
    assert (row["value"], row["source"]) == (_loaded("timezone"), "config") == ("UTC", "config")


def test_a_read_that_fails_in_an_unexpected_way_answers_in_the_contracts_shape(monkeypatch) -> None:
    def broken():
        raise KeyError("a bug")

    monkeypatch.setattr(settings_api, "_snapshot", broken)
    _refused(_get(), 500, "internal_error")


def test_nothing_is_served_while_the_audit_log_cannot_start(monkeypatch) -> None:
    import kiro_crew.sel as sel_mod

    def broken():
        raise OSError("no key")

    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: False)
    monkeypatch.setattr(sel_mod, "sel", broken)
    _refused(_get(), 503, "audit_unavailable")


# ── who is refused ───────────────────────────────────────────────────────────


def test_both_routes_are_owner_rows_with_a_label() -> None:
    assert set(_routes()) == {"GET", "PATCH"}
    for method in _routes():
        assert ROUTES[(method, PATH)].api_tier == OWNER
        assert (method, PATH) in route_access.ROUTES


@pytest.mark.parametrize("who", ["app", "internal", "internal-app"])
def test_an_app_or_an_internal_caller_is_refused(who) -> None:
    _refused(_get(who), 403, "owner_only")


def _refuse_direct(publish) -> None:
    for method, handler in _routes().items():
        app = web.Application()
        state = FakeState()
        state.owner_id = "U_HOST_OWNER"  # type: ignore[attr-defined]
        app["state"] = state
        # No body: a route that read it first would answer something else.
        request = make_mocked_request(method, PATH, app=app)
        publish(request)
        response = asyncio.run(handler(request))
        _refused((response.status, json.loads(response.body)), 403, "owner_only")


@pytest.mark.parametrize("who", TEAMMATES)
def test_a_shared_crew_teammate_is_refused(monkeypatch, who) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _refuse_direct(lambda request: _publish(request, who))


@pytest.mark.parametrize(
    "caller",
    [
        # The owner's own credential for a program on another machine: it reaches only
        # the routes written out for it, and these two are not.
        "owner-remote:grant_1",
        # A token another issuer signed.
        "issuer:https://idp.example.com:client_1",
    ],
)
def test_a_credential_that_is_not_the_machine_owners_session_is_refused(caller) -> None:
    def publish(request: web.Request) -> None:
        request["user"] = request["app"] = caller
        request[CREDENTIAL_KEY] = SimpleNamespace(scopes=frozenset({"instance:manage"}))

    _refuse_direct(publish)


def test_no_scope_an_app_credential_can_hold_opens_either_route() -> None:
    every_scope = {s for row in ROUTES.values() for s in row.scopes if isinstance(s, str)}
    for method in _routes():
        refusal = refusal_for((method, PATH), every_scope, ())
        assert refusal is not None and refusal.code == "owner_only"


@pytest.mark.parametrize("name", ["gateway_settings", "gateway_settings_change"])
def test_the_owner_is_told_of_each_route_and_an_app_is_not(name) -> None:
    assert name in instance.FEATURES and name in instance.SERVED_FEATURES
    # ``OWNER_FEATURES`` are answered ``false`` to an app (test_crew_api_instance.py).
    assert name in instance.OWNER_FEATURES
