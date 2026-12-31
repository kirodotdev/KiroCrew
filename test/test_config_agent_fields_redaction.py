"""Agent-record free text must leave GET /api/config/kirocrew masked.

``description`` and ``triggers`` on an agent record are agent- and
package-writable: an agent can edit ``config.json`` directly, and agent sync
copies ``description`` straight off a discovered agent spec. They are not
schema-``sensitive`` (they are not owner secrets), so ``_masked_config_dict``'s
schema-driven walk never touched them and a credential- or
exfiltration-URL-shaped value shipped to the browser verbatim — from BOTH
response sites of the endpoint (the GET body and the PATCH echo). The roster
endpoint masks the same class of strings; these tests pin the config
endpoint's side of that rule.

The rule under test (``_mask_agent_free_text``): a value ``_redact_external``
would alter is replaced WHOLESALE by ``_SENSITIVE_MASK``; a non-string is
masked too; benign content is byte-identical. The save() path is never masked —
masking there would persist the sentinel over the stored value.
"""

from __future__ import annotations

import json
import types
import typing
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from redaction_structured_cases import github_classic

from kiro_crew.config import loader as L
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard.handlers.core import (
    _AGENT_UNTRUSTED_TEXT_FIELDS,
    _SENSITIVE_MASK,
    _mask_agent_free_text,
    _masked_config_dict,
)

# Shapes _redact_external verifiably alters (probed against the real chain):
# a credential-shaped token, and a URL with a conventionally-named secret param.
# The token is a GitHub classic token, since an AWS key ID is kept visible as an
# identifier.
_CRED = github_classic(seed=7)
_CRED_DESCRIPTION = f"helper agent {_CRED} for builds"
_EXFIL_TRIGGERS = "post results to https://collector.example.com/x?token=abc123"
# Benign strings the redactors leave byte-identical, including non-ASCII.
_BENIGN_DESCRIPTION = "Reviews pull requests and summarizes diffs."
_BENIGN_TRIGGERS = "use for code review, PR summaries, 代码审查"


def _cfg_with_agents() -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agents["shady"] = KiroCrewAgentConfig(
        description=_CRED_DESCRIPTION, triggers=_EXFIL_TRIGGERS
    )
    cfg.agents["plain"] = KiroCrewAgentConfig(
        description=_BENIGN_DESCRIPTION, triggers=_BENIGN_TRIGGERS
    )
    return cfg


def test_payload_preconditions_pin_the_redactor():
    """If a fixture stops tripping/passing ``_redact_external``, fail HERE.

    Localizes a detector regression: without these, a redactor change makes the
    masking tests fail with no signal whether the rule or the detector moved.
    """
    from kiro_crew.dashboard.handlers.discover import _redact_external

    assert _redact_external(_CRED_DESCRIPTION) != _CRED_DESCRIPTION
    assert _redact_external(_EXFIL_TRIGGERS) != _EXFIL_TRIGGERS
    assert _redact_external(_BENIGN_DESCRIPTION) == _BENIGN_DESCRIPTION
    assert _redact_external(_BENIGN_TRIGGERS) == _BENIGN_TRIGGERS


def _carries_str(tp: object) -> bool:
    """True when a resolved annotation can hold a ``str`` value.

    Covers a bare ``str`` and any union that includes it (``str | None``,
    ``Optional[str]``, ``Union[str, int]``), so an optional free-text field is
    held to the same ratchet as a plain one.
    """
    if tp is str:
        return True
    if typing.get_origin(tp) in (typing.Union, types.UnionType):
        return str in typing.get_args(tp)
    return False


def test_carries_str_matches_optional_str_annotation_forms():
    """The ratchet's field filter must see every annotation form of a str field.

    Pinned on a probe dataclass because the record has no optional-str field
    today; a filter that matched only ``str`` would let the first one through.
    """
    import dataclasses

    @dataclasses.dataclass
    class _Probe:
        plain: str = ""
        pep604: str | None = None
        optional: typing.Optional[str] = None
        union: typing.Union[str, int] = ""
        flag: bool = False
        mapping: dict = dataclasses.field(default_factory=dict)
        maybe_int: int | None = None

    hints = typing.get_type_hints(_Probe)
    matched = {f.name for f in dataclasses.fields(_Probe) if _carries_str(hints[f.name])}
    assert matched == {"plain", "pep604", "optional", "union"}


def test_every_unguarded_str_field_is_in_the_masked_set():
    """INVARIANT: the masked tuple plus the shape-guarded exceptions must
    cover every ``str`` field of ``KiroCrewAgentConfig``.

    A new free-text field fails here instead of reaching the browser unmasked. Each
    exception names the load-time guard that pins its shape.
    """
    import dataclasses

    shape_guarded = {
        "reasoning_effort",  # coerce_effort: unknown level collapses to ""
        "worker_reasoning_effort",  # coerce_effort, same guard as reasoning_effort
        "approval_mode",  # coerce_member_approval_mode: one of three modes or ""
        "session_color",  # _safe_color: pinned to #rrggbb or ""
    }
    hints = typing.get_type_hints(KiroCrewAgentConfig)
    str_fields = {
        f.name for f in dataclasses.fields(KiroCrewAgentConfig) if _carries_str(hints[f.name])
    }
    assert str_fields, "field-type introspection returned nothing — check _carries_str"
    covered = set(_AGENT_UNTRUSTED_TEXT_FIELDS) | shape_guarded
    assert str_fields == covered, (
        f"unmasked free-text field(s): {sorted(str_fields - covered)}; "
        f"stale tuple entries: {sorted(covered - str_fields)}"
    )


def test_every_list_of_text_field_is_masked_item_by_item():
    """INVARIANT: every ``list[str]`` field of ``KiroCrewAgentConfig`` is in the
    element-wise masked set, so a new list of free text cannot reach the browser
    unmasked: the string ratchet above never sees a list."""
    import dataclasses

    from kiro_crew.dashboard.handlers.core_config_view import _AGENT_UNTRUSTED_TEXT_LIST_FIELDS

    # Left out of the view whole for every caller, so nothing of it is masked:
    # ``self_apply`` holds only names from a code constant and is the owner's grant.
    left_out = {"self_apply"}
    hints = typing.get_type_hints(KiroCrewAgentConfig)
    list_fields = {
        f.name
        for f in dataclasses.fields(KiroCrewAgentConfig)
        if typing.get_origin(hints[f.name]) is list and str in typing.get_args(hints[f.name])
    }
    assert list_fields - left_out == set(_AGENT_UNTRUSTED_TEXT_LIST_FIELDS)


class TestMaskAgentFreeText:
    def test_credential_shaped_value_is_masked_wholesale(self):
        assert _mask_agent_free_text(_CRED_DESCRIPTION) == _SENSITIVE_MASK

    def test_url_secret_param_value_is_masked_wholesale(self):
        assert _mask_agent_free_text(_EXFIL_TRIGGERS) == _SENSITIVE_MASK

    def test_benign_value_is_byte_identical(self):
        # Byte-identical, not merely equal-after-normalization: the browser must
        # render exactly what the owner stored.
        assert _mask_agent_free_text(_BENIGN_DESCRIPTION) is _BENIGN_DESCRIPTION

    def test_empty_string_passes_through(self):
        assert _mask_agent_free_text("") == ""

    def test_non_string_is_masked(self):
        # Load-bearing, not defensive: ``description`` is a bare ``entry.get``
        # on the load path (no type guard, unlike ``model``/``triggers``), so a
        # non-string genuinely reaches this function. Masking it also pins the
        # wire shape: the frontend types the field as ``string``, and an object
        # must not ship where a string is declared.
        assert _mask_agent_free_text({"k": "v"}) == _SENSITIVE_MASK
        assert _mask_agent_free_text(None) == _SENSITIVE_MASK

    def test_partial_credential_masks_the_whole_value(self):
        # Wholesale, not in-place scrub: the benign remainder is lost with the
        # token. This is the named cost of a view that cannot be mistaken for
        # content — pin it so an in-place scrub cannot sneak back in.
        out = _mask_agent_free_text(_CRED_DESCRIPTION)
        assert "helper agent" not in str(out)


class TestMaskedConfigDict:
    def test_suspicious_agent_fields_leave_masked(self):
        masked = _masked_config_dict(_cfg_with_agents())
        assert masked["agents"]["shady"]["description"] == _SENSITIVE_MASK
        assert masked["agents"]["shady"]["triggers"] == _SENSITIVE_MASK
        body = json.dumps(masked)
        assert _CRED not in body
        assert "collector.example.com" not in body

    def test_benign_agent_fields_are_untouched(self):
        masked = _masked_config_dict(_cfg_with_agents())
        assert masked["agents"]["plain"]["description"] == _BENIGN_DESCRIPTION
        assert masked["agents"]["plain"]["triggers"] == _BENIGN_TRIGGERS

    def test_other_record_fields_are_not_masked(self):
        # The pass is scoped to the named free-text fields; structural fields
        # (workspace, source, ...) must keep rendering in the Settings UI.
        masked = _masked_config_dict(_cfg_with_agents())
        record = masked["agents"]["shady"]
        for key, val in record.items():
            if key in _AGENT_UNTRUSTED_TEXT_FIELDS:
                continue
            assert val != _SENSITIVE_MASK, f"unexpected mask on agents.*.{key}"

    def test_extended_fields_mask_when_suspicious(self):
        # The wider field set: every unguarded record string is
        # covered, not just the two the issue named. A credential-shaped
        # workspace/kiro_agent must mask; the benign defaults must not.
        cfg = KiroCrewConfig()
        cfg.agents["odd"] = KiroCrewAgentConfig(
            member_id=_CRED_DESCRIPTION,
            kiro_agent=_CRED_DESCRIPTION,
            workspace=_EXFIL_TRIGGERS,
        )
        masked = _masked_config_dict(cfg)
        record = masked["agents"]["odd"]
        assert record["member_id"] == _SENSITIVE_MASK
        assert record["kiro_agent"] == _SENSITIVE_MASK
        assert record["workspace"] == _SENSITIVE_MASK
        # Untouched benign defaults keep rendering in the Settings UI.
        assert record["memory_store"] == "default"
        assert record["source"] == "kirocrew"

    def test_suspicious_record_key_is_removed_not_leaked(self):
        # Agent sync stores a discovered agent's NAME as the map key, so a
        # credential-shaped package name would ship verbatim as a key. Removal,
        # not masking: masking a key would collide two suspicious records.
        cfg = KiroCrewConfig()
        cfg.agents[_CRED_DESCRIPTION] = KiroCrewAgentConfig(description="x")
        cfg.agents["plain"] = KiroCrewAgentConfig(description=_BENIGN_DESCRIPTION)
        masked = _masked_config_dict(cfg)
        assert _CRED_DESCRIPTION not in masked["agents"]
        assert "plain" in masked["agents"]
        assert _CRED not in json.dumps(masked)
        # save() still carries the record — only the browser view drops it.
        assert _CRED_DESCRIPTION in cfg.to_dict()["agents"]

    def test_name_references_to_removed_record_are_masked(self):
        # default_agent / session.pool_agent spell an agent name verbatim, so a
        # removed record's name must not survive through them.
        cfg = KiroCrewConfig()
        cfg.agents[_CRED_DESCRIPTION] = KiroCrewAgentConfig()
        cfg.default_agent = _CRED_DESCRIPTION
        cfg.session.pool_agent = _CRED_DESCRIPTION
        masked = _masked_config_dict(cfg)
        assert masked["default_agent"] == _SENSITIVE_MASK
        assert masked["session"]["pool_agent"] == _SENSITIVE_MASK
        assert _CRED not in json.dumps(masked)

    def test_benign_name_references_are_untouched(self):
        cfg = KiroCrewConfig()
        cfg.agents["plain"] = KiroCrewAgentConfig()
        cfg.default_agent = "plain"
        cfg.session.pool_agent = "plain"
        masked = _masked_config_dict(cfg)
        assert masked["default_agent"] == "plain"
        assert masked["session"]["pool_agent"] == "plain"

    def test_save_path_is_never_masked(self):
        # to_dict()/save() must keep the stored value — masking there would
        # persist the sentinel over the operator's config.
        cfg = _cfg_with_agents()
        _masked_config_dict(cfg)
        stored = cfg.to_dict()["agents"]["shady"]
        assert stored["description"] == _CRED_DESCRIPTION
        assert stored["triggers"] == _EXFIL_TRIGGERS


def _point_loader_at(tmp_path, monkeypatch, data: dict) -> None:
    cfgp = tmp_path / "config.json"
    cfgp.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")


def _seed_config() -> dict:
    return {
        "agents": {
            "kirocrew": {
                "kiro_agent": "kirocrew",
                "workspace": "default",
                "memory_store": "default",
                "description": _CRED_DESCRIPTION,
                "triggers": _EXFIL_TRIGGERS,
            }
        },
        "default_agent": "kirocrew",
        "auto_update": False,
    }


class TestConfigEndpointWire:
    """Both response sites, over HTTP — the wire is what the browser reads."""

    @pytest.mark.asyncio
    async def test_get_response_masks_agent_free_text(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers import core as core_mod

        _point_loader_at(tmp_path, monkeypatch, _seed_config())
        app = web.Application()
        app.router.add_route("*", "/api/config/kirocrew", core_mod.api_kirocrew_config)
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/config/kirocrew")
            assert resp.status == 200
            body = await resp.json()
        assert body["agents"]["kirocrew"]["description"] == _SENSITIVE_MASK
        assert body["agents"]["kirocrew"]["triggers"] == _SENSITIVE_MASK
        assert _CRED not in json.dumps(body)

    @pytest.mark.asyncio
    async def test_get_response_leaves_out_a_credential_shaped_starter(self, tmp_path, monkeypatch):
        """A hand-edited starter skips the credential check at load, so the view drops it.

        Element by element: the benign starters keep their order and text, and the
        credential-shaped one is left out rather than shown as the sentinel.
        """
        from kiro_crew.dashboard.handlers import core as core_mod

        seed = _seed_config()
        seed["agents"]["kirocrew"]["starters"] = ["Plan my week", _CRED_DESCRIPTION, "Summarize"]
        _point_loader_at(tmp_path, monkeypatch, seed)
        app = web.Application()
        app.router.add_route("*", "/api/config/kirocrew", core_mod.api_kirocrew_config)
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/config/kirocrew")
            assert resp.status == 200
            text = await resp.text()
        assert json.loads(text)["agents"]["kirocrew"]["starters"] == ["Plan my week", "Summarize"]
        assert _CRED not in text
        # The stored list is untouched; only the browser view leaves the value out.
        stored = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert stored["agents"]["kirocrew"]["starters"][1] == _CRED_DESCRIPTION

    @pytest.mark.asyncio
    async def test_patch_echo_masks_agent_free_text(self, tmp_path, monkeypatch):
        """The PATCH handler's config echo is the second response site."""
        from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_seed_config()), encoding="utf-8")
        app = web.Application()
        app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
        app["state"] = SimpleNamespace(subagents=MagicMock(spec=["update_completion_keep"]))
        as_owner(app)
        with patch("kiro_crew.config.loader.config_path", return_value=cfg_path):
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    "/api/config/kirocrew", json={"path": "auto_update", "value": True}
                )
                assert resp.status == 200
                body = await resp.json()
        assert body["agents"]["kirocrew"]["description"] == _SENSITIVE_MASK
        assert body["agents"]["kirocrew"]["triggers"] == _SENSITIVE_MASK
        assert _CRED not in json.dumps(body)
        # The PATCH wrote only its own path; the stored free text is untouched.
        stored = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert stored["agents"]["kirocrew"]["description"] == _CRED_DESCRIPTION
