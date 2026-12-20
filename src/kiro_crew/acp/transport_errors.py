"""The ACP error taxonomy and the classification of harness failures.

Defines ``AcpError`` and its subclasses, and turns what a harness reports -- a JSON-RPC
error frame, its stderr, a compaction-failure payload -- into the exception, the
retry verdict and the user-facing message both ACP transports raise. The patterns
and the retry verdict are module-level in ``transport_errors_classification``, so the
message a user reads and the retry decision the transports make are always taken from
one reading of the same text. This module is a mirror facade over that module and
``transport_errors_model`` (:mod:`kiro_crew._facade_mirror`).

``kiro_crew.acp.client`` re-exports every name defined here.
"""

from __future__ import annotations

import asyncio
import functools
import importlib as _importlib
import logging
import re
import sys as _sys
from typing import TYPE_CHECKING, Any, Sequence

from kiro_crew import _facade_mirror, kiro_cli
from kiro_crew.acp import user_rate_limit_errors as _url
from kiro_crew.acp.compaction_errors import (  # noqa: F401 - re-exported via this module's facade
    _COMPACTION_DETAIL_KEYS,
    _COMPACTION_DETAIL_MAX_CHARS,
    _COMPACTION_DETAIL_PLACEHOLDERS,
    _COMPACTION_TRANSIENT_MARKERS,
    _COMPACTION_WALK_MAX_DEPTH,
    _walk_compaction_payload,
    compaction_failure_detail,
    compaction_failure_is_transient,
)
from kiro_crew.acp.delegate_launch_signatures import (  # noqa: F401 - re-exported
    DELEGATE_LAUNCH_FAILURE_MESSAGE,
    KIRO_CLI_TOO_OLD_MESSAGE,
    KIRO_CLI_TOO_OLD_TERMINAL_MESSAGE,
    delegate_launch_failure_message,
    is_delegate_launch_failure_output,
)
from kiro_crew.acp.error_frames import raw_error_detail
from kiro_crew.acp.image_dimension_wedge import (
    format_many_image_dimension_message,
    is_many_image_dimension,
)
from kiro_crew.acp.image_input_unsupported import (
    format_model_image_input_message,
    is_model_image_input_unsupported,
)
from kiro_crew.acp.kas_gateway_errors import kas_gateway_error
from kiro_crew.acp.malformed_request_errors import (
    _RE_MALFORMED_REQUEST,
    ADAPTER_INVALID_JSON_BODY_TEXT,
    is_adapter_invalid_json_body,
)
from kiro_crew.acp.model_registry_errors import (
    MODEL_REGISTRY_UNAVAILABLE_TEXT,
    is_model_registry_unavailable,
)
from kiro_crew.acp.oversized_request_errors import (
    _RE_ADAPTER_INPUT_TOO_LONG,
    _RE_OVERSIZED_REQUEST,
    _is_request_size_exceeded,
)
from kiro_crew.acp.proxy_refusal import (  # noqa: F401 - re-exported
    PROXY_REFUSAL_TEXT,
    _is_proxy_refusal,
    _proxy_refusal_line,
    drop_proxy_refusal_lines,
)
from kiro_crew.acp.registration_throttle import (  # noqa: F401 - re-exported
    _RE_REGISTRATION_FAILED,
    _RE_REGISTRATION_THROTTLE_MARK,
    is_registration_throttle_output,
    registration_throttle_line,
)
from kiro_crew.acp.runtime_models import (
    DEFAULT_MODEL,
    advertised_model_ids,
    model_is_unusable,
    resolve_pin_spelling_on,
)
from kiro_crew.acp.structured_error_data import (
    _RE_KAS_NETWORK_ERROR,
    CREDENTIALS_REFUSED_TEXT,
    OVERSIZE_REPLY_DATA,
    UNEXPLAINED_INTERNAL_ERROR_TEXT,
    _error_kind_from_frame,
    frame_is_unknown_session,
    frame_names_authentication_failure,
    is_unexplained_internal_error,
    provider_data_text,
    structured_data_prose,
)
from kiro_crew.acp.thinking_binding_errors import (
    _is_thinking_binding_mismatch,
    _is_tools_list_refusal,
)
from kiro_crew.acp.transport_errors_classification import (  # noqa: F401 - re-exported
    _5XX_SEP,
    _RE_5XX_HINT,
    _RE_5XX_NAMED,
    _RE_5XX_STATUS,
    _RE_AUTH,
    _RE_AUTH_STATUS,
    _RE_CONNECTION,
    _RE_CONNECTOR_FAILURE,
    _RE_CONTEXT_WINDOW_OVERFLOW,
    _RE_GENERATE_FAILED,
    _RE_IMAGE_FORMAT_UNSUPPORTED,
    _RE_INVALID_BEARER,
    _RE_PROCESS_FAILED,
    _RE_SESSION_EXPIRED,
    _RE_THROTTLE_GENERIC,
    _RE_THROTTLE_NAMED,
    _RE_USAGE_LIMIT,
    PROVIDER_ERROR_AUTH,
    PROVIDER_ERROR_CONNECTION,
    PROVIDER_ERROR_CREDENTIAL_PROPAGATION,
    PROVIDER_ERROR_HTTP_5XX,
    PROVIDER_ERROR_MALFORMED_REQUEST,
    PROVIDER_ERROR_MODEL_UNAVAILABLE,
    PROVIDER_ERROR_SESSION_EXPIRED,
    PROVIDER_ERROR_THROTTLE,
    PROVIDER_ERROR_UNKNOWN,
    PROVIDER_ERROR_USAGE_LIMIT,
    ProviderErrorClass,
    _is_session_expired,
    _is_transient_raw_error,
    _throttle_match,
    classify_provider_error,
    is_auth_failure_output,
)
from kiro_crew.acp.transport_errors_model import (  # noqa: F401 - re-exported via this module's facade
    _RE_INVALID_MODEL_ID,
    _RE_MODEL_TEMP_UNAVAILABLE,
    _RE_MODEL_UNAVAILABLE,
    _auto_remedy,
    _model_is_unentitled,
    _rejected_model_from_error,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_HOST_AUTH_CALLBACK,
    ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
)
from kiro_crew.acp.usage_limit_window import is_kiro_limit as _is_kiro_limit
from kiro_crew.acp.user_rate_limit_errors import (
    USER_RATE_LIMIT_TEXT,
    is_user_rate_limit,
    note_user_rate_limit,
)
from kiro_crew.agent_sdk import host_auth
from kiro_crew.credential_errors import is_credential_propagation_delay
from kiro_crew.limit_reset import parse_limit_reset
from kiro_crew.sandbox import (
    LAUNCHER_EXIT_PREFIXES,
    SANDBOX_LAYER_CREW,
    SANDBOX_LAYER_HARNESS,
    corroborate_launcher_refusal,
    launcher_refusal,
    sandbox_init_remediation,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.usage_limit_pause import request_usage_refresh

# Logged under the ACP client's name: these are the client's diagnostics, and operator
# log filters and level settings key on that name.
logger = logging.getLogger("kiro_crew.acp.client")


class AcpError(Exception):
    """Base ACP error.

    ``transient`` carries the retry-eligibility verdict computed from the RAW
    JSON-RPC error at raise time (see :func:`_is_transient_raw_error`), so the
    retry layer (``llm_helpers``, ``chat_runner``) decides retryability
    independently of how :func:`_format_acp_error` words the user-facing
    message. ``None`` means "unclassified" — callers fall back to
    string-matching the formatted message.

    ``code`` is the raw JSON-RPC error code when the failure came back as an
    error frame (``-32602`` Invalid params, ``-32601`` Method not found, ...),
    else ``None``. Carried as data so a caller can classify a rejection by code
    instead of parsing the redacted message: a codex session dies at startup on
    a bare ``{"code": -32602, "message": "Invalid params"}`` with no ``data``,
    which no message match can tell from a protocol error.
    """

    def __init__(
        self,
        *args: object,
        transient: bool | None = None,
        code: int | None = None,
        user_worded: bool = False,
    ) -> None:
        super().__init__(*args)
        self.transient = transient
        self.code = code
        # Whether Kiro Crew wrote this message for a person to read: a curated
        # formatter branch, or a raise site with fixed recovery wording. False
        # for the formatter's fallback, which passes the provider's own text or
        # the raw error dict through. A surface that shows backend errors to a
        # chat audience keys on this, not on ``transient``, which is a retry
        # verdict and is set on the fallback too.
        self.user_worded = user_worded
        # Reactive-fallback metadata, set by :func:`_raise_acp_error` when a
        # prompt-time error names a rejected model (so run_bg_oneliner can retry
        # once with a served model). Guarded so AcpModelUnavailable — which sets
        # ``advertised`` BEFORE calling super().__init__ — is not clobbered.
        if not hasattr(self, "rejected_model"):
            self.rejected_model: str | None = None
        if not hasattr(self, "advertised"):
            self.advertised: list[str] = []
        if not hasattr(self, "unentitled"):
            self.unentitled: bool = False
        # Sign-in failure tags, set by :func:`_raise_acp_error` from a session-expiry or
        # rejected-credential frame: ``sign_in_needed`` (every harness) fails the task
        # row as auth unread; ``auth_required`` (signs in through Crew) offers the Kiro
        # card, ``kiro_cli_sign_in`` (the Kiro CLI harness) kiro-cli's sign-in commands.
        self.sign_in_needed = self.auth_required = self.kiro_cli_sign_in = False
        # The sign-in could not be renewed now but was not refused, so none of the three
        # tags above is set (``agent_sdk.kas_machine.raise_turn_error``).
        self.sign_in_not_renewed: bool = False
        # The organization's own network or key rule kept Kiro from the sign-in, so none of
        # the three tags above is set (``agent_sdk.kas_machine.raise_turn_error``).
        self.organization_blocked: bool = False
        # Spent-allowance tag, set by :func:`_raise_acp_error` when the raw
        # frame is a usage-limit answer ("The monthly usage limit has been
        # reached"), so the dashboard's error row can offer a route that needs
        # no inference where one exists (the feature-request form) instead of a
        # retry that reproduces the rejection. Terminal like ``auth_required``
        # and, like it, decided from the raw frame rather than the prose.
        self.usage_limit: bool = False
        # When that limit opens again (epoch seconds), read from the provider's own
        # "resets ..." clause at raise time. ``None`` when the frame names no clause
        # :func:`kiro_crew.limit_reset.parse_limit_reset` reads.
        self.usage_limit_reset_at: float | None = None
        # Whether that limit is Kiro's own (``acp/usage_limit_window.py``): its reset
        # may then come from the next GetUsageLimits reading's spent window.
        self.kiro_usage_limit: bool = False
        # Structural-rejection tag, set by :func:`_raise_acp_error` when the raw
        # frame says the request shape is deterministic: malformed request, or
        # an unsupported image already embedded in the conversation. Unlike a
        # transient backend fault, re-sending the identical context reproduces
        # either rejection. ``transient`` already carries the retry-layer verdict
        # for the SAME frame (False); this is the narrower fact a self-driving
        # caller uses to stop re-firing the same context. A spent usage limit or
        # an unentitled model are also terminal, but a new context can succeed,
        # so they are not structural terminality.
        self.structural_terminal: bool = False
        # Narrow structural subtype for a model-window rejection. Higher layers
        # inspect the flag instead of importing another ACP exception across
        # their architecture boundary.
        self.context_overflow: bool = False
        # Structural subtype for a request the model service could not parse
        # (``malformed_request_errors``): like an overflow, only a fresh
        # conversation seeded from the transcript's text gets past it.
        self.malformed_request: bool = False
        # Whether this error happened while STARTING a session rather than on a
        # prompt or another request. The twin of
        # ``AcpRequestTimeout.session_start_failed`` on the runtime path: the two
        # exception families share no base, so a self-driving caller reads the
        # fact with ``getattr`` and both halves must spell it the same way. Only
        # the raise sites that know the method set it True.
        self.session_start_failed: bool = False
        # _start_exit_error confirmed that the child exited without a client kill.
        self.startup_process_exit: bool = False
        # Whether the kiro-cli binary was not found, so no process was spawned.
        # The twin of ``AcpKiroCliMissing.kiro_cli_missing`` on the runtime
        # path, read with ``getattr`` for the same reason as the tag above. Only
        # the dedicated client's not-found raise sets it True.
        self.kiro_cli_missing: bool = False
        # Narrow structural subtype used by the dashboard to distinguish a bad
        # current attachment from an unsupported image retained in native
        # history. Set only from the raw provider data field.
        self.image_format_unsupported: bool = False
        # Narrow structural subtype for the provider's many-image PIXEL cap: an
        # image already in native history exceeds 2000px on its longest edge.
        # Distinct from ``image_format_unsupported`` and ``context_overflow``
        # because its fix is distinct -- the oversized images can be downscaled
        # in the transcript in place (``session_image_repair``), losing no turns.
        # The dashboard reads this flag to offer "Repair images and resume"
        # instead of Resume. Set only from the raw provider data field.
        self.image_dimension_wedge: bool = False
        # Whether a TRANSIENT failure is the network path to the provider
        # (dispatch failure, connection reset or refused, DNS, TLS, connect
        # timeout) rather than a provider answer such as a 5xx or a throttle.
        # Decided from the raw frame by :func:`_raise_acp_error`, so the retry
        # layer never parses the user-facing card wording.
        # ``None`` means unclassified: readers fall back to the message text.
        self.connection_failure: bool | None = None
        # Whether a TRANSIENT failure is the provider throttling (429, "Too many requests",
        # ThrottlingException), from the raw frame like ``connection_failure``. The ladder
        # waits longer for it and rewinds the failed prompt. ``None`` means unclassified.
        self.throttle: bool | None = None
        self.server_error: bool | None = None  # a TRANSIENT provider 5xx, same rules
        self.user_rate_limit: bool = False  # a throttle on Kiro's per-user limit (every model)
        # The same throttle from Kiro CLI or KAS, the backends the request limit gate
        # paces (``request_limit_gate.paces``). Another backend's frame never sets it.
        self.user_rate_limit_gated: bool = False
        self.model_unavailable: bool = False  # TRANSIENT capacity/rollout refusal: offer the picker
        # Set by :func:`_raise_acp_error` when the frame's ``data`` names
        # ``errorKind: cloud_credential_error``: the process cached credentials
        # it cannot reload, so the remedy is a fresh process, not a retry.
        # ``llm_helpers.acp_error_is_session_not_found`` routes it down the
        # reset-and-reload-once path a dropped session takes.
        self.credential_reload: bool = False
        # Set by ``acp.kas_refused_sign_in``: Kiro refused the prompt while Crew's sign-in
        # is valid, so no sign-in fixes it and none of the sign-in tags above is set.
        self.signed_in_refused: bool = False
        # Set with it when the chosen Kiro profile was deleted.
        self.kiro_profile_gone: bool = False
        # Set from the raw frame when the backend holds no session under the id it
        # was asked for (``structured_error_data.frame_is_unknown_session``); the
        # same reset-and-reload-once path as a "Session not found" answer.
        self.session_unknown: bool = False
        # The provider-failure text the harness sent as a reply just before this
        # error, redacted, which ``acp.failure_text_hold`` moved here; "" when none.
        self.harness_failure_text: str = ""
        # The AWS exception name of a credential rejection (``ExpiredTokenException``),
        # set by :func:`_raise_acp_error` from the raw frame, so a caller compares a code.
        self.auth_error_code: str = ""
        # Redacted harness frame behind curated wording; see error_frames.raw_error_detail.
        self.raw_detail: str = ""
        # The ``data.errorType`` of a KAS model-gateway error, whose text is KAS's and
        # the gateway's, so no text rule may read it (``acp/kas_gateway_errors.py``).
        self.kas_gateway_error: str = ""


class AcpTimeoutError(AcpError):
    """Prompt timed out."""

    def __init__(self, partial_output: str = "", *, message: str = "ACP prompt timed out"):
        self.partial_output = partial_output
        super().__init__(message)


class AcpPermissionNeeded(AcpError):  # noqa: N818
    """Tool approval required."""

    def __init__(self, prompt: str, response_so_far: str = ""):
        self.prompt = prompt
        self.response_so_far = response_so_far
        super().__init__("Permission needed")


class AcpProcessDied(AcpError):  # noqa: N818
    """kiro-cli process exited unexpectedly.

    ``ambiguous_delivery`` is True when the death followed a request-frame drain
    stall: the frame had already been handed to the transport, so a kiro-cli that
    merely paused reading could still consume it after the death is raised. The
    recovery path must then NOT replay the prompt verbatim (that would run its
    tools a second time) -- it resumes from restored conversation state instead,
    the same choice it makes once a turn has emitted output. A write that never
    reached the transport (a lock-phase stall, a broken pipe before the write)
    leaves this False: the replay is the frame's first and only delivery.
    An ambiguous death is never transient: a retry ladder that re-sends on a
    transient verdict would replay exactly the prompt that may have run, so the
    verdict is pinned False rather than left to the message's wording.

    ``scope_start_refused`` is the client's twin of ``AcpRuntimeDead``'s: the
    process exited during scope admission while the user manager was not up
    (``acp.user_manager_exit``), and ``user_manager_starting`` that the manager was
    still starting then. Set only by the client's ``_admit_scope``.
    """

    scope_start_refused = False
    user_manager_starting = False

    def __init__(self, *args: object, ambiguous_delivery: bool = False, **kwargs: object) -> None:
        # Forward transient/code to AcpError so AcpRegistrationRateLimited (which
        # subclasses this and passes transient=True) keeps working.
        if ambiguous_delivery:
            kwargs["transient"] = False
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.ambiguous_delivery = ambiguous_delivery


class AcpAuthRequired(AcpError):  # noqa: N818
    """The harness is not authenticated — the user must sign in again.

    Non-retryable: respawning the process hits the same wall, so callers must
    surface the actionable message and skip the retry ladder rather than
    reset-and-requeue the turn.

    ``backend`` decides whose sign-in fixes it. A harness that authenticates through
    Crew's identity (``ACP_BACKENDS_HOST_AUTH_CALLBACK``, harness parity H6) is tagged
    ``auth_required``, so the dashboard offers the Kiro sign-in card; the Kiro CLI
    harness ``kiro_cli_sign_in``, so the row shows kiro-cli's sign-in commands; any
    other keeps a plain error carrying that harness's own remedy.
    """

    def __init__(self, message: str = "", *, backend: str = "") -> None:
        super().__init__(message)
        self.backend = backend
        self.auth_required = backend in ACP_BACKENDS_HOST_AUTH_CALLBACK
        self.kiro_cli_sign_in = backend == ACP_BACKEND_KIRO


class AcpSandboxInitFailed(AcpError):  # noqa: N818
    """An OS sandbox refused to initialize, so the agent child never started.

    Non-retryable, for the reason :class:`AcpAuthRequired` and
    :class:`AcpToolGateUnroutable` are: the refusal is a property of the host and
    its configuration, so the respawn the reconnect ladder would make hits the
    same wall, and every attempt costs a spawn plus a teardown before reporting
    the same thing. ``transient`` is fixed ``False`` so the retry ladders that
    read the verdict off the exception (``llm_helpers.acp_error_is_transient``,
    and through it every consumer from the dashboard turn to a cron tick) stop on
    the first one without any of them matching on wording.

    A DISTINCT type rather than a flag on ``AcpProcessDied``, because the two
    answer different questions. ``AcpProcessDied`` says the child is gone and
    leaves whether to resubmit the turn to its own classification; this says the
    child cannot be started at all until a human changes something.

    The message names which of the two isolation layers wrapped the spawn and what
    to do about it, and ``corroborated`` decides how far that goes: the switch that
    turns a layer OFF is emitted only when a TRUSTED run reached that verdict, never
    on the strength of the dead child's own stderr -- see
    :func:`sandbox.sandbox_init_remediation`.

    Deliberately NOT an automatic downgrade to an unconfined spawn. Falling back
    to no isolation on a sandbox failure is refused by design -- it would turn a
    broken host into a silently unsandboxed agent -- so the useful thing this can
    do is fail fast and say which layer to look at, loudly.
    """

    def __init__(self, *, layer: str, detail: str = "", corroborated: bool = False) -> None:
        # Layer and remedy are LOCALS folded into the message, not attributes: the
        # message is what an operator and every error surface read, and a
        # structured field with no reader is a promise nobody keeps.
        remediation = sandbox_init_remediation(layer, corroborated=corroborated)
        # ``detail`` is the child's own stderr, already redacted by the caller
        # that captured it (both transports redact before retaining: the text is
        # untrusted subprocess output that can echo a token, and this message
        # reaches a session card, the security event log, and a cron job's
        # persisted last_error).
        said = f" -- {detail}" if detail.strip() else ""
        super().__init__(
            f"the {layer} sandbox failed to initialize, so the agent process could "
            f"not start{said}. {remediation}",
            transient=False,
        )


class AcpDelegateLaunchFailed(AcpError):  # noqa: N818
    """The ``kiro-cli-chat`` delegate failed to launch, so the agent child never started.

    Non-retryable, for the reason :class:`AcpSandboxInitFailed` is: a stale or
    version-skewed Kiro CLI install reproduces on every respawn, so the reconnect
    ladder would only pay a spawn and a teardown to report the same wall.

    A DISTINCT ``AcpError`` subclass, deliberately NOT an ``AcpProcessDied``: the
    chat surfaces dispatch process deaths by TYPE into their respawn-and-requeue
    arms without reading ``transient``, so an ``AcpProcessDied`` here would loop
    into "Connection lost -- retrying..." and end at "Session stuck" instead of
    ever showing the install repair. As a plain non-transient ``AcpError`` it
    takes their terminal error arm, which shows this fixed, curated message
    (``user_worded``).

    Deliberately NOT tagged ``session_start_failed``, as
    :class:`AcpSandboxInitFailed` is not: that tag renders the start-failure
    card, whose Resume and repeat-start "restart the gateway" affordances cannot
    fix an install and would contradict the repair this message names.

    The message is one of the curated texts :func:`delegate_launch_failure_message`
    picks from the child's stderr: the install repair by default, or the update
    remedy when the CLI rejected the ``--auth-method`` option because it is too
    old (:data:`KIRO_CLI_TOO_OLD_MESSAGE`, or :data:`KIRO_CLI_TOO_OLD_TERMINAL_MESSAGE`
    where no dashboard latched the Kiro CLI check). Never the child's own text.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message or DELEGATE_LAUNCH_FAILURE_MESSAGE, transient=False, user_worded=True
        )


async def delegate_launch_failed(message: str | None) -> AcpDelegateLaunchFailed:
    """The delegate-launch error for the curated *message*, latching a too-old CLI.

    The one build site both ACP transports call. A too-old CLI latches the Kiro CLI
    check (``mark_registered_cli_too_old``), and its error names the dashboard's
    Update Kiro CLI button only when the latch is set, so the button will show;
    otherwise it names ``kiro-cli update``.
    """
    if message == KIRO_CLI_TOO_OLD_MESSAGE:
        # circular import: the prerequisite service sits above the ACP layer.
        from kiro_crew.kiro_prerequisite import mark_registered_cli_too_old

        if not await mark_registered_cli_too_old():
            message = KIRO_CLI_TOO_OLD_TERMINAL_MESSAGE
    return AcpDelegateLaunchFailed(message)


class AcpRegistrationRateLimited(AcpProcessDied):  # noqa: N818
    """The runtime died after its dynamic registration was throttled (HTTP 429).

    A SUBCLASS of :class:`AcpProcessDied`, because the process IS gone and every
    existing death handler must keep treating it as a death; the narrower fact is
    WHY: the child's registration calls were rate-limited by the endpoint, which
    is a transient property of the endpoint's capacity, not of this host or this
    request. ``transient`` is fixed True so the retry ladders that read the
    verdict off the exception (``llm_helpers.acp_error_is_transient``, and
    through it the sub-agent run loop and ``stream_and_collect``) retry with
    their existing bounded backoff instead of surfacing a terminal generic
    death. Replay SAFETY stays where it already lives: every consumer's
    zero-activity gate decides between a verbatim replay and a continue, so this
    classification never widens what a retry may re-run.

    The message carries ONE retained cause rather than the full stderr tail: the
    throttle prints the identical line on every attempt, and five copies of it
    behind a death summary is the repetitive wall this type exists to replace.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=True)


class AcpToolGateUnroutable(AcpError):  # noqa: N818
    """The harness's tool calls would not reach Kiro Crew's PreToolUse gate.

    Non-retryable, and a DISTINCT type from the transport errors around it: the
    condition is a configuration fact, so a respawn re-reads the same answer and
    refuses again while consuming a reconnect budget meant for transport faults.

    Wraps :class:`kiro_crew.acp_tool_gate.ToolGateUnroutable`, which cannot
    subclass ``AcpError`` itself -- it lives in a LEAF module that must not import
    this one (import cycle, and a forbidden-root edge for the SDK boundary gate).
    Branchless callers keep degrading through their generic ``AcpError`` handling.
    """


class AcpSideConfinementRefused(AcpToolGateUnroutable):  # noqa: N818
    """A side or thread session was refused because its confinement is unproved.

    An opencode plugin or custom tool could shadow a read-only built-in, so the
    side or thread session must not start. Non-retryable like its parent: the
    configuration must change before a retry can run. The thread turn maps it to
    its actionable confinement message rather than the generic failure text.
    """


class AcpHeldProjectConfig(AcpError):  # noqa: N818
    """A held opencode / MiMo folder whose project config would run code is not started.

    Non-retryable, and a DISTINCT type from the transport errors around it: the refusal
    is a configuration fact (the folder is held and has a code dir), so a respawn reaches
    the same ``resolve_spawn`` decision and refuses identically -- paying a second sandbox
    preflight, version probe, digest and git scan to report the same thing. ``ensure_ready``
    gives it its own arm (like :class:`AcpNoModelProvider`) so the refused start runs once,
    not twice. Carries the user-worded reason the dashboard card / channel reply shows.
    """


class PiGateExtensionTampered(AcpError):  # noqa: N818
    """The shipped gate extension's bytes do not match the digest this build pinned.

    Raised before any harness child is started: a gate whose code is not the code
    this build was tested with is not a gate, whatever its probe command says.
    """


class AcpConversationBindingMismatch(AcpError):  # noqa: N818
    """Preserved thinking belongs to a different conversation prefix.

    The provider rejected the request before generation and its own text names
    the stored native conversation as the problem. Retrying the same ACP session
    resends the same incompatible history, so ``transient`` is always False; a
    caller may recover only by dropping that native conversation.

    Deliberately narrower than a generic invalid thinking signature: a tampered or
    undecryptable signature does not say it is bound to another conversation and
    stays a terminal :class:`AcpError`.
    """


class AcpModelUnavailable(AcpError):  # noqa: N818
    """An explicitly requested model is not available to this account.

    A DISTINCT type because the semantics differ from every other ``set_model``
    failure. The generic ones ("the call didn't land") are legitimately handled
    by tearing the session down and cold-starting. This one means "the request
    itself is invalid, and no amount of restarting changes that" — falling back
    to a reset would destroy a live conversation and then quietly land on a
    different model, reporting success. Callers must surface it (4xx / user
    error), not recover from it.

    Non-retryable: ``transient`` is fixed False, since no retry earns an
    entitlement.
    """

    def __init__(
        self,
        model_id: str,
        advertised: Sequence[str] | None = None,
        *,
        advertised_but_refused: bool = False,
        backend: str,
    ) -> None:
        self.model_id = model_id
        self.advertised = list(advertised or [])
        usable = ", ".join(self.advertised) if self.advertised else "none advertised"
        # The identity hint is CONDITIONAL by construction ("if you expected") and
        # names only a read-only probe. A user genuinely on a free tier is
        # correctly served by the first sentence and should not be nudged toward
        # re-authenticating, so this must never read as an instruction to log out:
        # `whoami` answers "which tier am I actually on" for the user who signed in
        # to the wrong one, and merely confirms the situation for everyone else.
        if advertised_but_refused:
            # The adapter ADVERTISED this id and then refused it, on a harness
            # whose advertised list IS its entitlement: that is a spelling gap
            # between the list and the switch channel (a codex
            # ``<model>[<effort>]`` pair its ``model`` option does not take), not
            # an entitlement verdict. Pointing the user at their sign-in here
            # would send them to fix an account that is fine.
            #
            # The CALLER decides, because "advertised implies entitled" is a
            # per-harness fact that holds only for
            # ``ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS`` members. Read off
            # ``model_id in advertised`` alone it also fires for a harness that
            # advertises models an account cannot run, and tells a user on the
            # wrong tier their account is fine.
            super().__init__(
                f"The adapter advertised the model {model_id!r} but refused to "
                f"switch to it. This is a mismatch inside the adapter, not an "
                f"account restriction; try another entry from the list or restart "
                f"the session. Available models: {usable}.",
                transient=False,
                user_worded=True,
            )
            return
        # The hint is for every harness that signs in through the host kiro-cli
        # identity store (kiro itself and KAS, spawned as ``kiro-cli acp
        # --auth-method cli``): there `kiro-cli whoami` names the account whose
        # entitlement the advertised list reflects. ``host_auth`` owns that fact,
        # so a backend's own string is not the test.
        if not host_auth.signs_in_separately(backend):
            super().__init__(
                f"The model {model_id!r} is not available on your account. "
                f"Available models: {usable}. "
                f"If you expected this model to be included in your plan, check which "
                f"account you are signed in as with `kiro-cli whoami` — a Builder ID "
                f"sign-in carries a different entitlement than organization SSO.",
                transient=False,
                user_worded=True,
            )
            return
        # The sign-in advice above is about the host kiro-cli identity store:
        # `kiro-cli whoami` and Builder ID versus organization SSO mean nothing to
        # a harness that signs in separately, and there a miss is as likely a
        # catalog spelling as an entitlement. Say only what is known. "Does the
        # list carry this id" is the shared predicate's question, asked here only
        # when there IS a list: its empty-set answer is "allow", which would read
        # as "advertised" against "none advertised".
        if self.advertised and not model_is_unusable(model_id, self.advertised):
            detail = (
                f"The {backend} adapter refused to switch to the model "
                f"{model_id!r}, which it advertises; it may not be available to "
                f"the account this session uses."
            )
        else:
            detail = (
                f"The model {model_id!r} is not among the models this {backend} "
                f"session advertises."
            )
        super().__init__(f"{detail} Available models: {usable}.", transient=False, user_worded=True)

    @classmethod
    def for_recorded_refusal(
        cls, model_id: str, available_models: object, *, backend: str
    ) -> AcpModelUnavailable:
        """The error for a pick that a non-strict apply recorded as refused.

        Callers outside the ACP layer hold only the provider's raw
        ``available_models()`` entries and the backend name. The wording verdict
        (the advertised ids, and whether a pair-id harness's list serves the bare
        id) is computed here, so those callers need no ACP model helpers.
        """
        advertised = advertised_model_ids(available_models)
        return cls(
            model_id,
            advertised,
            backend=backend,
            advertised_but_refused=(
                backend in ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS
                and bool(resolve_pin_spelling_on(model_id, advertised, backend=backend))
            ),
        )


class AcpPromptBusy(AcpError):  # noqa: N818
    """A prompt is already in progress on this session.

    The backend still has an in-flight prompt (tool stall, timeout, or race
    between messages). Callers should reset the session so the next message
    cold-starts cleanly.
    """


# Named by the path callers import them from: an error chain renders each raised class
# as ``module.qualname`` (``subagent._describe_exception``), and that text reaches the
# Subagents panel and tracebacks, so this module's name must not leak into it.
for _raised in (
    AcpError,
    AcpTimeoutError,
    AcpPermissionNeeded,
    AcpProcessDied,
    AcpAuthRequired,
    AcpSandboxInitFailed,
    AcpDelegateLaunchFailed,
    AcpRegistrationRateLimited,
    AcpToolGateUnroutable,
    AcpSideConfinementRefused,
    PiGateExtensionTampered,
    AcpModelUnavailable,
    AcpPromptBusy,
):
    _raised.__module__ = "kiro_crew.acp.client"
del _raised


# An OS sandbox that refused to initialize, read off the dead child's stderr.
# Detected during spawn/init for the same reason `is_auth_failure_output` is: the
# condition is DETERMINISTIC, so the respawn the reconnect ladder is about to make
# reproduces it exactly, and the operator gets a generic "process exited" card
# several failed attempts later instead of the one line that names the fix.
#
# Anchored on a sandbox token in every alternative, deliberately. The failure
# arrives as a three-line burst whose other two lines are a bare spawn error
# (``Failed to spawn child process`` / ``Invalid argument (os error 22)``) and a
# bare errno (``Operation not permitted``) -- neither is sandbox-specific, both
# are ordinary output for a missing binary, a bad interpreter or a denied
# credential file, and matching either alone would latch a PERMANENT verdict onto
# a class of deaths a respawn legitimately fixes. Whichever layer refused prints a
# sandbox token of its own, so requiring one costs no coverage:
#
# * ``sandbox initialization failed`` / ``sandbox_apply`` -- Seatbelt's own
#   refusal, printed by whichever process called it (the harness's internal
#   sandbox, or ``sandbox-exec`` under Crew's wrap).
# * ``sandbox-exec:`` -- the macOS wrapper Crew's own seatbelt path execs.
# * Crew's Linux namespace launcher refusing after the spawn, classified by
#   :func:`sandbox.launcher_refusal` rather than by its prefixes. The prefixes
#   alone are the WRONG test: that function deliberately answers ``None`` for
#   launcher lines that are not sandbox failures at all, and two of them are
#   actively retryable -- ``FATAL ... did not publish`` is a failed parent/child
#   pipe handshake it classifies as ``transient`` (it self-heals on the next
#   spawn), and the hardlinked-credential refusal means the sandbox WORKED and
#   found host state it must not paper over. Only its ``no_backend`` kind -- the
#   host cannot build the sandbox -- is this signature. Classified per LINE
#   because that function returns on its first matching line, so a hardlink line
#   above a real ``unshare`` refusal would otherwise hide it.
#
# The EMITTER does not identify the responsible LAYER, which is why the raise site
# supplies that separately -- see :func:`sandbox_init_failure`. A harness sandbox
# nested inside Crew's wrap fails with the harness's own wording while the layer
# to turn off is Crew's.
_RE_SANDBOX_INIT_FAILURE = re.compile(
    r"sandbox\s+initialization\s+failed|\bsandbox_apply\b|^\s*sandbox-exec:",
    re.IGNORECASE | re.MULTILINE,
)


def is_sandbox_init_failure_output(haystack: str) -> bool:
    """True when *haystack* (a child's stderr) carries an OS-sandbox init refusal.

    Shared by both ACP transports -- ``AcpClient`` reads its own stderr ring
    buffer, ``AcpRuntime`` latches per line at its drain -- so the two cannot come
    to disagree about what the signature IS, the same anti-drift reason
    :func:`is_auth_failure_output` is one function.
    """
    if _RE_SANDBOX_INIT_FAILURE.search(haystack):
        return True
    for line in haystack.splitlines():
        if not line.strip().startswith(LAUNCHER_EXIT_PREFIXES):
            continue
        classified = launcher_refusal(line)
        if classified is not None and classified[0] == "no_backend":
            return True
    return False


async def sandbox_init_failure(
    detail: str,
    *,
    crew_wrap: bool,
    mode: str = "",
    extra_hidden_dirs: tuple[str, ...] = (),
    corroboration_output: str = "",
) -> "AcpSandboxInitFailed":
    """Build the classified error for a spawn an OS sandbox refused.

    *crew_wrap* is the one fact the stderr cannot carry: WHICH layer wrapped the
    spawn. Callers read it from the argv their own wrap returned
    (:func:`sandbox.wrapped_by_crew_sandbox`) rather than from the signature,
    because a harness sandbox nested inside Crew's wrap prints the harness's
    wording while the layer the operator must change is Crew's -- the field
    reports this exists for were resolved by Crew's own switch, on stderr that
    named the harness. When Crew's wrap is NOT in the chain the harness's own
    sandbox is the only one left. Two layers, no third state: a spawn with neither
    cannot produce this signature at all.

    ASYNC because of the second question, which is the one that decides whether the
    message may hand out a disable switch: does a TRUSTED run agree that the layer
    refuses on this host? ``corroborate_launcher_refusal`` answers it by re-running
    the real launcher around a trusted no-op, whose stderr no child wrote -- and it
    blocks on a subprocess, so it goes off the loop exactly as the first-run gate
    runs it. It answers ``None`` off Linux and for output carrying no launcher line,
    and ``transient`` for a failed launcher readiness handshake; only its
    ``no_backend`` verdict -- the host cannot build the sandbox -- corroborates.

    *extra_hidden_dirs* is the refused spawn's own mask set so the trusted run
    exercises the same mounts. Omitting it can only make the trusted run refuse
    LESS, which withholds the switch rather than handing it out wrongly -- the safe
    direction for a default.

    *corroboration_output* is the stderr to CLASSIFY, separate from *detail* which
    is the stderr to SHOW, because the two need different shapes. The launcher's
    refusal is recognised per LINE, and a caller whose display string folds the tail
    onto one line behind a summary prefix (the shared runtime's ``death_summary()``
    does exactly that) would present nothing a line test can match -- corroboration
    would silently never run and the switch would never be reachable. Defaults to
    *detail*, which is the right answer for a caller holding the raw tail.
    """
    layer = SANDBOX_LAYER_CREW if crew_wrap else SANDBOX_LAYER_HARNESS
    corroborated = False
    to_classify = corroboration_output or detail
    if launcher_refusal(to_classify) is not None:
        verdict = await asyncio.to_thread(
            functools.partial(
                corroborate_launcher_refusal,
                to_classify,
                mode=mode or "strict",
                extra_hidden_dirs=extra_hidden_dirs,
            )
        )
        # ``no_backend`` ONLY. The same function answers ``("transient", ...)``
        # for a failed launcher readiness handshake, which says nothing about the
        # host and self-heals on the next spawn, so treating it as corroborated
        # would hand out the disable switch for a condition that fixes itself.
        # The identical test the signature detector applies to a launcher line,
        # for the identical reason.
        corroborated = verdict is not None and verdict[0] == "no_backend"
    return AcpSandboxInitFailed(layer=layer, detail=detail, corroborated=corroborated)


async def sandbox_init_failure_for_runtime(runtime: Any) -> "AcpSandboxInitFailed | None":
    """The classified error when *runtime* observed a sandbox refusal, else ``None``.

    ONE function for the three sites that translate a shared-runtime STARTUP
    failure, so they cannot answer this differently. All three are in
    ``providers/acp_runtime_start.py`` -- the first ``spawn()``, the resume respawn, and
    ``create_session()`` -- and each already restates the auth translation inline.
    A third restatement of THIS one is how one startup path ends up classifying
    what another does not, which is the shape that let the shared-runtime startup
    miss the latch entirely in the first place.

    Three and not four: the per-turn death translation reads no latch, because the
    latch is spent when ``initialize`` completes and a live session exists only
    after that.

    Duck-typed rather than annotated against ``AcpRuntime``: this module is below
    the runtime in the import order and cannot name it.

    Settles the stderr drain FIRST, and that is not a nicety. The latch is written
    by the drain task, while the death that brings a caller here is discovered on
    the stdout side and fails the pending ``initialize`` synchronously -- so both
    are runnable at once and a straight read can see ``False`` for a line already
    in the pipe. That is the ordinary shape of a real refusal, not a corner: the
    child writes its signature and closes stdout together. Bounded, and swallowing
    everything except a cancel of the caller (see :meth:`AcpRuntime.settle_stderr`).
    Because every caller asks this BEFORE the auth translation, the settle covers
    that read too.
    """
    await runtime.settle_stderr()
    if not runtime.saw_sandbox_init_failure():
        return None
    # The retained summary already carries the redacted stderr tail; it is empty
    # on a restricted session, where the latch still fires and the remedy is what
    # matters.
    return await sandbox_init_failure(
        runtime.death_summary() or "",
        crew_wrap=runtime.sandbox_wrapped_by_crew,
        mode=runtime.sandbox_mode,
        extra_hidden_dirs=runtime.sandbox_hidden_dirs,
        # The retained summary is what an operator READS -- one line, the tail
        # folded behind a returncode prefix. Corroboration needs the lines
        # themselves, so it gets them separately; passing the summary would leave
        # the launcher's own refusal unrecognisable and the trusted run unmade.
        corroboration_output=runtime.redacted_stderr_tail(),
    )


def registration_rate_limited_error(base: str, cause: str) -> "AcpRegistrationRateLimited":
    """Build the typed error for a death whose evidence shows a registration throttle.

    ONE composer for every translation site (the shared-runtime ``_died``, the
    provider's ``_translate_dead``, the direct client's own death paths), so the
    guidance and the one-retained-cause shape cannot drift apart. *base* is the
    site's own death context; *cause* is the single matched stderr line, already
    redacted by whichever reader captured it.
    """
    return AcpRegistrationRateLimited(
        f"{base} — dynamic registration was rate-limited by the endpoint "
        f"(HTTP 429); this is endpoint throttling, not a crash — retry later. "
        f"Cause: {cause}"
    )


# A concurrent in-flight prompt on the session, in kiro-cli's words and in goose's
# (-32602 "session already has active run `<id>`" for a prompt sent while its run is
# live). Read by the user-facing formatter below and by `_raise_acp_error`'s
# AcpPromptBusy classification. One pattern, but two haystacks: the formatter scopes
# to the provider `data` field while the classifier also searches the JSON-RPC
# `message`, so an echo carried only by `message` raises AcpPromptBusy under the
# unrecognised-shape text.
_PROMPT_BUSY_RE = re.compile(r"already in progress|session already has active run", re.IGNORECASE)

# kiro-cli's envelope for a failure that happened mid-stream. The text after the
# colon is the provider's own message — the same words the CLI prints in a
# terminal — so it is what a user needs to see.
_RE_STREAM_ENVELOPE = re.compile(
    r"^\s*Encountered an error in the response stream:\s*", re.IGNORECASE
)
# Trailing "(request_id: ...)" is stripped from the detail because every branch
# re-appends it via req_id_suffix; leaving it would print the id twice. It takes
# every spelling the suffix reader takes ("(Request ID: ...)" included). The
# pattern starts at the "(": with a leading `\s*` each character of a whitespace
# run was a start that rescanned the rest of the run. `_provider_detail` strips
# the whitespace left in front of the suffix.
_RE_TRAILING_REQ_ID = re.compile(
    r"\(request(?:_|\s+)id\s*[:=]\s*[0-9a-fA-F-]+\)\s*$", re.IGNORECASE
)


def _provider_detail(data: str) -> str:
    """The provider's own error text, unwrapped from kiro-cli's stream envelope.

    Returns "" when *data* carries nothing worth showing. Used by the
    unknown-shape fallback so an unrecognised provider failure surfaces its real
    message (CLI parity) instead of a ``repr`` of the JSON-RPC dict. Recognised
    failure modes keep their curated guidance and do not call this.
    """
    detail = _RE_STREAM_ENVELOPE.sub("", str(data or "")).strip()
    detail = _RE_TRAILING_REQ_ID.sub("", detail).strip()
    return detail


def _format_acp_error(
    error: object,
    available_models: Sequence[str] | None = None,
    *,
    backend: str = "",
) -> str:
    """Format a JSON-RPC error from the ACP backend into actionable user text.

    See :func:`_format_acp_error_worded`, which also reports whether the text
    came from a curated branch.
    """
    return _format_acp_error_worded(error, available_models, backend=backend)[0]


def _format_acp_error_worded(
    error: object,
    available_models: Sequence[str] | None = None,
    *,
    backend: str = "",
) -> tuple[str, bool]:
    """Format a JSON-RPC error, and say whether a curated branch worded it.

    The flag is False only for the fallback below, which shows the provider's own
    message or the raw error dict. Every other branch writes fixed recovery text.

    The ACP backend (kiro-cli or claude-agent-acp) surfaces upstream Bedrock
    failures as JSON-RPC ``error`` objects with shape
    ``{"code": int, "message": str, "data": str}``.  The ``data`` field
    typically contains the raw provider error string and a request_id.

    For known failure modes (model unavailable, throttling, auth) we rewrite
    the message into concrete recovery steps.  For everything else we fall
    back to the previous behaviour ``"Prompt error: <raw dict>"`` so we don't
    swallow new error shapes.

    The provider request_id is preserved in every variant so that operators
    can correlate against support tickets and Bedrock logs.

    Security: the ``data`` field originates from upstream and may contain
    credential patterns or exfiltration URLs (especially in the fallback
    path that echoes the raw dict).  The return value is therefore passed
    through ``redact_credentials`` and ``redact_exfiltration_urls`` before
    being raised to the dashboard / Slack / CLI surfaces.
    """
    worded = True
    if isinstance(error, dict) and error.get("data") == OVERSIZE_REPLY_DATA:
        formatted = str(error.get("message", "") or "")  # wire can send it: redact below
    elif isinstance(error, dict):
        data = provider_data_text(error)  # a structured `data` reads its prose from `message`
        prose = structured_data_prose(error)
        message = str(error.get("message", "") or "")
        haystack = f"{data} {message}"

        req_id_match = re.search(
            r"request(?:_|\s+)id\s*[:=]\s*([0-9a-fA-F-]+)", data, re.IGNORECASE
        )
        req_id_suffix = f" (request_id: {req_id_match.group(1)})" if req_id_match else ""

        # Entitlement failure: this account was never offered the model, so the
        # capacity/rollout advice below would be actively misleading (there is
        # nothing to wait for). Checked FIRST because upstream uses the same
        # string for both cases.
        unentitled = _model_is_unentitled(data, available_models)
        if unentitled:
            from kiro_crew.config.paths import data_home_display

            config_file = data_home_display("config.json")
            usable = [m.strip() for m in (available_models or []) if m and m.strip()]
            # Cap the list: an account with many models would otherwise bury the
            # message, and the picker shows the full set anyway.
            shown = ", ".join(usable[:8])
            more = f" (+{len(usable) - 8} more)" if len(usable) > 8 else ""
            if not usable:
                # KAS named the cause without a served list to offer: the model
                # is not one this account is served, whether hidden from a picker
                # or not, misspelled or retired. Name it and the two places a
                # pin lives; the picker already shows what can be chosen.
                formatted = (
                    f"The model '{unentitled}' is not available on your account. Pick another "
                    "model in the model picker for this session, and change the default model "
                    f"under Settings → Chat (agent.model in {config_file}) or the agent's own "
                    f"model if it is set to '{unentitled}'. Retrying will not help.{req_id_suffix}"
                )
            elif unentitled.strip().lower() == DEFAULT_MODEL:
                # The rejected id IS the "let the backend choose" sentinel: some
                # partitions do not serve it, so the usual "set agent.model to
                # 'auto'" advice would send the user in a circle. Every layer
                # that can name a model (session picker, per-agent pin, the
                # global default under Settings -> Chat) has to move off it.
                # The CAUSE is not named: the served list looks the same for a
                # regional partition and a plan/tier exclusion, so the message
                # states only what the evidence supports — not on this account.
                # The same row reaches the CLI, subagents and messaging
                # channels, where there is no picker and no Settings page, so
                # the config.json spelling of the default is named too.
                formatted = (
                    f"Your account does not have access to model '{unentitled}' — "
                    f"the automatic model choice is not available on your account. "
                    f"Available to you: {shown}{more}. Pick one of these in the "
                    f"model picker for this session, and change the default model "
                    f"under Settings → Chat (agent.model in {config_file}) "
                    f"so new sessions do not start on 'auto' again. Retrying will "
                    f"not help."
                    f"{req_id_suffix}"
                )
            elif not model_is_unusable(DEFAULT_MODEL, available_models):
                # Same two-step shape as the branches around it (the error card
                # says "do both" under every entitlement row): the picker fixes
                # this session, the default stops the next one -- and here
                # 'auto' is served, so it is the natural value for the default.
                formatted = (
                    f"Your account does not have access to model '{unentitled}'. "
                    f"Available to you: {shown}{more}. Pick one of these in the "
                    f"model picker for this session, and change the default model "
                    f"under Settings → Chat if it is set to '{unentitled}' — set "
                    f"agent.model to 'auto' in {config_file} to let the "
                    f"backend choose a model your plan includes. Retrying will not help."
                    f"{req_id_suffix}"
                )
            else:
                # A pinned model rejected on a partition that does not serve
                # ``auto`` either: recommending ``auto`` here would re-open the
                # circle the branch above closes, so only the picker is offered.
                formatted = (
                    f"Your account does not have access to model '{unentitled}'. Available to you: "
                    f"{shown}{more}. Pick one in the model picker for this session, and change the "
                    f"default model under Settings → Chat (agent.model in {config_file}) if it is "
                    f"set to '{unentitled}'. Retrying will not help.{req_id_suffix}"
                )
        # Bedrock model alias resolved to a version that is currently
        # unavailable (capacity throttle, region rollout in progress,
        # deprecated, etc.).
        elif _RE_USAGE_LIMIT.search(haystack) or _is_kiro_limit(error, backend):
            # Plan allowance exhausted. Quote the provider's own sentence rather
            # than paraphrasing it: it is the authoritative statement of WHICH
            # limit was hit, and the CLI shows exactly this, so the dashboard
            # matching it means the two surfaces cannot tell different stories.
            _limit_detail = _provider_detail(prose or data)
            # The provider sentence has no trailing period, so add one before
            # appending guidance or the two run together as one sentence.
            if _limit_detail and _limit_detail[-1] not in ".!?":
                _limit_detail += "."
            formatted = (
                f"{_limit_detail} Retrying will not help until the limit resets. "
                f"Check your plan's usage allowance, or switch to a model or "
                f"account tier with remaining capacity."
                f"{req_id_suffix}"
            )
        elif _RE_CONTEXT_WINDOW_OVERFLOW.search(data):
            # The provider rejected the whole envelope it was sent. The formatter
            # is surface-blind: it cannot tell a first turn from a later one, so
            # it names neither and gives both remedies. Retrying on this native
            # session reproduces the failure either way; only the caller knows
            # which cause applies.
            formatted = (
                "The agent context exceeded the model window. "
                "Retrying on the same model session will not help. In an established "
                "conversation the accumulated history no longer fits, so start a fresh "
                "session; in a fresh session the always-loaded agent resources and "
                "tools already fill the window, so reduce them."
                f"{req_id_suffix}"
            )
        elif is_adapter_invalid_json_body(message):
            formatted = f"{ADAPTER_INVALID_JSON_BODY_TEXT}{req_id_suffix}"
        elif _RE_ADAPTER_INPUT_TOO_LONG.search(message):
            # The provider's sentence first (it is what the CLI prints), then
            # the fix. Surface-blind like its kiro-cli sibling above: it names
            # no dashboard control, only the remedy every surface has.
            formatted = (
                "This chat is too big for the model to read in one request (Input is "
                "too long), often because it holds many images such as screenshots. "
                "Retrying or switching models will not help. Start a fresh session."
                f"{req_id_suffix}"
            )
        elif is_many_image_dimension(data):
            # The provider's many-image PIXEL cap (>2000px on an image already in
            # history). Surface-blind like its image siblings; the harness-specific
            # remedy is built in image_dimension_wedge.
            formatted = format_many_image_dimension_message(backend, req_id_suffix)
        elif is_model_image_input_unsupported(data):
            # A text-only model refused an image in the request; the message
            # is built in image_input_unsupported.
            formatted = format_model_image_input_message(data, req_id_suffix)
        elif _RE_IMAGE_FORMAT_UNSUPPORTED.search(data):
            # Deterministic image rejection. A new attachment can be repaired by
            # the sender; an image retained in native history needs a fresh
            # conversation. The formatter is surface-blind, so it names no
            # dashboard-only command.
            formatted = (
                "The model could not process an image in this conversation. "
                "Retrying the unchanged conversation will fail again. If this "
                "turn attached the image, remove it or re-encode it as PNG or "
                "JPEG; otherwise start a new conversation so retained image "
                "data is not replayed."
                f"{req_id_suffix}"
            )
        elif _RE_MODEL_UNAVAILABLE.search(data):
            model = str(_RE_MODEL_UNAVAILABLE.search(data).group(1))  # type: ignore[union-attr]
            formatted = (
                f"Model '{model}' is unavailable on the backend right now "
                f"(capacity throttle or region rollout). Try: (1) pick a "
                f"different model in the model picker, {_auto_remedy(available_models)}"
                f"wait a minute and retry."
                f"{req_id_suffix}"
            )
        elif _RE_MODEL_TEMP_UNAVAILABLE.search(data):
            # Same capacity/rollout rejection as above in kiro-cli >= 2.16
            # wording, which names no model. Rewritten for the same reasons as
            # its named sibling: the provider's advice quotes the '/model' TUI
            # command, which does nothing in the dashboard, Slack, or a cron —
            # and the "is unavailable on the backend" prose keeps the
            # _TRANSIENT_MARKERS string fallback recognising it for free.
            formatted = (
                f"The selected model is unavailable on the backend right now "
                f"(capacity throttle or region rollout). Try: (1) pick a "
                f"different model in the model picker, {_auto_remedy(available_models)}"
                f"wait a minute and retry."
                f"{req_id_suffix}"
            )
        elif is_user_rate_limit(haystack):  # per user, not per model: no switch advice
            formatted = USER_RATE_LIMIT_TEXT + req_id_suffix
        elif _throttle_match(haystack):
            # Throttle / rate limit (usage and user-rate limits checked above).
            # Worded by backend: only kiro-cli reaches the model through Bedrock,
            # so only it names Bedrock (POSITIVE identity, AGENTS.md "Harness
            # parity"). "throttling" keeps the llm_helpers "throttl" marker.
            subject = "Bedrock" if backend == ACP_BACKEND_KIRO else "The model provider"
            formatted = (
                f"{subject} is throttling requests. Try: (1) wait a few seconds "
                "and retry, or (2) switch to a different model in the picker."
                f"{req_id_suffix}"
            )
        elif is_credential_propagation_delay(haystack):
            # Not-yet-propagated credential (see is_credential_propagation_delay).
            # Ahead of the Bedrock-auth and session-expiry branches, which match
            # the same frame and would tell the operator to re-authenticate a
            # credential that is already valid. Names "credential-propagation
            # delay" because llm_helpers._TRANSIENT_MARKERS keys on that phrase,
            # so the string-fallback classifier recognises this wording too.
            formatted = (
                "The AWS credential was rejected as invalid — usually a transient IAM "
                "credential-propagation delay right after a credential is minted, in "
                "which case the same credential works within a few seconds. Retry in a "
                "moment; if it keeps failing the access key itself is invalid (deleted, "
                "rotated, or mistyped) — refresh your AWS credentials."
                f"{req_id_suffix}"
            )
        elif host_auth.reports_hidden_aws_profile(backend, haystack) or (
            _RE_AUTH.search(haystack) and host_auth.bedrock_auth_remedy(backend)
        ):
            formatted = host_auth.bedrock_auth_remedy(backend) + req_id_suffix
        elif _RE_AUTH.search(haystack):
            # Bedrock auth failure — almost always missing/expired AWS
            # credentials.
            formatted = (
                "Bedrock authentication failed. Refresh your AWS credentials "
                "(e.g. re-run your SSO/login or 'aws sso login'), then retry. If "
                "the failure persists, check that the configured AWS profile has "
                "Bedrock InvokeModel access."
                f"{req_id_suffix}"
            )
        elif frame_names_authentication_failure(error):
            # The provider named the refused credential: its own prose is the remedy.
            detail = str(error.get("message", "") or "").removeprefix("Internal error: ")
            formatted = CREDENTIALS_REFUSED_TEXT.format(detail=detail) + req_id_suffix
        elif _is_session_expired(haystack):
            # Session expiry (401/403, or prose saying as much) — distinct from
            # the Bedrock credential errors above. Switching models cannot
            # succeed, so the message must not suggest it.
            #
            # The sign-in half comes from the harness's own declaration: which
            # command re-authenticates is a per-harness fact. This arm HAS
            # evidence -- a 401/403 or prose saying the session expired -- so it
            # takes the signed-out message, which is allowed to assert the state;
            # the standing caveat the panel renders unprobed is not.
            #
            # An empty *backend* resolves to the kiro declaration, because the
            # kiro id IS the empty string. That is correct rather than a fallback:
            # a caller reaching here with no backend in hand is on the shared
            # runtime, whose harnesses are the two on the host identity store.
            # The model-switch verdict stays hard-coded -- that is this arm's own
            # finding about the error, not sign-in advice.
            #
            # No "Your session has expired." lead: these signals also fire for a
            # host that was never signed in, and the signed-out message is true
            # in both cases.
            formatted = (
                f"{host_auth.signed_out_message(backend)} "
                "Switching models will not help — this is a sign-in issue, not "
                "a backend error."
                f"{req_id_suffix}"
            )
        elif is_model_registry_unavailable(error.get("data")):
            formatted = MODEL_REGISTRY_UNAVAILABLE_TEXT + req_id_suffix
        elif _is_proxy_refusal(haystack):
            # A proxy between this computer and the backend refused the request.
            # Signing in again cannot help, so this does not take the sign-in arm.
            formatted = PROXY_REFUSAL_TEXT + req_id_suffix
        elif _RE_CONNECTION.search(haystack) or _RE_CONNECTOR_FAILURE.search(haystack):
            formatted = (
                "Could not reach the model backend (connection refused, reset, "
                "or timed out). Retry in a moment. If it keeps happening, check "
                "that the backend endpoint is up and listening."
                f"{req_id_suffix}"
            )
        elif (
            _RE_5XX_NAMED.search(haystack)
            or _RE_5XX_STATUS.search(haystack)
            # A KAS network error's own sentence carries the hint too, and keeps it.
            or (_RE_5XX_HINT.search(haystack) and not _RE_KAS_NETWORK_ERROR.search(haystack))
        ):
            # Transient backend 5xx — Bedrock/Codewhisperer surfaces a
            # momentary InternalServerError (often wrapped in a
            # CodewhispererChatResponseStream ServiceError with a
            # "please try again" hint). Distinct from throttling: a server-side
            # blip, not a rate limit, so retry first. One that persists can be the
            # selected model's capacity, which another model does not share.
            #
            # Match the combined `data + message` haystack so a 5xx token in
            # either field is caught. Scanning `message` is safe
            # here precisely because we require a real transient *token* (named
            # exception, a 50[0234]/529 status after HTTP/status/API Error:, or a retry hint):
            # -32603's canonical message is literally "Internal error", which
            # carries no such token, so a bare uncaught -32603 (malformed-
            # request, context-length, deterministic backend bug) still falls
            # through to the unknown-shape branch rather than being mis-told to
            # retry a condition that will never succeed. A bare numeric like
            # "max_tokens 500" is likewise not a status code and won't match.
            formatted = (
                "The model backend hit a transient error (HTTP 5xx). This is "
                "usually momentary — retry in a moment. If it keeps happening, "
                "switch to a different model in the picker."
                f"{req_id_suffix}"
            )
        elif _RE_GENERATE_FAILED.search(data):
            # kiro-cli's generic pre-stream generation failure ("Kiro failed
            # to generate a response"): the backend call died before a
            # response stream existed, so there is no request_id and no error
            # class. Almost always a momentary model capacity / rollout blip
            # — same guidance as the 5xx branch. Kept as its own branch (not
            # folded into _RE_5XX_HINT) because it matches `data` only, so a
            # stray phrase echo in the JSON-RPC `message` can't flip an
            # otherwise-terminal error to transient.
            formatted = (
                "The model failed to generate a response (transient error — the "
                "backend call died before streaming started, usually a momentary "
                "capacity blip). Retry in a moment; if it keeps happening, switch "
                "to a different model in the picker."
                f"{req_id_suffix}"
            )
        elif _RE_PROCESS_FAILED.search(data):
            # kiro-cli's sibling wrapper ("The service failed to process the
            # request (request_id: ...)"): the backend call failed after the
            # turn was under way, so a request_id exists but no error class.
            # Same momentary-blip guidance as the branch above, scoped to
            # `data` for the same reason. The phrase is kept in the rewrite so
            # the string classifier in llm_helpers matches either form.
            formatted = (
                "The model backend failed to process the request (transient error, "
                "usually a momentary capacity blip). Retry in a moment; if it keeps "
                "happening, switch to a different model in the picker."
                f"{req_id_suffix}"
            )
        elif _RE_MALFORMED_REQUEST.search(data):
            # Structural rejection: the backend refused the payload
            # because of its shape, not a momentary fault. Retrying the same
            # payload will be rejected identically, and so is `/compact`: the
            # engine summarizes by sending the model the same stored history and
            # tool list (its text-only fallback runs on a context-limit error
            # only), so only a new conversation drops whatever in the
            # accumulated context tripped the parser. Kept plain and
            # non-alarmist, matching the other branches. Matched against `data`
            # only via the shared _RE_MALFORMED_REQUEST, so a phrase echo in the
            # JSON-RPC `message` can't flip an unrelated error into this branch.
            #
            # The reset is prose, not a command, because this formatter does not
            # know which surface renders its output and the reset command differs
            # per surface -- see docs/system-specs/common/error-handling.md.
            formatted = (
                "The request was rejected as malformed. This is a structural "
                "problem with the request, so retrying it as-is will not help, "
                "and neither will `/compact`: it sends the same conversation to "
                "be summarized. Start a new conversation."
                f"{req_id_suffix}"
            )
        elif _PROMPT_BUSY_RE.search(data):
            # The backend still has an in-flight prompt on this session.
            # This means a previous turn didn't complete cleanly (tool stall,
            # timeout, or race between messages). The session will auto-recover
            # on the next attempt once the stale turn expires.
            #
            # Names no command, for the reason given in the malformed-request
            # branch above: this formatter is surface-blind. Telling the user to
            # "send `!restart`" would be wrong three ways -- it is a Slack-only
            # bang alias, it is owner-gated even there, and it restarts the
            # GATEWAY rather than the session. It is also unnecessary: the
            # handlers reset and re-queue on AcpPromptBusy by themselves (see
            # _on_acp_retryable in dashboard/chat_turn/acp_recovery.py).
            formatted = (
                "I'm still processing a previous request. Please wait a moment "
                "and try again; it clears on its own once the stale turn "
                "expires. If it persists, start a new conversation."
            )
        elif host_auth.reports_signed_out(backend, haystack):
            # The harness's OWN words for "no provider / no key", declared per
            # harness in ``host_auth``. Without this the answer fell through to the
            # branch below and reached the user as a raw -32603 frame that names
            # no fix; the declared message names the one that works.
            formatted = f"{host_auth.signed_out_message(backend)}{req_id_suffix}"
        elif is_unexplained_internal_error(error):
            formatted = UNEXPLAINED_INTERNAL_ERROR_TEXT
        else:
            worded = False
            # Unrecognised failure mode. Show the PROVIDER'S OWN message when
            # there is one — it is the true error, and the same words the CLI
            # prints, so the two surfaces agree. This is the path every provider
            # failure without a curated branch above takes; an over-broad 5xx
            # match would swallow such an error and report a momentary blip, so
            # the real cause would never reach the user at all.
            #
            # Falls back to the raw dict only when there is no usable detail
            # (empty/odd data), so a genuinely opaque shape still loses nothing.
            # Redaction below scrubs any embedded secrets either way.
            _detail = _provider_detail(prose or data)
            if _detail:
                # Keep the JSON-RPC `message` too when it carries signal. For
                # -32603 it is the fixed boilerplate "Internal error" (pure
                # noise next to the provider text), but other codes use it as
                # the actual summary, and dropping it there would lose the only
                # description the error has.
                _summary = "" if message.strip().lower() == "internal error" else message.strip()
                if _summary and _summary.lower() not in _detail.lower():
                    formatted = f"{_summary}: {_detail}{req_id_suffix}"
                else:
                    formatted = f"{_detail}{req_id_suffix}"
            else:
                formatted = f"Prompt error: {error}"
    else:
        worded = False
        formatted = f"Prompt error: {error}"

    # Defense-in-depth: scrub any credentials or suspicious exfiltration URLs
    # that may have been embedded in the upstream provider response before
    # the message reaches dashboard / Slack / CLI surfaces.
    redacted, url_warnings = redact_exfiltration_urls(formatted)
    redacted, cred_warnings = redact_credentials(redacted)
    if url_warnings or cred_warnings:
        # Log so security review can spot when an upstream provider is
        # echoing sensitive content back. The warning lists are bounded
        # (one entry per match) and intentionally do NOT include the matched
        # values themselves — those have already been redacted.
        logger.warning(
            "ACP error contained sensitive content (scrubbed before raise): "
            "%d suspicious url(s), %d credential pattern(s)",
            len(url_warnings),
            len(cred_warnings),
        )
    return redacted, worded


# ---------------------------------------------------------------------------
def _raise_acp_error(
    error: object,
    available_models: Sequence[str] | None = None,
    *,
    backend: str = "",
) -> None:
    """Format and raise the appropriate :class:`AcpError` for *error*.

    Delegates formatting to ``_format_acp_error``. Prompt-busy uses
    ``AcpPromptBusy``; other failures use ``AcpError`` and receive any
    structural, model, auth, or usage tags from their raw frame.

    *available_models* is passed to BOTH the formatter and the transient
    classifier so a model-rejection's wording and its retry verdict are decided
    from the same evidence.

    *backend* only reaches the formatter, where an auth-expiry needs the failing
    harness's own sign-in message. It defaults to empty, which is the KIRO id
    rather than a sentinel: a caller with no backend in reach is on the shared
    runtime, and both harnesses there resolve tokens from kiro-cli's own store,
    so kiro's message is the right answer for it. The retry verdict does not
    depend on it.

    A KAS model-gateway error skips all of this and raises in KAS's own words
    (``acp/kas_gateway_errors.py``).
    """
    gateway_error = kas_gateway_error(error)
    if gateway_error is not None:
        _url.count_gateway_limit(error, backend)
        raise gateway_error
    formatted, worded = _format_acp_error_worded(error, available_models, backend=backend)
    kiro_limit = _is_kiro_limit(error, backend)
    # Detect prompt-busy from the raw error (before formatting rewrites it)
    raw_data = ""
    if isinstance(error, dict):
        raw_data = f"{error.get('data', '')} {error.get('message', '')}"
    # Curated wording hides the provider's text; keep the frame for the log.
    raw_detail = raw_error_detail(error) if worded else ""
    if _PROMPT_BUSY_RE.search(raw_data):
        busy = AcpPromptBusy(formatted, user_worded=worded)
        busy.raw_detail = raw_detail
        raise busy
    # A binding mismatch changes only the exception TYPE and its retry verdict;
    # it is built here, not raised early, so the tags below still read the frame.
    err: AcpError
    if _is_thinking_binding_mismatch(error):
        err = AcpConversationBindingMismatch(formatted, transient=False, user_worded=worded)
        # The two harnesses whose spawn reads the never-defer list, named one by one.
        if backend in (ACP_BACKEND_KIRO, ACP_BACKEND_KAS) and _is_tools_list_refusal(error):
            # The refusal the never-defer floor exists to prevent, on an engine
            # the floor let through. Remembered before the caller's one rebuild,
            # so that rebuild and every later spawn send the full tool list.
            kiro_cli.note_tools_list_refusal()
            logger.warning(
                "A request was refused because a deferred tool load changed its "
                "tools list; Kiro Crew's own MCP servers stay out of Tool Search "
                "deferral until this process restarts"
            )
    else:
        err = AcpError(
            formatted,
            # A Kiro limit the shared pattern misses is as terminal as one it matches.
            transient=not kiro_limit and _is_transient_raw_error(error, available_models),
            user_worded=worded,
        )
    err.raw_detail = raw_detail
    # Tag a network-path drop so the interactive retry ladder can wait out a
    # short outage instead of spending the fixed provider-error budget. Only a
    # transient verdict qualifies, so a terminal frame never becomes waitable.
    _frame_kind = classify_provider_error(raw_data).kind
    err.connection_failure = bool(err.transient) and _frame_kind == PROVIDER_ERROR_CONNECTION
    err.throttle = bool(err.transient) and _frame_kind == PROVIDER_ERROR_THROTTLE
    err.server_error = bool(err.transient) and _frame_kind == PROVIDER_ERROR_HTTP_5XX
    verdict = classify_provider_error(raw_data)
    err.auth_error_code = verdict.matched if verdict.kind == PROVIDER_ERROR_AUTH else ""
    # Tag deterministic STRUCTURAL rejections so self-driving callers stop resending
    # identical context. Data-scoped: a phrase echoed only in JSON-RPC ``message``
    # cannot stamp an unrelated error, except the anchored overflow sentences below. Covers
    # context overflow (kiro-cli's window, the claude adapter's input-too-long,
    # the model service's request size cap), malformed request, image validation
    # failure, the many-image pixel-dimension cap, and kiro-cli's own refusal of a request
    # it could not shrink to fit -- each reproduced exactly by re-sending the same context.
    raw_data_field = provider_data_text(error)  # the same field the verdict above read
    raw_message_field = str(error.get("message", "") or "") if isinstance(error, dict) else ""
    _data_kind = classify_provider_error(raw_data, data=raw_data_field).kind
    err.model_unavailable = bool(err.transient) and _data_kind == PROVIDER_ERROR_MODEL_UNAVAILABLE
    _frame_text = f"{raw_data_field} {raw_message_field}"
    err.user_rate_limit = _url.pace_user_rate_limit(err.throttle, _frame_text, backend)
    # Only Kiro CLI and KAS frames reach the gate's pacing (``request_limit_gate.paces``).
    err.user_rate_limit_gated = err.user_rate_limit and backend in (
        ACP_BACKEND_KIRO,
        ACP_BACKEND_KAS,
    )
    if err.user_rate_limit_gated:
        note_user_rate_limit()  # pauses the dashboard's background one-liners
    # The claude adapter's overflow rides in ``message`` (anchored, _RE_ADAPTER_INPUT_TOO_LONG)
    # and the size cap in either field (_RE_REQUEST_SIZE_EXCEEDED); other tags are data-scoped.
    _context_overflow = bool(
        _RE_CONTEXT_WINDOW_OVERFLOW.search(raw_data_field)
        or _RE_ADAPTER_INPUT_TOO_LONG.search(raw_message_field)
        or _is_request_size_exceeded(raw_data_field, raw_message_field)
    )
    _image_format_unsupported = bool(
        _RE_IMAGE_FORMAT_UNSUPPORTED.search(raw_data_field)
        or is_model_image_input_unsupported(raw_data_field)
    )
    _image_dimension_wedge = is_many_image_dimension(raw_data_field)
    err.malformed_request = bool(
        _RE_MALFORMED_REQUEST.search(raw_data_field)
        or is_adapter_invalid_json_body(raw_message_field)
    )
    if (
        _context_overflow
        or err.malformed_request
        or _image_format_unsupported
        or _image_dimension_wedge
        or _RE_OVERSIZED_REQUEST.search(raw_data_field)
    ):
        err.structural_terminal = True
    if _context_overflow:
        # Explicit even though the shared classifier reaches the same verdict:
        # subtype metadata and same-session retry eligibility stay inseparable.
        err.transient = False
        err.context_overflow = True
    if _image_format_unsupported:
        err.image_format_unsupported = True
    if _image_dimension_wedge:
        # Terminal for every harness (re-sending the same oversized history is
        # refused identically), so transient stays False. But the REPAIR this
        # tag offers is Kiro-only -- it rewrites kiro-cli's own transcript -- so
        # the dashboard-repair tag is set only for the kiro-cli backend
        # (``""`` IS the kiro id, per the session-expiry branch above). Under
        # another harness the error stays terminal and structural but carries no
        # repair affordance, which is honest: a remedy written for Kiro is not
        # offered by default to a harness it cannot help (AGENTS.md "Harness
        # parity", the H-class negative-identity shape). The self-wake loop reads
        # structural_terminal (set above) and stops re-firing regardless.
        err.transient = False
        if backend in ("", ACP_BACKEND_KIRO):
            err.image_dimension_wedge = True
    # Tag a model-rejection so the SUBSTITUTE (background) retry layer can pick a
    # served model; harmless on every other error (attributes just stay unset).
    rejected = _rejected_model_from_error(error)
    if rejected:
        err.rejected_model = rejected
        err.advertised = list(available_models or [])
        # The entitlement verdict the formatter and the retry judgement used, kept
        # on the error so the row's kind cannot disagree with its prose: the
        # backend's own token makes a rejection terminal with no served list,
        # where a membership test on that list would answer "unknowable".
        err.unentitled = (
            _model_is_unentitled(provider_data_text(error), available_models) is not None
        )
    # Tag a session-expiry / rejected-credential answer so the dashboard can offer
    # the fix -- the Kiro sign-in card -- instead of a Continue that hits the same
    # wall. Decided from the raw frame, never from the prose, and only when the
    # formatter would have reached its sign-in branch: a Bedrock-named credential
    # exception (`_RE_AUTH`, a different remedy) or a usage-limit answer that
    # happens to carry a 401/403 is not a Kiro sign-in problem. The card is gated on
    # a harness signing in through Crew (harness parity H6); the Kiro CLI harness
    # gets kiro-cli's commands, any other only ``sign_in_needed`` and its own remedy.
    limit_frame = bool(_RE_USAGE_LIMIT.search(raw_data)) or kiro_limit
    err.sign_in_needed = (
        not rejected
        and (_is_session_expired(raw_data) or frame_names_authentication_failure(error))
        and not _RE_AUTH.search(raw_data)
        and not limit_frame
    )
    err.auth_required = err.sign_in_needed and backend in ACP_BACKENDS_HOST_AUTH_CALLBACK
    err.kiro_cli_sign_in = err.sign_in_needed and backend == ACP_BACKEND_KIRO
    # Tag a spent plan allowance the same way: from the raw frame, and only when
    # the formatter reached its usage-limit branch -- an entitlement rejection
    # that happens to carry limit wording keeps its own (served-model) remedy.
    # The sign-in tag above already withholds itself for this wording, so the
    # two tags are exclusive and the row's kind is unambiguous.
    if limit_frame and not _model_is_unentitled(raw_data_field, available_models):
        err.usage_limit = True
        err.usage_limit_reset_at = parse_limit_reset(raw_data)
        if kiro_limit:
            # The 402 names no window and no reset: the next usage reading does.
            err.kiro_usage_limit = True
            request_usage_refresh()
    # A stale-credential answer, read from the structured field (not the prose),
    # recycles the process instead of retrying it. Pinned non-transient: the
    # prose ends in "try again", and a retry would re-ask the one process that
    # cannot reload. Not ``auth_required``: that card signs in the wrong identity
    # for a harness that loads its own credentials (harness parity H6).
    if _error_kind_from_frame(error) == "cloud_credential_error":
        err.credential_reload = True
        err.transient = False
    if frame_names_authentication_failure(error):
        # Terminal as ``-32000`` is: a retry re-sends the credential the provider refused.
        err.transient = False
    err.session_unknown = frame_is_unknown_session(error)
    raise err


# A write of a name the owners share with this module, made here or forwarded here from
# ``kiro_crew.acp.client``, reaches every owner binding it (test_transport_errors_facade).
_OWNERS = ("kiro_crew.acp.transport_errors_model", "kiro_crew.acp.transport_errors_classification")
for _owner in _OWNERS:
    _importlib.import_module(_owner)
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.acp.transport_errors_model import _RE_KAS_INVALID_MODEL_TYPE  # noqa: F401
