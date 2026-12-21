"""``agent.strands_providers``: the user's own Strands provider list.

The claims: an entry is checked whole (id, wire, base URL, region, key) with a
refusal that names the entry and never the URL or the key; the dashboard writes it
as a change keyed by id, merged under the lock; a plain-text key never reaches
disk; a launch on ``<entry>/<model>`` runs the wire's built-in prefix with only that
entry's names and its preset's flags; a removed entry refuses the chat by name; the
picker lists every entry model; the website preset list stays inside the flag table.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.acp.harness import strands_presets as presets
from kiro_crew.agent_sdk.backends_launch import STRANDS_VERIFIED_VERSION
from kiro_crew.config import strands_providers as sp
from kiro_crew.config.loader_document import ConfigWriteRefused, _refuse_unpublishable

REPO = Path(__file__).resolve().parent.parent


def _entry(**over: object) -> dict:
    entry = {
        "id": "kimi",
        "preset": "moonshot",
        "wire": "openai-chat",
        "base_url": "https://api.moonshot.cn/v1",
        "key": "secret://STRANDS_P_kimi_KEY",
        "models": ["kimi-k2"],
        "region": "",
    }
    entry.update(over)
    return entry


# ── the entry rules ──


def test_a_good_entry_passes_on_every_wire() -> None:
    assert sp.strands_provider_entry_issue(_entry()) == ""
    assert sp.strands_provider_entry_issue(_entry(wire="openai-responses")) == ""
    assert sp.strands_provider_entry_issue(_entry(wire="anthropic")) == ""
    for wire in ("bedrock", "bedrock-mantle"):
        assert (
            sp.strands_provider_entry_issue(_entry(wire=wire, base_url="", region="us-west-2"))
            == ""
        )
    assert sp.strands_provider_entry_issue(_entry(wire="google", base_url="")) == ""


@pytest.mark.parametrize(
    ("over", "words"),
    [
        ({"id": "Kimi"}, "lowercase"),
        ({"id": "openai"}, "built-in"),
        ({"wire": "grpc"}, "wire"),
        ({"base_url": ""}, "needs a base URL"),
        ({"base_url": "http://api.example.com/v1"}, "use https"),
        ({"base_url": "https://u:p@api.example.com"}, "user name"),
        ({"wire": "google"}, "does not take"),
        ({"wire": "bedrock", "base_url": "", "region": ""}, "region"),
        ({"region": "us-west-2"}, "does not take"),
        ({"key": "sk-plain"}, "plain text"),
        ({"key": ""}, "no key"),
        ({"models": ["has space"]}, "model id"),
    ],
)
def test_each_rule_refuses_by_field_never_the_value(over: dict, words: str) -> None:
    issue = sp.strands_provider_entry_issue(_entry(**over))
    assert words in issue
    for secret in ("sk-plain", "u:p", "api.example.com"):
        assert secret not in issue


def test_no_key_is_allowed_only_for_a_server_on_this_machine() -> None:
    local = _entry(key="", base_url="http://127.0.0.1:8080/v1")
    assert sp.strands_provider_entry_issue(local) == ""


def test_coercion_repairs_types_and_drops_non_entries() -> None:
    raw = [{"id": " kimi ", "models": ["a", 3, " "], "wire": 7}, "junk", None]
    assert sp.coerce_strands_providers(raw) == [
        {
            "id": "kimi",
            "preset": "",
            "wire": "",
            "base_url": "",
            "key": "",
            "region": "",
            "models": ["a"],
            "headers": {},
        }
    ]
    assert sp.coerce_strands_providers({"id": "x"}) == []


# ── the keyed change ──


def test_a_change_is_keyed_by_id_and_merged_in_place() -> None:
    stored = [_entry(id="a"), _entry(id="b")]
    change = sp.validate_strands_providers_patch(
        {"b": _entry(id="b", models=["m2"]), "c": _entry(id="c")}
    )
    merged = sp.merge_strands_providers_patch(stored, change)
    assert [e["id"] for e in merged] == ["a", "b", "c"]
    assert merged[1]["models"] == ["m2"]
    removed = sp.merge_strands_providers_patch(
        merged, sp.validate_strands_providers_patch({"a": None})
    )
    assert [e["id"] for e in removed] == ["b", "c"]


@pytest.mark.parametrize(
    "value",
    [[], {}, {"kimi": _entry(id="other")}, {"Bad Id": None}, {"kimi": _entry(key="sk-plain")}],
)
def test_a_bad_change_is_refused(value: object) -> None:
    with pytest.raises(ValueError) as exc:
        sp.validate_strands_providers_patch(value)
    assert "sk-plain" not in str(exc.value)


@web.middleware
async def _owner_identity(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    state = request.app.get("state")
    if state is not None:
        state.owner_id = ""
    return await handler(request)


def _app(*routes: tuple[str, str, object]) -> web.Application:
    app = web.Application(middlewares=[_owner_identity])
    app["state"] = MagicMock()
    for method, path, handler in routes:
        app.router.add_route(method, path, handler)
    return app


@pytest.fixture
def tmp_config(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"agent": {"approval_mode": "auto"}}), encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=cfg_path):
        yield cfg_path


@pytest.mark.asyncio
async def test_the_patch_route_merges_by_id_and_refuses_a_plain_key(tmp_config) -> None:
    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    app = _app(("PATCH", "/api/config/kirocrew", api_kirocrew_config_patch))
    async with TestClient(TestServer(app)) as client:

        async def send(value: object):
            resp = await client.patch(
                "/api/config/kirocrew", json={"path": "agent.strands_providers", "value": value}
            )
            return resp.status, await resp.json()

        assert (await send({"a": _entry(id="a")}))[0] == 200
        assert (await send({"b": _entry(id="b")}))[0] == 200
        assert (await send({"a": None}))[0] == 200
        status, body = await send({"c": _entry(id="c", key="sk-plain")})
        assert status == 400
        assert "sk-plain" not in json.dumps(body)
    stored = json.loads(tmp_config.read_text(encoding="utf-8"))["agent"]["strands_providers"]
    assert [e["id"] for e in stored] == ["b"]


def test_the_publish_floor_refuses_a_plain_key_this_write_introduces(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    data = {"agent": {"strands_providers": [_entry(key="sk-plain")]}}
    with pytest.raises(ConfigWriteRefused) as exc:
        _refuse_unpublishable(data, path)
    assert "'kimi'" in str(exc.value) and "sk-plain" not in str(exc.value)
    _refuse_unpublishable({"agent": {"strands_providers": [_entry()]}}, path)


# ── the launch ──


def _config(entries: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(agent=SimpleNamespace(strands_providers=entries))


def test_a_launch_on_an_entry_finds_it_and_a_builtin_id_finds_none(monkeypatch) -> None:
    from kiro_crew.config import loader

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: _config([_entry()])))
    assert strands_mod._strands_provider_entry_for("kimi/kimi-k2")["id"] == "kimi"
    assert strands_mod._strands_provider_entry_for("openai/gpt-5") is None
    assert strands_mod._strands_provider_entry_for("") is None
    with pytest.raises(ValueError, match="'gone'.*no longer lists"):
        strands_mod._strands_provider_entry_for("gone/m")


def test_an_entry_refused_by_the_rules_refuses_the_launch(monkeypatch) -> None:
    from kiro_crew.config import loader

    bad = _entry(base_url="http://203.0.113.5/v1")
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: _config([bad])))
    with pytest.raises(ValueError, match="'kimi' has a base URL"):
        strands_mod._strands_provider_entry_for("kimi/kimi-k2")


def test_the_wire_decides_the_chat_flag_over_the_preset_row() -> None:
    chat = strands_mod.strands_entry_flags(_entry(preset="deepseek", wire="openai-chat"))
    assert chat[presets.OPENAI_WIRE_FLAG] == presets.OPENAI_WIRE_CHAT
    responses = strands_mod.strands_entry_flags(_entry(preset="qwen", wire="openai-responses"))
    assert presets.OPENAI_WIRE_FLAG not in responses
    kimi = strands_mod.strands_entry_flags(_entry())
    assert json.loads(kimi[presets.CHAT_THINKING_FLAG]) == {"type": "enabled", "keep": "all"}
    assert strands_mod.strands_entry_flags(_entry(preset="custom", wire="anthropic")) == {}


def test_the_key_file_holds_only_the_entry_names() -> None:
    names = strands_mod.strands_entry_names(_entry(), {})
    assert names == {
        "OPENAI_API_KEY": "secret://STRANDS_P_kimi_KEY",
        "OPENAI_BASE_URL": "https://api.moonshot.cn/v1",
    }
    minimax = _entry(
        preset="minimax", wire="anthropic", base_url="https://api.minimax.io/anthropic"
    )
    bearer = strands_mod.strands_entry_names(minimax, strands_mod.strands_entry_flags(minimax))
    assert set(bearer) == {"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"}
    bedrock = _entry(wire="bedrock", base_url="", region="us-west-2")
    assert strands_mod.strands_entry_names(bedrock, {}) == {
        "AWS_BEARER_TOKEN_BEDROCK": "secret://STRANDS_P_kimi_KEY",
        "AWS_REGION": "us-west-2",
        "AWS_DEFAULT_REGION": "us-west-2",
    }
    # Never a built-in key beside an entry's base URL.
    assert "ANTHROPIC_API_KEY" not in strands_mod.strands_entry_names(
        _entry(wire="openai-responses"), {}
    )


def test_the_entry_names_resolve_from_the_vault(monkeypatch) -> None:
    seen = {}

    def resolve(env, _dir, *, subject):
        seen.update(subject=subject)
        return {k: ("sk" if v.startswith("secret://") else v) for k, v in env.items()}, set()

    monkeypatch.setattr(strands_mod, "resolve_secret_uris", resolve)
    env = strands_mod._strands_entry_env(strands_mod.strands_entry_names(_entry(), {}))
    assert env == {"OPENAI_API_KEY": "sk", "OPENAI_BASE_URL": "https://api.moonshot.cn/v1"}
    assert seen["subject"] == "agent.strands_providers"


def test_the_picker_lists_every_entry_model_once() -> None:
    entries = [_entry(models=["a", "b"]), _entry(id="mm", models=["c"])]
    rows = sp.strands_provider_model_rows(entries, [{"model_name": "kimi/a"}])
    assert [r["model_name"] for r in rows] == ["kimi/b", "mm/c"]


# ── the website's preset data ──


def _website_presets() -> str:
    return (REPO / "website" / "src" / "pages" / "developer" / "strandsPresets.ts").read_text(
        encoding="utf-8"
    )


def test_the_website_presets_stay_inside_the_flag_table() -> None:
    source = _website_presets()
    block = source[source.index("export const STRANDS_PRESETS") :]
    ids = set(re.findall(r"\bid: '([a-z0-9-]+)'", block)) - {"custom"}
    assert "CUSTOM_PRESET_ID" in block
    assert ids <= set(presets.STRANDS_PRESET_FLAGS)


def test_the_website_release_list_ends_at_the_verified_strands_release() -> None:
    match = re.search(r"STRANDS_RELEASES: readonly string\[\] = \[([^\]]*)\]", _website_presets())
    assert match is not None
    releases = re.findall(r"'([^']+)'", match.group(1))
    assert releases[-1] == STRANDS_VERIFIED_VERSION


def test_an_entry_model_is_strands_own_even_when_another_catalog_lists_it(monkeypatch) -> None:
    from kiro_crew.config import loader

    monkeypatch.setattr(strands_mod.model_scope, "foreign_namespaces", lambda m, ns: {"opencode"})
    monkeypatch.setattr(
        loader.KiroCrewConfig, "load", classmethod(lambda cls: _config([_entry(id="opencode")]))
    )
    assert strands_mod.strands_model_is_foreign("opencode/big-pickle") is False
    assert strands_mod.strands_model_args("opencode/big-pickle") == [
        "--model",
        "opencode/big-pickle",
    ]
    assert strands_mod.strands_model_is_foreign("other/big-pickle") is True


def test_the_config_view_masks_a_plain_text_entry_key_only() -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers.core_config_view import _SENSITIVE_MASK, _masked_config_dict

    cfg = KiroCrewConfig()
    cfg.agent.strands_providers = [_entry(), _entry(id="hand", key="sk-plain")]
    entries = _masked_config_dict(cfg)["agent"]["strands_providers"]
    assert entries[0]["key"] == "secret://STRANDS_P_kimi_KEY"
    assert entries[1]["key"] == _SENSITIVE_MASK


def test_a_keyless_loopback_entry_launches_with_a_placeholder_key() -> None:
    # The OpenAI and Anthropic SDKs refuse a client with no key; a real-machine run
    # on a keyless local server failed with "Missing credentials" before this.
    local = _entry(key="", base_url="http://127.0.0.1:8080/v1")
    assert strands_mod.strands_entry_names(local, {}) == {
        "OPENAI_API_KEY": sp.NO_KEY_PLACEHOLDER,
        "OPENAI_BASE_URL": "http://127.0.0.1:8080/v1",
    }
    anth = _entry(key="", wire="anthropic", base_url="http://127.0.0.1:8080")
    assert strands_mod.strands_entry_names(anth, {})["ANTHROPIC_API_KEY"] == sp.NO_KEY_PLACEHOLDER
    assert "AWS_BEARER_TOKEN_BEDROCK" not in strands_mod.strands_entry_names(
        _entry(key="", wire="bedrock", base_url="", region="us-west-2"), {}
    )
