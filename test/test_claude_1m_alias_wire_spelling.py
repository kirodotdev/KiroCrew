"""A 1M Claude pick must reach claude-agent-acp as the 1M alias, not the 200K one.

claude-agent-acp can advertise version-less family aliases beside their 1M
siblings (``sonnet`` and ``sonnet[1m]``; Claude Code builds those two option
values itself). A session pinned to the 1M Sonnet 4.6
(``global.anthropic.claude-sonnet-4-6[1m]``) shares no normalized key with
either, so ``model_registry.resolve_wire_model_id`` falls back to the registry
row's version-less alias. That fallback compared the advertised ids literally,
so only ``sonnet`` matched: the 200K form went on the wire while the seed's own
``availableModels`` (``seed_available_models``) lists only ``sonnet[1m]``.
"""

from __future__ import annotations

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client, _seed

from kiro_crew import model_registry as mr

#: An alias-style list, from the option values Claude Code itself builds for an
#: account served the 1M window (``opus[1m]``, ``sonnet[1m]``).
ADVERTISED = ["default", "opus", "opus[1m]", "sonnet", "sonnet[1m]", "haiku"]

#: A versioned-style list (a Bedrock route), where the key compare already
#: matches. It also holds a bare ``sonnet`` with no ``sonnet[1m]``.
VERSIONED = [
    "default",
    "fable",
    "haiku",
    "sonnet",
    "claude-sonnet-4-6",
    "claude-sonnet-4-6[1m]",
    "global.anthropic.claude-opus-5-5[1m]",
    "claude-opus-5-5",
    "claude-opus-4-8",
    "claude-opus-4-8[1m]",
]


def _advertise(monkeypatch, ids):
    monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": list(ids)})


@pytest.fixture
def warm_cache(monkeypatch):
    _advertise(monkeypatch, ADVERTISED)


@pytest.mark.parametrize(
    ("pin", "wire"),
    [
        ("global.anthropic.claude-sonnet-4-6[1m]", "sonnet[1m]"),
        ("global.anthropic.claude-opus-4-8[1m]", "opus[1m]"),
        ("global.anthropic.claude-opus-5-5[1m]", "opus[1m]"),
        # A registry spelling of the 1M Opus 5.5 row with no window marker.
        ("claude-opus-5-5", "opus[1m]"),
        ("sonnet-4.6-1m", "sonnet[1m]"),
    ],
)
def test_a_1m_pin_folds_onto_the_advertised_1m_alias(warm_cache, pin, wire):
    sent = mr.resolve_wire_model_id(pin, "claude_code")
    assert sent == wire
    # Wire and seed agree: the id sent is one the seed's allowlist names.
    assert sent in mr.seed_available_models("claude_code")


@pytest.mark.parametrize(
    ("advertised", "pin", "wire"),
    [
        # No 1M form advertised: the bare alias is all there is.
        (["default", "opus", "sonnet"], "global.anthropic.claude-opus-4-8[1m]", "opus"),
        (["default", "opus", "opus[1m]", "sonnet"], "sonnet-4.6-1m", "sonnet"),
        # The 200K Opus row has no version-less alias, so it never folds onto one.
        (ADVERTISED, "global.anthropic.claude-opus-4-8", "global.anthropic.claude-opus-4-8"),
        # Substitution aliases on the 1M Sonnet row are served at 200K.
        (ADVERTISED, "claude-sonnet-4.5", "sonnet"),
        (ADVERTISED, "claude-sonnet-4", "sonnet"),
        (ADVERTISED, "claude-haiku-4.5", "sonnet"),
        # Advertised verbatim: sent as picked.
        (ADVERTISED, "sonnet", "sonnet"),
        (ADVERTISED, "sonnet[1m]", "sonnet[1m]"),
        # A versioned list: the key compare already names the 1M id.
        (VERSIONED, "global.anthropic.claude-opus-4-8[1m]", "claude-opus-4-8[1m]"),
        (VERSIONED, "global.anthropic.claude-sonnet-4-6[1m]", "claude-sonnet-4-6[1m]"),
        # The key compare folds the window marker, so a 200K pin names the one
        # sibling the seed keeps, as it always has.
        (VERSIONED, "global.anthropic.claude-opus-4-8", "claude-opus-4-8[1m]"),
    ],
)
def test_lists_without_a_1m_alias_and_200k_pins_are_unchanged(monkeypatch, advertised, pin, wire):
    _advertise(monkeypatch, advertised)
    assert mr.resolve_wire_model_id(pin, "claude_code") == wire


@pytest.mark.asyncio
async def test_claude_session_start_sends_the_1m_alias(warm_cache):
    """The per-chat claude client's startup push: one write, the 1M spelling."""
    from kiro_crew.acp.client import ACP_BACKEND_CLAUDE, AcpClient

    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = "sess-1"
    client._model = "global.anthropic.claude-sonnet-4-6[1m]"
    client._available_models = [{"modelId": m, "name": m} for m in ADVERTISED]
    applied: list[tuple[str, str]] = []

    async def _set_config_option(config_id, value):
        applied.append((config_id, value))

    client.set_config_option = _set_config_option

    await client._apply_startup_model()

    assert applied == [("model", "sonnet[1m]")]
    assert client._model == "sonnet[1m]"
    assert client._resolved_model_id == "sonnet[1m]"


@pytest.mark.asyncio
async def test_claude_mid_chat_switch_sends_the_1m_alias(warm_cache, tmp_path):
    """A model switch to the 1M Opus 4.8 from the picker, on a live claude chat."""
    from kiro_crew.acp.client import ACP_BACKEND_CLAUDE, AcpClient

    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE, work_dir=tmp_path)
    client._session_id = "sess-1"
    client._available_models = [{"modelId": m, "name": m} for m in ADVERTISED]
    applied: list[tuple[str, str]] = []

    async def _set_config_option(config_id, value):
        applied.append((config_id, value))

    client.set_config_option = _set_config_option
    client._write_settings_seed = lambda: None  # the seed's own tests cover the file

    await client.set_model("global.anthropic.claude-opus-4-8[1m]")

    assert applied == [("model", "opus[1m]")]
    assert client._model == "opus[1m]"


def test_a_substitution_retry_names_the_1m_alias(warm_cache, tmp_path):
    """The retry seed names the pin on the spelling the push sends."""
    from kiro_crew.acp import client_claude_seed
    from kiro_crew.acp.client import ACP_BACKEND_CLAUDE, AcpClient

    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE, work_dir=tmp_path)
    client._model = "global.anthropic.claude-opus-5-5[1m]"

    assert client_claude_seed._substitution_retry_model(client, "haiku") == "opus[1m]"


def test_a_second_1m_opus_chat_in_the_folder_shares_the_seed(tmp_path, monkeypatch):
    """The sibling-seed check judges the folded pin against the seed's own list.

    Another settings source defines ``availableModels``, so the seed lists the
    deduped advertised ids (``opus[1m]``, no ``opus``). A second chat in the same
    folder, pinned to the same 1M Opus and rendering the list in another order
    (the cache moved between the two starts), shares the seed only when its pin
    folds onto an id that list names. Refused, it runs with Crew's MCP tools
    withheld.
    """
    monkeypatch.setattr(
        "kiro_crew.acp.client_claude_seed.other_sources_define_available_models",
        lambda *a, **k: True,
    )
    pin = "global.anthropic.claude-opus-4-8[1m]"
    _advertise(monkeypatch, ADVERTISED)
    owner = _client(tmp_path, model=pin)
    owner._write_claude_local_settings()
    assert "opus" not in _seed(tmp_path)["availableModels"]

    _advertise(monkeypatch, reversed(ADVERTISED))
    sibling = _client(tmp_path, model=pin)
    sibling._write_claude_local_settings()

    assert sibling._claude_settings_shared is True
    assert sibling._permission_surface_governed is True


# ── A bare opus/sonnet pin stays the alias until the session's own list is known ──

OPUS_5_5 = "global.anthropic.claude-opus-5-5[1m]"
OPUS_4_8 = "global.anthropic.claude-opus-4-8[1m]"
OPUS_4_7 = "global.anthropic.claude-opus-4-7[1m]"


def _claude_session(model):
    from kiro_crew.acp.client import ACP_BACKEND_CLAUDE, AcpClient

    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = "sess-1"
    client._model = model
    client._install_idle_reader = lambda: None
    return client


def _accepting_set_config_option(client, applied, accepted):
    from kiro_crew.acp.client import AcpError

    async def _set_config_option(config_id, value):
        applied.append((config_id, value))
        if value not in accepted:
            raise AcpError(f"Invalid value for config option model: {value}")

    client.set_config_option = _set_config_option


async def _spawn_capture_apply(client, session_models, monkeypatch, tmp_path):
    """resolve_spawn, the session's own capture, then the startup push."""
    from kiro_crew.acp.client import ACP_BACKEND_CLAUDE
    from kiro_crew.acp.harness import SpawnContext
    from kiro_crew.acp.harness import claude as claude_mod
    from kiro_crew.acp.harness import process_adapter_for
    from kiro_crew.agent_sdk.drivers.acp import forget_cached_resolution

    async def _prepare(session, argv):
        return None

    monkeypatch.setattr(claude_mod, "prepare_claude_session", _prepare)
    monkeypatch.setattr(
        claude_mod, "_resolve_claude_acp_bin", lambda: (["/opt/bin/claude-agent-acp"], "")
    )
    ctx = SpawnContext(
        agent="kirocrew", work_dir=tmp_path, model=None, environ={}, home=tmp_path, session=client
    )
    forget_cached_resolution(ACP_BACKEND_CLAUDE)
    try:
        await process_adapter_for(ACP_BACKEND_CLAUDE).resolve_spawn(ctx)
    finally:
        forget_cached_resolution(ACP_BACKEND_CLAUDE)
    after_spawn = client._model
    if session_models:
        client._capture_available_models(
            {"models": {"availableModels": [{"modelId": m, "name": m} for m in session_models]}}
        )
    await client._apply_startup_model()
    return after_spawn


@pytest.mark.asyncio
async def test_bare_opus_takes_the_sessions_only_opus_when_the_cache_names_a_newer_one(
    monkeypatch, tmp_path
):
    _advertise(monkeypatch, [OPUS_5_5])
    client = _claude_session("opus")
    applied = []
    _accepting_set_config_option(client, applied, {OPUS_4_8})

    after_spawn = await _spawn_capture_apply(client, [OPUS_4_8], monkeypatch, tmp_path)

    assert after_spawn == "opus"
    assert applied == [("model", OPUS_4_8)]
    assert client.model_pin_refused == ""


@pytest.mark.asyncio
async def test_bare_opus_takes_the_sessions_newest_over_an_older_cache(monkeypatch, tmp_path):
    _advertise(monkeypatch, [OPUS_4_7])
    client = _claude_session("opus")
    applied = []
    _accepting_set_config_option(client, applied, {OPUS_4_7, OPUS_4_8})

    await _spawn_capture_apply(client, [OPUS_4_7, OPUS_4_8], monkeypatch, tmp_path)

    assert applied == [("model", OPUS_4_8)]
    assert client.model_pin_refused == ""


@pytest.mark.asyncio
async def test_bare_opus_on_a_cold_cache_takes_the_pick_from_the_sessions_list(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    client = _claude_session("opus")
    applied = []
    _accepting_set_config_option(client, applied, {OPUS_4_7, OPUS_4_8})

    await _spawn_capture_apply(client, [OPUS_4_7, OPUS_4_8], monkeypatch, tmp_path)

    assert applied == [("model", OPUS_4_8)]
    assert client.model_pin_refused == ""


@pytest.mark.asyncio
async def test_bare_opus_is_sent_bare_when_the_session_advertises_the_alias(monkeypatch, tmp_path):
    _advertise(monkeypatch, [OPUS_5_5])
    client = _claude_session("opus")
    applied = []
    _accepting_set_config_option(client, applied, {"opus", "sonnet", "haiku"})

    await _spawn_capture_apply(client, ["opus", "sonnet", "haiku"], monkeypatch, tmp_path)

    assert applied == [("model", "opus")]
    assert client.model_pin_refused == ""


@pytest.mark.asyncio
async def test_bare_opus_falls_back_to_the_shared_cache_when_the_session_lists_nothing(
    monkeypatch, tmp_path
):
    _advertise(monkeypatch, [OPUS_5_5])
    client = _claude_session("opus")
    applied = []
    _accepting_set_config_option(client, applied, {OPUS_5_5})

    # session/new carried no models at all.
    await _spawn_capture_apply(client, [], monkeypatch, tmp_path)

    assert applied == [("model", OPUS_5_5)]
    assert client.model_pin_refused == ""


@pytest.mark.asyncio
async def test_set_model_resolves_a_bare_opus_against_the_sessions_list(monkeypatch, tmp_path):
    _advertise(monkeypatch, [OPUS_5_5, OPUS_4_8])
    from kiro_crew.acp.client import ACP_BACKEND_CLAUDE, AcpClient

    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE, work_dir=tmp_path)
    client._session_id = "sess-1"
    client._available_models = [{"modelId": OPUS_4_8, "name": OPUS_4_8}]
    client._write_settings_seed = lambda: None
    applied = []
    _accepting_set_config_option(client, applied, {OPUS_4_8})

    await client.set_model("opus")

    assert applied == [("model", OPUS_4_8)]
    assert client._model == OPUS_4_8
