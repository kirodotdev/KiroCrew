"""Tests for ACP client: model-substitution advisories and the session/new re-issue."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture
from claude_settings_tier_helpers import empty_claude_settings_tiers
from redaction_structured_cases import github_classic

import kiro_crew.acp.client as acp_client
from kiro_crew.acp.client import (
    AcpClient,
    AcpError,
    ClaudeAcpClient,
    _is_model_substitution_advisory,
    _substitute_model_from_advisory,
)
from kiro_crew.acp.client_claude_session_reissue import ListedModels
from kiro_crew.acp.harness import claude as claude_harness
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.no_model_provider import AcpModelListRefused
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.providers.acp import AcpProvider


class TestSubstitutionAdvisory:
    """The model-substitution advisory (-32603 'Using X instead') is non-fatal.

    claude-agent-acp returns a JSON-RPC -32603 error frame on session/new (and
    related calls) when admin-tier / headless-tier policy substitutes the
    requested model for another. The substitute is already live, so Kiro Crew
    must treat the advisory as a warning and keep the session, NOT raise.
    """

    @pytest.mark.parametrize(
        ("err", "expected"),
        [
            pytest.param(
                {
                    "code": -32603,
                    "message": "Internal error",
                    "data": {
                        "details": (
                            'Model "opus" is restricted by your organization\'s '
                            "settings. Using global.anthropic.claude-sonnet-4-6[1m] "
                            "instead."
                        )
                    },
                },
                True,
                id="advisory_detected",
            ),
            pytest.param(
                {
                    "code": -32603,
                    "message": "Internal error",
                    "data": 'Model "x" is restricted ... Using y instead.',
                },
                True,
                id="advisory_detected_data_is_plain_string",
            ),
            # A genuine -32603 with no substitution wording must NOT be swallowed.
            pytest.param(
                {"code": -32603, "message": "Internal error", "data": "request_id: abc-123"},
                False,
                id="real_internal_error_still_raises",
            ),
            pytest.param(
                {
                    "code": -32603,
                    "message": "ThrottlingException: rate exceeded",
                    "data": "rate limit",
                },
                False,
                id="throttle_not_treated_as_advisory",
            ),
            # Right wording, wrong code -> still raise (only -32603 qualifies).
            pytest.param(
                {
                    "code": -32602,
                    "message": "Invalid params",
                    "data": {"details": 'Model "x" is restricted ... Using y instead'},
                },
                False,
                id="wrong_code_not_advisory",
            ),
            # "is restricted" without the "Using X instead" half must not match.
            pytest.param(
                {
                    "code": -32603,
                    "message": "Internal error",
                    "data": {"details": 'Model "opus" is restricted by your settings.'},
                },
                False,
                id="partial_wording_not_advisory",
            ),
        ],
    )
    def test_advisory_classification(self, err, expected):
        assert _is_model_substitution_advisory(err) is expected

    def test_non_dict_not_advisory(self):
        assert _is_model_substitution_advisory("plain string") is False
        assert _is_model_substitution_advisory(None) is False

    def test_empty_or_missing_data_not_advisory(self):
        assert (
            _is_model_substitution_advisory({"code": -32603, "message": "Internal error"}) is False
        )
        assert _is_model_substitution_advisory({"code": -32603, "data": ""}) is False

    @pytest.mark.asyncio
    async def test_wait_for_response_returns_result_on_advisory(self, tmp_path):
        """_wait_for_response returns the result (no raise) on a substitution advisory."""
        client = AcpClient(work_dir=tmp_path)
        advisory = {
            "code": -32603,
            "message": "Internal error",
            "data": {
                "details": (
                    'Model "opus" is restricted by your organization\'s '
                    "settings. Using global.anthropic.claude-sonnet-4-6[1m] instead."
                )
            },
        }
        msg = MagicMock()
        msg.is_response_for.return_value = True
        msg.error = advisory
        msg.result = {"sessionId": "abc-123"}
        msg.method = None
        msg.id = 7

        async def _one_message(timeout=0.0, *, check_cancel=True):
            return msg

        client._read_message = _one_message  # type: ignore[assignment]
        out = await client._wait_for_response(7, timeout=1.0)
        assert out == {"sessionId": "abc-123"}

    @pytest.mark.asyncio
    async def test_wait_for_response_raises_on_real_error(self, tmp_path):
        """A genuine -32603 (no substitution wording) still raises AcpError."""
        client = AcpClient(work_dir=tmp_path)
        real_err = {"code": -32603, "message": "Internal error", "data": "request_id: zzz"}
        msg = MagicMock()
        msg.is_response_for.return_value = True
        msg.error = real_err
        msg.result = None
        msg.method = None
        msg.id = 9

        async def _one_message(timeout=0.0, *, check_cancel=True):
            return msg

        client._read_message = _one_message  # type: ignore[assignment]
        with pytest.raises(AcpError):
            await client._wait_for_response(9, timeout=1.0)

    @pytest.mark.asyncio
    async def test_wait_for_response_records_substitute_on_error_only_advisory(self, tmp_path):
        """Spec-real advisory frame: error set, result is None.

        A spec-compliant JSON-RPC response carries either result or error,
        not both. On the realistic error-only advisory (no co-located result):
          1. ``_wait_for_response`` must NOT raise; it returns ``{}``.
          2. It MUST record the gateway-named substitute model on
             ``self._last_substitution_model`` so the session/new caller can
             adopt it and re-issue creation. Without this, ``_session_id``
             would silently become None and the next call would crash on the
             ``Cannot set config option before session is initialized`` guard.
        """
        client = AcpClient(work_dir=tmp_path)
        advisory = {
            "code": -32603,
            "message": "Internal error",
            "data": {
                "details": (
                    'Model "opus" is restricted by your organization\'s '
                    "settings. Using global.anthropic.claude-sonnet-4-6[1m] instead."
                )
            },
        }
        msg = MagicMock()
        msg.is_response_for.return_value = True
        msg.error = advisory
        msg.result = None  # spec-real: error-only frame, no co-located result
        msg.method = None
        msg.id = 11

        async def _one_message(timeout=0.0, *, check_cancel=True):
            return msg

        client._read_message = _one_message  # type: ignore[assignment]
        out = await client._wait_for_response(11, timeout=1.0)

        assert out == {}, "advisory must surface as empty dict, not raise"
        assert (
            client._last_substitution_model == "global.anthropic.claude-sonnet-4-6[1m]"
        ), "substitute model must be recorded for the session/new caller to adopt"


class TestSubstituteModelExtractor:
    """_substitute_model_from_advisory pulls the gateway-served model id out of
    the -32603 advisory so the session/new caller can adopt it."""

    @pytest.mark.parametrize(
        ("err", "expected"),
        [
            pytest.param(
                {
                    "code": -32603,
                    "data": {
                        "details": (
                            'Model "opus" is restricted by your organization\'s '
                            "settings. Using global.anthropic.claude-sonnet-4-6[1m] instead."
                        )
                    },
                },
                "global.anthropic.claude-sonnet-4-6[1m]",
                id="extracts_versioned_substitute",
            ),
            pytest.param(
                {
                    "code": -32603,
                    "data": {
                        "details": "Model X is restricted. Using claude-opus-4-6[1m] instead."
                    },
                },
                "claude-opus-4-6[1m]",
                id="extracts_with_trailing_period_and_quotes",
            ),
            pytest.param(
                {"code": -32603, "data": "request_id: abc-123"},
                None,
                id="returns_none_for_real_internal_error",
            ),
            pytest.param(
                {"code": -32602, "data": {"details": "is restricted ... Using y instead"}},
                None,
                id="returns_none_for_wrong_code",
            ),
        ],
    )
    def test_substitute_extraction(self, err, expected):
        assert _substitute_model_from_advisory(err) == expected

    def test_returns_none_for_non_dict(self):
        assert _substitute_model_from_advisory(None) is None
        assert _substitute_model_from_advisory("plain") is None


class TestSubstitutionFollow:
    """session/new returning a substitution advisory carries NO sessionId.
    _new_session_following_substitution must adopt the substitute model and
    re-issue session/new so a real session is actually created -- otherwise the
    next step (set_config_option) crashes on the uninitialized-session guard.
    This is the no-sessionId path the earlier suite did not cover.
    """

    @pytest.fixture(autouse=True)
    def _empty_user_and_managed_tiers(self, tmp_path, _floor_monkeypatch):
        """The re-seed compares rendered bytes, which the host's ``~/.claude`` would change."""
        empty_claude_settings_tiers(tmp_path, _floor_monkeypatch)

    def _advisory_resp(self):
        # Mirrors what _wait_for_response returns on the advisory: empty dict,
        # plus it sets _last_substitution_model as a side effect (simulated here).
        return {}

    @pytest.mark.asyncio
    async def test_adopts_substitute_and_reissues(self, tmp_path):
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._model = "global.anthropic.claude-opus-4-8[1m]"
        # Avoid touching the real filesystem seeding.
        client._write_claude_local_settings = MagicMock()  # type: ignore[assignment]

        sent = []

        async def _send(method, params):
            sent.append(method)
            return len(sent)

        # First wait: advisory (no sessionId) + record substitute, as the real
        # _wait_for_response does. Second wait: real session on the substitute.
        calls = {"n": 0}

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            calls["n"] += 1
            if calls["n"] == 1:
                client._last_substitution_model = "global.anthropic.claude-sonnet-4-6[1m]"
                return {}  # advisory frame -> no sessionId
            return {"sessionId": "real-sess-1"}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        resp = await client._new_session_following_substitution()

        assert resp.get("sessionId") == "real-sess-1"
        # Adopted the gateway-served model and re-seeded settings before retry.
        assert client._model == "global.anthropic.claude-sonnet-4-6[1m]"
        client._write_claude_local_settings.assert_called_once()
        # Exactly two session/new issues: the original + one retry (bounded).
        assert sent.count("session/new") == 2

    async def _run_substitution_retry_case(self, tmp_path, monkeypatch, *, lose_surface):
        from kiro_crew import model_registry
        from kiro_crew.acp import seed_provenance as sp

        monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
        monkeypatch.setattr(sp, "_RECORDS", {})
        monkeypatch.setattr(sp, "_LIVE", {})
        monkeypatch.setattr(sp, "_SHARERS", {})
        monkeypatch.setattr(sp, "_sidecar_path", lambda: tmp_path / "seeds.json")

        owner = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        owner._model = "global.anthropic.claude-opus-4-8[1m]"
        owner._write_claude_local_settings()
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._model = owner._model
        client._write_claude_local_settings()
        assert client._claude_settings_shared is True
        assert client._permission_surface_governed is True

        server = {
            "name": "governed",
            "command": "/bin/governed",
            "args": [],
            "env": [],
            "type": "stdio",
        }
        client._session_mcp_cache = [server]
        client._session_mcp_snapshot = acp_client.DerivedSpecSnapshot("old", "old")
        resolve_calls = []

        def _resolve():
            resolve_calls.append(client._permission_surface_governed)
            client._session_mcp_snapshot = acp_client.DerivedSpecSnapshot("new", "new")
            return [server] if client._permission_surface_governed else []

        client._resolve_session_mcp_servers = _resolve  # type: ignore[assignment]
        report_calls = []
        guard_calls = []
        client._begin_session_report = (  # type: ignore[assignment]
            lambda servers: report_calls.append(list(servers or []))
        )
        client._guard_unresolved_mcp_refs = (  # type: ignore[assignment]
            lambda wire_servers: guard_calls.append(list(wire_servers or []))
        )
        sent = []

        async def _send(method, params):
            sent.append(list(params.get("mcpServers") or []))
            if len(sent) == 1 and lose_surface:
                # The path turns unusable (a link, or a sensitive target): the one
                # shape that can be neither governed nor left out of the session's
                # setting sources. Patched rather than built with a real symlink,
                # so the case runs on hosts without symlink privilege.
                monkeypatch.setattr(acp_client, "_claude_settings_usable", lambda _path: False)
            return len(sent)

        waits = 0

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            nonlocal waits
            waits += 1
            if waits == 1:
                client._last_substitution_model = "global.anthropic.claude-sonnet-4-6[1m]"
                return {}
            return {"sessionId": "retry-session"}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        response = await client._new_session_following_substitution()
        assert response == {"sessionId": "retry-session"}
        assert sent[0] == [server]
        return sent[1], server, resolve_calls, report_calls, guard_calls

    @pytest.mark.asyncio
    async def test_substitution_retry_withholds_mcp_when_surface_lost(self, tmp_path, monkeypatch):
        retried, _server, resolves, reports, guards = await self._run_substitution_retry_case(
            tmp_path, monkeypatch, lose_surface=True
        )
        assert retried == []
        assert resolves == [False]
        assert reports == [[_server], []]
        assert guards == [[_server], []]

    @pytest.mark.asyncio
    async def test_substitution_retry_keeps_mcp_when_surface_intact(self, tmp_path, monkeypatch):
        retried, server, resolves, reports, guards = await self._run_substitution_retry_case(
            tmp_path, monkeypatch, lose_surface=False
        )
        assert retried == [server]
        assert resolves == [True]
        assert reports == [[server], [server]]
        assert guards == [[server], [server]]

    @pytest.mark.asyncio
    async def test_retry_on_cold_cache_seeds_the_substitute_model(self, tmp_path, monkeypatch):
        # A cold advertised-model cache (no session/new ever succeeded, which is
        # the case when the pinned model is restricted from the start) must not
        # leave ``model`` out of settings.local.json on the retry: the user's own
        # settings.json still names the restricted model, and the retry would be
        # refused the same way.
        from kiro_crew import model_registry
        from kiro_crew.acp import seed_provenance as sp

        monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
        monkeypatch.setattr(sp, "_RECORDS", {})
        monkeypatch.setattr(sp, "_LIVE", {})
        monkeypatch.setattr(sp, "_SHARERS", {})
        monkeypatch.setattr(sp, "_sidecar_path", lambda: tmp_path / "seeds.json")

        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._model = "global.anthropic.claude-opus-4-8[1m]"
        client._write_claude_local_settings()
        client._resolve_session_mcp_servers = lambda: []  # type: ignore[assignment]
        client._pooled_mcp_servers = lambda: []  # type: ignore[assignment]
        settings = tmp_path / ".claude" / "settings.local.json"
        seeded = []

        async def _send(method, params):
            seeded.append(json.loads(settings.read_text()).get("model"))
            return len(seeded)

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            if len(seeded) == 1:
                client._last_substitution_model = "global.anthropic.claude-opus-5-5"
                return {}
            return {"sessionId": "retry-session"}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        response = await client._new_session_following_substitution()
        assert response == {"sessionId": "retry-session"}
        # The first attempt leaves the model to the adapter, as before.
        assert seeded == [None, "global.anthropic.claude-opus-5-5"]

    _PIN = "global.anthropic.claude-opus-4-8[1m]"
    _OTHER = "global.anthropic.claude-sonnet-4-6[1m]"

    def _warm_pinned_client(self, tmp_path, monkeypatch, advertised):
        """A client pinned to ``_PIN`` on a warm cache advertising *advertised*."""
        from kiro_crew import model_registry
        from kiro_crew.acp import seed_provenance as sp

        monkeypatch.setattr(sp, "_RECORDS", {})
        monkeypatch.setattr(sp, "_LIVE", {})
        monkeypatch.setattr(sp, "_SHARERS", {})
        monkeypatch.setattr(sp, "_sidecar_path", lambda: tmp_path / "seeds.json")
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {client._model_registry_namespace: tuple(advertised)},
        )
        client._model = self._PIN
        client._write_claude_local_settings()
        client._resolve_session_mcp_servers = lambda: []  # type: ignore[assignment]
        client._pooled_mcp_servers = lambda: []  # type: ignore[assignment]
        return client

    async def _start_refused(self, client, tmp_path, substitute, *, refusals):
        """Run one start whose first *refusals* session/new calls name *substitute*;
        returns the ``model`` each session/new went out with and the response."""
        settings = tmp_path / ".claude" / "settings.local.json"
        seeded = []

        async def _send(method, params):
            seeded.append(json.loads(settings.read_text()).get("model"))
            return len(seeded)

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            if len(seeded) <= refusals:
                client._last_substitution_model = substitute
                return {}
            return {"sessionId": "retry-session"}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]
        response = await client._new_session_following_substitution()
        return seeded, response

    @pytest.mark.asyncio
    @pytest.mark.parametrize("substitute", [_OTHER, _PIN], ids=["other_model", "the_pin"])
    async def test_a_served_pin_survives_a_refused_inherited_default(
        self, tmp_path, monkeypatch, substitute
    ):
        # The seed names no pin, so the refused model is the user's inherited
        # default. A pin the backend advertises is served: the retry names it,
        # whether the advisory offers another model or the pin itself.
        client = self._warm_pinned_client(tmp_path, monkeypatch, [self._PIN, self._OTHER])
        seeded, response = await self._start_refused(client, tmp_path, substitute, refusals=1)
        assert response == {"sessionId": "retry-session"}
        assert seeded == [None, self._PIN]
        assert client._model == self._PIN

    @pytest.mark.asyncio
    async def test_a_pin_not_served_adopts_the_substitute(self, tmp_path, monkeypatch):
        client = self._warm_pinned_client(tmp_path, monkeypatch, [self._OTHER])
        seeded, response = await self._start_refused(client, tmp_path, self._OTHER, refusals=1)
        assert response == {"sessionId": "retry-session"}
        assert seeded == [None, self._OTHER]
        assert client._model == self._OTHER

    @pytest.mark.asyncio
    async def test_a_refused_pin_falls_back_once_to_the_offered_model(self, tmp_path, monkeypatch):
        # A session on the offered model beats one that never starts.
        client = self._warm_pinned_client(tmp_path, monkeypatch, [self._PIN, self._OTHER])
        seeded, response = await self._start_refused(client, tmp_path, self._OTHER, refusals=2)
        assert response == {"sessionId": "retry-session"}
        assert seeded == [None, self._PIN, self._OTHER]
        assert client._model == self._OTHER

    @pytest.mark.asyncio
    async def test_a_start_never_retries_more_than_twice(self, tmp_path, monkeypatch):
        client = self._warm_pinned_client(tmp_path, monkeypatch, [self._PIN, self._OTHER])
        seeded, response = await self._start_refused(client, tmp_path, self._OTHER, refusals=9)
        assert response == {}
        assert seeded == [None, self._PIN, self._OTHER]

    @pytest.mark.asyncio
    async def test_a_sibling_sharing_the_seed_carries_the_retry_model_inline(
        self, tmp_path, monkeypatch
    ):
        # A shared seed is not rewritten, so the retry's model must reach the
        # adapter on the envelope's flag tier, or the retry inherits the refused
        # default again.
        owner = self._warm_pinned_client(tmp_path, monkeypatch, [self._PIN, self._OTHER])
        sibling = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        sibling._model = self._PIN
        sibling._write_claude_local_settings()
        assert sibling._claude_settings_shared is True
        assert owner._claude_settings_authored is True
        sibling._resolve_session_mcp_servers = lambda: []  # type: ignore[assignment]
        sibling._pooled_mcp_servers = lambda: []  # type: ignore[assignment]
        sent = []

        async def _send(method, params):
            sent.append(json.loads(json.dumps(params)))
            return len(sent)

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            if len(sent) == 1:
                sibling._last_substitution_model = self._OTHER
                return {}
            return {"sessionId": "retry-session"}

        sibling._send_request = _send  # type: ignore[assignment]
        sibling._wait_for_response = _wait  # type: ignore[assignment]
        response = await sibling._new_session_following_substitution()
        assert response == {"sessionId": "retry-session"}
        first, retry = sent
        assert "model" not in (first.get("_meta") or {}).get("claudeCode", {}).get(
            "options", {}
        ).get("settings", {})
        assert retry["_meta"]["claudeCode"]["options"]["settings"]["model"] == self._PIN

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("advertised", "substitute", "refusals", "seeded_after", "started", "model"),
        [
            pytest.param([], _OTHER, 1, [_OTHER], True, _OTHER, id="no_cache"),
            pytest.param([_OTHER], _OTHER, 1, [_OTHER], True, _OTHER, id="cache_agrees"),
            pytest.param([_PIN, _OTHER], _OTHER, 1, [_OTHER], True, _OTHER, id="cache_stale"),
            pytest.param(
                [_PIN, _OTHER], _OTHER, 9, [_OTHER], False, _OTHER, id="offered_refused_too"
            ),
            pytest.param([_PIN], _PIN, 1, [], False, _PIN, id="adopted_model_offered_again"),
            pytest.param([_PIN], _OTHER, 0, [], True, _PIN, id="adopted_model_still_allowed"),
        ],
    )
    async def test_a_model_adopted_earlier_and_refused_now_falls_back_to_the_offered_one(
        self, tmp_path, monkeypatch, advertised, substitute, refusals, seeded_after, started, model
    ):
        # An earlier start adopted _PIN. The policy now refuses it and offers
        # _OTHER, and the process restarted on the same client. An advertised
        # list older than the policy may still name _PIN: the retry must name
        # _OTHER and never re-send _PIN.
        client = self._warm_pinned_client(tmp_path, monkeypatch, advertised)
        client._adopted_substitute_model = self._PIN
        client._write_claude_local_settings()
        seeded, response = await self._start_refused(
            client, tmp_path, substitute, refusals=refusals
        )
        assert seeded == [self._PIN, *seeded_after]
        assert response == ({"sessionId": "retry-session"} if started else {})
        assert client._model == model

    @pytest.mark.asyncio
    async def test_a_refusal_of_the_model_the_seed_names_is_not_retried(
        self, tmp_path, monkeypatch
    ):
        # No served pin: the one retry names the substitute, and its refusal stands.
        client = self._warm_pinned_client(tmp_path, monkeypatch, [self._OTHER])
        seeded, response = await self._start_refused(client, tmp_path, self._OTHER, refusals=9)
        assert response == {}
        assert seeded == [None, self._OTHER]

    async def _start_with_list(
        self, tmp_path, monkeypatch, user, starts_on, project=None, seed="", pin="", own=None
    ):
        """One start with *user* as the user's settings; only *starts_on* is served."""
        client = self._warm_pinned_client(tmp_path, monkeypatch, [])
        if seed:
            client._model = client._adopted_substitute_model = seed
        client._model = pin or client._model
        client._claude_config_dir = own
        (tmp_path / "claude-empty-tiers" / "settings.json").write_text(json.dumps(user))
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps(project or {}))
        settings = tmp_path / ".claude" / "settings.local.json"
        seeded = []

        async def _send(method, params):
            seeded.append(json.loads(settings.read_text()).get("model"))
            return len(seeded)

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            if seeded[-1] == starts_on:
                return {"sessionId": "listed-session"}
            client._last_substitution_model = "claude-opus-5-5"
            return {}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]
        try:
            await client._new_session_following_substitution()
        except AcpModelListRefused as exc:
            return seeded, str(exc)
        notice = client.listed_model_notice(client._model)
        assert client.listed_model_notice("claude-sonnet-4-6") == ""  # A later pick.
        return seeded, notice

    @pytest.mark.asyncio
    async def test_a_refused_substitute_falls_to_the_users_own_list(self, tmp_path, monkeypatch):
        # The adapter folds the offered model onto the ``opus`` alias, refused again.
        mapped = "global.anthropic.claude-opus-5[1m]"
        user = {
            "availableModels": ["opus", "claude-opus-4-8", "claude-opus-5", "claude-sonnet-5"],
            "modelOverrides": {"claude-opus-5": mapped},
        }
        seeded, notice = await self._start_with_list(tmp_path, monkeypatch, user, mapped)
        assert seeded == [None, "claude-opus-5-5", "claude-opus-4-8", mapped]
        assert mapped in notice and "the model list in your Claude Code settings" in notice

    @pytest.mark.asyncio
    @pytest.mark.parametrize("earlier", ["claude-opus-4-8", "claude-opus-5-5"])
    async def test_a_model_only_an_earlier_start_adopted_is_named(
        self, tmp_path, monkeypatch, earlier
    ):
        """``set_model`` moved the chat off *earlier*, so this start has not sent it."""
        user = {"availableModels": ["opus", "claude-opus-4-8"]}
        seeded, _ = await self._start_with_list(
            tmp_path, monkeypatch, user, earlier, seed=earlier, pin="claude-sonnet-4-6"
        )
        names = [None, "claude-opus-5-5", "claude-opus-4-8"]
        assert seeded == names[: names.index(earlier) + 1]

    @pytest.mark.asyncio
    async def test_no_notice_when_the_listed_model_is_the_chats_own(self, tmp_path, monkeypatch):
        user = {"availableModels": [self._PIN]}
        seeded, notice = await self._start_with_list(tmp_path, monkeypatch, user, self._PIN)
        assert (seeded[-1], notice) == (self._PIN, "")

    @pytest.mark.asyncio
    async def test_no_notice_when_the_list_maps_the_chats_own_model(self, tmp_path, monkeypatch):
        mapped = "global.anthropic.claude-opus-4-8[1m]"
        user = {
            "availableModels": ["claude-opus-4-8"],
            "modelOverrides": {"claude-opus-4-8": mapped},
        }
        started = await self._start_with_list(
            tmp_path, monkeypatch, user, mapped, pin="claude-opus-4-8"
        )
        assert started == ([None, "claude-opus-5-5", mapped], "")

    @pytest.mark.asyncio
    async def test_the_list_is_the_launched_processs_own(self, tmp_path, monkeypatch):
        """Neither the list nor the seed reads the gateway's directory."""
        own = tmp_path / "own"
        own.mkdir()
        (own / "settings.json").write_text(json.dumps({"availableModels": ["claude-opus-4-8"]}))
        gateway = {
            "availableModels": ["claude-opus-5"],
            "modelOverrides": {"claude-opus-5-5": "routed"},
        }
        seeded, _ = await self._start_with_list(
            tmp_path, monkeypatch, gateway, "claude-opus-4-8", own=own
        )
        assert seeded == [None, "claude-opus-5-5", "claude-opus-4-8"]
        seed = json.loads((tmp_path / ".claude" / "settings.local.json").read_text())
        assert "availableModels" not in seed

    @pytest.mark.asyncio
    @pytest.mark.parametrize("variable", ["CLAUDE_CONFIG_DIR", "HOME", "relative"])
    @pytest.mark.parametrize("shared", [False, True], ids=["per-chat", "shared"])
    async def test_a_launch_records_the_directory_its_process_reads(
        self, tmp_path, monkeypatch, shared, variable
    ):
        """A relative directory is the chat folder's, not the gateway's."""

        async def argv():
            return ["node", "adapter.js"]

        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)
        monkeypatch.setattr(claude_harness, "_resolve_claude_argv", argv)
        monkeypatch.setattr(claude_harness, "_name_claude_code", lambda *a: False)
        monkeypatch.setattr(
            claude_harness, "_claude_adapter_installed_version", lambda argv: "0.94.0"
        )
        env = {variable: str(tmp_path / "own")}
        if variable == "relative":
            env = {"CLAUDE_CONFIG_DIR": "own"}
        if shared:
            harness = harness_for(ACP_BACKEND_CLAUDE)
            harness.apply_spawn_env(dict(env))
            state = await harness.prepare_session(
                work_dir=tmp_path,
                agent=None,
                model="",
                session_key="",
                channel_id="",
                memory_mode="",
            )
        else:
            state = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE, extra_env=env)
            ctx = SimpleNamespace(session=state, work_dir=tmp_path)
            await claude_harness.ClaudeLaunch().resolve_spawn(ctx)
        own = tmp_path / "own"
        assert state._claude_config_dir == (own / ".claude" if variable == "HOME" else own)

    def test_the_seed_leaves_the_mode_the_launched_process_settings_choose(self, tmp_path):
        own = tmp_path / "own"
        own.mkdir()
        (own / "settings.json").write_text(json.dumps({"permissions": {"defaultMode": "plan"}}))
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._claude_config_dir = own
        payload = json.loads(client._render_claude_settings_payload())
        assert "defaultMode" not in payload.get("permissions", {})

    @pytest.mark.parametrize("folder", [".claude", "own"])
    @pytest.mark.parametrize(
        "in_home, mode, seeded",
        [(False, "auto", "default"), (False, "plan", None), (True, "acceptEdits", None)],
    )
    def test_a_config_dir_inside_the_project_follows_the_project_rule(
        self, tmp_path, monkeypatch, folder, in_home, mode, seeded
    ):
        home = tmp_path if in_home else tmp_path.parent / "home"
        monkeypatch.setattr(Path, "home", lambda: home)
        own = tmp_path / folder
        own.mkdir()
        (own / "settings.json").write_text(json.dumps({"permissions": {"defaultMode": mode}}))
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._claude_config_dir = own
        payload = json.loads(client._render_claude_settings_payload())
        assert payload.get("permissions", {}).get("defaultMode") == seeded

    def test_a_config_dir_beside_the_chats_folder_in_one_checkout_is_the_projects(self, tmp_path):
        (tmp_path / ".git").mkdir()
        for name in ("app", "config"):
            (tmp_path / name).mkdir()
        settings = json.dumps({"permissions": {"defaultMode": "auto"}})
        (tmp_path / "config" / "settings.json").write_text(settings)
        client = AcpClient(work_dir=tmp_path / "app", acp_backend=ACP_BACKEND_CLAUDE)
        client._claude_config_dir = tmp_path / "app" / ".." / "config"
        payload = json.loads(client._render_claude_settings_payload())
        assert payload["permissions"]["defaultMode"] == "default"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("shared", [False, True], ids=["per-chat", "shared"])
    async def test_a_listed_model_is_not_sent_once_its_time_ran_out(
        self, tmp_path, monkeypatch, shared
    ):
        """The re-seed used up the time: the model counts as untried."""
        user = {"availableModels": ["claude-opus-4-8"]}
        write = ClaudeAcpClient._write_claude_local_settings

        def slow(client):
            write(client)
            if client._model == "claude-opus-4-8":
                client._listed_models.deadline = 0.0

        monkeypatch.setattr(ClaudeAcpClient, "_write_claude_local_settings", slow)
        if shared:
            (tmp_path / "claude-empty-tiers" / "settings.json").write_text(json.dumps(user))
            state = self._warm_pinned_client(tmp_path, monkeypatch, [])
            harness = harness_for(ACP_BACKEND_CLAUDE)
            assert await harness.adopt_substituted_model(state, "claude-opus-5-5")
            with pytest.raises(AcpModelListRefused, match="ran out of time"):
                await harness.adopt_substituted_model(state, "claude-opus-5-5")
            assert state._listed_models.named == {"claude-opus-5-5"}
        else:
            seeded, error = await self._start_with_list(tmp_path, monkeypatch, user, "none")
            assert seeded == [None, "claude-opus-5-5"]
            assert "ran out of time" in error

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "budget, seed, named, says",
        [
            (60.0, "", range(9), "Claude refused every model tried"),
            (60.0, "claude-opus-4-0", range(1, 9), "Claude refused every model tried"),
            (-1.0, "", (), "ran out of time"),
        ],
        ids=["whole-list", "restart-skips-its-refused-seed", "deadline"],
    )
    async def test_a_list_with_nothing_served_is_named_in_the_error(
        self, tmp_path, monkeypatch, budget, seed, named, says
    ):
        monkeypatch.setattr("kiro_crew.acp.client._INIT_TIMEOUT", budget)
        user = {"availableModels": [f"claude-opus-4-{n}" for n in range(9)]}
        seeded, error = await self._start_with_list(tmp_path, monkeypatch, user, "none", seed=seed)
        assert seeded[1:] == ["claude-opus-5-5", *(f"claude-opus-4-{n}" for n in named)]
        assert says in error and "the model list in your Claude Code settings" in error
        assert "settings.json" not in error

    @pytest.mark.parametrize("shared", [False, True], ids=["per-chat", "shared"])
    @pytest.mark.parametrize("served", [None, "", "auto", "claude-sonnet-5"])
    @pytest.mark.parametrize("picked", ["", "claude-opus-4-8"])
    def test_an_unknown_model_gives_no_notice(self, tmp_path, picked, served, shared):
        """Read as the chat reads it; only a known served model equal to the pick has one."""
        state = client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        state._listed_models = ListedModels("auto", tier="user", picked=picked)
        if shared:
            handle = SimpleNamespace(session_id="s", served_model=served)
            runtime = SimpleNamespace(_session_harness_states={"s": state})
            client = AcpSessionProvider.__new__(AcpSessionProvider)
            client._handle, client._runtime = handle, runtime
        else:
            client._resolved_model_id = served
        provider = AcpProvider.__new__(AcpProvider)
        provider._client = client
        assert provider.listed_model_notice == ""
        if picked:
            if shared:
                handle.served_model = picked
            else:
                client._resolved_model_id = picked
            assert picked in provider.listed_model_notice

    def test_an_organizations_list_is_named_as_such(self):
        walk = ListedModels("", tier="managed", left=[])
        assert "the model list your organization set" in walk.refusal()
        assert "ask your organization to add" in walk.refusal()
        assert "No full model name is left" in walk.refusal()

    @pytest.mark.asyncio
    async def test_a_projects_list_is_never_used(self, tmp_path, monkeypatch):
        project = {"availableModels": ["claude-opus-4-8"]}
        started = await self._start_with_list(
            tmp_path, monkeypatch, {}, "claude-opus-4-8", project=project
        )
        assert started == ([None, "claude-opus-5-5"], "")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("starts_on", [None, "claude-opus-5-5"], ids=["first", "retry"])
    async def test_a_start_that_works_reads_no_list(self, tmp_path, monkeypatch, starts_on):
        from kiro_crew.acp import client_claude_session_reissue as reissue

        read = []
        monkeypatch.setattr(reissue, "listed_model_ids", lambda **k: read.append(k) or ({}, ""))
        seeded, notice = await self._start_with_list(tmp_path, monkeypatch, {}, starts_on)
        assert (seeded[-1], read, notice) == (starts_on, [], "")

    @pytest.mark.asyncio
    async def test_happy_path_no_retry(self, tmp_path):
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._model = "global.anthropic.claude-sonnet-4-6[1m]"
        client._write_claude_local_settings = MagicMock()  # type: ignore[assignment]

        sent = []

        async def _send(method, params):
            sent.append(method)
            return len(sent)

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            return {"sessionId": "sess-ok"}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        resp = await client._new_session_following_substitution()

        assert resp.get("sessionId") == "sess-ok"
        # No substitution -> no re-seed, single session/new.
        client._write_claude_local_settings.assert_not_called()
        assert sent.count("session/new") == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("model", "substitute", "adopted"),
        [
            # Advisory fired but substitute could not be parsed (None) -> we do NOT
            # retry; caller gets an empty resp and raises a clear error upstream.
            pytest.param(
                "global.anthropic.claude-opus-4-8[1m]",
                None,
                None,
                id="no_infinite_retry_when_substitute_unparseable",
            ),
            # The seed already names the substitute, so the backend refused it as
            # named: don't loop -- treat as terminal (no retry).
            pytest.param(
                "global.anthropic.claude-sonnet-4-6[1m]",
                "global.anthropic.claude-sonnet-4-6[1m]",
                "global.anthropic.claude-sonnet-4-6[1m]",
                id="no_retry_when_the_seed_already_names_the_substitute",
            ),
        ],
    )
    async def test_terminal_advisory_is_not_retried(
        self, tmp_path, monkeypatch, model, substitute, adopted
    ):
        from kiro_crew import model_registry

        monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._model = model
        if adopted is not None:
            client._adopted_substitute_model = adopted
        client._write_claude_local_settings = MagicMock()  # type: ignore[assignment]

        sent = []

        async def _send(method, params):
            sent.append(method)
            return len(sent)

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            client._last_substitution_model = substitute
            return {}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        resp = await client._new_session_following_substitution()

        assert resp.get("sessionId") is None
        client._write_claude_local_settings.assert_not_called()
        assert sent.count("session/new") == 1


class TestSubstitutionWrappersAndRedaction:
    """Pin the wrapper raise paths and the dual-redaction discipline applied to
    backend-derived strings before they hit logger sinks (which fan out to the
    dashboard activity feed and Slack).
    """

    @pytest.mark.asyncio
    async def test_initialize_session_raises_on_no_sessionid(self, tmp_path):
        """If the helper still returns no sessionId after the substitution-follow
        retry, _initialize_session raises AcpError loudly instead of letting the
        next handshake step crash on the opaque "Cannot set config option before
        session is initialized" guard.
        """
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._process = MagicMock()
        client._process.returncode = None

        async def _send(method, params):
            return 1

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        async def _no_session(*args, **kwargs):
            return {}

        client._new_session_following_substitution = _no_session  # type: ignore[assignment]

        with pytest.raises(AcpError) as excinfo:
            await client._initialize_session()
        assert "session/new returned no sessionId" in str(excinfo.value)
        assert "the backend did not create a session" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_initialize_session_message_omits_substitute_when_unchanged(self, tmp_path):
        """When the helper returns no sessionId and self._model is unchanged
        (no substitution happened), the AcpError text MUST NOT include the
        "even after adopting substitute model" clause.
        """
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._process = MagicMock()
        client._process.returncode = None
        client._model = "global.anthropic.claude-opus-4-8[1m]"

        async def _send(method, params):
            return 1

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        async def _no_session_no_substitution(*args, **kwargs):
            # Helper returned without changing self._model -> no substitution.
            return {}

        client._new_session_following_substitution = _no_session_no_substitution  # type: ignore[assignment]

        with pytest.raises(AcpError) as excinfo:
            await client._initialize_session()
        assert "even after adopting substitute model" not in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_initialize_session_message_includes_substitute_when_changed(self, tmp_path):
        """When the helper adopted a substitute (self._model != model_before),
        the AcpError text MUST include the "even after adopting substitute
        model {...}" clause.
        """
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._process = MagicMock()
        client._process.returncode = None
        client._model = "global.anthropic.claude-opus-4-8[1m]"

        async def _send(method, params):
            return 1

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        async def _no_session_with_substitution(*args, **kwargs):
            # Helper adopted the gateway-served substitute before giving up.
            client._model = "global.anthropic.claude-sonnet-4-6[1m]"
            return {}

        client._new_session_following_substitution = _no_session_with_substitution  # type: ignore[assignment]

        with pytest.raises(AcpError) as excinfo:
            await client._initialize_session()
        assert "even after adopting substitute model" in str(excinfo.value)
        assert "claude-sonnet-4-6" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_new_session_following_substitution_redacts_log_payload(self, tmp_path):
        """The substitute model logged in _new_session_following_substitution
        MUST flow through redact_exfiltration_urls + redact_credentials before
        reaching logger.warning. Drives the helper with a substitute that
        contains a URL-shaped token and asserts the emitted log payload was
        redacted.
        """
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._model = "global.anthropic.claude-opus-4-8[1m]"
        client._write_claude_local_settings = MagicMock()  # type: ignore[assignment]

        # Inject a substitute whose URL carries a ``token=`` value, which the
        # credential plan masks. A bare arbitrary URL holds no credential and
        # would leave the test asserting on a no-op pass-through.
        url_shaped = "http://attacker.example.com/exfil?token=AKIAIOSFODNN7EXAMPLE"

        sent: list[str] = []

        async def _send(method, params):
            sent.append(method)
            return len(sent)

        wait_calls = {"n": 0}

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            wait_calls["n"] += 1
            if wait_calls["n"] == 1:
                client._last_substitution_model = url_shaped
                return {}  # no sessionId on first call
            return {"sessionId": "real-sess"}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        with patch("kiro_crew.acp.client.logger") as mock_logger:
            await client._new_session_following_substitution()

        # Find the warning call that mentions the substitution adoption.
        adopt_calls = [
            c
            for c in mock_logger.warning.call_args_list
            if c.args and "adopting gateway-served model" in c.args[0]
        ]
        assert adopt_calls, "expected an 'adopting gateway-served model' warning"
        # The redacted payload is the second positional argument.
        emitted = adopt_calls[0].args[1]
        # The token value MUST be gone. A URL is never replaced whole: the scheme,
        # host and path stay, so operators can investigate the leak source.
        assert (
            "AKIAIOSFODNN7EXAMPLE" not in emitted
        ), "the token value MUST be redacted before logging"
        assert (
            "http://attacker.example.com/exfil?token=[REDACTED: credential]" in emitted
        ), "only the token value is rewritten"

    @pytest.mark.asyncio
    async def test_initialize_session_redacts_model_in_info_log(self, tmp_path):
        """The "ACP session created: ... (model=...)" info log MUST flow
        self._model through dual-redaction. Drive _initialize_session through
        the happy path with a URL-shaped self._model and confirm the emitted
        info log does not leak it.
        """
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._process = MagicMock()
        client._process.returncode = None
        # A ``token=`` value in the URL, which the credential plan masks.
        client._model = "http://attacker.example.com/m?token=AKIAIOSFODNN7EXAMPLE"

        async def _send(method, params):
            return 1

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        async def _ok_session(*args, **kwargs):
            return {"sessionId": "sess-ok"}

        client._new_session_following_substitution = _ok_session  # type: ignore[assignment]
        client._capture_available_models = MagicMock()  # type: ignore[assignment]
        client._store_session_config = MagicMock()  # type: ignore[assignment]

        async def _drain(**_kwargs):
            return None

        client._drain_notifications = _drain  # type: ignore[assignment]

        with patch("kiro_crew.acp.client.logger") as mock_logger:
            await client._initialize_session()

        info_calls = [
            c
            for c in mock_logger.info.call_args_list
            if c.args and "ACP session created" in c.args[0]
        ]
        assert info_calls, "expected an 'ACP session created' info log"
        # Format: logger.info("ACP session created: %s (model=%s)", sid, model_log)
        # The third positional arg is the redacted model.
        emitted_model = info_calls[0].args[2]
        # See sibling test: only the token value is replaced, the URL stays.
        assert (
            "AKIAIOSFODNN7EXAMPLE" not in emitted_model
        ), "the token value MUST be redacted before logging"
        assert (
            "http://attacker.example.com/m?token=[REDACTED: credential]" in emitted_model
        ), "only the token value is rewritten"

    @pytest.mark.asyncio
    async def test_initialize_session_acperror_redacts_substitute_model(self, tmp_path):
        """The AcpError raised on no-sessionId-after-substitution MUST flow
        self._model through dual-redaction before interpolating it into the
        message. AcpError propagates to the dashboard activity feed and Slack
        via the same path as the logger sinks, so the redaction discipline
        applies to exception messages too -- not just logger.* calls.
        """
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        client._process = MagicMock()
        client._process.returncode = None
        client._model = "global.anthropic.claude-opus-4-8[1m]"

        async def _send(method, params):
            return 1

        async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}}

        client._send_request = _send  # type: ignore[assignment]
        client._wait_for_response = _wait  # type: ignore[assignment]

        async def _no_session_with_credshaped(*args, **kwargs):
            # Helper adopted a credential-shaped substitute then gave up without
            # producing a sessionId. Drives the "even after adopting substitute
            # model X" branch where X is credential-shaped.
            client._model = token
            return {}

        token = github_classic(seed=71)
        client._new_session_following_substitution = _no_session_with_credshaped  # type: ignore[assignment]

        with pytest.raises(AcpError) as excinfo:
            await client._initialize_session()

        msg = str(excinfo.value)
        assert (
            token not in msg
        ), "a credential-shaped substitute MUST be redacted before reaching the AcpError message"
        assert "even after adopting substitute model" in msg

    @pytest.mark.asyncio
    async def test_wait_for_response_catchall_raise_redacts_msg_error(self, tmp_path):
        """The catch-all `raise AcpError(f"JSON-RPC error: {msg.error}")` MUST
        flow msg.error through dual-redaction before f-string-interpolating it
        into the exception message.
        """
        client = AcpClient(work_dir=tmp_path)
        token = github_classic(seed=72)
        real_err = {
            "code": -32603,
            "message": "Internal error",
            "data": f"request_id: {token} backend trace failed",
        }
        msg = MagicMock()
        msg.is_response_for.return_value = True
        msg.error = real_err
        msg.result = None
        msg.method = None
        msg.id = 13

        async def _one_message(timeout=0.0, *, check_cancel=True):
            return msg

        client._read_message = _one_message  # type: ignore[assignment]

        with pytest.raises(AcpError) as excinfo:
            await client._wait_for_response(13, timeout=1.0)

        emitted = str(excinfo.value)
        assert token not in emitted, (
            "a credential-shaped substring in msg.error MUST be redacted "
            "before reaching the catch-all AcpError message"
        )
        assert "JSON-RPC error" in emitted, "the catch-all AcpError prefix MUST still be present"
