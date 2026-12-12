"""AcpSessionProvider model entitlement on the live path and the advertised model ids."""

from __future__ import annotations

from unittest.mock import AsyncMock, call

import pytest
from test_acp_session_provider import _make_handle, _make_runtime


class TestLivePathModelEntitlement:
    """The guard has to sit on the path real sessions actually take.

    Dashboard sessions do NOT go through AcpClient's handshake — providers.acp
    spawns an AcpRuntime and applies the configured model with
    ``handle.set_model``. A guard in AcpClient alone would be inert here, which
    is exactly how the unusable model kept reaching the wire.
    """

    @staticmethod
    def _provider(advertised):
        from kiro_crew.acp.session_provider import AcpSessionProvider

        handle = _make_handle()
        handle.available_models = [{"modelId": m, "name": m} for m in advertised]
        handle.set_model = AsyncMock()
        # Default: the revalidation probe cannot confirm anything (returns []),
        # so a stale-snapshot refusal stands. Tests exercising the heal path
        # override this with a side_effect that also updates available_models.
        handle.refresh_available_models = AsyncMock(return_value=[])
        # A kiro runtime: the refusal wording, sign-in hint included, is kiro's.
        return AcpSessionProvider(handle, _make_runtime()), handle

    @pytest.mark.asyncio
    async def test_explicit_switch_refused_on_live_path(self):
        from kiro_crew.acp.client import AcpModelUnavailable

        provider, handle = self._provider(["claude-sonnet-4.6", "claude-haiku-4.5"])

        with pytest.raises(AcpModelUnavailable) as excinfo:
            await provider.set_model("claude-opus-4.8")

        handle.set_model.assert_not_awaited()
        msg = str(excinfo.value)
        assert "not available on your account" in msg
        assert "claude-sonnet-4.6" in msg
        # Terminal, so the retry ladder does not reproduce the same rejection.
        assert excinfo.value.transient is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "advertised",
        [
            pytest.param(
                ["claude-sonnet-4.6", "claude-opus-4.8"],
                id="advertised_switch_still_applied_on_live_path",
            ),
            # A backend that advertises nothing must not have every switch refused.
            pytest.param([], id="unknown_advertised_set_still_applied"),
            # Remote-shaped input degrades to "unknown", never an exception.
            pytest.param("not-a-list", id="malformed_advertised_payload_does_not_raise"),
            # The probe runs only on a would-be refusal: an allowed switch costs
            # no extra round-trip.
            pytest.param(["claude-opus-4.8"], id="advertised_pick_never_probes"),
        ],
    )
    async def test_an_allowed_switch_is_applied_without_a_probe(self, advertised):
        provider, handle = self._provider([])
        if isinstance(advertised, list):
            handle.available_models = [{"modelId": m, "name": m} for m in advertised]
        else:
            handle.available_models = advertised

        await provider.set_model("claude-opus-4.8")

        assert handle.set_model.await_args_list == [call("claude-opus-4.8")]
        assert handle.refresh_available_models.await_count == 0

    @pytest.mark.asyncio
    async def test_stale_refusal_revalidates_and_allows(self):
        """A would-be refusal on the session-init snapshot is revalidated
        against a fresh probe; when the fresh answer advertises the model, the
        switch proceeds instead of freezing a false 'not entitled' verdict."""
        provider, handle = self._provider(["claude-sonnet-4", "claude-sonnet-4.5"])
        fresh = [
            {"modelId": "auto", "name": "auto", "description": ""},
            {"modelId": "claude-opus-5", "name": "claude-opus-5", "description": ""},
        ]

        async def _refresh(*_a, **_kw):
            handle.available_models = fresh
            return fresh

        handle.refresh_available_models = AsyncMock(side_effect=_refresh)

        await provider.set_model("claude-opus-5")

        assert handle.refresh_available_models.await_args_list == [call(force=True)]
        assert handle.set_model.await_args_list == [call("claude-opus-5")]

    @pytest.mark.asyncio
    async def test_refusal_stands_when_fresh_probe_still_lacks_model(self):
        """A real downgrade survives revalidation — and the error names the
        FRESH advertised set, not the stale one."""
        from kiro_crew.acp.client import AcpModelUnavailable

        provider, handle = self._provider(["claude-sonnet-4.6"])
        handle.refresh_available_models = AsyncMock(
            return_value=[
                {"modelId": "claude-sonnet-4", "name": "s4", "description": ""},
                {"modelId": "claude-sonnet-4.5", "name": "s45", "description": ""},
            ]
        )

        with pytest.raises(AcpModelUnavailable) as excinfo:
            await provider.set_model("claude-opus-4.8")

        handle.set_model.assert_not_awaited()
        assert "claude-sonnet-4.5" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_refusal_names_stale_set_when_probe_fails(self):
        """An empty probe result is not evidence: the stale verdict stands and
        the error names the only set we actually have."""
        from kiro_crew.acp.client import AcpModelUnavailable

        provider, handle = self._provider(["claude-sonnet-4.6"])

        with pytest.raises(AcpModelUnavailable) as excinfo:
            await provider.set_model("claude-opus-4.8")

        handle.refresh_available_models.assert_awaited_once()
        assert "claude-sonnet-4.6" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_refusal_heal_forces_a_fresh_probe(self):
        """D1: an explicit pick is a user action, so its revalidation passes
        force=True — it must not be refused on a no-evidence failure the picker
        read path may have cached in the shared attempt-clock window."""
        from kiro_crew.acp.client import AcpModelUnavailable

        provider, handle = self._provider(["claude-sonnet-4.6"])

        with pytest.raises(AcpModelUnavailable):
            await provider.set_model("claude-opus-4.8")

        handle.refresh_available_models.assert_awaited_once()
        assert handle.refresh_available_models.await_args.kwargs.get("force") is True


class TestAdvertisedModelIds:
    def test_extracts_ids_and_tolerates_junk(self):
        from kiro_crew.acp.client import advertised_model_ids

        assert advertised_model_ids([{"modelId": "a"}, {"value": "b"}]) == ["a", "b"]
        # Non-list, non-dict members, and blank ids are all dropped rather than
        # raising inside session startup.
        assert advertised_model_ids(None) == []
        assert advertised_model_ids("nope") == []
        assert advertised_model_ids([{"modelId": "  "}, "x", 7]) == []
