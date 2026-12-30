"""Harness profiles: the table's write rule, its load, the fence and the two writers."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.agent_sdk import harness_profiles as hp
from kiro_crew.config import live
from kiro_crew.security import (
    is_sensitive_path,
    is_sensitive_write_path,
    sandbox_credential_targets,
)
from kiro_crew.testing.links import make_dir_link

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")
_ABS = os.path.abspath(os.sep + "profiles")


@pytest.fixture(autouse=True)
def _no_gateway_claude_dir(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The table itself is reset per test by ``conftest_resets_harness_profiles``."""
    _floor_monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


def _entry(directory: object) -> dict:
    return {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": directory}}


def _install(table: dict[str, object]) -> None:
    hp.install(hp.parse_harness_profiles({k: _entry(str(v)) for k, v in table.items()}))


# ── The rule ─────────────────────────────────────────────────────────────────


def test_the_documented_example_is_stored_as_written_and_loads_expanded() -> None:
    table = {"claude-work": _entry("~/.claude-work")}
    assert hp.validate_harness_profiles(table) == table
    loaded = hp.parse_harness_profiles(table)["claude-work"]
    assert loaded.base == "claude"
    assert loaded.env == {
        "CLAUDE_CONFIG_DIR": os.path.realpath(os.path.expanduser("~/.claude-work"))
    }


_W = os.path.join(_ABS, "w")


@pytest.mark.parametrize(
    "table, rule",
    [
        pytest.param(["claude-work"], "must be an object", id="not_an_object"),
        pytest.param({"Claude-work": _entry(_W)}, "2 to 32 lowercase", id="uppercase_id"),
        pytest.param({"a" * 33: _entry(_W)}, "2 to 32 lowercase", id="long_id"),
        pytest.param({"codex": _entry(_W)}, "built-in", id="harness_id"),
        pytest.param({"kiro": _entry(_W)}, "built-in", id="kiro_id"),
        pytest.param({"claude-work": {"base": "claude"}}, "exactly the keys", id="no_env"),
        pytest.param(
            {"claude-work": {"base": "codex", "env": {"CLAUDE_CONFIG_DIR": _W}}},
            r"\.base: must be one of: claude",
            id="other_base",
        ),
        pytest.param(
            {"claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": _W, "X": "y"}}},
            "must set exactly CLAUDE_CONFIG_DIR",
            id="extra_variable",
        ),
        pytest.param(
            {"claude-work": {"base": "claude", "env": {"CODEX_HOME": _W}}},
            "must set exactly CLAUDE_CONFIG_DIR",
            id="other_variable",
        ),
        pytest.param({"claude-work": _entry("rel/dir")}, "absolute path", id="relative"),
        pytest.param({"claude-work": _entry("~/.claude")}, "own default", id="base_default"),
        pytest.param(
            {"claude-a": _entry(_W), "claude-b": _entry(_W)},
            "directory of profile 'claude-a'",
            id="shared_directory",
        ),
    ],
)
def test_a_table_breaking_a_rule_is_refused_naming_it(table: object, rule: str) -> None:
    with pytest.raises(ValueError, match=rule):
        hp.validate_harness_profiles(table)


def test_the_gateway_own_directory_and_the_data_home_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config.paths import data_home

    gateway = str(tmp_path / "gateway-claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", gateway)
    with pytest.raises(ValueError, match="gateway's own CLAUDE_CONFIG_DIR"):
        hp.validate_harness_profiles({"claude-work": _entry(gateway)})
    inside = os.path.join(os.fspath(data_home()), "claude-work")
    with pytest.raises(ValueError, match="inside the Kiro Crew data home"):
        hp.validate_harness_profiles({"claude-work": _entry(inside)})


def test_a_relative_gateway_directory_refuses_every_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A base chat resolves a relative CLAUDE_CONFIG_DIR in its own folder, so the
    # profile's absolute spelling of that folder could share the base account.
    project = tmp_path / "project"
    (project / "signins").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "signins")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="gateway's own CLAUDE_CONFIG_DIR is relative"):
        hp.validate_harness_profiles({"claude-work": _entry(str(project / "signins"))})
    assert hp.parse_harness_profiles({"claude-work": _entry(str(project / "signins"))}) == {}


def test_a_gateway_directory_with_a_leading_tilde_counts_as_relative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claude Code joins ``~/signin`` to the chat's folder unexpanded, so the profile
    # naming ``<project>/~/signin`` would share the base account's directory.
    project = tmp_path / "project"
    (project / "~" / "signin").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "~/signin")
    with pytest.raises(ValueError, match="gateway's own CLAUDE_CONFIG_DIR is relative"):
        hp.validate_harness_profiles({"claude-work": _entry(str(project / "~" / "signin"))})


def test_the_load_drops_an_invalid_entry_with_a_warning_and_never_raises(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    good = str(tmp_path / "good")
    with caplog.at_level(logging.WARNING, logger=hp.__name__):
        parsed = hp.parse_harness_profiles({"claude": _entry(good), "claude-work": _entry(good)})
        assert hp.parse_harness_profiles(["claude-work"]) == {}
    assert list(parsed) == ["claude-work"]
    assert any(
        "'claude'" in r.getMessage() and "built-in" in r.getMessage() for r in caplog.records
    )


def test_the_first_install_wins_and_lookups_answer_installed_profiles_only(tmp_path: Path) -> None:
    directory = str(tmp_path / "w")
    _install({"claude-work": directory})
    _install({"claude-home": tmp_path / "h"})
    assert hp.profile_ids() == ("claude-work",)
    assert hp.base_of("claude-work") == "claude"
    assert hp.base_of("claude-home") == "claude-home"
    assert hp.base_of(None) is None
    assert hp.profile_env("claude-work") == {"CLAUDE_CONFIG_DIR": directory}
    assert hp.profile_env("claude") == {}


# ── The fence ────────────────────────────────────────────────────────────────


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # os.path.expanduser reads USERPROFILE, not HOME, on Windows.
    monkeypatch.setenv("USERPROFILE", str(home))
    # No watcher in a test process unless one is planted.
    monkeypatch.setattr(live, "snapshot", lambda: None)
    return home


@_POSIX_ONLY
def test_a_profile_token_and_permission_files_are_fenced_for_every_session(
    home: Path, tmp_path: Path
) -> None:
    profile_dir = tmp_path / "claude-work"
    credentials = str(profile_dir / ".credentials.json")
    permissions = [str(profile_dir / leaf) for leaf in ("settings.json", "settings.local.json")]
    assert not is_sensitive_path(credentials)
    assert not any(is_sensitive_write_path(p) for p in permissions)
    _install({"claude-work": profile_dir})
    assert is_sensitive_path(credentials) and is_sensitive_write_path(credentials)
    assert all(is_sensitive_write_path(p) for p in permissions)
    assert is_sensitive_path(str(home / ".claude" / ".credentials.json"))
    assert credentials in sandbox_credential_targets()


@_POSIX_ONLY
def test_with_no_watcher_a_profile_only_in_config_json_is_fenced(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fence reads config.json itself when no watcher holds a snapshot."""
    from kiro_crew.config import paths as config_paths

    data_home = tmp_path / "data"
    data_home.mkdir()
    added = tmp_path / "added"
    (data_home / "config.json").write_text(
        json.dumps({"agent": {"harness_profiles": {"claude-new": _entry(str(added))}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_paths, "peek_data_home", lambda: data_home)
    credentials = str(added / ".credentials.json")
    assert is_sensitive_path(credentials)
    assert hp.fenced_profile_roots() == (("CLAUDE_CONFIG_DIR", str(added)),)


@_POSIX_ONLY
def test_a_profile_only_in_the_live_config_is_fenced_and_the_installed_one_stays(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed, added = tmp_path / "installed", tmp_path / "added"
    _install({"claude-work": installed})
    table = {"claude-new": _entry(str(added))}
    snapshot = SimpleNamespace(agent=SimpleNamespace(harness_profiles=table))
    monkeypatch.setattr(live, "snapshot", lambda: snapshot)
    assert is_sensitive_path(str(added / ".credentials.json"))
    assert is_sensitive_path(str(installed / ".credentials.json"))

    def _unreadable() -> None:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(live, "snapshot", _unreadable)
    assert hp.fenced_profile_roots() == (("CLAUDE_CONFIG_DIR", str(installed)),)


@_POSIX_ONLY
def test_with_no_profile_the_fence_roots_are_mains(home: Path) -> None:
    from kiro_crew.security import paths_targets as pt

    hp.install({})
    roots = pt._resolve_root_anchors(str(home)).adapter_roots
    assert roots == tuple((env, pt._expanded_env_root(env)) for env in pt._ADAPTER_ROOT_ENVS)


# ── The writers ──────────────────────────────────────────────────────────────

BAD = {"claude": _entry(_W)}


def _rule_text(raw: object) -> str:
    with pytest.raises(ValueError) as raised:
        hp.validate_harness_profiles(raw)
    return str(raised.value)


@pytest.fixture
def crew(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text("{}", encoding="utf-8")
    with (
        patch("kiro_crew.config.loader.config_path", return_value=d / "config.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=d),
    ):
        yield d


def _stored(crew: Path) -> dict:
    return json.loads((crew / "config.json").read_text(encoding="utf-8"))


def _cli(crew: Path, key: str, value: str) -> None:
    from kiro_crew.cli_config import _config_cmd

    args = argparse.Namespace(
        config_action="set", key=key, value=value, value_base64=None, file=None, local=False
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=crew / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=crew / "config.local.json"),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


def test_the_cli_writes_a_valid_table_and_asks_for_a_restart(crew, tmp_path, capsys):
    table = {"claude-work": _entry(str(tmp_path / "w"))}
    _cli(crew, "agent.harness_profiles", json.dumps(table))
    assert _stored(crew)["agent"]["harness_profiles"] == table
    assert "Restart the gateway" in capsys.readouterr().out


@pytest.mark.parametrize(
    "key, value, text",
    [
        pytest.param("agent.harness_profiles", json.dumps(BAD), _rule_text(BAD), id="bad_table"),
        pytest.param("agent.harness_profiles.claude-work.base", "claude", "set as one object"),
    ],
)
def test_the_cli_refuses_with_the_shared_rule(crew, capsys, key, value, text):
    with pytest.raises(SystemExit):
        _cli(crew, key, value)
    assert text in capsys.readouterr().err
    assert "agent" not in _stored(crew)


@web.middleware
async def _identity(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


async def _patch(path: str, value: object) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    app = web.Application(middlewares=[_identity])
    app["state"] = MagicMock()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    async with TestClient(TestServer(app)) as client:
        resp = await client.patch("/api/config/kirocrew", json={"path": path, "value": value})
        return resp.status, await resp.json()


@pytest.fixture
def host_owner(monkeypatch: pytest.MonkeyPatch):
    from kiro_crew.dashboard.handlers import source_providers

    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    answer = {"host": True}
    monkeypatch.setattr(
        source_providers, "is_host_owner_dashboard_request", lambda _r: answer["host"]
    )
    return answer


@pytest.mark.asyncio
async def test_the_route_writes_for_the_owner_and_refuses_with_the_cli_text(
    crew, tmp_path, host_owner
):
    table = {"claude-work": _entry(str(tmp_path / "w"))}
    status, body = await _patch("agent.harness_profiles", BAD)
    assert (status, body["error"]) == (400, _rule_text(BAD))
    status, _body = await _patch("agent.harness_profiles", table)
    assert status == 200
    assert _stored(crew)["agent"]["harness_profiles"] == table


@pytest.mark.asyncio
async def test_the_route_validates_a_table_off_the_event_loop(crew, tmp_path, host_owner):
    import threading

    seen: list[bool] = []
    real = hp.validate_harness_profiles

    def _recording(raw):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(raw)

    with patch.dict(
        "kiro_crew.dashboard.core_config_schema._EDITABLE_CONFIG",
        {"agent.harness_profiles": {"type": "normalized", "normalize": _recording}},
    ):
        status, _body = await _patch("agent.harness_profiles", {})
    assert status == 200 and seen == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [None, 3, ["agent.harness_profiles"]])
async def test_a_path_that_is_not_a_string_is_a_client_error(crew, host_owner, path):
    status, body = await _patch(path, {})
    assert status == 400, body


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["agent.harness_profiles", "agent.harness_profiles.claude-work"])
async def test_a_teammate_who_is_not_the_host_owner_is_refused(crew, tmp_path, host_owner, path):
    from kiro_crew.shared_crew.teammate_rules import owner_rule_for_config_key

    # Through the one Shared Crew owner-rule table, which the dashboard reads too.
    rule = owner_rule_for_config_key(path)
    assert rule is not None and rule.action == "config.security"
    host_owner["host"] = False
    status, body = await _patch(path, {"claude-work": _entry(str(tmp_path / "w"))})
    assert (status, body["code"]) == (403, "owner_only"), body
    assert "harness_profiles" not in (crew / "config.json").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_only_acp_backend_takes_an_installed_profile_id(crew, tmp_path, host_owner):
    from kiro_crew.dashboard.core_config_schema import (
        _acp_backend_choice_values,
        _acp_backend_patch_values,
    )

    _install({"claude-work": tmp_path / "w"})
    assert "claude-work" in _acp_backend_choice_values()
    assert "claude-work" not in _acp_backend_patch_values()
    status, _body = await _patch("knowledge.extraction_backend", "claude-work")
    assert status == 400


def test_a_profile_is_named_with_its_base_and_its_own_id(tmp_path: Path) -> None:
    """Two sign-ins of one harness never read as the same choice in a message."""
    from kiro_crew.crewmate_harness import harness_label

    _install({"claude-work": tmp_path / "w"})
    assert harness_label("claude") == "Claude Code"
    assert harness_label("claude-work") == "Claude Code · claude-work"
    assert harness_label("kiro") == harness_label("kas")


def test_a_profile_is_offered_to_a_patch_only_while_its_base_is_selectable(tmp_path, monkeypatch):
    from kiro_crew.dashboard import core_config_schema as schema
    from kiro_crew.dashboard.handlers import core

    _install({"claude-work": tmp_path / "w"})
    # Through the facade, which writes every module of the family that binds the name.
    monkeypatch.setattr(core, "selectable_stored_backend_values", lambda: ["kas"])
    assert "claude-work" not in schema._acp_backend_choice_values()


@_POSIX_ONLY
def test_the_child_gets_the_directory_the_checks_judged(tmp_path: Path) -> None:
    """A link followed by ``..`` resolves through the link, for the check and the child."""
    (tmp_path / "real" / "inner").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real" / "inner", target_is_directory=True)
    raw = str(tmp_path / "link" / ".." / "store")
    loaded = hp.parse_harness_profiles({"claude-work": _entry(raw)})["claude-work"]
    assert loaded.env["CLAUDE_CONFIG_DIR"] == os.path.realpath(tmp_path / "real" / "store")
    with pytest.raises(ValueError, match="directory of profile 'claude-a'"):
        hp.validate_harness_profiles(
            {"claude-a": _entry(str(tmp_path / "real" / "store")), "claude-b": _entry(raw)}
        )


def test_a_regular_file_is_refused_and_a_directory_to_create_is_not(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    for bad in (settings, settings / "below"):
        with pytest.raises(ValueError, match="must be a directory"):
            hp.validate_harness_profiles({"claude-work": _entry(str(bad))})
    hp.validate_harness_profiles({"claude-work": _entry(str(tmp_path / "new" / "store"))})


def test_a_symlink_alias_of_a_taken_directory_is_the_same_directory(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    make_dir_link(alias, real)
    with pytest.raises(ValueError, match="directory of profile 'claude-a'"):
        hp.validate_harness_profiles(
            {"claude-a": _entry(str(real)), "claude-b": _entry(str(alias))}
        )


def test_the_fence_live_read_touches_no_profile_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate reads the live table on the event loop; the resolver child resolves it."""
    added = str(tmp_path / "link" / ".." / "added")
    table = {"claude-new": _entry(added), "bad": _entry("relative")}
    snapshot = SimpleNamespace(agent=SimpleNamespace(harness_profiles=table))
    monkeypatch.setattr(live, "snapshot", lambda: snapshot)

    def _no_filesystem(*_args: object) -> None:
        raise AssertionError("the fence's live read touched the filesystem")

    for name in ("realpath", "lexists", "isdir"):
        monkeypatch.setattr(os.path, name, _no_filesystem)
    assert hp.fenced_profile_roots() == (("CLAUDE_CONFIG_DIR", added),)


def test_a_config_reload_does_not_parse_the_table_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import loader_builders

    table = {"claude-work": _entry(str(tmp_path / "w"))}
    loader_builders._build_agent_config({"harness_profiles": table})
    assert hp.profile_ids() == ("claude-work",)

    def _no_parse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a reload re-ran the resolving parse")

    monkeypatch.setattr(hp, "parse_harness_profiles", _no_parse)
    loader_builders._build_agent_config({"harness_profiles": table})


def test_two_spellings_differing_by_case_are_one_directory(home: Path, tmp_path: Path) -> None:
    """A case-insensitive volume (the macOS default) opens both as one directory."""
    with pytest.raises(ValueError, match="directory of profile 'claude-a'"):
        hp.validate_harness_profiles(
            {
                "claude-a": _entry(str(tmp_path / "Store")),
                "claude-b": _entry(str(tmp_path / "store")),
            }
        )
    with pytest.raises(ValueError, match="own default directory"):
        hp.validate_harness_profiles({"claude-a": _entry(str(home / ".CLAUDE"))})


# ── The sign-in command ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path, nt, home, expected",
    [
        pytest.param(
            "/u/me/Work Account",
            False,
            "/u/me",
            'CLAUDE_CONFIG_DIR="$HOME/Work Account" claude',
            id="posix_under_home_with_a_space",
        ),
        pytest.param(
            '/u/me/a$b"c`d\\e',
            False,
            "/u/me",
            'CLAUDE_CONFIG_DIR="$HOME/a\\$b\\"c\\`d\\\\e" claude',
            id="posix_specials_escaped",
        ),
        pytest.param(
            "/srv/Work Account",
            False,
            "/u/me",
            "CLAUDE_CONFIG_DIR='/srv/Work Account' claude",
            id="posix_outside_home_quoted",
        ),
        pytest.param(
            "/u/meant/x",
            False,
            "/u/me",
            "CLAUDE_CONFIG_DIR=/u/meant/x claude",
            id="posix_sibling_of_home_is_outside",
        ),
        pytest.param(
            "C:\\Users\\Me\\Work Account",
            True,
            "c:\\users\\me",
            '$env:CLAUDE_CONFIG_DIR="$HOME\\Work Account"; claude',
            id="windows_under_home_any_case",
        ),
        pytest.param(
            'C:\\Users\\Me\\a$b"c`d',
            True,
            "C:\\Users\\Me",
            '$env:CLAUDE_CONFIG_DIR="$HOME\\a`$b`"c``d"; claude',
            id="windows_specials_escaped",
        ),
        pytest.param(
            "D:\\Bob's Work",
            True,
            "C:\\Users\\Me",
            "$env:CLAUDE_CONFIG_DIR='D:\\Bob''s Work'; claude",
            id="windows_outside_home_quoted",
        ),
    ],
)
def test_the_sign_in_command_fits_the_host_shell(
    path: str, nt: bool, home: str, expected: str
) -> None:
    assert hp._sign_in_line("CLAUDE_CONFIG_DIR", path, "claude", nt=nt, home=home) == expected


@_POSIX_ONLY
def test_the_sign_in_command_names_the_installed_directory(home: Path) -> None:
    """Built from the installed (resolved) directory, not the stored ``~`` spelling."""
    _install({"claude-work": "~/Work Account"})
    assert hp.sign_in_command("claude-work") == 'CLAUDE_CONFIG_DIR="$HOME/Work Account" claude'
    assert hp.sign_in_commands() == {"claude-work": hp.sign_in_command("claude-work")}
    assert hp.sign_in_command("claude-other") is None
    assert hp.sign_in_command("claude") is None


@_POSIX_ONLY
def test_a_home_reached_through_a_link_still_reads_as_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The directory is resolved at install, so ``$HOME`` must match its resolved spelling."""
    real = tmp_path / "local" / "u"
    real.mkdir(parents=True)
    link = tmp_path / "u"
    link.symlink_to(real)
    monkeypatch.setenv("HOME", str(link))
    monkeypatch.setattr(live, "snapshot", lambda: None)
    _install({"claude-work": "~/.claude-work"})
    assert hp.sign_in_command("claude-work") == 'CLAUDE_CONFIG_DIR="$HOME/.claude-work" claude'


def test_with_no_profile_installed_there_is_no_sign_in_command() -> None:
    assert hp.sign_in_command("claude-work") is None
    assert hp.sign_in_commands() == {}
    assert hp.sign_in_dir("claude-work") is None
    assert hp.sign_in_dirs() == {}


@pytest.mark.parametrize(
    ("path", "nt", "home", "expected"),
    [
        pytest.param("/u/me/.claude-work", False, "/u/me", "~/.claude-work", id="posix_under_home"),
        pytest.param("/u/me/Work Account", False, "/u/me", "~/Work Account", id="posix_space"),
        pytest.param("/u/me", False, "/u/me", "~", id="posix_home_itself"),
        pytest.param("/srv/work", False, "/u/me", "/srv/work", id="posix_outside_home"),
        pytest.param("/u/meant/x", False, "/u/me", "/u/meant/x", id="posix_sibling_of_home"),
        pytest.param(
            "C:\\Users\\Me\\Work", True, "c:\\users\\me", "~\\Work", id="windows_under_home"
        ),
        pytest.param("D:\\Work", True, "C:\\Users\\Me", "D:\\Work", id="windows_outside_home"),
    ],
)
def test_the_sign_in_dir_reads_from_home(path: str, nt: bool, home: str, expected: str) -> None:
    assert hp._display_dir(path, nt=nt, home=home) == expected


@_POSIX_ONLY
def test_the_sign_in_dir_names_the_installed_directory(home: Path) -> None:
    _install({"claude-work": "~/Work Account"})
    assert hp.sign_in_dir("claude-work") == "~/Work Account"
    assert hp.sign_in_dirs() == {"claude-work": "~/Work Account"}
    assert hp.sign_in_dir("claude-other") is None
    assert hp.sign_in_dir("claude") is None


@_POSIX_ONLY
def test_a_home_reached_through_a_link_still_reads_as_home_in_the_sign_in_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "local" / "u"
    real.mkdir(parents=True)
    link = tmp_path / "u"
    link.symlink_to(real)
    monkeypatch.setenv("HOME", str(link))
    monkeypatch.setattr(live, "snapshot", lambda: None)
    _install({"claude-work": "~/.claude-work"})
    assert hp.sign_in_dir("claude-work") == "~/.claude-work"


@pytest.mark.asyncio
async def test_the_config_response_carries_the_sign_in_commands_read_only(
    crew, tmp_path, host_owner
):
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.dashboard.handlers.core_config_view import _config_body

    _install({"claude-work": tmp_path / "w"})
    agent = _config_body(KiroCrewConfig())["agent"]
    assert agent["harness_profile_sign_in"] == {"claude-work": hp.sign_in_command("claude-work")}
    assert agent["harness_profile_dir"] == {"claude-work": hp.sign_in_dir("claude-work")}
    assert "harness_profile_sign_in" not in KiroCrewConfig().to_dict()["agent"]
    assert "harness_profile_dir" not in KiroCrewConfig().to_dict()["agent"]
    status, _body = await _patch("agent.harness_profile_sign_in", {"claude-work": "rm -rf ~"})
    assert status == 400
    status, _body = await _patch("agent.harness_profile_dir", {"claude-work": "/elsewhere"})
    assert status == 400
    saved = (crew / "config.json").read_text(encoding="utf-8")
    assert "harness_profile_sign_in" not in saved
    assert "harness_profile_dir" not in saved
