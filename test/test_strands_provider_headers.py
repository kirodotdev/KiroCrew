"""``agent.strands_providers[].headers``: an entry's extra request headers.

The claims (``docs/request-for-change/rfc-strands-user-providers.md``, "Secret
headers"): a header is allowed only on the three base-URL wires, its name passes
the name rule and is not one the SDK or the key route owns, its value is a vault
reference only; the names travel as a key-file flag and the values as vault values
under ``KIROCREW_STRANDS_HEADER_<n>``; a value is never quoted in a refusal, the
config view or the publish floor; an entry without headers launches exactly as
before.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.config import strands_providers as sp
from kiro_crew.config.loader_document import ConfigWriteRefused, _refuse_unpublishable

_PLAIN = "relay-plain-value-91c2"

#: Shared with the gate module's copy of the rule (``test_strands_gate_module``).
HEADER_NAME_CASES = [
    ("X-Relay-Token", True),
    ("x-tenant", True),
    ("Tenant1", True),
    ("A" * 64, True),
    ("A" * 65, False),
    ("-x", False),
    ("x_tenant", False),
    ("x tenant", False),
    ("", False),
    ("Authorization", False),
    ("x-api-key", False),
    ("Cookie", False),
    ("Host", False),
    ("Content-Type", False),
    ("anthropic-version", False),
    ("OpenAI-Organization", False),
    ("x-stainless-lang", False),
    ("Proxy-Foo", False),
    ("sec-fetch-mode", False),
]


def _entry(**over: object) -> dict:
    entry = {
        "id": "relay",
        "preset": "custom",
        "wire": "openai-chat",
        "base_url": "https://relay.example.com/v1",
        "key": "secret://STRANDS_P_relay_KEY",
        "models": ["m"],
        "region": "",
        "headers": {"X-Relay-Token": "secret://STRANDS_P_relay_HEADER_1"},
    }
    entry.update(over)
    return entry


@pytest.mark.parametrize(("name", "accepted"), HEADER_NAME_CASES)
def test_the_header_name_rule(name: str, accepted: bool) -> None:
    assert (sp.strands_header_name_issue(name) == "") is accepted


def test_headers_pass_on_the_three_base_url_wires() -> None:
    for wire in ("openai-responses", "openai-chat", "anthropic"):
        assert sp.strands_provider_entry_issue(_entry(wire=wire)) == ""


@pytest.mark.parametrize(
    ("over", "words"),
    [
        ({"wire": "google", "base_url": ""}, "does not take"),
        ({"headers": {"Authorization": "secret://A"}}, "header name"),
        ({"headers": {"X-A": "secret://A", "x-a": "secret://B"}}, "twice"),
        ({"headers": {"X-A": _PLAIN}}, "plain text"),
        ({"headers": {"X-A": "secret:// A"}}, "vault entry"),
        ({"headers": {f"X-{n}": "secret://A" for n in range(9)}}, "more than 8"),
        ({"headers": ["X-A"]}, "not an object"),
    ],
)
def test_each_header_rule_refuses_without_the_value(over: dict, words: str) -> None:
    issue = sp.strands_provider_entry_issue(_entry(**over))
    assert words in issue
    assert _PLAIN not in issue


def test_coercion_keeps_headers_and_repairs_a_non_object() -> None:
    (kept,) = sp.coerce_strands_providers([_entry()])
    assert kept["headers"] == {"X-Relay-Token": "secret://STRANDS_P_relay_HEADER_1"}
    (repaired,) = sp.coerce_strands_providers([_entry(headers="junk")])
    assert repaired["headers"] == {}


def test_values_travel_as_vault_names_and_the_names_as_a_flag() -> None:
    entry = _entry(headers={"X-A": "secret://HA", "X-B": "secret://HB"})
    flags = strands_mod.strands_entry_flags(entry)
    assert json.loads(flags[sp.HEADER_NAMES_FLAG]) == ["X-A", "X-B"]
    names = strands_mod.strands_entry_names(entry, flags)
    assert names["KIROCREW_STRANDS_HEADER_1"] == "secret://HA"
    assert names["KIROCREW_STRANDS_HEADER_2"] == "secret://HB"
    assert strands_mod.strands_flag_header_names(flags) == ["X-A", "X-B"]


def test_an_entry_without_headers_launches_as_before() -> None:
    entry = _entry()
    del entry["headers"]
    flags = strands_mod.strands_entry_flags(entry)
    names = strands_mod.strands_entry_names(entry, flags)
    assert sp.HEADER_NAMES_FLAG not in flags
    assert not [n for n in names if n.startswith(sp.HEADER_VALUE_PREFIX)]
    assert strands_mod.strands_entry_flags(_entry(headers={})) == flags


def _resolving(monkeypatch, values: dict[str, str]) -> None:
    def resolve(env, _dir, *, subject):
        out = {}
        for k, v in env.items():
            if v.startswith("secret://"):
                if v not in values:
                    raise ValueError(f"{subject} env var {k!r} references a missing secret")
                out[k] = values[v]
            else:
                out[k] = v
        return out, set()

    monkeypatch.setattr(strands_mod, "resolve_secret_uris", resolve)


@pytest.mark.parametrize(
    "bad", ["", "line\r\nX-Evil: 1", "x" * 4097, "naïve", " padded", "padded "]
)
def test_a_value_that_cannot_be_sent_refuses_the_chat_by_header_name(monkeypatch, bad) -> None:
    _resolving(monkeypatch, {"secret://H": bad})
    names = {"KIROCREW_STRANDS_HEADER_1": "secret://H"}
    with pytest.raises(strands_mod.StrandsHeaderUnusable) as refused:
        strands_mod._strands_entry_env(names, ["X-Relay-Token"], "relay")
    assert "entry 'relay' header 'X-Relay-Token'" in str(refused.value)
    if bad.strip():
        assert bad.strip() not in str(refused.value)


def test_a_missing_header_secret_names_the_header(monkeypatch) -> None:
    _resolving(monkeypatch, {})
    with pytest.raises(strands_mod.StrandsHeaderUnusable, match="header 'X-Relay-Token'"):
        strands_mod._strands_entry_env(
            {"KIROCREW_STRANDS_HEADER_1": "secret://GONE"}, ["X-Relay-Token"]
        )


def test_a_good_value_resolves(monkeypatch) -> None:
    _resolving(monkeypatch, {"secret://H": "tenant-1"})
    env = strands_mod._strands_entry_env({"KIROCREW_STRANDS_HEADER_1": "secret://H"}, ["X-A"])
    assert env == {"KIROCREW_STRANDS_HEADER_1": "tenant-1"}


def test_the_publish_floor_refuses_a_plain_header_value(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    data = {"agent": {"strands_providers": [_entry(headers={"X-A": _PLAIN})]}}
    with pytest.raises(ConfigWriteRefused) as exc:
        _refuse_unpublishable(data, path)
    assert "'relay'" in str(exc.value) and _PLAIN not in str(exc.value)
    _refuse_unpublishable({"agent": {"strands_providers": [_entry()]}}, path)


def test_the_config_view_masks_a_plain_header_value_only() -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers.core_config_view import _SENSITIVE_MASK, _masked_config_dict

    cfg = KiroCrewConfig()
    cfg.agent.strands_providers = [_entry(headers={"X-A": "secret://HA", "X-B": _PLAIN})]
    (entry,) = _masked_config_dict(cfg)["agent"]["strands_providers"]
    assert entry["headers"] == {"X-A": "secret://HA", "X-B": _SENSITIVE_MASK}


def test_test_connection_sends_the_headers_beside_the_key() -> None:
    from kiro_crew.dashboard.handlers.strands_provider_check import _request_for

    shape = {"bearer": False, "chat_thinking": None, "responses_drop": [], "headers": {"X-A": "v"}}
    for wire in ("openai-chat", "openai-responses", "anthropic"):
        _url, headers, _body = _request_for(_entry(wire=wire), "sk", shape)
        assert headers["X-A"] == "v"
        assert ("x-api-key" in headers) or headers.get("Authorization") == "Bearer sk"


def test_test_connection_reads_the_header_values_from_the_vault(monkeypatch) -> None:
    from kiro_crew.agent_sdk.drivers.acp import strands_provider_request_shape

    _resolving(
        monkeypatch,
        {"secret://STRANDS_P_relay_KEY": "sk", "secret://STRANDS_P_relay_HEADER_1": "tenant-1"},
    )
    shape, key = strands_provider_request_shape(_entry())
    assert key == "sk"
    assert shape["headers"] == {"X-Relay-Token": "tenant-1"}


def test_the_launch_writes_header_values_to_the_key_file_and_withholds_them(
    tmp_path, monkeypatch
) -> None:
    """The values reach only the one-time key file, under names the key-route proof
    expects; the launch environment carries neither the value nor its name."""
    # The key-file handoff with the platform flag off; test_acp_strands_windows_mask.py
    # runs the key file's write with the flag on.
    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", False)
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.acp.harness import strands_keys

    _resolving(
        monkeypatch,
        {"secret://STRANDS_P_relay_KEY": "sk", "secret://STRANDS_P_relay_HEADER_1": _PLAIN},
    )
    entry = _entry()
    launch = strands_mod.StrandsLaunch()
    launch._session = SimpleNamespace(_scratch_dir=tmp_path, _shared_scratch=None)
    launch._preset_flags = strands_mod.strands_entry_flags(entry)
    launch._entry_names = strands_mod.strands_entry_names(entry, launch._preset_flags)
    env: dict[str, str] = {"KIROCREW_STRANDS_HEADER_1": "inherited"}

    async def to_thread(fn, *args):
        return fn(*args)

    asyncio.run(launch.prepare_spawn_env(env, to_thread=to_thread))
    key_file = env[strands_keys.KEYS_FILE_ENV]
    with open(key_file, encoding="utf-8") as handle:
        written = json.load(handle)
    strands_keys.discard_keys_file(key_file)
    assert written["KIROCREW_STRANDS_HEADER_1"] == _PLAIN
    assert json.loads(written[sp.HEADER_NAMES_FLAG]) == ["X-Relay-Token"]
    assert "KIROCREW_STRANDS_HEADER_1" not in env
    assert _PLAIN not in json.dumps(env)
    assert "KIROCREW_STRANDS_HEADER_1" in env["KIROCREW_STRANDS_WITHHELD"].split(":")
    # The proof's expected set: the vault names plus the flags, headers included.
    expected = sorted({*launch._entry_names, *launch._preset_flags})
    assert expected == sorted(written)


def test_test_connection_tells_a_header_problem_from_a_missing_key(monkeypatch) -> None:
    from kiro_crew.agent_sdk.drivers.acp import strands_provider_request_shape

    _resolving(monkeypatch, {"secret://STRANDS_P_relay_KEY": "sk"})
    with pytest.raises(strands_mod.StrandsHeaderUnusable, match="entry 'relay' header"):
        strands_provider_request_shape(_entry())


def test_fetch_models_sends_the_headers_beside_the_key() -> None:
    from kiro_crew.dashboard.handlers.strands_provider_check import _models_request_for

    shape = {"bearer": False, "chat_thinking": None, "responses_drop": [], "headers": {"X-A": "v"}}
    for wire in ("openai-chat", "openai-responses", "anthropic"):
        _url, headers = _models_request_for(_entry(wire=wire), "sk", shape)
        assert headers["X-A"] == "v"
        assert ("x-api-key" in headers) or headers.get("Authorization") == "Bearer sk"


def test_fetch_models_drops_an_id_that_holds_a_header_value() -> None:
    from kiro_crew.dashboard.handlers.strands_provider_check import strands_models_verdict

    reply = {"data": [{"id": "good"}, {"id": f"leak-{_PLAIN}"}]}
    verdict = strands_models_verdict(200, json.dumps(reply), "sk", (_PLAIN,))
    assert verdict["models"] == ["good"]


def test_fetch_models_checks_a_short_header_value_too() -> None:
    from kiro_crew.dashboard.handlers.strands_provider_check import strands_models_verdict

    reply = json.dumps({"data": [{"id": "good"}, {"id": "model-ab12"}]})
    assert strands_models_verdict(200, reply, "sk", ("ab12",))["models"] == ["good"]
    assert strands_models_verdict(200, reply, "sk", ("",))["models"] == ["good", "model-ab12"]
