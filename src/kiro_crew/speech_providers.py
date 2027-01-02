"""Read the edition's speech providers from the composed platform context.

The one place core reads ``PlatformContext.speech``. The STT config loader and
the TTS provider resolver ask here which names an edition registered and which
default it chose, and union that with their own built-in sets. With the default
registry every answer is empty or ``None``, so a standalone install validates
and defaults exactly as it did before the seam existed.

Read through ``installed_context()``, not ``current_context()``. The STT half
runs inside ``KiroCrewConfig.load()``, and ``current_context()`` with nothing
installed loads config to compose its lazy default, which would re-enter this
same load. The no-context answer is "no registered providers", which is the
standalone answer and the conservative one: an unknown stored name keeps
today's fallback (STT fails closed to ``off``, TTS falls back to the built-in
local default). The TTS half reads the same way so both halves answer the same
question about one process.

Boot validates the registry once (:func:`validate_speech_registry`), so the
readers below never see a colliding or duplicate name from a booted context.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from typing import TYPE_CHECKING, Any, Callable, Optional, Tuple
from urllib.parse import urlsplit

from kiro_crew.platform.context import PlatformCompositionError, installed_context
from kiro_crew.platform.interfaces import ProviderAction, ProviderStatus

if TYPE_CHECKING:
    from kiro_crew.platform.interfaces import (
        DuplexProvider,
        SpeechProviderRegistry,
        SttProvider,
        TtsProvider,
    )

logger = logging.getLogger(__name__)

# ── Built-in reply (TTS) providers ──
# Defined here, below ``voice_reply``, so boot can validate an edition's registry against
# them without loading the synthesis code; ``voice_reply`` serves the same names.
PROVIDER_POLLY = "polly"
PROVIDER_SYSTEM = "system"
VALID_PROVIDERS = frozenset({PROVIDER_POLLY, PROVIDER_SYSTEM})
# Removed providers a saved config may still name. Each resolves to the
# default with one warning per process; see docs/request-for-change/
# rfc-remove-piper-tts.md. The ``piper_*`` keys beside it are left in
# config.json, unread, so a downgrade still finds them.
REMOVED_PROVIDERS = frozenset({"piper"})
# The host's built-in speech engine is the default because it is the only
# provider that needs nothing installed and no account: macOS and Windows both
# ship one, so auto-speak works on a fresh machine. Polly is the paid cloud
# option, used only when explicitly selected.
DEFAULT_PROVIDER = PROVIDER_SYSTEM

#: How long one provider's ``check()`` may take before core reports it unavailable.
#: A capability page lists every provider, so one slow hosted check must not hold it.
CHECK_TIMEOUT_SECS = 5.0

#: The longest sentence a duplex voice provider may say about itself in Settings.
MAX_DESCRIPTION_CHARS = 200
MIN_CONVERSATION_SECS = 120
#: The longest address of a duplex voice provider's page about itself.
MAX_URL_CHARS = 300


def _installed_speech() -> "Optional[SpeechProviderRegistry]":
    """The installed context's speech registry, or ``None`` when none is installed."""
    ctx = installed_context()
    if ctx is None:
        return None
    return ctx.speech


def _names(providers: Any) -> Tuple[str, ...]:
    """The ``name`` of each provider, keeping only non-empty strings."""
    out: list[str] = []
    for provider in providers or ():
        name = getattr(provider, "name", None)
        if isinstance(name, str) and name and name not in out:
            out.append(name)
    return tuple(out)


def _read(fn_name: str, fallback: Any) -> Any:
    """Call ``speech.<fn_name>()``, degrading to *fallback* on an adapter error.

    A booted registry has already answered every one of these calls once, at
    boot, so an error here is transient; degrading to the built-in answer keeps
    voice working on the built-ins rather than breaking the config load.
    """
    speech = _installed_speech()
    if speech is None:
        return fallback
    try:
        return getattr(speech, fn_name)()
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("speech registry %s() failed; using built-ins", fn_name, exc_info=True)
        return fallback


def registered_stt_names() -> Tuple[str, ...]:
    """Names of the edition's registered STT providers, in registration order."""
    return _names(_read("stt_providers", ()))


def registered_tts_names() -> Tuple[str, ...]:
    """Names of the edition's registered TTS providers, in registration order."""
    return _names(_read("tts_providers", ()))


#: Core's own duplex voice provider (``duplex_nova.NAME``), which no edition may replace.
DUPLEX_BUILTIN = "amazon-nova-sonic"
#: The edition's duplex voice providers as the full bootstrap installed them, for the life of the
#: process: an edition can not change without a restart. Core has none.
_duplex: "Tuple[DuplexProvider, ...]" = ()


def duplex_providers() -> "Tuple[DuplexProvider, ...]":
    """Core's own duplex voice provider, then the edition's as they were at boot."""
    # Imported here: the config loader imports this module in every process.
    from kiro_crew.duplex_nova import PROVIDER

    return (PROVIDER, *_duplex)


def duplex_provider(name: str) -> "Optional[DuplexProvider]":
    """The duplex voice provider called *name*, or ``None``."""
    return next((p for p in duplex_providers() if p.name == name), None)


def _default(fn_name: str) -> Optional[str]:
    value = _read(fn_name, None)
    return value if isinstance(value, str) and value else None


def edition_default_stt() -> Optional[str]:
    """The ``stt.provider`` an absent key resolves to, or ``None`` for core's."""
    return _default("default_stt")


def edition_default_tts() -> Optional[str]:
    """The ``voice_reply.provider`` an absent key resolves to, or ``None`` for core's."""
    return _default("default_tts")


def _refuse(message: str) -> PlatformCompositionError:
    return PlatformCompositionError(f"speech provider registry: {message}")


#: A registered provider name: a lowercase ASCII slug. ``fullmatch`` with ``\Z``
#: semantics, so no trailing newline, space, upper case or invisible character
#: (a zero-width joiner, say) can make a name look like a reserved one.
_PROVIDER_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def _checked_names(
    providers: Any, kind: str, reserved: "frozenset[str]", reserved_why: str
) -> Tuple[str, ...]:
    reserved_folded = frozenset(r.casefold() for r in reserved)
    names: list[str] = []
    for provider in providers:
        name = getattr(provider, "name", None)
        if not isinstance(name, str) or not _PROVIDER_NAME_RE.fullmatch(name):
            raise _refuse(
                f"{kind} provider {provider!r} has no usable name ({name!r}); a name "
                "is a lowercase slug of letters, digits, '-' or '_'"
            )
        if name.casefold() in reserved_folded:
            raise _refuse(
                f"{kind} provider name {name!r} {reserved_why}; an edition may add "
                "providers but never replace one"
            )
        if name in names:
            raise _refuse(f"{kind} provider name {name!r} is registered twice")
        names.append(name)
    return tuple(names)


def learn_more_url(provider: Any) -> str:
    """*provider*'s page about itself, or ``""`` for none or one Settings may not link to.

    Only a plain form every browser opens: a host by name, a port it can have, no login and
    no character that is read in more than one way.
    """
    url = getattr(provider, "learn_more_url", None)
    if not isinstance(url, str) or len(url) > MAX_URL_CHARS or not url.startswith("https://"):
        return ""
    if not (url.isascii() and url.isprintable()) or any(ch in url for ch in ' \\<>"`{|}^'):
        return ""
    try:
        parts = urlsplit(url)
        labels, _ = (parts.hostname or "").split("."), parts.port
    except ValueError:
        return ""
    named = all(label.replace("-", "").isalnum() for label in labels) and labels[-1][0].isalpha()
    return url if named and "@" not in parts.netloc else ""


def converses(provider: Any) -> bool:
    """Whether *provider* is a ``ConversingProvider``: its model can talk with the person by
    itself. Optional, so one built before it does not."""
    secs = getattr(provider, "conversation_secs", None)
    # Shorter than that, one session would be renewed before it is of use.
    lasts = isinstance(secs, (int, float)) and secs >= MIN_CONVERSATION_SECS
    can = getattr(provider, "converses", False) is True
    return can and lasts and callable(getattr(provider, "open_conversation", None))


def _checked_duplex(registry: Any) -> "Tuple[DuplexProvider, ...]":
    """*registry*'s duplex voice providers, refused as :func:`validate_speech_registry` does."""
    # Optional, so a registry built before it has none.
    offer = getattr(registry, "duplex_providers", None)
    duplex = tuple(offer() or ()) if callable(offer) else ()
    _checked_names(
        duplex, "duplex voice", frozenset({"off", DUPLEX_BUILTIN}), "is core's own or no provider"
    )
    for provider in duplex:
        # Refused, not cut: the end of the sentence may be the part that says what is kept.
        said = _text(getattr(provider, "description", None), MAX_DESCRIPTION_CHARS + 1)
        if said is None or len(said) > MAX_DESCRIPTION_CHARS:
            raise _refuse(
                f"duplex voice provider {provider.name!r} needs a description of 1 to "
                f"{MAX_DESCRIPTION_CHARS} characters: where the sound goes and what is kept"
            )
        if getattr(provider, "learn_more_url", None) is not None and not learn_more_url(provider):
            raise _refuse(
                f"duplex voice provider {provider.name!r} has a learn_more_url that is no "
                f"https address of at most {MAX_URL_CHARS} characters"
            )
    return duplex


def keep_duplex_providers(providers: "Tuple[DuplexProvider, ...]") -> None:
    """The full bootstrap installs the registry that :func:`validate_speech_registry` read
    *providers* from: :func:`duplex_providers` answers with them from now on."""
    global _duplex
    _duplex = providers


def validate_speech_registry(
    registry: "SpeechProviderRegistry",
) -> "Tuple[DuplexProvider, ...]":
    """Refuse a registry that would shadow a built-in, at boot, fail-closed.

    Raises ``PlatformCompositionError`` when a registered STT name is a built-in,
    a retired name or ``off``; when a registered TTS name is a built-in; when a
    name is empty or registered twice; when a default names no known provider;
    or when the registry cannot be read at all. Duplex voice names are
    checked like the others, and each needs a description. The Default registry passes.
    Answers the duplex voice providers it checked.
    """
    # Imported here: this module is imported by the config loader, and both the
    # STT section and ``voice_reply`` sit above it.
    from kiro_crew.config.sections_stt import _RETIRED_STT_PROVIDERS, _VALID_STT_PROVIDERS

    try:
        stt = tuple(registry.stt_providers() or ())
        tts = tuple(registry.tts_providers() or ())
        duplex = _checked_duplex(registry)
        default_stt = registry.default_stt()
        default_tts = registry.default_tts()
    except PlatformCompositionError:
        raise
    except Exception as exc:
        raise _refuse(f"could not be read ({type(exc).__name__}: {exc})") from exc

    stt_names = _checked_names(
        stt,
        "STT",
        frozenset(_VALID_STT_PROVIDERS) | frozenset(_RETIRED_STT_PROVIDERS),
        "is a built-in, retired or 'off' STT provider",
    )
    tts_names = _checked_names(
        tts,
        "TTS",
        frozenset(VALID_PROVIDERS) | frozenset(REMOVED_PROVIDERS),
        "is a built-in or removed TTS provider",
    )

    if default_stt is not None and default_stt not in (*_VALID_STT_PROVIDERS, *stt_names):
        raise _refuse(f"default_stt() names {default_stt!r}, which is not an STT provider")
    if default_tts is not None and default_tts not in (*VALID_PROVIDERS, *tts_names):
        raise _refuse(f"default_tts() names {default_tts!r}, which is not a TTS provider")
    return duplex


def registry_pending() -> bool:
    """Whether an edition registry may still arrive: no context yet, a companion installed.

    True only before boot on a host with a companion entry point. There a name
    the built-ins do not know may be one the edition is about to register, so a
    caller defers calling it unknown until boot. A standalone host has no entry
    point, so this is False and every answer is immediate, as before the seam.
    """
    if _installed_speech() is not None:
        return False
    try:
        # Imported here: discovery sits above the config loader that calls this.
        from kiro_crew.platform.discovery import plugin_entry_points

        return bool(plugin_entry_points())
    except Exception:
        logger.debug("companion entry-point scan failed; not deferring", exc_info=True)
        return False


def edition_changes_stt() -> bool:
    """Whether the installed registry adds an STT provider or moves the STT default.

    False for the Default registry, so a standalone boot does nothing extra.
    """
    return bool(registered_stt_names()) or edition_default_stt() is not None


# ── dispatch: find a registered provider, ask it whether it can run ──


def _registered(fn_name: str, name: object, builtins: "frozenset[str] | tuple[str, ...]") -> Any:
    """The registered provider called *name*, or ``None``.

    A built-in name is never looked up: boot already refuses a registered name
    that collides with one, and refusing here too means a dispatch site that
    checks the registry first can never route a built-in name anywhere new.
    """
    if not isinstance(name, str) or not name or name in builtins:
        return None
    for provider in _read(fn_name, ()) or ():
        if getattr(provider, "name", None) == name:
            return provider
    return None


def stt_provider(name: object) -> "Optional[SttProvider]":
    """The edition's STT provider called *name*; ``None`` for a built-in or unknown name."""
    from kiro_crew.config.sections_stt import _RETIRED_STT_PROVIDERS, _VALID_STT_PROVIDERS

    return _registered(
        "stt_providers", name, frozenset(_VALID_STT_PROVIDERS) | frozenset(_RETIRED_STT_PROVIDERS)
    )


def tts_provider(name: object) -> "Optional[TtsProvider]":
    """The edition's TTS provider called *name*; ``None`` for a built-in or unknown name."""

    return _registered("tts_providers", name, VALID_PROVIDERS | REMOVED_PROVIDERS)


def registered_stt_providers() -> "Tuple[SttProvider, ...]":
    """The edition's STT providers with a usable name, in registration order."""
    names = registered_stt_names()
    return tuple(p for n in names if (p := stt_provider(n)) is not None)


def registered_tts_providers() -> "Tuple[TtsProvider, ...]":
    """The edition's TTS providers with a usable name, in registration order."""
    names = registered_tts_names()
    return tuple(p for n in names if (p := tts_provider(n)) is not None)


def streaming_stt_names(builtins: "Tuple[str, ...]") -> "Tuple[str, ...]":
    """The built-in streaming *builtins*, then each edition provider that streams.

    An edition provider joins only when it declared ``streaming`` as exactly
    True. Positive membership stays the rule, so ``off`` and a non-streaming
    provider never stream. With the default registry this IS *builtins*.
    """
    extra = tuple(p.name for p in registered_stt_providers() if streams(p))
    return (*builtins, *extra) if extra else builtins


def streams(provider: Any) -> bool:
    """Whether *provider* declared ``streaming`` as exactly ``True``."""
    return getattr(provider, "streaming", False) is True


def owns_session_limit(provider: Any) -> bool:
    """Whether *provider* declared ``owns_session_limit`` as exactly ``True``.

    Such a provider's backend decides how long a session runs and ends it
    itself, so core applies no duration cap of its own. The attribute is
    optional and positive membership is the rule, as for ``streaming``: a
    provider that never mentions it, or sets a truthy non-bool, keeps core's cap.
    """
    return getattr(provider, "owns_session_limit", False) is True


def needs_pcm_wav(provider: Any) -> bool:
    """Whether *provider* declared ``needs_pcm_wav`` as exactly ``True``.

    Such a provider reads only a 16 kHz mono 16-bit PCM WAV, so
    ``transcribe.transcribe_audio`` converts any other clip before handing it over.
    """
    return getattr(provider, "needs_pcm_wav", False) is True


def language_identifying_stt_names(builtins: "Tuple[str, ...]") -> "Tuple[str, ...]":
    """The built-in *builtins* that identify languages, then each edition provider that does.

    An edition provider joins only when it declared ``identifies_languages`` as
    exactly True; the attribute is optional, so a provider that never mentions it
    stays out. Such a provider reads ``stt.transcribe_language_identification``
    itself: core only decides whether the Settings page offers the picker.
    """
    extra = tuple(p.name for p in registered_stt_providers() if identifies_languages(p))
    return (*builtins, *extra) if extra else builtins


def identifies_languages(provider: Any) -> bool:
    """Whether *provider* declared ``identifies_languages`` as exactly ``True``."""
    return getattr(provider, "identifies_languages", False) is True


# What a check may return is read by the helpers every edition provider check
# shares (``kiro_crew.provider_checks``). They are imported where a check is read,
# not at module scope: the config loader imports this module in every process, and
# a check is read only where a capability list is built.


def _text(value: object, limit: int = 200) -> Optional[str]:
    """*value* as a short one-line string, or ``None`` when it is not a usable one."""
    from kiro_crew.provider_checks import one_line

    return one_line(value, limit)


def _coerce_action(action: object) -> Optional[ProviderAction]:
    """Keep an ``action`` only when it is a sign-in step with a label."""
    from kiro_crew.provider_checks import coerce_action

    return coerce_action(action)


def _coerce_status(status: object) -> ProviderStatus:
    """A well-formed :class:`ProviderStatus` from whatever ``check()`` returned.

    Fail-closed: anything without ``available is True`` is unavailable. ``error``
    is never taken from the provider: an answered check is not a failed one.
    """
    available = getattr(status, "available", False) is True
    return ProviderStatus(
        available=available,
        reason=None if available else _text(getattr(status, "reason", None)),
        label=_text(getattr(status, "label", None), 80) or "",
        action=_coerce_action(getattr(status, "action", None)),
    )


# ── calling a provider ──
#
# Core calls a provider on whatever event loop runs the caller: the gateway's,
# a channel's, or a short-lived loop for a blocking caller. The provider
# contract forbids keeping a loop-bound client (an aiohttp or httpx session)
# across calls, so no call needs a particular loop.

#: Extra time a blocking caller waits past :data:`CHECK_TIMEOUT_SECS` for the
#: check's own loop to finish cancelling a provider that timed out.
_SYNC_GRACE_SECS = 1.0


async def _bounded(make: "Callable[[], Any]", timeout: float) -> Any:
    """:func:`provider_checks.bounded`, naming a speech provider's call in its error."""
    from kiro_crew.provider_checks import bounded

    return await bounded(make, timeout, what="the speech provider's call")


def _failed(name: object, timed_out: bool) -> ProviderStatus:
    if timed_out:
        logger.warning("speech provider %r check timed out", name)
        return ProviderStatus(False, "the provider did not answer in time", error=True)
    logger.warning("speech provider %r check failed", name, exc_info=True)
    return ProviderStatus(False, "the provider check failed", error=True)


async def check_status(provider: Any, config: Any) -> ProviderStatus:
    """Ask *provider* whether it can run, bounded and fail-closed. Never raises.

    Runs on the caller's loop. A check that times out or raises reports the
    provider unavailable once, with ``error`` set; core does not retry it. An
    answered "not available" keeps ``error`` false.
    """
    name = getattr(provider, "name", "?")
    try:
        status = await _bounded(lambda: provider.check(config), CHECK_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        return _failed(name, True)
    except Exception:
        return _failed(name, False)
    return _coerce_status(status)


def check_status_sync(provider: Any, config: Any) -> ProviderStatus:
    """:func:`check_status` for a BLOCKING caller (a worker thread or the CLI).

    Runs the check on a fresh loop in a daemon thread and waits at most
    :data:`CHECK_TIMEOUT_SECS` plus a short grace. A provider that ignores its
    cancellation keeps only that thread, never the caller. The answer is handed
    back from inside the coroutine, so ``asyncio.run`` waiting afterwards for
    the check's leftover tasks or threads never delays it or turns it into a
    timeout.
    """
    name = getattr(provider, "name", "?")
    result: "list[ProviderStatus]" = []
    answered = threading.Event()

    async def _ask() -> None:
        result.append(await check_status(provider, config))
        answered.set()

    def _run() -> None:
        asyncio.run(_ask())

    worker = threading.Thread(target=_run, name="speech-provider-check", daemon=True)
    worker.start()
    # check_status never raises, so no answer means the wait ran out.
    if not answered.wait(CHECK_TIMEOUT_SECS + _SYNC_GRACE_SECS):
        return _failed(name, True)
    return result[0]


def provider_entry(
    name: str, label: str, builtin: bool, status: ProviderStatus
) -> "dict[str, Any]":
    """One row of a capability ``providers`` list, in its fixed wire shape."""
    action = status.action
    return {
        "name": name,
        "label": status.label or label or name,
        "builtin": builtin,
        "available": status.available,
        "reason": None if status.available else (status.reason or None),
        "error": status.error,
        "action": None if action is None else {"kind": action.kind, "label": action.label},
    }


#: The most entries of a provider's voice list that are read. The rest are counted, not served.
MAX_VOICES = 500
#: The longest voice id served. A longer one is dropped, never cut.
MAX_VOICE_ID_CHARS = 200


async def provider_voices(provider: Any, config: Any) -> "Tuple[list[dict[str, str]], int]":
    """The voices *provider* offers for *config*, in its order and the wire shape.

    With them, how many entries were left out: those past :data:`MAX_VOICES` and
    those whose ID a list may not hold. Repeated IDs are merged. Empty for
    a provider that lists none. A timeout or a provider error is the caller's.
    """
    if not callable(getattr(provider, "voices", None)):
        return [], 0
    listed = await _bounded(lambda: provider.voices(config), CHECK_TIMEOUT_SECS)
    # A lazy result would be read here, on the event loop and outside the time limit.
    if not isinstance(listed, list):
        raise TypeError("voices() must answer a list")
    voices: "dict[str, dict[str, str]]" = {}
    omitted = max(0, len(listed) - MAX_VOICES)
    for voice in listed[:MAX_VOICES]:
        voice_id = getattr(voice, "id", None)
        # Saved with its outer spaces removed and sent back so: any other ID is served as it is.
        if (
            not isinstance(voice_id, str)
            or not 0 < len(voice_id) <= MAX_VOICE_ID_CHARS
            or voice_id != voice_id.strip()
            or not voice_id.isprintable()
        ):
            omitted += 1
            continue
        if voice_id in voices:
            continue
        voices[voice_id] = {
            "id": voice_id,
            "name": _text(getattr(voice, "name", None), 80) or voice_id,
            "languageCode": _text(getattr(voice, "language_code", None), 40) or "",
            "gender": _text(getattr(voice, "gender", None), 40) or "",
        }
    if omitted:
        logger.warning("voice list of %r: left out %d entries", provider.name, omitted)
    return list(voices.values()), omitted


async def registered_entries(
    providers: "Tuple[Any, ...]", config_for: "Callable[[Any], Any]"
) -> "list[dict[str, Any]]":
    """Capability rows for the edition's *providers*, each checked concurrently.

    ``config_for(provider)`` is the config its ``check()`` receives.
    """
    statuses = await asyncio.gather(*(check_status(p, config_for(p)) for p in providers))
    return [
        provider_entry(p.name, _text(getattr(p, "label", None), 80) or p.name, False, s)
        for p, s in zip(providers, statuses)
    ]
