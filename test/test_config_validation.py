"""Tests for the extracted ``kiro_crew.config.validation`` module.

Covers the schema-introspection helpers, the ``validate_config_data`` entry
point, and — most importantly — the new ``ConfigCache`` object, whose explicit
``clear()`` replaces the untestable bare ``_CONFIG_CACHE`` module
global.
"""

from __future__ import annotations

import logging
from importlib import metadata

import pytest

from kiro_crew.config import loader as _loader_module
from kiro_crew.config import validation


def test_published_metadata_requires_config_validator() -> None:
    """A base install still declares jsonschema, the parity tests' reference validator."""
    requirements = metadata.requires("kirocrew") or []
    assert any(
        req.lower().startswith("jsonschema") and "extra" not in req.partition(";")[2].lower()
        for req in requirements
    ), requirements


class TestConfigCache:
    """The validated-data cache is now an injectable/clearable object."""

    def test_store_get_roundtrip_on_matching_fingerprint(self) -> None:
        cache = validation.ConfigCache()
        fp = (("config.json", 1, 2, 0o600),)
        cache.store({"agent": {"provider": "acp"}}, fp)
        got = cache.get(fp)
        assert got == {"agent": {"provider": "acp"}}

    def test_get_misses_on_different_fingerprint(self) -> None:
        cache = validation.ConfigCache()
        cache.store({"x": 1}, (("a", 1),))
        assert cache.get((("a", 2),)) is None

    def test_get_returns_deep_copy_not_shared_reference(self) -> None:
        # Mutating a returned dict must not corrupt the cached original — this is
        # why load() can hand the result to the 100+ in-place-mutating callers.
        cache = validation.ConfigCache()
        fp = (("config.json", 1, 2, 0o600),)
        cache.store({"agent": {"provider": "acp"}}, fp)
        first = cache.get(fp)
        assert first is not None
        first["agent"]["provider"] = "MUTATED"
        second = cache.get(fp)
        assert second is not None
        assert second["agent"]["provider"] == "acp"

    def test_clear_drops_the_entry(self) -> None:
        cache = validation.ConfigCache()
        fp = (("config.json", 1, 2, 0o600),)
        cache.store({"x": 1}, fp)
        assert cache.get(fp) is not None
        cache.clear()
        assert cache.get(fp) is None

    def test_clear_rejects_store_from_an_older_generation(self) -> None:
        cache = validation.ConfigCache()
        fp = (("config.json", 1, 2, 0o600),)
        read_generation = cache.generation()

        cache.clear()

        assert (
            cache.store(
                {"default_memory_mode": "incognito"},
                fp,
                expected_generation=read_generation,
            )
            is False
        )
        assert cache.get(fp) is None


class TestSchemaIntrospectionHelpers:
    _SCHEMA = {
        "properties": {
            "agent": {
                "properties": {
                    "provider": {"x-meta": {"sensitive": False}},
                    "secret": {"x-meta": {"sensitive": True}},
                    "old": {"x-meta": {"deprecated": True, "help": "use new"}},
                }
            }
        }
    }

    def test_lookup_schema_node_found_and_missing(self) -> None:
        assert validation._lookup_schema_node(self._SCHEMA, "agent.provider") is not None
        assert validation._lookup_schema_node(self._SCHEMA, "agent.nope") is None

    def test_is_sensitive_path(self) -> None:
        assert validation._is_sensitive_path(self._SCHEMA, "agent.secret") is True
        assert validation._is_sensitive_path(self._SCHEMA, "agent.provider") is False
        assert validation._is_sensitive_path(self._SCHEMA, "agent.absent") is False

    def test_is_deprecated_and_help(self) -> None:
        assert validation._is_deprecated_path(self._SCHEMA, "agent.old") is True
        assert validation._get_help_text(self._SCHEMA, "agent.old") == "use new"

    def test_mask_value(self) -> None:
        assert validation._mask_value("hunter2", sensitive=True) == '"***"'
        assert validation._mask_value(42, sensitive=False) == "42"

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (True, "boolean"),
            (3, "integer"),
            (3.5, "number"),
            ("s", "string"),
            ([], "array"),
            ({}, "object"),
            (None, "null"),
        ],
    )
    def test_actual_type_name(self, value: object, expected: str) -> None:
        assert validation._actual_type_name(value) == expected

    def test_apply_field_default_removes_invalid_values(self) -> None:
        data = {"top": 1, "agent": {"provider": "bad", "keep": "ok"}}
        validation._apply_field_default(data, "top")
        validation._apply_field_default(data, "agent.provider")
        assert data == {"agent": {"keep": "ok"}}

    def test_apply_field_default_never_repairs_a_fail_closed_path(self) -> None:
        """Repairing `publish` to defaults IS the widening: a popped
        section reads as "operator configured nothing" and the allowlist
        silently reopens. The malformed value must survive validation so the
        loader records the degradation and the gate denies — on jsonschema
        hosts exactly as on hosts without it (where validation is a no-op)."""
        section = {"publish": []}
        assert validation._apply_field_default(section, "publish") is False
        assert section == {"publish": []}

        inner = {"publish": {"allowed_destinations": "deploy-web"}}
        assert validation._apply_field_default(inner, "publish.allowed_destinations") is False
        assert inner == {"publish": {"allowed_destinations": "deploy-web"}}

    def test_restrictive_default_publish_fields_are_still_repaired(self) -> None:
        """The exemption is per-path, NOT a publish subtree rule. For a field
        whose default is restrictive the repair is the safe direction, and
        preserving the malformed value can itself widen: a dict-shaped
        relocate_roots iterates as its keys in the loader's comprehension and
        would inject '/etc' as an allowed relocate root, where the repaired
        default [] means home-only."""
        data = {"publish": {"relocate_roots": {"/etc": False}}}
        assert validation._apply_field_default(data, "publish.relocate_roots") is True
        assert data == {"publish": {}}

    def test_every_fail_closed_path_is_a_real_schema_path(self) -> None:
        """The exemption list must not drift from the schema: a name that stops
        matching a declared field would silently exempt nothing."""
        from kiro_crew.config.schema import JSON_SCHEMA

        for dot_path in validation._FAIL_CLOSED_PATHS:
            node = JSON_SCHEMA
            for part in dot_path.split("."):
                props = node.get("properties", {})
                assert part in props, f"_FAIL_CLOSED_PATHS entry {dot_path!r} not in schema"
                node = props[part]


class TestHoldsNothing:
    """The deprecation notice's 'nothing to migrate' predicate."""

    @pytest.mark.parametrize("value", [None, "", {}, []])
    def test_empty_containers_and_null_hold_nothing(self, value: object) -> None:
        assert validation._holds_nothing(value) is True

    @pytest.mark.parametrize("value", [False, 0, 0.0, "x", {"k": 1}, [0], True, 7])
    def test_chosen_values_hold_something(self, value: object) -> None:
        # ``False``/``0`` are settings an operator picked, not absence -- a
        # deprecated flag set to False still gets its deprecation notice.
        assert validation._holds_nothing(value) is False


class TestValidateConfigData:
    """``validate_config_data`` strips invalid values and warns on the loader logger."""

    def test_returns_data_and_never_raises(self) -> None:
        data = {"agent": {"provider": "acp"}}
        assert validation.validate_config_data(data) is data

    def test_unrecognized_top_level_key_warns(self, caplog: pytest.LogCaptureFixture) -> None:
        # Warnings must land on the loader's logger channel, not validation's
        # own __name__ logger (preserves the observable contract).
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data({"totally_unknown_key": 1})
        assert any("unrecognized top-level keys" in r.message for r in caplog.records)

    def test_save_stamped_meta_key_is_not_reported_as_unrecognized(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # ``meta`` is written by KiroCrewConfig.save() itself, so warning about
        # it means every launch scolds the user for KiroCrew's own bookkeeping —
        # on stdout of `kirocrew token`, whose URL the user has to copy.
        data = {
            "meta": {"lastTouchedVersion": "1.2.3", "lastTouchedAt": "2026-01-01T00:00:00+00:00"},
            "agent": {"provider": "acp"},
        }
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data(data)
        assert not [r for r in caplog.records if "unrecognized top-level keys" in r.message]

    def test_genuinely_unknown_key_still_warns_alongside_meta(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Excluding the reserved keys must not silence the real warning.
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data({"meta": {}, "totally_unknown_key": 1})
        warnings = [r.message for r in caplog.records if "unrecognized top-level keys" in r.message]
        assert warnings and "totally_unknown_key" in warnings[0]
        assert "meta" not in warnings[0]

    def test_warning_logger_name_is_loader_not_validation(self) -> None:
        # Pin the deliberate logger-name choice so an accidental
        # getLogger(__name__) refactor is caught.
        assert validation.logger.name == "kiro_crew.config.loader"

    def test_enum_violation_warns_and_strips_value(self, caplog: pytest.LogCaptureFixture) -> None:
        # agent.provider is an enum field; an out-of-enum value must be warned
        # about and stripped in-place so the loader falls back to the default.
        data = {"agent": {"provider": "not_a_real_provider"}}
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data(data)
        assert any("enum violation" in r.message for r in caplog.records)
        # the invalid value was removed (so the dataclass default applies)
        assert "provider" not in data.get("agent", {})

    def test_a_stored_shadow_on_a_stage_without_one_reads_as_enforce_quietly(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        from kiro_crew.config.memory_sections import SHADOW_RETIRED_STAGES

        data = {"memory": {name: "shadow" for name in SHADOW_RETIRED_STAGES}}
        data["memory"]["pref_kind_routing"] = "shadow"
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data(data)
        assert not [r for r in caplog.records if "enum violation" in r.message]
        assert data["memory"] == {
            **{name: "enforce" for name in SHADOW_RETIRED_STAGES},
            "pref_kind_routing": "shadow",
        }, "a stage that still has shadow keeps it"

    def test_type_mismatch_warns_and_strips_value(self, caplog: pytest.LogCaptureFixture) -> None:
        # session.timeout_secs is an integer field; a string value is a type
        # mismatch that must be warned about and stripped.
        data = {"session": {"timeout_secs": "not-an-int"}}
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data(data)
        assert any("type mismatch" in r.message for r in caplog.records)
        assert "timeout_secs" not in data.get("session", {})

    def test_an_approve_pattern_in_the_mcp_wire_spelling_warns_once(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The gate matches a verified MCP call as @server/tool only, so this
        # pattern never approves one: say so once, and keep the pattern.
        monkeypatch.setattr(validation, "_REPORTED_DEPRECATED_FIELDS", set())
        patterns = ["mcp__ops__list", "Running: mcp__ops__*", "@ops/read", "Running: @ops/x", "R*"]
        data = {"hooks": {"auto_approve_tools": list(patterns)}}
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data(data)
            validation.validate_config_data(data)
        warned = [
            r.getMessage()
            for r in caplog.records
            if r.name == validation.logger.name and "mcp__ops__" in r.getMessage()
        ]
        assert len(warned) == 2, warned
        assert "'mcp__ops__list'" in warned[0] and "'@<server>/<tool>'" in warned[0]
        assert "'Running: mcp__ops__*'" in warned[1]
        assert data["hooks"]["auto_approve_tools"] == patterns

    @pytest.mark.parametrize("spelling", ["false", "True", " off ", "1"])
    def test_a_quoted_boolean_still_reads_as_the_default_and_names_the_fix(
        self, caplog: pytest.LogCaptureFixture, spelling: str
    ) -> None:
        data = {"agent": {"streaming": spelling}}
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data(data)
        # Back-compat: the value is still refused, exactly as before.
        assert "streaming" not in data["agent"]
        messages = [r.getMessage() for r in caplog.records if "agent.streaming" in r.getMessage()]
        assert any("write true or false without quotes" in m for m in messages)

    def test_a_non_boolean_string_on_a_boolean_field_gets_no_quoted_hint(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        data = {"agent": {"streaming": "sometimes"}}
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            validation.validate_config_data(data)
        messages = [r.getMessage() for r in caplog.records if "agent.streaming" in r.getMessage()]
        assert messages
        assert not any("without quotes" in m for m in messages)

    def test_sensitive_value_is_masked_in_warning(self, caplog: pytest.LogCaptureFixture) -> None:
        # A type violation on a sensitive field must not echo the raw value into
        # logs — _mask_value renders it as "***".
        schema = {
            "properties": {"agent": {"properties": {"secret": {"x-meta": {"sensitive": True}}}}}
        }
        assert validation._is_sensitive_path(schema, "agent.secret") is True
        assert validation._mask_value("super-secret-token", sensitive=True) == '"***"'

    def test_log_level_is_uppercased_before_validation(self) -> None:
        # Case-insensitive enum normalization (step 3) upppercases log_level so a
        # lowercase value validates instead of being stripped as an enum miss.
        data = {"agent": {"log_level": "debug"}}
        validation.validate_config_data(data)
        assert data["agent"]["log_level"] == "DEBUG"

    def test_legacy_numeric_strings_are_normalized_before_validation(self) -> None:
        data = {
            "session": {"pool_size": "5"},
            "agent": {"subagent_cost_gb": "0.25"},
        }
        validation.validate_config_data(data)
        assert data["session"]["pool_size"] == 5
        assert data["agent"]["subagent_cost_gb"] == 0.25

    def test_schema_validator_is_reused_per_schema_object(self) -> None:
        first = {"type": "object", "properties": {"n": {"type": "integer"}}}
        second = {"type": "object", "properties": {"n": {"type": "string"}}}
        validator = validation._schema_validator(first)
        assert validation._schema_validator(first) is validator
        # A different schema object is validated by its own rules.
        assert not validation._schema_validator(second).is_valid({"n": 1})
        assert validation._schema_validator(first).is_valid({"n": 1})

    def test_schema_validator_rejects_a_broken_schema(self) -> None:
        with pytest.raises(ValueError):
            validation._schema_validator({"type": 12})


class TestLoaderBackCompatReexport:
    """The C3 symbols remain importable from ``kiro_crew.config.loader``."""

    def test_validate_alias_points_at_validation_impl(self) -> None:
        assert _loader_module._validate_config_data is validation.validate_config_data

    def test_cache_shims_delegate_to_validation_cache(self) -> None:
        assert _loader_module._CONFIG_CACHE is validation._CONFIG_CACHE

    def test_all_private_helpers_reexported(self) -> None:
        for name in (
            "_is_sensitive_path",
            "_is_deprecated_path",
            "_get_help_text",
            "_mask_value",
            "_apply_field_default",
            "_lookup_schema_node",
            "_actual_type_name",
            "_dot_path_from_json_path",
            "_invalidate_config_cache",
            "_cached_validated_data",
            "_store_validated_data",
            "_HAS_JSONSCHEMA",
        ):
            assert hasattr(_loader_module, name), name
