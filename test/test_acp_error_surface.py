"""Tests for how a JSON-RPC error frame reaches the user.

``AcpSessionHandle`` (the shared-runtime path every dashboard chat takes) used
to raise ``AcpError(f"ACP error: {msg.error}")`` — a ``repr`` of the raw
``{code, message, data}`` dict — so a routine model-unavailable failure landed
in the transcript as an unreadable red wall:

    ACP error: {'code': -32603, 'message': 'Internal error', 'data':
    "Encountered an error in the response stream: The model 'claude-opus-4.8'
    is not available. Please use '/model' to select a different model and try
    again. (request_id: ...)"}

Meanwhile ``AcpClient`` — the other producer of the identical frame — routed
through ``_raise_acp_error``, which rewrites known failure modes into recovery
steps, redacts credentials, and raises ``AcpPromptBusy`` for a concurrent
prompt. Both handle sites now delegate to that helper, so the two producers
cannot drift.

The raw dump was quietly LOAD-BEARING: ``chat_runner`` decided prompt-busy
retry eligibility by searching the message for "already in progress", which
only ever matched because the dict was echoed verbatim. Formatting rewrites
that marker away, so the runner's check is now structural
(``isinstance(exc, AcpPromptBusy)``) with the string kept as a fallback. The
coupling guard below fails if a future reformat re-breaks it.

Both handle sites also pass the session's advertised model ids, so the
entitlement discriminator (``_model_is_unentitled``) fires on this path — the
path every dashboard chat takes, not only the ``AcpClient`` sites where the
discriminator is also wired.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from default_data_home_helpers import default_data_home  # noqa: F401

from kiro_crew.acp.client import AcpError, AcpPromptBusy
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.llm_helpers import acp_error_is_session_not_found

# The exact frame from the reported transcript, minus the request id value.
_MODEL_UNAVAILABLE = {
    "code": -32603,
    "message": "Internal error",
    "data": (
        "Encountered an error in the response stream: The model "
        "'claude-opus-4.8' is not available. Please use '/model' to select a "
        "different model and try again. (request_id: "
        "863ae6fe-de1d-4149-b3ff-6ee02d8d58a2)"
    ),
}

_PROMPT_BUSY = {
    "code": -32603,
    "message": "Internal error",
    "data": "Prompt already in progress",
}

# goose's answer to a `session/prompt` sent while its own run is still live, as
# reported (the user saw it rendered "Invalid params: <data>"). The same shape
# goose uses for its other -32602 answers ("no active run to steer").
_GOOSE_ACTIVE_RUN = {
    "code": -32602,
    "message": "Invalid params",
    "data": (
        "session already has active run "
        "`run_63917c4b-a210-47ee-8c41-112231a29ddb`; "
        "use _goose/unstable/session/steer"
    ),
}

# kiro-cli >= 2.16 rewording of the capacity rejection, which names NO model.
# A representative capacity-rejection frame, with the request id value
# swapped. Before its own pattern existed this fell
# through to the unknown-shape branch and classified TERMINAL, so unattended
# callers failed fast on a momentary blip instead of retrying.
_MODEL_TEMP_UNAVAILABLE = {
    "code": -32603,
    "message": "Internal error",
    "data": (
        "The model you've selected is temporarily unavailable. Please use "
        "'/model' to select a different model and try again. (request_id: "
        "863ae6fe-de1d-4149-b3ff-6ee02d8d58a2)"
    ),
}

# A structural "Improperly formed request" rejection. The backend
# passes this string through verbatim; before FEAT-001 it fell through to the
# unknown-shape branch (raw passthrough) with an incidental terminal verdict.
_MALFORMED_REQUEST = {
    "code": -32603,
    "message": "Internal error",
    "data": "Improperly formed request. (request_id: 863ae6fe-de1d-4149-b3ff-6ee02d8d58a2)",
}

# Exact user-facing shape captured from kiro-cli after a read_file image result
# poisoned the retained native history. Later text-only turns returned the same
# frame because the old image block was replayed on every request.
_IMAGE_FORMAT_UNSUPPORTED = {
    "code": -32603,
    "message": "Internal error",
    "data": (
        "Could not process image (Request ID: "
        "acec2dfe-d396-4597-9621-16631c3474a9): "
        "{'errorType': 'ImageValidationError', "
        "'retryErrorType': 'CLIENT_ERROR'}"
    ),
}

# kiro-cli's OWN refusal of an oversized request: the context overflowed and the
# pending message cannot be shrunk (image blocks have no truncated form), so no
# compaction round can make the request fit. Surfaced as an agent-loop error,
# which the ACP server maps to `internal_error(text)` -- the sentence rides in
# `data`, `message` is the -32603 boilerplate. Observed verbatim on a gateway
# whose nudge loop re-inlined the same screenshot every cycle.
_OVERSIZED_REQUEST = {
    "code": -32603,
    "message": "Internal error",
    "data": (
        "This message is too large to send, and it contains no text that can "
        "be shortened. Remove or reduce the attached content and try again."
    ),
}


def _handle() -> AcpSessionHandle:
    rt = MagicMock()
    rt.pid = None
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    h = AcpSessionHandle("sErr", asyncio.Queue(), rt)
    h._turn_done.clear()
    return h


async def _raise_via_wait(error: dict, models: list[dict] | None = None) -> BaseException:
    """Drive ``_wait_for_response`` to the error branch and return the raised exc."""
    h = _handle()
    if models is not None:
        h._available_models = models
    h._queue.put_nowait(JsonRpcMessage(id=7, error=error))
    with pytest.raises(AcpError) as ei:
        await h._wait_for_response(7, timeout=5.0)
    return ei.value


async def _raise_via_dispatch(error: dict, models: list[dict] | None = None) -> BaseException:
    """Drive ``_dispatch_events`` to the error branch and return the raised exc."""
    h = _handle()
    if models is not None:
        h._available_models = models
    h._queue.put_nowait(JsonRpcMessage(id=7, error=error))
    with pytest.raises(AcpError) as ei:
        async for _ev in h._dispatch_events(7, timeout=5.0):
            pass
    return ei.value


async def _raise_on_backend(error: dict, backend: str, driver) -> BaseException:
    """Drive *error* through a handle whose runtime reports *backend*.

    The shared handle is the path every dashboard chat takes, so this is where
    the throttle wording's backend dependency has to be exercised: the two
    raise sites must forward ``self._runtime.acp_backend``.
    """
    h = _handle()
    h._runtime.acp_backend = backend
    h._queue.put_nowait(JsonRpcMessage(id=7, error=error))
    if driver is _raise_via_wait:
        with pytest.raises(AcpError) as ei:
            await h._wait_for_response(7, timeout=5.0)
    else:
        with pytest.raises(AcpError) as ei:
            async for _ev in h._dispatch_events(7, timeout=5.0):
                pass
    return ei.value


class TestThrottleWordingThroughTheSharedHandle:
    """The throttle subject is chosen from the backend the handle forwards. A
    Claude seat runs on the shared ``AcpSessionHandle``; if the raise sites drop
    the backend, its throttle reads "Bedrock" (the empty-string kiro id is the
    default) and the whole fix is undone on the path that matters most.
    """

    _THROTTLE = {"code": -32603, "message": "Internal error", "data": "ThrottlingException"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_non_kiro_runtime_says_the_model_provider(self, driver):
        msg = str(await _raise_on_backend(self._THROTTLE, "claude", driver))
        assert "Bedrock" not in msg
        assert "The model provider is throttling requests" in msg

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_kiro_runtime_still_says_bedrock(self, driver):
        msg = str(await _raise_on_backend(self._THROTTLE, "", driver))
        assert "Bedrock is throttling requests" in msg


class TestNoRawDictInUserFacingError:
    """Both handle raise sites must format, never dump the JSON-RPC dict."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_model_unavailable_is_actionable(self, driver):
        msg = str(await driver(_MODEL_UNAVAILABLE))

        # The dict repr and the JSON-RPC boilerplate are gone.
        assert "'code': -32603" not in msg
        assert "ACP error: {" not in msg
        assert "Internal error" not in msg
        # The failing model and the recovery step are present.
        assert "claude-opus-4.8" in msg
        assert "model picker" in msg
        # The provider's own advice names a kiro-cli TUI command that does
        # nothing in the dashboard, Slack, or a cron — it must not be echoed.
        assert "/model" not in msg
        # request_id survives for support correlation.
        assert "863ae6fe-de1d-4149-b3ff-6ee02d8d58a2" in msg

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_transient_verdict_still_carried(self, driver):
        """Formatting must not cost the retry ladder its structured verdict."""
        assert (await driver(_MODEL_UNAVAILABLE)).transient is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_prompt_busy_raises_subclass(self, driver):
        """A concurrent in-flight prompt gets the typed exception, not bare AcpError."""
        exc = await driver(_PROMPT_BUSY)
        assert isinstance(exc, AcpPromptBusy)
        assert "still processing a previous request" in str(exc)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_prompt_busy_guidance_names_no_unknown_command(self, driver):
        """The busy branch must not name `!restart` either.

        `!restart` is a Slack-only, owner-gated alias that restarts the gateway, and the
        handlers re-queue on AcpPromptBusy themselves. Paired with a check that the
        recovery advice survives.
        """
        msg = str(await driver(_PROMPT_BUSY))

        assert "!restart" not in msg
        assert "clears on its own" in msg

    @pytest.mark.asyncio
    async def test_unknown_shape_still_preserved(self):
        """An unrecognised frame must not be swallowed — the raw shape is kept."""
        msg = str(await _raise_via_wait({"code": -32602, "message": "Invalid params"}))
        assert "Invalid params" in msg


class TestEntitlementReachesTheHandlePath:
    """The shared-runtime path must feed the entitlement discriminator too.

    Every dashboard chat goes through ``AcpSessionHandle``; without its advertised ids a
    free-tier rejection reads as a capacity blip and burns the retry ladder.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_unentitled_model_is_terminal_and_names_alternatives(self, driver):
        exc = await driver(
            _MODEL_UNAVAILABLE,
            [
                {"modelId": "claude-sonnet-4-5", "name": "Sonnet", "description": ""},
                {"modelId": "auto", "name": "Auto", "description": ""},
            ],
        )
        msg = str(exc)
        # Access problem, not capacity — and retrying is called out as futile.
        assert "does not have access" in msg
        assert "claude-sonnet-4-5" in msg
        assert "Retrying will not help" in msg
        # Terminal: the retry ladder must not spend attempts reproducing this.
        assert exc.transient is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_advertised_model_stays_a_retryable_capacity_blip(self, driver):
        """A rejected model the account WAS offered is a genuine transient."""
        exc = await driver(
            _MODEL_UNAVAILABLE,
            [{"modelId": "claude-opus-4.8", "name": "Opus", "description": ""}],
        )
        assert "does not have access" not in str(exc)
        assert exc.transient is True

    @pytest.mark.asyncio
    async def test_empty_advertised_list_leaves_behaviour_unchanged(self):
        """No advertised set means entitlement is unknowable — stay transient."""
        exc = await _raise_via_wait(_MODEL_UNAVAILABLE, [])
        assert "does not have access" not in str(exc)
        assert exc.transient is True


class TestNamelessCapacityWording:
    """kiro-cli >= 2.16's nameless capacity rejection must stay retryable.

    The wording has no model name, so ``_RE_MODEL_UNAVAILABLE`` misses it; the
    unknown-shape branch would mark it terminal and skip every retry.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_verdict_is_transient(self, driver):
        """The retry ladder must get a shot at a momentary capacity blip."""
        assert (await driver(_MODEL_TEMP_UNAVAILABLE)).transient is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_formatted_is_actionable(self, driver):
        msg = str(await driver(_MODEL_TEMP_UNAVAILABLE))

        # Rewritten into the capacity guidance, not the raw passthrough.
        assert "model picker" in msg
        # The provider's '/model' TUI advice does nothing in the dashboard,
        # Slack, or a cron — it must not be echoed (same contract as the
        # named-model branch).
        assert "/model" not in msg
        # request_id survives for support correlation.
        assert "863ae6fe-de1d-4149-b3ff-6ee02d8d58a2" in msg

    def test_message_field_echo_does_not_flip_verdict(self):
        """The pattern is data-scoped, like its named sibling.

        A phrase echo in the JSON-RPC ``message`` alone must not reclassify an
        otherwise-terminal error as transient.
        """
        from kiro_crew.acp.client import _is_transient_raw_error

        echo_only = {
            "code": -32603,
            "message": "The model you've selected is temporarily unavailable.",
            "data": "ValidationException: malformed request",
        }
        assert _is_transient_raw_error(echo_only) is False

    def test_typographic_apostrophe_still_matches(self):
        """Providers flip between straight and curly quotes; both must match."""
        from kiro_crew.acp.client import _is_transient_raw_error

        curly = dict(
            _MODEL_TEMP_UNAVAILABLE,
            data="The model you\u2019ve selected is temporarily unavailable.",
        )
        assert _is_transient_raw_error(curly) is True

    def test_pre_rewrite_passthrough_still_classifies_via_marker(self):
        """A transcript written by a pre-fix gateway carries the raw wording.

        The string-fallback path (``_TRANSIENT_MARKERS``) must recognise it so
        history-restored messages keep their retry verdict.
        """
        from kiro_crew.llm_helpers import is_transient_backend_error

        assert is_transient_backend_error(str(_MODEL_TEMP_UNAVAILABLE["data"]))


class TestImageFormatUnsupportedReachesTheHandlePath:
    """Unsupported image data is structural, typed, and actionable."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_image_rejection_is_actionable_and_preserves_request_id(self, driver):
        exc = await driver(_IMAGE_FORMAT_UNSUPPORTED)
        msg = str(exc)

        assert "could not process an image" in msg.lower()
        assert "PNG or JPEG" in msg
        assert "new conversation" in msg.lower()
        assert "acec2dfe-d396-4597-9621-16631c3474a9" in msg
        assert "'errorType'" not in msg

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_image_rejection_carries_terminal_structural_subtype(self, driver):
        exc = await driver(_IMAGE_FORMAT_UNSUPPORTED)

        assert exc.transient is False
        assert exc.structural_terminal is True
        assert exc.image_format_unsupported is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_image_rejection_outranks_cooccurring_transient_wrapper(self, driver):
        error = dict(
            _IMAGE_FORMAT_UNSUPPORTED,
            data=_IMAGE_FORMAT_UNSUPPORTED["data"] + " InternalServerError; please try again",
        )
        exc = await driver(error)

        assert exc.transient is False
        assert exc.image_format_unsupported is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_message_only_echo_does_not_tag_image_rejection(self, driver):
        exc = await driver(
            {
                "code": -32603,
                "message": "ImageValidationError",
                "data": "InternalServerError: temporary backend fault",
            }
        )

        assert exc.transient is True
        assert exc.structural_terminal is False
        assert exc.image_format_unsupported is False


# A text-only model's refusal of an image a tool put in the history, in the
# words the provider uses.
_MODEL_IMAGE_INPUT_UNSUPPORTED = {
    "code": -32603,
    "message": "Internal error",
    "data": (
        "The model 'example-text-only-model-1.0' does not support image input. "
        "(request_id: 92f95438-fcfd-4676-b191-c3f631849b1b)"
    ),
}


class TestModelWithoutImageInputReachesTheImageRecovery:
    """A text-only model's image refusal takes the image-history recovery."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_refusal_carries_the_image_recovery_tag(self, driver):
        exc = await driver(_MODEL_IMAGE_INPUT_UNSUPPORTED)

        assert exc.transient is False
        assert exc.structural_terminal is True
        assert exc.image_format_unsupported is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_refusal_names_the_model_and_the_remedy(self, driver):
        exc = await driver(_MODEL_IMAGE_INPUT_UNSUPPORTED)
        msg = str(exc)

        assert "'example-text-only-model-1.0' cannot read images" in msg
        assert "model that accepts images" in msg
        assert "new conversation" in msg.lower()
        assert "PNG or JPEG" not in msg
        assert "92f95438-fcfd-4676-b191-c3f631849b1b" in msg

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_refusal_outranks_cooccurring_transient_wrapper(self, driver):
        error = dict(
            _MODEL_IMAGE_INPUT_UNSUPPORTED,
            data=_MODEL_IMAGE_INPUT_UNSUPPORTED["data"] + " InternalServerError; please try again",
        )
        exc = await driver(error)

        assert exc.transient is False
        assert exc.image_format_unsupported is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_message_only_echo_does_not_tag(self, driver):
        exc = await driver(
            {
                "code": -32603,
                "message": "The model 'x' does not support image input.",
                "data": "InternalServerError: temporary backend fault",
            }
        )

        assert exc.image_format_unsupported is False
        assert exc.structural_terminal is False


class TestRunnerPromptBusyIsStructural:
    """The runner's retry gate must not depend on error-message wording."""

    def test_formatted_prompt_busy_has_no_string_marker(self):
        """Coupling guard: proves the string check ALONE would now miss.

        If a future edit reintroduces "already in progress" into the formatted
        text this assertion fails — which is the signal to re-check that the
        structural isinstance branch (not the resurrected substring) is what
        keeps the reset-and-requeue path alive.
        """
        from kiro_crew.acp.client import _format_acp_error

        assert "already in progress" not in _format_acp_error(_PROMPT_BUSY)

    def test_runner_gate_matches_typed_exception(self):
        """The runner's own predicate, evaluated on a formatted AcpPromptBusy."""
        from kiro_crew.acp.client import _format_acp_error

        exc = AcpPromptBusy(_format_acp_error(_PROMPT_BUSY))
        _msg = str(exc)
        # Mirrors chat_runner's `_retry_eligible` expression.
        eligible = (
            isinstance(exc, AcpPromptBusy)
            or "already in progress" in _msg
            or "process exited" in _msg
            or "not running" in _msg
        )
        assert eligible


class TestGooseActiveRunIsPromptBusy:
    """goose's busy answer takes the same reset-and-requeue path as kiro-cli's.

    goose refuses a `session/prompt` while its own run is live. Before this was
    recognised the frame raised a bare AcpError, so the runner's retry gate
    missed it and every auto-recovery re-prompt hit the same refusal.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_handle_path_raises_prompt_busy(self, driver):
        exc = await driver(_GOOSE_ACTIVE_RUN)
        assert isinstance(exc, AcpPromptBusy)
        assert "still processing a previous request" in str(exc)

    def test_client_path_raises_prompt_busy(self):
        from kiro_crew.acp.transport_errors import _raise_acp_error

        with pytest.raises(AcpPromptBusy):
            _raise_acp_error(_GOOSE_ACTIVE_RUN, backend="goose")

    def test_busy_text_only_in_message_still_classifies(self):
        """The classifier also reads `message`, as it does for kiro-cli's text."""
        from kiro_crew.acp.transport_errors import _raise_acp_error

        frame = {"code": -32602, "message": f"Invalid params: {_GOOSE_ACTIVE_RUN['data']}"}
        with pytest.raises(AcpPromptBusy):
            _raise_acp_error(frame, backend="goose")

    def test_steer_refusal_is_not_prompt_busy(self):
        """goose's "no active run to steer" means the opposite: nothing is running."""
        from kiro_crew.acp.transport_errors import _raise_acp_error

        frame = {"code": -32602, "message": "Invalid params", "data": "no active run to steer"}
        with pytest.raises(AcpError) as ei:
            _raise_acp_error(frame, backend="goose")
        assert not isinstance(ei.value, AcpPromptBusy)


class TestTransientMarkerCoupling:
    """``llm_helpers`` string fallback must recognise the formatted wording.

    ``stream_and_collect`` and restored messages match ``_TRANSIENT_MARKERS``, which quote
    ``_format_acp_error``'s prose, so a reword must update both. Pins the outcome: the
    capacity branch matches two markers, so dropping one does not fail.
    """

    @pytest.mark.parametrize(
        "error",
        [
            _MODEL_UNAVAILABLE,
            _MODEL_TEMP_UNAVAILABLE,
            {"code": -32603, "message": "Internal error", "data": "ThrottlingException"},
            {"code": -32603, "message": "Internal error", "data": "InternalServerError"},
        ],
    )
    def test_formatted_transient_still_classifies(self, error):
        from kiro_crew.acp.client import _format_acp_error
        from kiro_crew.llm_helpers import is_transient_backend_error

        assert is_transient_backend_error(_format_acp_error(error))

    def test_unentitled_wording_is_not_marked_transient(self):
        """The terminal sibling branch must NOT match a retry marker.

        A marker that caught the unentitled text would resurrect the pointless
        retry loop the entitlement split removed, via the string-fallback path.
        """
        from kiro_crew.acp.client import _format_acp_error
        from kiro_crew.llm_helpers import is_transient_backend_error

        formatted = _format_acp_error(_MODEL_UNAVAILABLE, ["claude-sonnet-4-5"])
        assert "does not have access" in formatted
        assert not is_transient_backend_error(formatted)

    @pytest.mark.usefixtures("default_data_home")
    def test_rejected_auto_sentinel_does_not_recommend_auto(self):
        """A partition that does not serve ``auto`` must not be told to set it.

        The generic wording ends with "set agent.model to 'auto'"; when the
        rejected id IS ``auto`` that advice sends the user in a circle. The
        message has to route them to the picker AND the default-model setting,
        and must never suggest the value that just failed.
        """
        from kiro_crew.acp.client import _format_acp_error

        error = dict(
            _MODEL_UNAVAILABLE, data=_MODEL_UNAVAILABLE["data"].replace("claude-opus-4.8", "auto")
        )
        served = ["gpt-5.6-sol", "deepseek-3.2", "glm-5"]
        formatted = _format_acp_error(error, served)
        assert "does not have access to model 'auto'" in formatted
        # State only what the served list proves: on this account. A regional
        # partition and a plan/tier exclusion produce identical evidence.
        assert "not available on your account" in formatted
        assert "region" not in formatted
        assert "set agent.model to 'auto'" not in formatted
        assert "Settings → Chat" in formatted
        assert "model picker" in formatted
        for m in served:
            assert m in formatted
        assert "Retrying will not help" in formatted
        # Headless surfaces (CLI, subagents, channels) have no picker or Settings
        # page: the config.json spelling of the default is named too.
        assert "agent.model in ~/.kiro/crew/config.json" in formatted
        # The generic (pinned-model) branch on the SAME auto-less partition must
        # not recommend 'auto' either -- that would re-open the circle.
        generic = _format_acp_error(_MODEL_UNAVAILABLE, served)
        assert "set agent.model to 'auto'" not in generic
        assert "model picker" in generic
        assert "Settings → Chat" in generic
        # Where 'auto' IS served, the generic branch still offers it as the escape.
        generic_auto = _format_acp_error(_MODEL_UNAVAILABLE, served + ["auto"])
        assert "set agent.model to 'auto'" in generic_auto
        # ...but as the same two-step shape the other branches use (the error
        # card's "both help" line sits under every entitlement row), not as an
        # either/or that contradicts it.
        assert "for this session, and change the default model" in generic_auto
        assert "or set agent.model" not in generic_auto

    def test_invalid_model_id_frame_takes_the_same_entitlement_branch(self):
        """MPS rejects with ``Invalid model ID: X`` rather than kiro-cli's
        "The model 'X' is not available". Both must reach the same served-list
        verdict and the same guidance, or a headless caller on the MPS wording
        gets the generic fallback with no usable remedy.
        """
        from kiro_crew.acp.client import _format_acp_error, _is_transient_raw_error

        served = ["gpt-5.6-sol", "glm-5"]
        error = {
            "code": -32603,
            "message": "Internal error",
            "data": "ValidationException: Invalid model ID: auto",
        }
        formatted = _format_acp_error(error, served)
        assert "does not have access to model 'auto'" in formatted
        assert "not available on your account" in formatted
        assert "set agent.model to 'auto'" not in formatted
        assert _is_transient_raw_error(error, served) is False
        # An advertised id under the same wording stays a non-entitlement case.
        ok = dict(error, data="ValidationException: Invalid model ID: glm-5")
        assert "does not have access" not in _format_acp_error(ok, served)

    def test_kas_invalid_model_error_is_terminal_without_a_served_list(self):
        """KAS answers a model the account is not served with the capacity
        sentence plus ``data.errorType: "InvalidModelError"``. It advertises no
        served list, so the token alone must make the verdict terminal and the
        message name the model; otherwise the turn is retried as a throttle and
        the rate-limit fallback moves it onto ``auto`` with a "throttled" notice.
        """
        from kiro_crew.acp.client import _format_acp_error, _is_transient_raw_error

        error = {
            "code": -32000,
            "message": (
                "The model 'claude-nonexistent-9' is not available. Please select a "
                "different model and try again. (Request ID: 78d0559a)"
            ),
            "data": {
                "errorType": "InvalidModelError",
                "retryErrorType": "CLIENT_ERROR",
                "requestId": "78d0559a",
            },
        }
        assert _is_transient_raw_error(error, []) is False
        assert _is_transient_raw_error(error, None) is False
        formatted = _format_acp_error(error, [])
        assert "'claude-nonexistent-9' is not available on your account" in formatted
        assert "Retrying will not help" in formatted
        assert "Available to you" not in formatted
        # The same sentence without the token keeps the capacity-blip verdict.
        blip = dict(error, data=error["message"])
        assert _is_transient_raw_error(blip, []) is True
        assert "unavailable on the backend right now" in _format_acp_error(blip, [])
        # A served list that names the model outranks the token: the backend also
        # answers it for a served model whose config has not reached the region
        # yet, which clears on its own, so that frame keeps the retry.
        assert _is_transient_raw_error(error, ["claude-nonexistent-9", "auto"]) is True
        assert "Retrying will not help" not in _format_acp_error(
            error, ["claude-nonexistent-9", "auto"]
        )
        # The row carries the entitlement kind, so the card offers the picker and
        # Settings actions: the verdict is stamped on the error, not re-derived from
        # the served list, which on KAS is empty ("unknowable").
        from kiro_crew.acp.client import _raise_acp_error
        from kiro_crew.dashboard.chat_runner import _model_unentitled_meta
        from kiro_crew.dashboard.chat_utils import MODEL_UNENTITLED_KIND

        with pytest.raises(AcpError) as raised:
            _raise_acp_error(error, [], backend="kas")
        assert raised.value.unentitled is True
        assert _model_unentitled_meta(raised.value) == {"kind": MODEL_UNENTITLED_KIND}
        for frame, served in ((blip, []), (error, ["claude-nonexistent-9", "auto"])):
            with pytest.raises(AcpError) as raised:
                _raise_acp_error(frame, served, backend="kas")
            assert raised.value.unentitled is False
            assert _model_unentitled_meta(raised.value) is None

    def test_capacity_blip_drops_the_auto_step_where_auto_is_not_served(self):
        """The two capacity-blip messages share the "(2) set agent.model to
        'auto'" remedy. On a partition whose served list lacks ``auto`` that
        advice re-opens the circle the unentitled branch closes, so it is
        emitted only when ``auto`` is served or the list is unknown.
        """
        from kiro_crew.acp.client import _format_acp_error

        # Advertised model rejected = capacity blip, not entitlement.
        no_auto = ["claude-opus-4.8", "glm-5"]
        with_auto = ["claude-opus-4.8", "auto"]
        named = _format_acp_error(_MODEL_UNAVAILABLE, no_auto)
        assert "does not have access" not in named
        assert "set agent.model to 'auto'" not in named
        assert "(1) pick a different model in the model picker, or (2) wait" in named
        assert "set agent.model to 'auto'" in _format_acp_error(_MODEL_UNAVAILABLE, with_auto)
        # Unknown served list keeps the historical three-step advice.
        assert "set agent.model to 'auto'" in _format_acp_error(_MODEL_UNAVAILABLE, None)

        unnamed = dict(
            _MODEL_UNAVAILABLE, data="The model you've selected is temporarily unavailable."
        )
        assert "set agent.model to 'auto'" not in _format_acp_error(unnamed, no_auto)
        assert "set agent.model to 'auto'" in _format_acp_error(unnamed, with_auto)

    @pytest.mark.usefixtures("default_data_home")
    def test_auto_served_checks_agree_with_model_is_unusable(self):
        """Both 'is ``auto`` served?' call sites route through the canonical
        helper: feed mixed-case, whitespace-padded advertised lists and assert
        each site's verdict is exactly the helper's, so a change to
        advertised-list semantics lands once.
        """
        from kiro_crew.acp.client import (
            DEFAULT_MODEL,
            _auto_remedy,
            _format_acp_error,
            model_is_unusable,
        )

        for advertised in ([" Auto ", "claude-x"], ["CLAUDE-X"]):
            served = not model_is_unusable(DEFAULT_MODEL, advertised)
            # (a) _auto_remedy emits the "(2) set agent.model" step iff served.
            remedy = _auto_remedy(advertised)
            assert ("(2) set agent.model" in remedy) is served
            # (b) an unentitled non-auto id picks the "set it to 'auto'"
            # wording iff served ('claude-opus-4.8' is absent from both lists).
            formatted = _format_acp_error(_MODEL_UNAVAILABLE, advertised)
            assert "does not have access to model 'claude-opus-4.8'" in formatted
            assert (
                "agent.model to 'auto' in ~/.kiro/crew/config.json to let" in formatted
            ) is served


class TestConnectionErrorClassification:
    """Connection failures are transient, while credential failures win precedence."""

    @pytest.mark.parametrize(
        "text",
        [
            "fetch failed",
            "connect ECONNREFUSED 127.0.0.1:8484",
            "Connection error.",
            "socket hang up",
            "read ECONNRESET",
            "connect ETIMEDOUT 127.0.0.1:8484",
            "getaddrinfo EAI_AGAIN fleet-router",
            "write EPIPE",
        ],
    )
    def test_connection_failures_are_transient(self, text):
        from kiro_crew.acp.client import _is_transient_raw_error

        assert _is_transient_raw_error({"code": -32603, "message": text, "data": ""})

    def test_dns_resolution_failure_stays_terminal(self):
        from kiro_crew.acp.client import _is_transient_raw_error

        assert not _is_transient_raw_error(
            {"code": -32603, "message": "getaddrinfo ENOTFOUND fleet-router", "data": ""}
        )

    @pytest.mark.parametrize(
        "data",
        [
            "Monthly usage limit has been reached. connect ECONNREFUSED 127.0.0.1:8484",
            "AccessDeniedException after connect ETIMEDOUT 127.0.0.1:8484",
        ],
    )
    def test_terminal_branches_keep_precedence_over_connection(self, data):
        from kiro_crew.acp.client import _is_transient_raw_error

        assert not _is_transient_raw_error({"code": -32603, "message": "", "data": data})

    def test_formatted_connection_wording_classifies_via_fallback(self):
        from kiro_crew.acp.client import _format_acp_error
        from kiro_crew.llm_helpers import is_transient_backend_error

        formatted = _format_acp_error(
            {"code": -32603, "message": "connect ECONNREFUSED 127.0.0.1:8484", "data": ""}
        )

        assert "Could not reach the model backend" in formatted
        assert is_transient_backend_error(formatted)


class TestMalformedRequestReachesTheHandlePath:
    """The shared-runtime path must surface the structural-rejection guidance
    and carry a terminal verdict, mirroring TestNoRawDictInUserFacingError.

    The same payload cannot succeed on retry, so it must not be re-sent in a loop.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_malformed_request_is_actionable(self, driver):
        msg = str(await driver(_MALFORMED_REQUEST))

        # The dict repr and the JSON-RPC boilerplate are gone.
        assert "'code': -32603" not in msg
        assert "ACP error: {" not in msg
        assert "Internal error" not in msg
        # It names the failure class and the repair that works.
        assert "malformed" in msg.lower()
        assert "Start a new conversation" in msg
        # request_id survives for support correlation.
        assert "863ae6fe-de1d-4149-b3ff-6ee02d8d58a2" in msg

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_malformed_request_guidance_names_no_unknown_command(self, driver):
        """Every command the guidance names must exist on the reader's surface.

        The terminal text reaches users on any surface, so it may name only commands
        spelled the same everywhere; ``/chat new`` exists nowhere. Asserted as an absence
        so copy edits stay free.
        """
        msg = str(await driver(_MALFORMED_REQUEST))

        assert "/chat new" not in msg
        # The reset affordance survives as prose, so the guidance still tells the
        # user what to do -- deleting the wrong command must not delete the advice.
        assert "new conversation" in msg.lower()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_malformed_request_verdict_is_terminal(self, driver):
        """A structurally-rejected payload must not be re-sent by the ladder."""
        assert (await driver(_MALFORMED_REQUEST)).transient is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_malformed_request_is_tagged_structural_terminal(self, driver):
        """The exception carries the narrower structural fact, not just terminal.

        ``structural_terminal`` tells the auto-nudge loop to stop re-firing the context; a
        spent usage limit is terminal too, but a fresh context can succeed there.
        """
        assert (await driver(_MALFORMED_REQUEST)).structural_terminal is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_message_only_echo_is_not_tagged_structural(self, driver):
        """A malformed phrase echoed only in the JSON-RPC ``message`` (with a
        real transient fault in ``data``) must NOT be read as structural.

        Scoping the pattern to ``data`` is what keeps an unrelated 5xx from being
        stamped terminal-structural by an incidental echo in ``message`` -- the
        same scope the transient classifier and the formatter use.
        """
        echo = {
            "code": -32603,
            "message": "Improperly formed request",
            "data": "InternalServerError: the backend hiccupped",
        }
        exc = await driver(echo)
        assert exc.structural_terminal is False
        assert exc.transient is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_other_terminal_errors_are_not_structural(self, driver):
        """A spent usage limit is terminal but NOT structural: a fresh context
        can succeed once the allowance resets, so it must not carry the tag that
        stops a loop from ever re-firing."""
        usage = {
            "code": -32603,
            "message": "Internal error",
            "data": "You have reached your usage limit for this period.",
        }
        exc = await driver(usage)
        assert exc.transient is False
        assert exc.structural_terminal is False


class TestOversizedRequestReachesTheHandlePath:
    """kiro-cli's own oversized-request refusal is structural, like a malformed one.

    kiro-cli refuses without compacting and leaves history unchanged, so re-sending the
    same context fails every cycle; ``structural_terminal`` stops the auto-nudge loop.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_oversized_request_is_tagged_structural_terminal(self, driver):
        exc = await driver(_OVERSIZED_REQUEST)

        assert exc.transient is False
        assert exc.structural_terminal is True
        # Not an image-validator rejection: that tag drives a different recovery
        # (discarding the native conversation), which must not fire here.
        assert exc.image_format_unsupported is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_oversized_request_surfaces_the_providers_own_sentence(self, driver):
        """No curated copy: the refusal already names the remedy, so the user
        sees kiro-cli's words, not the raw dict and not a retry suggestion."""
        msg = str(await driver(_OVERSIZED_REQUEST))

        assert "'code': -32603" not in msg
        assert "Internal error" not in msg
        assert "too large to send" in msg
        assert "Remove or reduce the attached content" in msg

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_oversized_request_outranks_cooccurring_transient_wrapper(self, driver):
        """The sentence ends in "try again"; a retry hint or a 5xx wrapper riding
        along must not turn a size verdict into a momentary blip."""
        error = dict(
            _OVERSIZED_REQUEST,
            data=_OVERSIZED_REQUEST["data"] + " InternalServerError; please try again",
        )
        exc = await driver(error)

        assert exc.transient is False
        assert exc.structural_terminal is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_message_only_echo_is_not_tagged_oversized(self, driver):
        """Same ``data``-only scope as its siblings: the phrase carried only by
        the JSON-RPC ``message`` beside a real transient fault stays transient."""
        echo = {
            "code": -32603,
            "message": "This message is too large to send",
            "data": "InternalServerError: the backend hiccupped",
        }
        exc = await driver(echo)

        assert exc.structural_terminal is False
        assert exc.transient is True


# The frame a Claude-on-Bedrock backend answers with once the AWS credentials
# its process cached cannot be loaded any more (the credential helper rotated
# them underneath the long-lived process; a chat started fresh in the same
# window works). The kind arrives STRUCTURALLY in ``data`` -- the formatter's
# unknown-shape branch pastes the dict's repr onto the message, which is where
# the ``: {'errorKind': ...}`` tail in the transcript comes from.
_CLOUD_CREDENTIAL_ERROR = {
    "code": -32603,
    "message": (
        "Internal error: API Error: Could not load AWS credentials · "
        "Could not load credentials from any providers. Check or refresh "
        "your AWS credentials and try again."
    ),
    "data": {"errorKind": "cloud_credential_error"},
}


class TestCloudCredentialErrorNamesAFreshProcess:
    """A stale-credential answer must route the backend into a reload, not a retry.

    The live process has stale credentials, so ``credential_reload`` (from
    ``data.errorKind``) routes to the reset-and-reload path. Not ``auth_required``: its
    Kiro sign-in card would sign in the wrong identity.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_credential_frame_is_tagged_for_a_process_reload(self, driver):
        assert (await driver(_CLOUD_CREDENTIAL_ERROR)).credential_reload is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_credential_frame_verdict_is_terminal(self, driver):
        """A retry on the stuck process cannot succeed, so the verdict is pinned.

        Pinned rather than left to the classifier: the prose ends in "try
        again", and a future rewording that trips a retry-hint pattern must not
        point a retry ladder back at the process that cannot reload.
        """
        assert (await driver(_CLOUD_CREDENTIAL_ERROR)).transient is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_credential_frame_stays_terminal_when_the_prose_reads_as_a_retry(self, driver):
        """The pin is what holds the verdict: wording that trips the retry hint
        ("please try again") would read transient without it."""
        reworded = dict(
            _CLOUD_CREDENTIAL_ERROR,
            message="Internal error: Could not load AWS credentials. Please try again.",
        )
        exc = await driver(reworded)

        assert exc.credential_reload is True
        assert exc.transient is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_credential_frame_does_not_offer_the_kiro_sign_in_card(self, driver):
        """``auth_required`` stays unset: the Kiro sign-in card is not the fix.

        The harness (claude) signs in through its own credential helper, so the
        card would sign in the wrong thing (harness parity H6). The remedy this
        error names is a fresh process, carried by ``credential_reload``.
        """
        exc = await driver(_CLOUD_CREDENTIAL_ERROR)

        assert exc.auth_required is False
        assert exc.credential_reload is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_credential_frame_carries_no_other_tag(self, driver):
        """The answer is none of the other tagged families.

        Not structural-terminal (a fresh process CAN succeed, so a new context
        is not the problem) and not a connection failure (the network path
        answered; the provider rejection came back on it).
        """
        exc = await driver(_CLOUD_CREDENTIAL_ERROR)

        assert exc.structural_terminal is False
        assert not exc.connection_failure

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_credential_frame_keeps_the_providers_remedy_prose(self, driver):
        """The provider's own sentence survives formatting (redaction aside)."""
        assert "Could not load AWS credentials" in str(await driver(_CLOUD_CREDENTIAL_ERROR))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_unknown_error_kind_is_not_tagged(self, driver):
        """Only the named kind tags the error: the generic ``unknown`` kind the
        adapter puts on a plain 500 (see the ``_RE_5XX_HINT`` note) must stay
        untagged, or every opaquely-wrapped blip would recycle the backend."""
        exc = await driver(
            {"code": -32603, "message": "Internal error", "data": {"errorKind": "unknown"}}
        )

        assert exc.credential_reload is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_kind_name_in_prose_is_not_read(self, driver):
        """The tag reads the STRUCTURED field, never the message or a stringified
        ``data``: the formatter pastes a string ``data`` verbatim into the user
        text, so a repr or prose mention there must not stamp the tag."""
        as_prose = {
            "code": -32603,
            "message": "Internal error",
            "data": (
                "API Error: Could not load AWS credentials · Check or refresh "
                "your AWS credentials and try again.: {'errorKind': "
                "'cloud_credential_error'}"
            ),
        }
        exc = await driver(as_prose)

        assert exc.credential_reload is False

    @pytest.mark.asyncio
    async def test_no_data_field_at_all_is_not_tagged(self):
        from kiro_crew.acp.client import AcpError
        from kiro_crew.acp.transport_errors import _raise_acp_error

        with pytest.raises(AcpError) as ei:
            _raise_acp_error({"code": -32603, "message": "Internal error"})
        assert ei.value.credential_reload is False

    @pytest.mark.asyncio
    async def test_non_dict_error_object_is_not_tagged(self):
        """A raise site handed a bare string (no frame at all) stays untagged."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.acp.transport_errors import _raise_acp_error

        with pytest.raises(AcpError) as ei:
            _raise_acp_error("the transport died")
        assert ei.value.credential_reload is False


# claude-agent-acp 0.107.0's answer for a session it does not hold: the ACP SDK's
# ``RequestError.sessionNotFound`` (its ``dist/v1/acp-agent.js`` prompt handler).
_UNKNOWN_SESSION = {
    "code": -32002,
    "message": "Resource not found",
    "data": {"sessionId": "sess-1"},
}
# 0.94.0's answer to a ``session/load`` of an id it cannot find: the SDK's generic
# ``RequestError.resourceNotFound``, the same code with a ``uri``.
_RESOURCE_NOT_FOUND = {"code": -32002, "message": "Resource not found", "data": {"uri": "sess-1"}}


class TestUnknownSessionFrameIsALostSession:
    """The SDK's unknown-session frame takes the lost-session recovery.

    Its prose is "Resource not found", so the "session not found" text match never
    sees it; the tag is read from the frame's code and ``data.sessionId``.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_unknown_session_frame_is_a_lost_session(self, driver):
        assert acp_error_is_session_not_found(await driver(_UNKNOWN_SESSION)) is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("driver", [_raise_via_wait, _raise_via_dispatch])
    async def test_resource_not_found_for_a_uri_is_not(self, driver):
        assert acp_error_is_session_not_found(await driver(_RESOURCE_NOT_FOUND)) is False
