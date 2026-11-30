"""Whether a ``computer_get_state`` reply carries its screenshot as an image.

A ``computer_get_state`` call with ``inline: true`` asks for the screenshot as an MCP
image block beside the text. :mod:`tools` renders the reply text exactly as it would
without the argument, then, as its last step, hands that text and the shaped snapshot
to :func:`decide` and :func:`attach`. Last, because any string operation on a
:class:`~kiro_crew.validation.TextWithImage` returns a plain ``str`` without the image.

The image is attached only when every condition holds. They are checked in this
order, and the first that fails names the reason the reply's warning line gives and
the per-call SEL record carries (``inline=withheld:<reason>``):

1. the call set ``inline: true`` -- the caller checks this before asking;
2. the shaped snapshot still holds image bytes after the capture floors (no secure
   field, no truncated walk) and the observation check -- ``floor``;
3. the invoke request's declared ``X-Session-Key`` equals the body's key and the
   transport attests it (``member_memory_auth.session_key_is_attested``: the auth
   middleware's ``peer_verified``, or an ``X-Session-Token`` that verifies to the
   key). The gateway handler proves that before it builds an :class:`InlineFacts`,
   so no facts means no image -- ``session``. The CLI ``call`` harness and the
   async ``tools.dispatch`` pass none;
4. the gateway runs on macOS (``platform_compat.IS_MACOS``), the one platform the
   image was measured on -- ``platform``; and the live runtime the gateway holds for
   that key speaks a harness in ``ACP_BACKENDS_TOOL_RESULT_IMAGES`` -- ``harness``;
5. that runtime's agent advertised ``promptCapabilities.image`` -- ``image_support``;
6. governance permits reading this capture's spooled file for the identity the
   PreToolUse gate is given for this session's calls: the title ``Reading <path>``
   judged against the platform ceiling and the profile ``resolve_active_scope``
   returns for the key and that agent and app, the question and the names the
   gate's own governance check (``hook_runtime.governance_gate._governance_denial``)
   uses. A capture with bytes but no spooled file fails as ``spool``; a deny, no
   recorded identity, or an evaluation error fails as ``governance``. A spool write
   that fails drops the bytes together with the path
   (``capture_macos.capture_snapshot_image``,
   ``capture_windows.capture_snapshot_image``, ``service._persist_image``), so such a
   capture reaches step 2 with no bytes and fails as ``floor``; ``spool`` is the
   fail-closed answer for a snapshot that carries bytes without a path;
7. the bytes fit as captured -- ``budget`` otherwise, also when the check raises.
   They are never re-encoded, because the reply's ``Screenshot:`` line prints this
   frame's size and its scale against the window, which a model uses to turn a point
   on the image into a screen point. So the frame must hold at most
   :data:`~kiro_crew.computer_use.capture_macos.SCREENSHOT_PIXEL_BUDGET` pixels, which
   the macOS and Windows drivers already encode to, and
   :func:`kiro_crew.imaging.downscale_image_block` must return it unchanged inside
   ``MAX_IMAGE_EDGE_PX`` and ``MAX_IMAGE_B64_BYTES``.

The pixels are :attr:`Snapshot.image_jpeg`, the in-memory capture the floors passed.
The spooled file is never read back: the agent can write to the spool directory, so a
read would have to defend against a swapped file, and the bytes are already here.

Every input but the pixels comes from the gateway's own records of the calling
session, never from the invoke body, whose identity fields are an audit identity and
not a permit. The decision runs in band on the dispatch path, like every other
Computer Use refusal, never at the fail-open ``hooks`` gate.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from kiro_crew.acp_backends import ACP_BACKENDS_TOOL_RESULT_IMAGES
from kiro_crew.computer_use.capture_macos import SCREENSHOT_PIXEL_BUDGET
from kiro_crew.computer_use.types import Snapshot
from kiro_crew.imaging import downscale_image_block
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.validation import TextWithImage

logger = logging.getLogger(__name__)

#: The encoding every Computer Use backend captures and spools.
CAPTURE_MIME = "image/jpeg"

#: The governance title of a file read. ``classify_tool_title`` maps ``Reading <path>``
#: to ``("filesystem.read", <path>)``, the scope a file read of the spooled frame is
#: judged in, so the inline image is held to the rule that read would meet.
READ_TITLE_PREFIX = "Reading "

OUTCOME_ATTACHED = "attached"
OUTCOME_WITHHELD_PREFIX = "withheld:"

WITHHELD_FLOOR = "floor"
WITHHELD_SESSION = "session"
WITHHELD_PLATFORM = "platform"
WITHHELD_HARNESS = "harness"
WITHHELD_IMAGE_SUPPORT = "image_support"
WITHHELD_SPOOL = "spool"
WITHHELD_GOVERNANCE = "governance"
WITHHELD_BUDGET = "budget"

#: The model-facing reason for each withheld outcome, after "`inline` left out: ".
#: Each is this module's own prose and names nothing from the desktop.
WITHHELD_REASONS: Mapping[str, str] = MappingProxyType(
    {
        WITHHELD_FLOOR: "no screenshot was captured for this window",
        WITHHELD_SESSION: "the calling session could not be verified",
        WITHHELD_PLATFORM: "inline images are available only when Kiro Crew runs on macOS",
        WITHHELD_HARNESS: (
            "this session's agent harness is not known to show a tool-result image " "to the model"
        ),
        WITHHELD_IMAGE_SUPPORT: "this session's agent did not report that it accepts images",
        WITHHELD_SPOOL: "the screenshot was not saved to a file",
        WITHHELD_GOVERNANCE: (
            "governance does not permit reading the screenshot file in this session"
        ),
        WITHHELD_BUDGET: "the screenshot is larger than an inline image may be",
    }
)

#: Appended to the reply when the image is left out, in the browser op's wording.
INLINE_WITHHELD_WARNING = "Warning: `inline` left out: {reason}"
#: Appended to the reply when the image is attached. The text still names the
#: spooled path, so the live view, the user and a harness that drops the block keep it.
INLINE_ATTACHED_NOTE = "The screenshot is attached as an image; no need to open the file."


@dataclass(frozen=True)
class InlineFacts:
    """What the gateway knows about the session that asked for an inline image.

    Built by the invoke handler only for a request whose declared ``X-Session-Key``
    equals the body's ``session_key`` and which the transport attests for that key
    (``member_memory_auth.session_key_is_attested``). Every field comes from the
    gateway's own state:

    * ``macos_host`` -- whether the gateway runs on macOS (``platform_compat.IS_MACOS``);
    * ``acp_backend`` -- the live runtime's ``AcpRuntime.acp_backend``, or ``None``
      when the gateway holds no live runtime for the key (or cannot read one);
    * ``supports_image_prompt`` -- that runtime's ``supports_image_prompt``, False
      when there is none;
    * ``agent`` and ``app`` -- the identity the PreToolUse gate is given for this
      session's calls, from the gateway's record of it (a dashboard chat's slot),
      ``None`` when no record holds one.
    """

    session_key: str
    macos_host: bool = False
    acp_backend: "str | None" = None
    supports_image_prompt: bool = False
    agent: "str | None" = None
    app: "str | None" = None


@dataclass(frozen=True)
class InlineDecision:
    """The result of :func:`decide`.

    ``outcome`` is the SEL value: ``attached`` or ``withheld:<reason>``. ``image`` is
    the ``(base64 data, MIME type)`` pair to attach, set only when attached.
    """

    outcome: str
    image: "tuple[str, str] | None" = None

    @property
    def reason(self) -> str:
        """The withheld reason key, or ``""`` when the image is attached."""
        if self.outcome.startswith(OUTCOME_WITHHELD_PREFIX):
            return self.outcome[len(OUTCOME_WITHHELD_PREFIX) :]
        return ""


def _withheld(reason: str) -> InlineDecision:
    return InlineDecision(f"{OUTCOME_WITHHELD_PREFIX}{reason}")


def decide(snap: Snapshot, facts: "InlineFacts | None") -> InlineDecision:
    """Decide conditions 2 to 7 for a call that set ``inline: true``.

    *snap* is the snapshot as the reply text was rendered from it, after the
    observation ceiling. Never raises except ``PlatformCompositionError``, which
    propagates as it does from every other step of the dispatch: the governance
    evaluation and the fit each turn any other error into their own reason.
    """
    if not snap.image_jpeg:
        return _withheld(WITHHELD_FLOOR)
    if facts is None:
        return _withheld(WITHHELD_SESSION)
    if facts.macos_host is not True:
        return _withheld(WITHHELD_PLATFORM)
    if facts.acp_backend is None or facts.acp_backend not in ACP_BACKENDS_TOOL_RESULT_IMAGES:
        return _withheld(WITHHELD_HARNESS)
    if facts.supports_image_prompt is not True:
        return _withheld(WITHHELD_IMAGE_SUPPORT)
    if not snap.image_path:
        return _withheld(WITHHELD_SPOOL)
    if not _governance_permits_read(snap.image_path, facts):
        return _withheld(WITHHELD_GOVERNANCE)
    fitted = _fit(snap)
    if fitted is None:
        return _withheld(WITHHELD_BUDGET)
    data, mime = fitted
    return InlineDecision(OUTCOME_ATTACHED, (base64.b64encode(data).decode("ascii"), mime))


def attach(text: str, decision: InlineDecision) -> str:
    """*text* with the decided image, or with the warning line naming why not.

    The last step of a dispatch: the returned :class:`TextWithImage` loses its image
    to any later string operation.
    """
    if decision.image is None:
        reason = WITHHELD_REASONS.get(decision.reason, WITHHELD_REASONS[WITHHELD_SESSION])
        return f"{text}\n{INLINE_WITHHELD_WARNING.format(reason=reason)}"
    return TextWithImage(f"{text}\n{INLINE_ATTACHED_NOTE}", decision.image)


def _fit(snap: Snapshot) -> "tuple[bytes, str] | None":
    """*snap*'s JPEG as it is when it fits every budget unchanged, else ``None``.

    The size is the encoded one the reply's ``Screenshot:`` line prints
    (``Snapshot.image_width`` and ``image_height``). A frame with no size, more than
    ``SCREENSHOT_PIXEL_BUDGET`` pixels, or one ``downscale_image_block`` would
    re-encode is not attached, because a re-encoded image would not match that line's
    size and scale. A check that raises (a decoder error on the capture) reads
    the same way, failing closed, so the call keeps its tree and gets the ``budget``
    warning line.
    """
    jpeg = snap.image_jpeg
    pixels = snap.image_width * snap.image_height
    if snap.image_width <= 0 or snap.image_height <= 0 or pixels > SCREENSHOT_PIXEL_BUDGET:
        return None
    try:
        fitted = downscale_image_block(jpeg, CAPTURE_MIME)
    except Exception:
        logger.warning("computer-use inline image: fitting the capture failed", exc_info=True)
        return None
    if fitted is None or fitted[0] != jpeg:
        return None
    return fitted


def _governance_permits_read(path: str, facts: InlineFacts) -> bool:
    """Whether governance would permit this session to read *path*, failing closed.

    The ceiling is the platform context's and the profile is ``resolve_active_scope``
    for the key and the gate's identity for the session (``facts.agent`` and
    ``facts.app``), as ``hook_runtime.governance_gate._governance_denial`` resolves
    them for the session's own calls. That is the deny-all profile, which refuses,
    for a sentinel key (``_bg``, ``_hb``, ``_consolidate``) on an unattended surface
    and while the profile store is unloaded; a real key with no bound profile gets
    none, so the ceiling alone decides. No recorded identity (either field
    ``None``) and any evaluation error refuse as well; an empty agent or app is a
    recorded value, passed to the resolution as it is.
    """
    if facts.agent is None or facts.app is None:
        return False
    try:
        from kiro_crew.platform.context import current_context
        from kiro_crew.platform.governance import gate_decision
        from kiro_crew.platform.governance_profiles import resolve_active_scope

        ceiling = getattr(current_context(), "governance", None)
        profile = resolve_active_scope(facts.session_key, agent=facts.agent, app=facts.app)
        decision = gate_decision(ceiling, profile, f"{READ_TITLE_PREFIX}{path}")
        return decision.permitted is True
    except PlatformCompositionError:
        raise
    except Exception:
        logger.warning("computer-use inline image: governance evaluation failed", exc_info=True)
        return False


__all__ = [
    "INLINE_ATTACHED_NOTE",
    "INLINE_WITHHELD_WARNING",
    "OUTCOME_ATTACHED",
    "WITHHELD_REASONS",
    "InlineDecision",
    "InlineFacts",
    "attach",
    "decide",
]
