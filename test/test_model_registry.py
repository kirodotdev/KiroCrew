"""Tests for the canonical model registry reader."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest
from model_registry_row_helpers import (
    CLAUDE_ONLY_ALIAS,
    CLAUDE_ONLY_ID,
    CLAUDE_ONLY_KEY,
    add_claude_only_row,
)
from named_cases_helpers import named_cases

from kiro_crew import model_registry as mr


class TestModelRegistry:
    def test_to_provider_id_canonical_key(self):
        assert (
            mr.to_provider_id("opus-4.8-1m", "claude_code")
            == "global.anthropic.claude-opus-4-8[1m]"
        )

    def test_is_canonical_key_true_for_top_level_keys(self):
        # Top-level registry keys — the display-only ids the /api/models
        # fallback wrongly offered and the set-model guard must reject.
        assert mr.is_canonical_key("fable-5-1m") is True
        assert mr.is_canonical_key("opus-4.8-1m") is True
        assert mr.is_canonical_key("opus-4.8") is True
        # 'auto' is a registry key too; the set-model guard allows it separately.
        assert mr.is_canonical_key("auto") is True

    def test_is_canonical_key_false_for_aliases_and_unknowns(self):
        # kiro/acp ids are ALIASES (or unregistered), never top-level keys, so
        # they pass the guard unchanged.
        assert mr.is_canonical_key("claude-fable-5") is False
        assert mr.is_canonical_key("claude-opus-4.8") is False
        assert mr.is_canonical_key("claude-sonnet-5") is False
        assert mr.is_canonical_key("") is False

    def test_to_provider_id_identity_passthrough_for_provider_id(self):
        # An already-resolved provider id passes through unchanged (back-compat).
        pid = "global.anthropic.claude-opus-4-8[1m]"
        assert mr.to_provider_id(pid, "claude_code") == pid

    def test_to_provider_id_unknown_passes_through_unchanged(self):
        # An unrecognized value (real-but-unregistered Bedrock id, regional
        # profile, or future model) is passed through UNCHANGED — we never
        # silently rewrite an operator's explicit id to the flagship default.
        assert (
            mr.to_provider_id("us.anthropic.claude-opus-4-8[1m]", "claude_code")
            == "us.anthropic.claude-opus-4-8[1m]"
        )
        assert mr.to_provider_id("nonexistent-model", "claude_code") == "nonexistent-model"

    def test_to_provider_id_logs_each_unregistered_pass_through_once(self, caplog):
        # Every config load translates the same configured ids again, so the
        # DEBUG line names each (value, provider) pair once, not once per call.
        with caplog.at_level(logging.DEBUG, logger=mr.__name__):
            for _ in range(3):
                assert mr.to_provider_id("nonexistent-model", "acp") == "nonexistent-model"
            mr.to_provider_id("nonexistent-model", "claude_code")
            mr.to_provider_id("another-nonexistent-model", "acp")
        assert [
            r.getMessage()
            for r in caplog.records
            if r.name == mr.__name__ and "not in registry" in r.getMessage()
        ] == [
            "Model 'nonexistent-model' not in registry for provider acp; passing through",
            "Model 'nonexistent-model' not in registry for provider claude_code; passing through",
            "Model 'another-nonexistent-model' not in registry for provider acp; passing through",
        ]

    def test_the_pass_through_log_memory_is_bounded(self, monkeypatch, caplog):
        # Request handlers pass arbitrary ids, so neither the number of remembered
        # pairs nor the size of one can grow with the input.
        monkeypatch.setattr(mr, "_PASSTHROUGH_LOGGED_MAX", 2, raising=False)
        with caplog.at_level(logging.DEBUG, logger=mr.__name__):
            for i in range(5):
                mr.to_provider_id(f"nonexistent-model-{i}", "acp")
            mr.to_provider_id("x" * 100_000, "acp")
        assert 0 < len(mr._passthrough_logged) <= 2
        assert all(len(repr(entry)) < 200 for entry in mr._passthrough_logged)

    def test_a_pass_through_while_debug_is_off_is_still_logged_once_it_is_on(self, caplog):
        # A gateway loads its config before it raises the log level, so a call the
        # level filtered out must not count as logged.
        with caplog.at_level(logging.WARNING, logger=mr.__name__):
            mr.to_provider_id("nonexistent-model", "acp")
        with caplog.at_level(logging.DEBUG, logger=mr.__name__):
            mr.to_provider_id("nonexistent-model", "acp")
            mr.to_provider_id("nonexistent-model", "acp")
        assert [
            r.getMessage()
            for r in caplog.records
            if r.name == mr.__name__ and "not in registry" in r.getMessage()
        ] == ["Model 'nonexistent-model' not in registry for provider acp; passing through"]

    def test_corrupt_registry_default_translates_to_valid_provider_id(self, monkeypatch):
        # If model_registry.json is corrupt/missing, _REGISTRY is empty and the
        # indices resolve nothing — but the default()->to_provider_id chain must
        # STILL yield a valid Bedrock id, not the bare canonical key (which the
        # adapter/Bedrock would reject with -32603/400). This is the end-to-end
        # "a corrupt registry can't brick the provider" guarantee.
        monkeypatch.setattr(mr, "_REGISTRY", {}, raising=True)
        monkeypatch.setattr(mr, "_CANONICAL_INDEX", {}, raising=True)
        monkeypatch.setattr(mr, "_DEFAULTS", {}, raising=True)
        canonical = mr.default("claude_code")
        assert canonical == mr._FALLBACK_CANONICAL  # the bare key
        # The fallback key must translate to the paired VALID provider id.
        assert mr.to_provider_id(canonical, "claude_code") == mr._FALLBACK_PROVIDER_ID
        assert mr.to_provider_id(canonical, "claude_code") == (
            "global.anthropic.claude-opus-4-8[1m]"
        )

    def test_from_provider_id_empty_returns_empty_not_auto(self):
        # Empty means "no model", NOT the 'auto' canonical key.
        assert mr.from_provider_id("", "claude_code") == ""

    def test_window_unlisted_1m_id_heuristic(self):
        # Parity with the frontend: an unlisted [1m]/-1m id still gets 1M.
        assert mr.window("global.anthropic.claude-opus-9-9[1m]") == 1_000_000
        assert mr.window("claude-future-1m") == 1_000_000
        # A genuinely-unknown id now resolves to the 1M REFERENCE (never a silent
        # 200k): model_window returns None, the window() shim substitutes the
        # reference. This is the deliberate "never shrink an unknown model" rule.
        assert mr.window("something-else") == mr.REFERENCE_WINDOW_TOKENS
        assert mr.window("something-else") == 1_000_000

    def test_model_window_returns_none_for_unknown(self):
        # The central resolver returns None (not a guessed 200k) for a genuinely
        # unknown model, so the caller decides the fail-safe.
        assert mr.model_window("something-else") is None
        assert mr.model_window("gpt-does-not-exist") is None
        # …but a [1m] token is a real 1M signal (forward-compat).
        assert mr.model_window("claude-future-1m") == 1_000_000
        assert mr.window_source("claude-future-1m") == "heuristic"
        assert mr.window_source("something-else") == "unknown"

    def test_model_window_live_tokens_win(self):
        # A live usage_update.size wins over every static source.
        assert mr.model_window("opus-4.8-1m", live_tokens=123456) == 123456
        # bool is excluded (True must not read as 1 token).
        assert mr.model_window("opus-4.8-1m", live_tokens=True) == 1_000_000

    def test_supplementary_windows_cover_headless_non_anthropic_models(self):
        # Regression: non-Anthropic models kiro-cli serves (DeepSeek/Qwen/GLM/…)
        # are neither in the canonical registry nor [1m]-tagged, so without a
        # static floor a headless start (Slack/cron) that never seeds the
        # kiro-list cache resolves them to None ⇒ the 1M reference and
        # over-assembles context. The supplementary map is the floor.
        # Windows match kiro-cli --list-models context_window_tokens (2026-07).
        assert mr.model_window("deepseek-3.2") == 164_000
        assert mr.model_window("minimax-m2.5") == 196_000
        assert mr.model_window("minimax-m2.1") == 196_000
        assert mr.model_window("minimax-m3") == 1_000_000
        assert mr.model_window("minimax-m2.7") == 204_800
        assert mr.model_window("glm-5") == 200_000
        assert mr.model_window("gpt-5.6-sol") == 272_000
        assert mr.model_window("gpt-5.6-terra") == 272_000
        assert mr.model_window("gpt-5.6-luna") == 272_000
        assert mr.model_window("qwen3-coder-next") == 256_000
        assert mr.model_window("qwen3-coder-480b") == 256_000
        assert mr.model_window("glm-4.7-flash") == 128_000
        for m in (
            "deepseek-3.2",
            "minimax-m2.5",
            "minimax-m3",
            "minimax-m2.7",
            "glm-5",
            "gpt-5.6-terra",
            "qwen3-coder-next",
            "glm-4.7-flash",
        ):
            assert mr.has_known_window(m) is True
            assert mr.window_source(m) == "supplementary"

    def test_supplementary_bedrock_windows(self):
        # Bedrock/legacy ids (formerly model_tokens.json) resolve via the folded
        # supplementary map — the registry does not list them.
        assert mr.model_window("anthropic.claude-sonnet-4-20250514-v1:0") == 200_000
        assert mr.model_window("amazon.nova-pro-v1:0") == 300_000
        assert mr.model_window("claude-3-5-sonnet-20241022") == 200_000
        assert mr.window_source("amazon.nova-pro-v1:0") == "supplementary"
        # Longest-substring: a Bedrock profile id embedding the dotted name hits.
        assert mr.model_window("some-prefix/anthropic.claude-sonnet-4-20250514") == 200_000
        assert mr.has_known_window("amazon.nova-pro-v1:0") is True

    def test_window_shim_never_silent_200k(self):
        # The window() shim resolves unknown -> 1M reference (never a silent 200k
        # that would shrink an unknown model's budget). A model that really is
        # 200k (registry/supplementary) still reports 200k.
        assert mr.window("opus-4.8") == 200_000  # real registry 200k
        assert mr.window("amazon.nova-lite-v1:0") == 300_000  # real supplementary
        assert mr.window("nonexistent-zzz") == mr.REFERENCE_WINDOW_TOKENS

    def test_refresh_kiro_windows_overrides_and_extends_registry(self, tmp_path, monkeypatch):
        # The kiro-list cache wins over the static registry (corrects stale
        # values) AND covers models the registry lacks (GPT). Uses 'auto' for the
        # override case: the registry lists auto=200k but kiro serves it at 1M.
        # Manipulate the in-memory cache directly (restored in teardown) to avoid
        # a module reload that would leak state into other tests.
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        saved = dict(mr._KIRO_WINDOWS)
        try:
            mr._KIRO_WINDOWS.clear()
            assert mr.model_window("auto") == 200_000  # stale registry literal
            assert (
                mr.model_window("unlisted-model-zzz") is None
            )  # neither registry nor supplementary
            # refresh does the in-memory update synchronously and returns True
            # when the cache changed (signalling the async caller to persist).
            changed = mr.refresh_kiro_windows(
                [
                    {"model_id": "auto", "context_window_tokens": 1000000},
                    {"model_id": "unlisted-model-zzz", "context_window_tokens": 272000},
                    {"model_id": "bad", "context_window_tokens": 0},  # skipped
                    {"model_id": "alsobad"},  # missing field, skipped
                ]
            )
            assert changed is True
            assert mr.model_window("auto") == 1000000  # cache corrects stale registry 200k
            assert mr.window_source("auto") == "kiro-list"
            assert mr.model_window("unlisted-model-zzz") == 272000
            assert mr.model_window("bad") is None  # 0 not cached
            # A no-op refresh (same snapshot) returns False — no persist needed.
            assert (
                mr.refresh_kiro_windows(
                    [
                        {"model_id": "auto", "context_window_tokens": 1000000},
                        {"model_id": "unlisted-model-zzz", "context_window_tokens": 272000},
                    ]
                )
                is False
            )
            # The catalog is ground truth: a model absent from it is evicted.
            assert (
                mr.refresh_kiro_windows([{"model_id": "auto", "context_window_tokens": 1000000}])
                is True
            )
            assert mr.model_window("unlisted-model-zzz") is None
            # A snapshot with no usable window never wipes a good cache.
            assert (
                mr.refresh_kiro_windows([{"model_id": "bad", "context_window_tokens": 0}]) is False
            )
            assert mr.model_window("auto") == 1000000
            # persist is a separate step (offloaded to an executor by the caller).
            mr.persist_kiro_windows()
            assert (tmp_path / "model_windows.json").is_file()  # persisted
        finally:
            mr._KIRO_WINDOWS.clear()
            mr._KIRO_WINDOWS.update(saved)

    def test_supports_effort_from_registry(self):
        assert mr.supports_effort("opus-4.8-1m") is True
        # auto entry has no supports_effort -> None (caller falls back).
        assert mr.supports_effort("auto") is None
        # unknown -> None
        assert mr.supports_effort("nonexistent") is None

    def test_ergo_is_text_only_and_has_a_1m_window(self):
        # The model card lists text input only, and the kiro catalog gives a 1M
        # window. KAS's model select carries no window, so this row is what the
        # KAS picker and context meter read.
        assert mr.supports_image("amazon-ergo") is False
        assert mr.supports_image("claude-opus-4.7") is None
        assert mr.supports_image("nonexistent") is None
        # False, not undeclared: only the acp index lists the row that says so.
        assert mr.supports_effort("amazon-ergo") is False
        assert mr.model_window("amazon-ergo") == 1_000_000
        assert mr.window_source("amazon-ergo") == "registry"
        assert mr.has_known_window("amazon-ergo") is True
        assert mr.to_acp_id("amazon-ergo") == "amazon-ergo"

    def test_released_at_resolves_ids_and_is_none_when_undated(self):
        assert mr.released_at("opus-4.8-1m") == "2026-05-28"
        # acp-first fold: kiro's distinct Opus 4.6 keeps its own date.
        assert mr.released_at("claude-opus-4.6") == "2026-02-05"
        assert mr.released_at("auto") is None
        assert mr.released_at("nonexistent") is None

    def test_claude_code_bare_family_aliases_pass_through(self, monkeypatch):
        # A bare family alias the claude backend advertised is sent UNCHANGED so
        # Claude Code resolves it to its own current model, rather than being
        # folded onto the registry's fixed versioned id (which goes stale on each
        # release).
        monkeypatch.setattr(
            mr,
            "_ADVERTISED_MODELS",
            {"claude_code": ["default", "opus", "fable", "sonnet", "haiku", "claude-opus-4-8"]},
        )
        for alias in ("sonnet", "opus", "haiku", "fable"):
            assert mr.to_provider_id(alias, "claude_code") == alias, alias
        # The pass-through is claude_code ONLY: the kiro-family path uses
        # to_acp_id, and to_provider_id on the acp namespace still resolves the
        # registry alias to kiro's own id (where it has one).
        assert mr.to_provider_id("opus", "acp") == "claude-opus-4.8"
        assert mr.to_provider_id("sonnet", "acp") == "claude-sonnet-4.6"
        # An explicit versioned id is untouched by the pass-through.
        assert (
            mr.to_provider_id("claude-opus-4.8", "claude_code")
            == "global.anthropic.claude-opus-4-8[1m]"
        )

    def test_the_wire_fold_leaves_a_bare_alias_bare_on_a_cold_cache(self, monkeypatch):
        # Cold cache: nothing was advertised, so a bare opus/sonnet stays the
        # alias; the session's own list resolves it once known.
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        assert mr.resolve_wire_model_id("opus", "claude_code") == "opus"
        assert mr.resolve_wire_model_id("sonnet", "claude_code") == "sonnet"

    def test_the_wire_fold_picks_the_newest_advertised_versioned_id(self, monkeypatch):
        # Versioned-only backends (Bedrock) advertise no bare alias: take the newest.
        monkeypatch.setattr(
            mr,
            "_ADVERTISED_MODELS",
            {"claude_code": ["global.anthropic.claude-opus-4-8[1m]"]},
        )
        assert (
            mr.resolve_wire_model_id("opus", "claude_code")
            == "global.anthropic.claude-opus-4-8[1m]"
        )

    def test_claude_code_bare_opus_sonnet_wait_for_the_wire_fold(self, monkeypatch):
        # A bare opus/sonnet pin stays the alias on claude_code, warm cache or
        # cold: the shared cache does not pick for it, the session's own list
        # does at the startup fold. haiku keeps today's registry-fold answer.
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        assert mr.to_provider_id("opus", "claude_code") == "opus"
        assert mr.to_provider_id("sonnet", "claude_code") == "sonnet"
        monkeypatch.setattr(
            mr,
            "_ADVERTISED_MODELS",
            {"claude_code": ["global.anthropic.claude-opus-5-5[1m]"]},
        )
        assert mr.to_provider_id("opus", "claude_code") == "opus"
        assert mr.to_provider_id("sonnet", "claude_code") == "sonnet"
        assert mr.to_provider_id("haiku", "claude_code") == "global.anthropic.claude-haiku-5-5[1m]"

    def test_kiro_dotted_aliases_resolve(self):
        # AIM-managed agents ship kiro dotted ids; they must map deterministically
        # (NOT fall back to the flagship), preserving e.g. agent-lite on sonnet.
        assert (
            mr.to_provider_id("claude-sonnet-4.6", "claude_code")
            == "global.anthropic.claude-sonnet-4-6[1m]"
        )
        assert (
            mr.to_provider_id("claude-opus-4.7", "claude_code")
            == "global.anthropic.claude-opus-4-7[1m]"
        )
        # Opus 4.6 has no Bedrock profile; alias collapses to the current flagship.
        assert (
            mr.to_provider_id("claude-opus-4.6", "claude_code")
            == "global.anthropic.claude-opus-4-8[1m]"
        )
        # bare 'opus'/'sonnet' aliases wait for the wire fold
        assert mr.to_provider_id("opus", "claude_code") == "opus"
        assert mr.to_provider_id("sonnet", "claude_code") == "sonnet"

    def test_legacy_dotted_ids_do_not_regress_to_flagship(self):
        # Models the OLD _CC_MODEL_ALIASES mapped to cheaper classes must NOT
        # silently resolve to the flagship Opus 4.8 1M (a cost regression).
        flagship = "global.anthropic.claude-opus-4-8[1m]"
        sonnet = "global.anthropic.claude-sonnet-4-6[1m]"
        # Sonnet/Haiku-class ids route to Sonnet (cheapest available), not Opus.
        for sid in (
            "claude-sonnet-4.5",
            "claude-sonnet-4.5-1m",
            "claude-sonnet-4",
            "claude-haiku-4.5",
        ):
            assert mr.to_provider_id(sid, "claude_code") == sonnet, sid
        # Opus 4.5 routes to the 200K Opus, not the 1M flagship.
        assert (
            mr.to_provider_id("claude-opus-4.5", "claude_code")
            == "global.anthropic.claude-opus-4-8"
        )
        # The -1m form of 4.6 maps to the flagship, not a 4.7 downgrade.
        assert mr.to_provider_id("claude-opus-4.6-1m", "claude_code") == flagship

    def test_fable_5_canonical_round_trip(self):
        # Fable 5 entry: canonical -> provider id -> canonical.
        assert (
            mr.to_provider_id("fable-5-1m", "claude_code") == "global.anthropic.claude-fable-5[1m]"
        )
        assert (
            mr.from_provider_id("global.anthropic.claude-fable-5[1m]", "claude_code")
            == "fable-5-1m"
        )

    def test_fable_5_aliases_resolve(self):
        expected = "global.anthropic.claude-fable-5[1m]"
        assert mr.to_provider_id("fable", "claude_code") == expected
        assert mr.to_provider_id("fable-5", "claude_code") == expected
        assert mr.to_provider_id("claude-fable-5", "claude_code") == expected

    def test_fable_5_window(self):
        assert mr.window("fable-5-1m") == 1_000_000

    def test_fable_5_supports_effort(self):
        assert mr.supports_effort("fable-5-1m") is True

    def test_fable_5_in_available_models(self):
        ids = mr.available_models("claude_code")
        assert "global.anthropic.claude-fable-5[1m]" in ids

    def test_bare_advertised_ids_fold_to_canonical_key(self):
        # claude-agent-acp advertises BARE ids (no "global.anthropic." prefix).
        # They must fold onto the canonical key via from_provider_id so the
        # dashboard dropdown does not show a duplicate row per model.
        assert mr.from_provider_id("claude-opus-4-8[1m]", "claude_code") == "opus-4.8-1m"
        assert mr.from_provider_id("claude-opus-4-8", "claude_code") == "opus-4.8"
        assert mr.from_provider_id("claude-opus-4-7[1m]", "claude_code") == "opus-4.7-1m"
        assert mr.from_provider_id("claude-sonnet-4-6[1m]", "claude_code") == "sonnet-4.6-1m"

    @pytest.mark.parametrize(
        (),
        [
            *named_cases("test_fable_5_not_default"),
            *named_cases("test_default_canonical"),
        ],
    )
    def test_the_claude_code_default_is_canonical(self):
        # Fable 5 is opt-in; Opus 4.8 stays default.
        assert mr.default("claude_code") == "opus-4.8-1m"

    def test_available_models_is_default_first(self):
        # The allowlist is default-first regardless of JSON key order: on the
        # 'auto' path settings.local.json omits the model key and the
        # claude-agent-acp adapter picks availableModels[0]. Adding Fable as the
        # first JSON entry must NOT make Auto sessions resolve to Fable.
        assert mr.available_models("claude_code")[0] == "global.anthropic.claude-opus-4-8[1m]"

    def test_auto_passes_through_empty(self):
        assert mr.to_provider_id("auto", "claude_code") == ""

    def test_window_by_canonical(self):
        assert mr.window("opus-4.8-1m") == 1_000_000
        assert mr.window("opus-4.8") == 200_000

    def test_window_by_provider_id(self):
        assert mr.window("global.anthropic.claude-opus-4-8[1m]") == 1_000_000

    def test_available_models_returns_provider_ids(self):
        ids = mr.available_models("claude_code")
        assert "global.anthropic.claude-opus-4-8[1m]" in ids
        assert "global.anthropic.claude-sonnet-4-6[1m]" in ids
        # 'auto' maps to "" and is excluded from the allowlist.
        assert "" not in ids

    def test_from_provider_id_reverse_lookup(self):
        assert (
            mr.from_provider_id("global.anthropic.claude-opus-4-8[1m]", "claude_code")
            == "opus-4.8-1m"
        )

    def test_display_list_shape(self):
        rows = mr.display_list("claude_code")
        assert {"model_name", "display_name", "description"} <= set(rows[0])
        # default first
        assert rows[0]["model_name"] == "opus-4.8-1m"

    def test_no_two_picker_rows_share_a_description(self):
        # The Claude Code picker prints each row's description under its name,
        # so a line copied from another row gives the reader nothing to choose
        # by. An empty description is not a copied line, so it is left out.
        rows = mr.display_list("claude_code")
        assert rows
        keys_by_text: dict[str, list[str]] = {}
        for row in rows:
            if row["description"]:
                keys_by_text.setdefault(row["description"], []).append(row["model_name"])
        shared = {text: keys for text, keys in keys_by_text.items() if len(keys) > 1}
        assert not shared, shared


class TestAcpProviderIds:
    """kiro-cli (the 'acp' provider) advertises BARE dotted ids (no
    'global.anthropic.' prefix, no '[1m]'), e.g. 'claude-opus-4.8', as seen in
    'kiro-cli chat --list-models'. Its session/set_model ONLY accepts those ids.
    After /api/models canonicalizes the picker to registry keys (e.g.
    'opus-4.8-1m'), the ACP factory MUST translate the canonical key back to the
    'acp' id via to_acp_id — otherwise kiro rejects it with 'The model
    'opus-4.8-1m' is not available'. These lock in that translation (model-id
    regression)."""

    def test_canonical_key_translates_to_kiro_id(self):
        # The exact regression: the picker sends 'opus-4.8-1m'; kiro needs the
        # bare dotted id.
        assert mr.to_acp_id("opus-4.8-1m") == "claude-opus-4.8"

    def test_all_canonical_keys_translate(self):
        expected = {
            "opus-4.8-1m": "claude-opus-4.8",
            "opus-4.8": "claude-opus-4.5",
            "opus-4.7-1m": "claude-opus-4.7",
            "sonnet-4.6-1m": "claude-sonnet-4.6",
            "fable-5-1m": "claude-fable-5",
        }
        for canonical, kiro_id in expected.items():
            assert mr.to_acp_id(canonical) == kiro_id, canonical

    def test_auto_translates_to_empty(self):
        assert mr.to_acp_id("auto") == ""
        assert mr.to_acp_id("") == ""

    def test_kiro_id_passes_through_unchanged(self):
        # An already-resolved kiro id is idempotent under translation.
        assert mr.to_acp_id("claude-opus-4.8") == "claude-opus-4.8"

    def test_unknown_model_passes_through_unchanged(self):
        # Non-Anthropic kiro models (GPT, DeepSeek, …) are not in the registry;
        # their ids must pass through so kiro can still select them.
        assert mr.to_acp_id("gpt-5.6-sol") == "gpt-5.6-sol"
        assert mr.to_acp_id("deepseek-3.2") == "deepseek-3.2"

    def test_distinct_kiro_aliases_are_NOT_downgraded(self):
        # REGRESSION GUARD: claude-haiku-4.5 / claude-sonnet-4.5 / claude-sonnet-4
        # are registry ALIASES of sonnet-4.6-1m (added only to fold
        # claude-agent-acp's advertised ids for dropdown dedup), and
        # claude-opus-4.6 is an alias of opus-4.8-1m. But kiro-cli serves each as
        # a DISTINCT real model. to_acp_id (unlike to_provider_id) must pass these
        # through unchanged — otherwise the Haiku-pinned kirocrew-knowledge agent
        # (and mcp_core subagents) silently run on Sonnet.
        assert mr.to_acp_id("claude-haiku-4.5") == "claude-haiku-4.5"
        assert mr.to_acp_id("claude-sonnet-4.5") == "claude-sonnet-4.5"
        assert mr.to_acp_id("claude-sonnet-4") == "claude-sonnet-4"
        assert mr.to_acp_id("claude-opus-4.6") == "claude-opus-4.6"
        # Contrast: to_provider_id DOES downgrade them on the claude_code path
        # (the claude backend has no Haiku), which is why the acp path needs its
        # own alias-blind translator.
        assert mr.to_provider_id("claude-haiku-4.5", "claude_code") == (
            "global.anthropic.claude-sonnet-4-6[1m]"
        )

    def test_kiro_id_folds_to_canonical_key(self):
        # Reverse: the bare kiro id resolves back to the canonical key (used by
        # /api/models to dedup the dropdown).
        assert mr.from_provider_id("claude-opus-4.8", "acp") == "opus-4.8-1m"
        assert mr.from_provider_id("claude-sonnet-4.6", "acp") == "sonnet-4.6-1m"

    def test_distinct_kiro_models_have_own_canonical_on_acp(self):
        # REGRESSION (adversarial review): haiku-4.5 / sonnet-4.5 / sonnet-4 /
        # opus-4.6 are DISTINCT kiro models but claude_code ALIASES of a 1M
        # canonical. On the acp path each must resolve to its OWN canonical (so
        # /api/models keeps them as separate pickable rows and _normalize_model
        # stores them distinctly) with its REAL window — while the claude_code
        # index still folds them for claude-agent-acp dropdown dedup/downgrade.
        cases = {
            # kiro id            acp canonical    window   cc fold (downgrade)
            "claude-haiku-4.5": ("haiku-4.5", 200_000, "sonnet-4.6-1m"),
            "claude-sonnet-4.5": ("sonnet-4.5", 200_000, "sonnet-4.6-1m"),
            "claude-sonnet-4": ("sonnet-4", 200_000, "sonnet-4.6-1m"),
            "claude-opus-4.6": ("opus-4.6-1m", 1_000_000, "opus-4.8-1m"),
        }
        for kiro_id, (acp_canon, win, cc_canon) in cases.items():
            assert mr.from_provider_id(kiro_id, "acp") == acp_canon, kiro_id
            assert mr.from_provider_id(kiro_id, "claude_code") == cc_canon, kiro_id
            # Window is the model's REAL served window (not the 1M fold) — the
            # acp-index-first resolution in _registry_window.
            assert mr.model_window(kiro_id) == win, kiro_id
            assert mr.model_window(acp_canon) == win, acp_canon
            # Round-trip: the acp canonical translates back to the kiro id, so a
            # picked model actually RUNS on kiro (not the folded flagship).
            assert mr.to_acp_id(acp_canon) == kiro_id, acp_canon

    def test_distinct_models_are_selectable_rows(self):
        # All four distinct models appear as their own acp dropdown rows (not
        # collapsed) with their own display label.
        names = {r["model_name"] for r in mr.display_list("acp")}
        assert {"haiku-4.5", "sonnet-4.5", "sonnet-4", "opus-4.6-1m", "sonnet-4.6-1m"} <= names

    def test_available_models_returns_kiro_ids(self):
        ids = mr.available_models("acp")
        assert "claude-opus-4.8" in ids
        assert "claude-sonnet-4.6" in ids
        assert "" not in ids

    def test_default_first(self):
        # Default-first ordering matches the claude_code column.
        assert mr.available_models("acp")[0] == "claude-opus-4.8"


class TestCorruptRegistryFallback:
    """The hardcoded _FALLBACK_PROVIDER_IDS table must not drift from the JSON."""

    def test_fallback_table_matches_registry(self):
        # Every claude_code canonical key + alias in the loaded registry must map
        # to the SAME provider id in the hardcoded fallback table, so the
        # corrupt-registry path (empty index) rescues any persisted cc_model to a
        # valid provider id instead of leaking a bare canonical key to Bedrock.
        index = mr._CANONICAL_INDEX["claude_code"]
        for canonical, entry in mr._REGISTRY.items():
            if entry.get("providers", {}).get("claude_code") is None:
                continue
            keys = [canonical, *entry.get("aliases", []), *entry.get("claude_code_aliases", [])]
            for k in keys:
                # Map each key through the live index, the path the fallback mirrors.
                pid = mr._REGISTRY[index[k]]["providers"]["claude_code"]
                assert k in mr._FALLBACK_PROVIDER_IDS, (
                    f"{k!r} missing from _FALLBACK_PROVIDER_IDS (corrupt-registry "
                    f"rescue would leak the bare key to Bedrock)"
                )
                assert mr._FALLBACK_PROVIDER_IDS[k] == pid, (
                    f"_FALLBACK_PROVIDER_IDS[{k!r}] drifted from the registry "
                    f"({mr._FALLBACK_PROVIDER_IDS[k]!r} != {pid!r})"
                )

    def test_fallback_rescues_non_default_key_when_index_empty(self, monkeypatch):
        # Simulate a corrupt/missing registry: empty index. to_provider_id must
        # still rescue a NON-default canonical key (not just the flagship).
        monkeypatch.setattr(mr, "_CANONICAL_INDEX", {})
        assert (
            mr.to_provider_id("sonnet-4.6-1m", "claude_code")
            == "global.anthropic.claude-sonnet-4-6[1m]"
        )
        assert (
            mr.to_provider_id("opus-4.8-1m", "claude_code")
            == "global.anthropic.claude-opus-4-8[1m]"
        )


class TestAdvertisedModelCache:
    """The provider-advertised model cache: seed source + wire-id folding.

    Uses monkeypatch to isolate the module-global ``_ADVERTISED_MODELS`` per
    test (it is process-wide runtime state, like ``_KIRO_WINDOWS``).
    """

    def test_seed_is_empty_on_cold_cache_rather_than_registry_derived(self, monkeypatch):
        # The seed is provider-advertised ONLY. Falling back to the static registry
        # here is what pinned a served-but-unregistered model to the base window:
        # the adapter merges availableModels union+dedup, so a registry list that
        # has not caught up REPLACES the adapter's correct provider list with one
        # carrying no [1m] id for that model. Seeding nothing leaves the adapter on
        # its own list, so no registry edit is needed per new model per provider.
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        assert mr.seed_available_models("claude_code") == []
        # The registry itself still answers the picker/window questions — only the
        # seed path stopped reading it.
        assert mr.available_models("claude_code")

    def test_seed_drops_base_window_sibling_of_a_1m_id(self, monkeypatch):
        # The 4.8 fix: when a backend advertises both the [1m] and the 200K
        # spelling of Opus 4.8, the seed must carry only the 1M one so the adapter
        # cannot collapse a 4.8 pick to the base window.
        monkeypatch.setattr(
            mr,
            "_ADVERTISED_MODELS",
            {
                "claude_code": [
                    "global.anthropic.claude-opus-4-8[1m]",
                    "global.anthropic.claude-opus-4-8",
                ]
            },
        )
        seed = mr.seed_available_models("claude_code")
        assert "global.anthropic.claude-opus-4-8[1m]" in seed
        assert "global.anthropic.claude-opus-4-8" not in seed

    def test_seed_dedups_advertised_siblings_too(self, monkeypatch):
        # A backend that advertises BOTH spellings is deduped the same way.
        monkeypatch.setattr(
            mr,
            "_ADVERTISED_MODELS",
            {
                "claude_code": [
                    "global.anthropic.claude-opus-4-8[1m]",
                    "global.anthropic.claude-opus-4-8",
                    "global.anthropic.claude-sonnet-5",
                ]
            },
        )
        assert mr.seed_available_models("claude_code") == [
            "global.anthropic.claude-opus-4-8[1m]",
            "global.anthropic.claude-sonnet-5",
        ]

    def test_dedup_keeps_order_and_drops_exact_dupes(self):
        # No 1M sibling to collapse against → only exact duplicates removed,
        # order preserved.
        assert mr._dedup_window_siblings(["a", "b", "a", "c"]) == ["a", "b", "c"]

    def test_dedup_keeps_distinct_base_models(self):
        # Two different 1M models are both kept — dedup is per normalized base.
        ids = ["global.anthropic.claude-opus-5[1m]", "global.anthropic.claude-opus-4-8[1m]"]
        assert mr._dedup_window_siblings(ids) == ids

    def test_seed_prefers_advertised_when_warm(self, monkeypatch):
        served = [
            "global.anthropic.claude-opus-5[1m]",
            "global.anthropic.claude-opus-4-8[1m]",
        ]
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": served})
        assert mr.seed_available_models("claude_code") == served

    def test_refresh_reports_change_and_dedupes(self, monkeypatch):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        assert mr.refresh_advertised_models("claude_code", ["a", "b", "a"]) is True
        assert mr.advertised_models("claude_code") == ["a", "b"]
        # Same set again → no change.
        assert mr.refresh_advertised_models("claude_code", ["a", "b"]) is False

    def test_refresh_empty_never_wipes_a_good_cache(self, monkeypatch):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": ["a"]})
        assert mr.refresh_advertised_models("claude_code", []) is False
        assert mr.advertised_models("claude_code") == ["a"]

    def test_full_read_between_shrinks_cancels_the_held_shrink(self, monkeypatch):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": ["opus", "haiku"]})
        mr.refresh_advertised_models("claude_code", ["haiku"], confirm_shrink=True)
        mr.refresh_advertised_models("claude_code", ["opus", "haiku"], confirm_shrink=True)
        assert mr.refresh_advertised_models("claude_code", ["haiku"], confirm_shrink=True) is False
        assert mr.advertised_models("claude_code") == ["opus", "haiku"]

    def test_held_shrink_keeps_cached_labels_and_takes_the_reads_new_ids(self, monkeypatch):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": ["opus", "haiku"]})
        monkeypatch.setattr(mr, "_ADVERTISED_META", {"claude_code": {"opus": {"name": "Opus"}}})
        rows = [{"modelId": "haiku", "name": "Haiku"}, {"modelId": "fable", "name": "Fable"}]
        changed = mr.refresh_advertised_models(
            "claude_code", ["haiku", "fable"], rows=rows, confirm_shrink=True
        )
        assert changed is True
        assert mr.advertised_models("claude_code") == ["opus", "haiku", "fable"]
        names = {
            r["model_name"]: r["display_name"] for r in mr.advertised_model_rows("claude_code")
        }
        assert names == {"opus": "Opus", "haiku": "Haiku", "fable": "Fable"}

    def test_unfiltered_catalog_refresh_still_replaces_on_shrink(self, monkeypatch):
        # The kiro --list-models catalog is unfiltered: a row it drops is gone.
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"acp": ["a", "b"]})
        assert mr.refresh_advertised_models("acp", ["a"]) is True
        assert mr.advertised_models("acp") == ["a"]

    def test_refresh_refuses_an_over_long_id_and_says_so_once(self, monkeypatch, caplog):
        # The id is REFUSED, not truncated: a truncated id names a different
        # model, or none. The rest of the list is retained, and the overflow is
        # said once so a shortened list is not read as "never advertised".
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        too_long = "x" * (mr.ADVERTISED_MODEL_ID_MAX_CHARS + 1)
        at_limit = "y" * mr.ADVERTISED_MODEL_ID_MAX_CHARS
        with caplog.at_level("WARNING", logger=mr.logger.name):
            assert mr.refresh_advertised_models("acp", ["a", too_long, at_limit]) is True
        assert mr.advertised_models("acp") == ["a", at_limit]
        assert sum("refused 1 model id(s)" in r.message for r in caplog.records) == 1

    def test_refresh_caps_the_count_at_the_shared_bound(self, monkeypatch, caplog):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        ids = [f"m{i}" for i in range(mr.ADVERTISED_MODELS_MAX_IDS + 3)]
        with caplog.at_level("WARNING", logger=mr.logger.name):
            assert mr.refresh_advertised_models("acp", ids) is True
        kept = mr.advertised_models("acp")
        assert len(kept) == mr.ADVERTISED_MODELS_MAX_IDS
        assert kept == ids[: mr.ADVERTISED_MODELS_MAX_IDS]
        assert any("refused 3 model id(s)" in r.message for r in caplog.records)
        # A duplicate past the cap is still the same id, not a new refusal.
        caplog.clear()
        with caplog.at_level("WARNING", logger=mr.logger.name):
            assert mr.refresh_advertised_models("acp", ids[:5] + ids[:5]) is True
        assert mr.advertised_models("acp") == ids[:5]
        assert not [r for r in caplog.records if r.name == mr.logger.name]

    def test_a_refused_id_is_not_readmitted_from_the_sidecar(self, monkeypatch, tmp_path, caplog):
        # The persisted copy is the same population: an oversized or over-long
        # entry written by another version must not bypass the refresh bound --
        # and the loader says what it refused, once, like the refresh does, so a
        # shortened list is not read as a backend that never named those ids.
        import json

        path = tmp_path / "pm.json"
        too_long = "x" * (mr.ADVERTISED_MODEL_ID_MAX_CHARS + 1)
        ids = [too_long] + [f"m{i}" for i in range(mr.ADVERTISED_MODELS_MAX_IDS + 2)]
        path.write_text(json.dumps({"acp": ids + ["m0"]}), encoding="utf-8")
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        monkeypatch.setattr(mr, "_advertised_models_cache_path", lambda: path)
        with caplog.at_level("WARNING", logger=mr.logger.name):
            mr._load_advertised_models()
        kept = mr.advertised_models("acp")
        assert too_long not in kept
        assert len(kept) == len(set(kept)) == mr.ADVERTISED_MODELS_MAX_IDS
        # 1 over-long + 2 past the cap; the duplicate "m0" is neither.
        assert (
            sum("sidecar for acp refused 3 model id(s)" in r.message for r in caplog.records) == 1
        )

    def test_a_refused_window_row_is_not_readmitted_from_the_sidecar(
        self, monkeypatch, tmp_path, caplog
    ):
        # The window sidecar is loaded at import, so the bounds must exist before
        # that load and be applied inside it: a pre-upgrade oversized file would
        # otherwise retain every row and persist them all again. The overflow is
        # said once, like every other store of these ids.
        import json

        path = tmp_path / "mw.json"
        too_long = "x" * (mr.ADVERTISED_MODEL_ID_MAX_CHARS + 1)
        data = {f"m{i}": 1000 for i in range(mr.ADVERTISED_MODELS_MAX_IDS + 2)}
        data[too_long] = 1000
        path.write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setattr(mr, "_KIRO_WINDOWS", {})
        monkeypatch.setattr(mr, "_kiro_windows_cache_path", lambda: path)
        with caplog.at_level("WARNING", logger=mr.logger.name):
            mr._load_kiro_windows()
        assert too_long not in mr._KIRO_WINDOWS
        assert len(mr._KIRO_WINDOWS) == mr.ADVERTISED_MODELS_MAX_IDS
        assert sum("window sidecar refused 3 model id(s)" in r.message for r in caplog.records) == 1

    def test_the_bounds_are_defined_before_the_import_time_loads(self):
        # Both sidecar loaders run at import and read the bounds; a constant
        # defined below the call would be a NameError at import, or a load that
        # silently ran unbounded.
        import inspect

        src = inspect.getsource(mr)
        bounds_at = src.index("ADVERTISED_MODELS_MAX_IDS = ")
        assert bounds_at < src.index("\n_load_kiro_windows()")
        assert bounds_at < src.index("\n_load_advertised_models()")

    def test_one_admission_feeds_both_caches(self, monkeypatch, caplog):
        # Two structures retaining one population (the catalog rows) take ONE
        # admission answer: an id the count or length bound refuses gets no row
        # in either cache, and the two hold exactly the same id set.
        monkeypatch.setattr(mr, "_KIRO_WINDOWS", {})
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        too_long = "x" * (mr.ADVERTISED_MODEL_ID_MAX_CHARS + 1)
        rows = [
            {"model_id": f"m{i}", "model_name": f"m{i}", "context_window_tokens": 1000}
            for i in range(mr.ADVERTISED_MODELS_MAX_IDS)
        ]
        rows.append({"model_id": "one-too-many", "context_window_tokens": 1000})
        rows.append({"model_id": too_long, "context_window_tokens": 1000})
        with caplog.at_level("WARNING", logger=mr.logger.name):
            assert mr.refresh_kiro_catalog(rows, "acp") == (True, True)
        assert set(mr._KIRO_WINDOWS) == set(mr.advertised_models("acp"))
        assert len(mr._KIRO_WINDOWS) == mr.ADVERTISED_MODELS_MAX_IDS
        assert "one-too-many" not in mr._KIRO_WINDOWS
        assert "one-too-many" not in mr.advertised_models("acp")
        assert too_long not in mr._KIRO_WINDOWS
        # Said once for the snapshot, not once per cache.
        assert sum("refused 2 model id(s)" in r.message for r in caplog.records) == 1
        assert sum("refused" in r.message for r in caplog.records) == 1

    def test_admission_keeps_an_id_without_a_window_and_evicts_the_stale(self, monkeypatch):
        # Vocabulary does not depend on the window field: a row with no valid
        # window is still a kiro id. And a full cache never refuses a NEW
        # catalog id -- the snapshot replaces the cache, so the two stores
        # cannot disagree about whether the newest model exists.
        monkeypatch.setattr(
            mr, "_KIRO_WINDOWS", {f"old{i}": 1 for i in range(mr.ADVERTISED_MODELS_MAX_IDS)}
        )
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        rows = [
            {"model_id": "new-model", "model_name": "new-model", "context_window_tokens": 272000},
            {"model_id": "no-window", "model_name": "no-window"},
        ]
        assert mr.refresh_kiro_catalog(rows, "acp") == (True, True)
        assert mr._KIRO_WINDOWS == {"new-model": 272000}
        assert mr.advertised_models("acp") == ["new-model", "no-window"]

    def test_admission_skips_malformed_rows_and_keeps_order(self):
        rows = [
            {"model_id": "a", "model_name": "a", "context_window_tokens": 10},
            {"model_id": "b-id", "model_name": "b", "context_window_tokens": 20},
            {"model_id": 3, "model_name": " "},
            None,
            {"model_name": "c"},
        ]
        ids, windows = mr.admit_catalog_rows(rows)
        assert ids == ["a", "b-id", "b", "c"]
        assert windows == {"a": 10, "b-id": 20, "b": 20}

    def test_a_registered_model_is_never_folded_onto_a_different_one(self):
        assert mr.registered_model_key("global.anthropic.claude-opus-4-8[1m]") == "opus-4.8-1m"
        assert mr.registered_model_key("claude-opus-4.8") == "opus-4.8-1m"
        assert mr.registered_model_key("claude-opus-4-8") == "opus-4.8"
        assert mr.registered_model_key("openai.gpt-9-nova[high]") is None
        assert mr.same_registered_model("claude-opus-4.8", "claude-opus-4-8") is False
        assert (
            mr.same_registered_model("global.anthropic.claude-opus-4-8[1m]", "claude-opus-4.8")
            is True
        )
        # Unknown is not different.
        assert mr.same_registered_model("openai.gpt-9-nova[high]", "claude-opus-4.8") is True
        # A hand-typed case variant is the same registered model, not an unknown
        # one -- otherwise the guard would wave the 200K pin onto the 1M id.
        assert mr.registered_model_key("CLAUDE-OPUS-4-8") == "opus-4.8"
        assert mr.registered_model_key("  Global.Anthropic.Claude-Opus-4-8[1M] ") == "opus-4.8-1m"
        assert mr.same_registered_model("CLAUDE-OPUS-4-8", "claude-opus-4.8") is False

    def test_persist_round_trips(self, monkeypatch, tmp_path):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        monkeypatch.setattr(mr, "_advertised_models_cache_path", lambda: tmp_path / "pm.json")
        mr.refresh_advertised_models("claude_code", ["global.anthropic.claude-opus-5[1m]"])
        mr.persist_advertised_models()
        # Reload into a fresh dict and confirm the sidecar was written.
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        mr._load_advertised_models()
        assert mr.advertised_models("claude_code") == ["global.anthropic.claude-opus-5[1m]"]

    def test_wire_id_folds_bare_onto_advertised_versioned(self, monkeypatch):
        # The core fix: a bare id the registry does not carry folds onto the
        # versioned [1m] id the backend advertised, so it stops collapsing to
        # the base window.
        monkeypatch.setattr(
            mr, "_ADVERTISED_MODELS", {"claude_code": ["global.anthropic.claude-opus-5[1m]"]}
        )
        assert (
            mr.resolve_wire_model_id("claude-opus-5", "claude_code")
            == "global.anthropic.claude-opus-5[1m]"
        )

    def test_wire_id_prefers_1m_when_both_spellings_advertised(self, monkeypatch):
        monkeypatch.setattr(
            mr,
            "_ADVERTISED_MODELS",
            {
                "claude_code": [
                    "global.anthropic.claude-opus-5",
                    "global.anthropic.claude-opus-5[1m]",
                ]
            },
        )
        assert (
            mr.resolve_wire_model_id("claude-opus-5", "claude_code")
            == "global.anthropic.claude-opus-5[1m]"
        )

    def test_wire_id_passthrough_when_cold_or_unmatched(self, monkeypatch):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
        # Cold cache → unchanged.
        assert mr.resolve_wire_model_id("claude-opus-5", "claude_code") == "claude-opus-5"
        # Warm but no normalized match → unchanged (never rewrites to a model
        # the provider does not serve).
        monkeypatch.setattr(
            mr, "_ADVERTISED_MODELS", {"claude_code": ["global.anthropic.claude-sonnet-4-6[1m]"]}
        )
        assert mr.resolve_wire_model_id("claude-opus-5", "claude_code") == "claude-opus-5"

    def test_wire_id_leaves_auto_and_empty_alone(self, monkeypatch):
        monkeypatch.setattr(
            mr, "_ADVERTISED_MODELS", {"claude_code": ["global.anthropic.claude-opus-5[1m]"]}
        )
        assert mr.resolve_wire_model_id("auto", "claude_code") == "auto"
        assert mr.resolve_wire_model_id("", "claude_code") == ""

    def test_wire_id_keeps_an_already_advertised_id(self, monkeypatch):
        served = "global.anthropic.claude-opus-4-8[1m]"
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": [served]})
        assert mr.resolve_wire_model_id(served, "claude_code") == served

    def test_wire_id_keeps_a_listed_versioned_id_over_a_cached_bare_alias(self, monkeypatch):
        # The shared cache holds only the bare alias; the session lists both. The
        # listed 4.8 id must not fold onto the cached `opus` and compare equal.
        served = "global.anthropic.claude-opus-4-8[1m]"
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": ["opus"]})
        listed = [served, "opus"]
        assert mr.resolve_wire_model_id(served, "claude_code", advertised=listed) == served

    def test_wire_id_keeps_the_session_s_unprefixed_spelling_of_a_prefixed_id(self, monkeypatch):
        # The session lists the bare-prefix spelling; the claim carries the prefixed one.
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": ["opus"]})
        listed = ["opus", "claude-opus-4-8[1m]"]
        assert (
            mr.resolve_wire_model_id(
                "global.anthropic.claude-opus-4-8[1m]", "claude_code", advertised=listed
            )
            == "claude-opus-4-8[1m]"
        )

    def test_wire_id_folds_stored_id_onto_bare_family_alias(self, monkeypatch):
        # An adapter can advertise the registry's bare family alias ("fable")
        # instead of the dotted provider id a session stored. The two share no
        # normalized key, so only the registry entry's own alias bridges them.
        monkeypatch.setattr(
            mr, "_ADVERTISED_MODELS", {"claude_code": ["default", "opus", "fable", "sonnet"]}
        )
        assert (
            mr.resolve_wire_model_id("global.anthropic.claude-fable-5[1m]", "claude_code")
            == "fable"
        )
        assert (
            mr.resolve_wire_model_id("global.anthropic.claude-opus-5-5[1m]", "claude_code")
            == "opus"
        )
        assert (
            mr.resolve_wire_model_id("global.anthropic.claude-opus-4-8[1m]", "claude_code")
            == "opus"
        )
        assert (
            mr.resolve_wire_model_id("global.anthropic.claude-sonnet-4-6[1m]", "claude_code")
            == "sonnet"
        )

    def test_acp_bare_family_aliases_keep_their_4_8_and_4_6_ids(self):
        # The claude-only 5.5 alias must not leak onto the acp (Kiro/KAS) path.
        assert mr.acp_id_correction("opus") == "claude-opus-4.8"
        assert mr.acp_id_correction("sonnet") == "claude-sonnet-4.6"
        assert mr.from_provider_id("opus", "acp") == "opus-4.8-1m"
        assert mr.from_provider_id("sonnet", "acp") == "sonnet-4.6-1m"

    def test_wire_id_never_folds_onto_a_substitution_alias(self, monkeypatch):
        # The Sonnet entry lists "claude-haiku-4.5" as an alias because the
        # claude backend serves no Haiku. An adapter that DOES advertise it is
        # serving a different model, so a stored Sonnet id must not fold onto it.
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": ["claude-haiku-4.5"]})
        stored = "global.anthropic.claude-sonnet-4-6[1m]"
        assert mr.resolve_wire_model_id(stored, "claude_code") == stored

    def test_wire_id_family_alias_keeps_the_context_window(self, monkeypatch):
        # "opus" is an alias of the 1M entry only; the 200K Opus must not fold onto it.
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": ["opus"]})
        stored = "global.anthropic.claude-opus-4-8"
        assert mr.resolve_wire_model_id(stored, "claude_code") == stored

    def test_to_provider_id_unknown_still_passes_through(self, monkeypatch):
        # Guard: the pure translation is unchanged — folding lives in
        # resolve_wire_model_id, not to_provider_id.
        monkeypatch.setattr(
            mr, "_ADVERTISED_MODELS", {"claude_code": ["global.anthropic.claude-opus-5[1m]"]}
        )
        assert mr.to_provider_id("claude-opus-5", "claude_code") == "claude-opus-5"

    def test_wire_id_folds_a_bare_alias_onto_the_newest_advertised_family_member(self, monkeypatch):
        # The cold-start wire read goes through resolve_wire_model_id, not to_provider_id.
        monkeypatch.setattr(
            mr,
            "_ADVERTISED_MODELS",
            {
                "claude_code": [
                    "global.anthropic.claude-opus-4-7[1m]",
                    "global.anthropic.claude-opus-4-8[1m]",
                    "global.anthropic.claude-sonnet-4-6[1m]",
                ]
            },
        )
        assert (
            mr.resolve_wire_model_id("opus", "claude_code")
            == "global.anthropic.claude-opus-4-8[1m]"
        )
        assert (
            mr.resolve_wire_model_id("sonnet", "claude_code")
            == "global.anthropic.claude-sonnet-4-6[1m]"
        )
        assert mr.resolve_wire_model_id("claude-opus-9-9", "claude_code") == "claude-opus-9-9"
        assert mr.resolve_wire_model_id("haiku", "claude_code") == "haiku"

    def test_wire_id_bare_alias_stays_raw_on_a_non_claude_provider(self, monkeypatch):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"acp": ["claude-opus-4.8"]})
        assert mr.resolve_wire_model_id("opus", "acp") == "opus"


class TestImportDoesNotCreateTheDataHome:
    """Importing the registry must not ``mkdir`` the data home.

    ``_load_kiro_windows`` runs at import to pick up the persisted window
    sidecar. Resolving that path through ``config_dir()`` would CREATE
    ``~/.kiro/crew`` (and refresh the recovery breadcrumb) as a side effect of a
    plain import -- observed as a real-host write from every test collector, and
    a surprise for any read-only tool that imports the package. The import must
    only ever peek at the path.
    """

    def test_a_fresh_interpreter_import_leaves_an_absent_home_absent(self, tmp_path):
        import subprocess
        import sys

        home = tmp_path / "home"
        home.mkdir()
        # The audit hook names the call site on failure, so a regression is
        # diagnosable from the assertion message alone.
        probe = (
            "import os, sys, traceback\n"
            "def hook(ev, args):\n"
            "    if ev == 'os.mkdir' and str(args[0]).startswith(sys.argv[1]):\n"
            "        sys.stderr.write('mkdir %s\\n' % args[0])\n"
            "        sys.stderr.write(''.join(traceback.format_stack(limit=12)[:-1]))\n"
            "sys.addaudithook(hook)\n"
            "import kiro_crew.model_registry\n"
            "from kiro_crew.config import paths\n"
            "sys.exit(1 if paths._default_home().exists() else 0)\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_HOME"}
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        proc = subprocess.run(
            # ``-B``: the child imports the source package; without it the import
            # leaves ``__pycache__`` in the checkout (no-test-side-effects).
            [sys.executable, "-B", "-c", probe, str(home)],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        assert not (home / ".kiro").exists()

    def test_the_sidecar_path_follows_the_data_home_without_creating_it(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.config import paths

        data = tmp_path / "data"
        monkeypatch.setenv("KIROCREW_HOME", str(data))
        assert mr._kiro_windows_cache_path() == data.resolve() / "model_windows.json"
        assert mr._advertised_models_cache_path() == data.resolve() / "provider_models.json"
        assert not data.exists(), "resolving a sidecar path must not create the home"
        assert mr._kiro_windows_cache_path().parent == paths.config_dir()


_CLAUDE_5X_ROWS = [
    # (key, its other spellings, claude_code id, acp id, what claude-agent-acp 0.94.0
    # advertises)
    (
        "opus-5.5-1m",
        ("claude-opus-5.5", "claude-opus-5-5", "claude-opus-5-5[1m]"),
        "global.anthropic.claude-opus-5-5[1m]",
        "claude-opus-5.5",
        "opus",
    ),
    (
        "sonnet-5.5-1m",
        ("claude-sonnet-5.5", "claude-sonnet-5-5", "claude-sonnet-5-5[1m]"),
        "global.anthropic.claude-sonnet-5-5[1m]",
        "claude-sonnet-5.5",
        "sonnet",
    ),
    (
        "fable-5.1-1m",
        ("claude-fable-5.1", "claude-fable-5-1", "claude-fable-5-1[1m]"),
        "global.anthropic.claude-fable-5-1[1m]",
        "claude-fable-5.1",
        "claude-fable-5-1[1m]",
    ),
]
_CLAUDE_5X_IDS = [row[0] for row in _CLAUDE_5X_ROWS]


class TestClaude55Rows:
    @pytest.mark.parametrize("key, aliases, pid, acp_id, wire", _CLAUDE_5X_ROWS, ids=_CLAUDE_5X_IDS)
    def test_every_spelling_resolves_to_its_own_1m_row(self, key, aliases, pid, acp_id, wire):
        for pin in (key, *aliases):
            assert mr.to_provider_id(pin, "claude_code") == pid, pin
            assert mr.registered_model_key(pin) == key, pin
            assert mr.supports_effort(pin) is True, pin
            assert mr.model_window(pin) == 1_000_000, pin

    @pytest.mark.parametrize("key, aliases, pid, acp_id, wire", _CLAUDE_5X_ROWS, ids=_CLAUDE_5X_IDS)
    def test_every_spelling_sends_what_claude_agent_acp_0_94_advertises(
        self, monkeypatch, key, aliases, pid, acp_id, wire
    ):
        advertised = ["default", "opus", "claude-fable-5-1[1m]", "sonnet", "haiku"]
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": advertised})
        for pin in (key, *aliases):
            stored = mr.to_provider_id(pin, "claude_code")
            assert mr.resolve_wire_model_id(stored, "claude_code") == wire, pin

    def test_advertised_fable_5_1_folds_onto_its_row(self):
        assert mr.from_provider_id("claude-fable-5-1[1m]", "claude_code") == "fable-5.1-1m"

    @pytest.mark.parametrize("key, aliases, pid, acp_id, wire", _CLAUDE_5X_ROWS, ids=_CLAUDE_5X_IDS)
    def test_to_acp_id_gives_the_kiro_dotted_id(self, key, aliases, pid, acp_id, wire):
        assert mr.to_acp_id(key) == acp_id

    @pytest.mark.parametrize("key, aliases, pid, acp_id, wire", _CLAUDE_5X_ROWS, ids=_CLAUDE_5X_IDS)
    def test_the_kiro_advertised_id_folds_onto_its_row(self, key, aliases, pid, acp_id, wire):
        assert mr.from_provider_id(acp_id, "acp") == key

    @pytest.mark.parametrize(
        "pin",
        [
            # kiro-cli advertises claude-fable-5.1, so a kiro pin of it must not be refused.
            *(
                pytest.param(pin, id=f"no_fable_5_1_spelling_lacks_an_acp_id-{pin}")
                for pin in (
                    "claude-fable-5.1",
                    "claude-fable-5-1",
                    "claude-fable-5-1[1m]",
                    "global.anthropic.claude-fable-5-1[1m]",
                )
            ),
            *(
                pytest.param(
                    pin, id=f"a_kiro_served_row_auto_or_an_unknown_id_does_not_lack_one-{pin}"
                )
                for pin in (
                    "claude-opus-4.8",
                    "claude-opus-5-5",
                    "auto",
                    "",
                    "not-a-registered-model",
                )
            ),
        ],
    )
    def test_a_pin_kiro_can_serve_does_not_lack_an_acp_id(self, pin):
        assert mr.lacks_acp_id(pin) is False

    @pytest.mark.parametrize("pin", [CLAUDE_ONLY_ALIAS, CLAUDE_ONLY_ID, CLAUDE_ONLY_KEY])
    def test_every_spelling_of_a_row_with_no_acp_id_lacks_one(self, monkeypatch, pin):
        add_claude_only_row(monkeypatch)
        assert mr.lacks_acp_id(pin) is True


_CLAUDE_56_ROWS = [
    # (key, its other spellings, claude_code id, kiro-cli id)
    (
        "opus-5.6-1m",
        ("claude-opus-5.6", "claude-opus-5-6", "claude-opus-5-6[1m]"),
        "global.anthropic.claude-opus-5-6[1m]",
        "claude-opus-5.6",
    ),
    (
        "sonnet-5.6-1m",
        ("claude-sonnet-5.6", "claude-sonnet-5-6", "claude-sonnet-5-6[1m]"),
        "global.anthropic.claude-sonnet-5-6[1m]",
        "claude-sonnet-5.6",
    ),
]
_CLAUDE_56_IDS = [row[0] for row in _CLAUDE_56_ROWS]


class TestClaude56Rows:
    @pytest.mark.parametrize("key, aliases, pid, acp_id", _CLAUDE_56_ROWS, ids=_CLAUDE_56_IDS)
    def test_every_spelling_resolves_to_its_own_1m_row(self, key, aliases, pid, acp_id):
        for pin in (key, *aliases, pid):
            assert mr.to_provider_id(pin, "claude_code") == pid, pin
            assert mr.registered_model_key(pin) == key, pin
            assert mr.supports_effort(pin) is True, pin
            assert mr.model_window(pin) == 1_000_000, pin

    @pytest.mark.parametrize("key, aliases, pid, acp_id", _CLAUDE_56_ROWS, ids=_CLAUDE_56_IDS)
    def test_the_prefixed_and_bare_claude_code_ids_fold_onto_the_row(
        self, key, aliases, pid, acp_id
    ):
        bare = pid.removeprefix("global.anthropic.")
        assert mr.from_provider_id(pid, "claude_code") == key
        assert mr.from_provider_id(bare, "claude_code") == key

    @pytest.mark.parametrize("key, aliases, pid, acp_id", _CLAUDE_56_ROWS, ids=_CLAUDE_56_IDS)
    def test_every_spelling_names_the_rows_kiro_id(self, key, aliases, pid, acp_id):
        assert mr.to_acp_id(key) == acp_id
        assert mr.from_provider_id(acp_id, "acp") == key
        for pin in (key, *aliases, pid):
            assert mr.lacks_acp_id(pin) is False, pin
            assert mr.acp_id_correction(pin) == (None if pin == acp_id else acp_id), pin

    @pytest.mark.parametrize("key, aliases, pid, acp_id", _CLAUDE_56_ROWS, ids=_CLAUDE_56_IDS)
    def test_the_row_takes_no_bare_family_alias(self, key, aliases, pid, acp_id):
        # Which older row owns a bare "opus" or "sonnet" is decided elsewhere; a
        # new row must not take it over.
        family = key.split("-", 1)[0]
        entry = mr._REGISTRY[key]
        assert family not in entry.get("aliases", [])
        assert family not in entry.get("claude_code_aliases", [])
        assert mr.registered_model_key(family) not in (None, key)
        for provider in ("claude_code", "acp"):
            assert mr.from_provider_id(family, provider) != key, provider


class TestBareFamilyAliases:
    @pytest.mark.parametrize("family", ["opus", "sonnet"])
    def test_bare_alias_resolves_to_the_newest_model_like_claude_code(self, family):
        assert mr.from_provider_id(family, "claude_code") == f"{family}-5.5-1m"

    @pytest.mark.parametrize("family", ["opus", "sonnet"])
    def test_acp_and_claude_code_indices_resolve_the_bare_alias_differently(self, family):
        # The claude-only alias lives in the claude_code index; acp keeps 4.8 / 4.6.
        acp_row = mr._CANONICAL_INDEX["acp"][family]
        cc_row = mr._CANONICAL_INDEX["claude_code"][family]
        assert acp_row == f"{family}-{'4.8' if family == 'opus' else '4.6'}-1m"
        assert cc_row == f"{family}-5.5-1m"

    @pytest.mark.parametrize("family", ["opus", "sonnet"])
    def test_acp_bare_alias_resolves_to_its_4_8_or_4_6_row(self, family):
        assert mr.canonical_key(family) == f"{family}-{'4.8' if family == 'opus' else '4.6'}-1m"

    @pytest.mark.parametrize(
        "advertised, family, expected",
        [
            (
                [
                    "global.anthropic.claude-opus-4-7[1m]",
                    "global.anthropic.claude-opus-4-8[1m]",
                    "global.anthropic.claude-sonnet-4-6[1m]",
                ],
                "opus",
                "global.anthropic.claude-opus-4-8[1m]",
            ),
            (
                ["claude-opus-4-1-20250805", "global.anthropic.claude-opus-4-8[1m]"],
                "opus",
                "global.anthropic.claude-opus-4-8[1m]",
            ),
            (
                ["global.anthropic.claude-opus-4-8", "global.anthropic.claude-opus-4-8[1m]"],
                "opus",
                "global.anthropic.claude-opus-4-8[1m]",
            ),
            (
                ["global.anthropic.claude-opus-4-8[1m]", "global.anthropic.claude-opus-5-5[1m]"],
                "opus",
                "global.anthropic.claude-opus-5-5[1m]",
            ),
            (
                ["global.anthropic.claude-sonnet-4-6[1m]"],
                "sonnet",
                "global.anthropic.claude-sonnet-4-6[1m]",
            ),
            # No id of the family advertised: the alias stays bare for the
            # session's own list, instead of taking the registry row.
            (["global.anthropic.claude-sonnet-5-5[1m]"], "opus", "opus"),
            (["global.anthropic.claude-fable-5-1[1m]"], "fable", "fable"),
            (
                ["claude-opus-4-1@20250805", "claude-opus-4-5@20251101"],
                "opus",
                "claude-opus-4-5@20251101",
            ),
            (["claude-sonnet-4@20250514"], "sonnet", "claude-sonnet-4@20250514"),
            (
                ["claude-opus-4-20250514", "global.anthropic.claude-opus-4-8[1m]"],
                "opus",
                "global.anthropic.claude-opus-4-8[1m]",
            ),
            (
                [
                    "anthropic.claude-opus-4-20250514-v1:0",
                    "us.anthropic.claude-opus-4-1-20250805-v1:0",
                ],
                "opus",
                "us.anthropic.claude-opus-4-1-20250805-v1:0",
            ),
        ],
        ids=[
            "opus-picks-4-8-over-4-7-and-sonnet",
            "dated-4-1-loses-to-4-8",
            "1m-spelling-wins-the-tie",
            "5-5-beats-4-8",
            "sonnet-only-versioned",
            "sonnet-only-list-leaves-the-alias-bare",
            "fable-versioned-list-leaves-the-alias-bare",
            "vertex-at-dated-4-5-beats-4-1",
            "vertex-at-dated-sonnet-4",
            "undated-4-loses-to-4-8",
            "bedrock-dated-4-1-beats-dated-4-0",
        ],
    )
    def test_bare_alias_takes_the_newest_advertised_id_of_its_family(
        self, monkeypatch, advertised, family, expected
    ):
        monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {"claude_code": advertised})
        assert mr.resolve_wire_model_id(family, "claude_code") == expected


_FAMILY_ROWS = json.loads(
    (Path(__file__).parent / "fixtures" / "claude_family_rows.json").read_text(encoding="utf-8")
)["rows"]


class TestTheClaudeFamilyOfABedrockArn:
    """A Bedrock ARN that names its model carries the family after the resource type;
    the rows are the shared table the served-family copy in the card reads too."""

    @pytest.mark.parametrize("row", _FAMILY_ROWS, ids=[row["id"] for row in _FAMILY_ROWS])
    def test_the_family_is_read_off_the_arn(self, row: dict):
        assert mr._served_family(row["id"]) == row["family"]


class TestAWindowSuffixedPinComparesThroughItsPick:
    """``is_model_downgrade`` is the non-claude-seam path's compare (only the claude
    path is window-aware in run_record): a window-suffixed family pin is still
    versionless, so it compares through the id its run picked."""

    def test_a_window_suffixed_family_pin_served_its_own_version_is_no_downgrade(self):
        # Main 0836bf2560 answered True here (a false downgrade); the partition
        # change is the behaviour this pins.
        assert (
            mr.is_model_downgrade("opus[1m]", "claude-opus-5-5[1m]", "claude-opus-5-5[1m]") is False
        )
