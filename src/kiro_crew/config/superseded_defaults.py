"""Detect stored config values that still hold a superseded dataclass default.

``config.json`` is written as a FULL materialization of the schema, and the loader
resolves each field as ``data.get(key, DEFAULT)``, so a stored value always beats the
dataclass default. A changed shipped default therefore reaches only new installs;
existing ones keep the value materialized at their last write, silently.

Why this mostly REPORTS rather than rewrites
--------------------------------------------
On disk, a stale materialized default and a deliberate choice of the same value are
the same bytes. For some keys the old value is a documented escape hatch (an
explicit ``mcp_gateway.forward_declared_env: false``, pinned by
``test_a_real_false_still_turns_it_off``), so a rewrite would override it. Entries
are report-only unless they say ``auto_adopt``.

Which entries adopt themselves
------------------------------
``auto_adopt`` is set only where the old value is not something an operator sets on
purpose AND holding it is harmful: the two agent timeout budgets (a stored
``agent.subagent_timeout_secs: 1800`` reaps every subagent at 30 minutes), the spawn
memory floor (``agent.spawn_min_memory_gb: 4.0`` stalls the queue on a 16 GB laptop),
``agent.kas_persist_mcp_sign_in: false`` (every remote MCP sign-in asked again per
session), ``agent.kas_api_key_sign_in: false`` (a ``KIRO_API_KEY`` signs nothing
in), ``memory.index.mode: "off"`` in a file a pre-0.16 build wrote (every
recall on a large store reads the whole store), ``browser.windows.idle_minutes: 15``
(a chat's browser window closes with an unsent form in it),
``browser.windows.max_open: 4`` (a fifth chat is told the browser is busy) and, on Windows only,
``agent.sandbox_allow_unsandboxed_exec: false`` (it refuses every KAS spawn there,
where an undeclared key resolves to true). A wide
numeric range is not the test: ``instances.warm_set_cap`` 5 is an ordinary config.
Rows whose old value another suite pins as supported stay report-only:
``test_a_real_false_still_turns_it_off``,
``test_a_persisted_ceiling_value_is_left_alone``,
``test_explicit_desktop_default_is_preserved_for_managed_service`` and
``test_put_persists_streaming``. Every other report-only row states its reason.

Adoption is ONE-SHOT per key, recorded in the sidecar's ``adopted`` map, so a value
the operator restores afterwards is never touched again. ``--keep`` still wins: an
acknowledged value is not drift. Adoption removes the stored key rather than writing
the new value, so the field resolves to whatever the running build ships until the
next full rewrite re-materializes it; a later default move on the same key needs its
own registry row.

Why the report is acknowledgeable
---------------------------------
An operator who chose a value equal to a superseded default would otherwise be told
on every load, forever, and an append-only registry of unanswerable lines teaches
operators to skip the section. :func:`acked_superseded` reads an acknowledgment file
of ``<dotted key> -> acked value``; a key whose stored value still equals its acked
value is not reported, and changing the value brings the report back. The file lives
outside ``config.json`` because a full ``to_dict()`` rewrite keeps only schema fields
and would drop it. Losing it changes only whether one line is printed.

Scope
-----
Nothing here writes configuration. Detection is pure; :func:`drop_drifted_keys`
mutates a dict from a caller that already holds the config lock; :func:`record_acks`
reads ``config.json`` under that lock so it never acks a stale value. The only file
written is the acknowledgment file. ``doctor``'s section lives here so the config
package stays the one reader of the stored document; ``kirocrew config defaults``
lives in ``cli_config`` because choosing adopt, affirm or look is the CLI's job.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SupersededDefault:
    """One shipped default change that already-materialized installs never saw.

    ``dotted_key`` addresses a scalar field as ``<section>.<field>``, or through
    nested sections (``memory.index.mode``). ``old_default`` and ``new_default`` are the
    literal values before and after the change; an install is reported as drifted
    only when its stored value equals ``old_default``. ``changed_in`` names the
    PR the change shipped in, so the report can say when the divergence started.

    ``auto_adopt`` opts this entry into the load path's one-shot adoption (see
    :func:`auto_adoptable`). Set it only where the old value carries no second
    meaning; ``mcp_gateway.forward_declared_env``'s stored ``False`` is also an
    opt-out, so it stays report-only. Default False.

    ``note`` is one sentence that ``doctor``, ``kirocrew config defaults`` and the
    ``--keep`` confirmation append, for a fact the bare old/new values do not carry
    (the meaning moved, or adopting this key alone does not reach the new behaviour).
    ``meaning_moved`` also puts it on the one-line load-path warning, for a stored
    value that now selects a different behaviour, so ``--keep`` is not mistaken for
    keeping the old one. Other notes stay off that line so it does not grow.

    ``applies`` gets the stored base document and returns whether the row can drift
    on this install (``None`` means everywhere), for when another field decides
    whether the change is observable. It reads that field's EFFECTIVE value, overlay
    included, because that is what runs.

    ``stamp_bounded``: ``applies`` reads only ``meta.lastTouchedVersion``. Every
    ``config.json`` write that acks a value stamps this build, and a value in
    ``config.local.json`` is never adopted, so when ``applies`` is False for this
    build's stamp an explicit write needs no ack (:func:`ack_explicit_write`).
    """

    dotted_key: str
    old_default: object
    new_default: object
    changed_in: str
    new_default_display: str | None = None
    auto_adopt: bool = False
    note: str | None = None
    meaning_moved: bool = False
    applies: Callable[[dict], bool] | None = None
    stamp_bounded: bool = False


_ABSENT = object()


def _stamp(base: dict) -> str:
    """``meta.lastTouchedVersion``: the build that last wrote *base*, or ``""``."""
    meta = base.get("meta")
    stamp = meta.get("lastTouchedVersion") if isinstance(meta, dict) else None
    return stamp if isinstance(stamp, str) else ""


def _written_before_default_sharing(base: dict) -> bool:
    """Whether a build older than 0.15 last wrote *base* (its ``meta`` stamp says so).

    Only such a file can hold ``mcp_gateway.enabled: false`` as the old default a
    full rewrite materialized. A file a 0.15+ build wrote, or one with no stamp,
    holds a choice, so it is never adopted.
    """
    parts = _stamp(base).split(".")
    if len(parts) < 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        return False
    return (int(parts[0]), int(parts[1])) < (0, 15)


def _stamp_before_release(stamp: str, release: tuple[int, int, int]) -> bool:
    """Whether *stamp* names a build before *release*, counting its pre-releases.

    The shapes ``__version__`` takes, and so the stamp: ``0.16.0`` (a release),
    ``0.16.0.7`` (a ``BUILD_VERSION`` build of it), ``0.16.0.dev20261203120000``
    (nightly wheel), ``0.16.0-nightly.20261203t120000`` (nightly desktop),
    ``0.16.0rc4`` (insider wheel), ``0.16.0-insider.4`` / ``0.16.0-rc.2`` (insider
    desktop). The last four are before ``0.16.0``. A stamp none of these reads as
    is False: a file no build is known to have written holds choices.
    """
    parts = stamp.split(".")
    version = _stamp_release_line(stamp)
    if version is None:
        return False
    if version != release:
        return version < release
    patch = parts[2]
    tail = patch[len(patch) - len(patch.lstrip("0123456789")) :]
    if tail:
        return tail.startswith(("-", "rc"))  # a semver pre-release, or PEP 440 rc
    return len(parts) > 3 and parts[3].startswith("dev")


def _stamp_release_line(stamp: str) -> tuple[int, int, int] | None:
    """The ``major.minor.patch`` a stamp names, its pre-release tail dropped, or None.

    ``0.17.0-rc.3``, ``0.17.0rc3`` and ``0.17.0.dev20261203120000`` all name
    ``(0, 17, 0)``; a stamp none of :func:`_stamp_before_release`'s shapes reads as is
    None.
    """
    parts = stamp.split(".")
    if len(parts) < 3 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    patch = parts[2]
    digits = len(patch) - len(patch.lstrip("0123456789"))
    if not digits:
        return None
    return (int(parts[0]), int(parts[1]), int(patch[:digits]))


#: The 0.17.0 pre-releases cut before Settings had the key controls: release/0.17.0
#: was cut again from main for rc.4, which carries Stop using key and Remove key, and
#: so does the 0.17.0 stable built from it.
_PRE_KEY_CONTROL_0170_RCS = frozenset({1, 2, 3})


def _stamp_0170_lacks_key_controls(stamp: str) -> bool:
    """Whether a ``0.17.0`` stamp names a build without the key controls.

    Before them: rc.1 to rc.3 (``0.17.0-rc.3``, ``0.17.0rc3``), and the 0.17.0
    nightlies (``0.17.0.dev...``, ``0.17.0-nightly...``), built while main said
    0.17.0. With them: rc.4 and later, and the bare ``0.17.0`` release. A
    ``BUILD_VERSION`` build (``0.17.0.7``) names no RC, so it keeps its ``false``,
    the safe side.
    """
    rest = stamp[len("0.17.0") :]
    if rest.startswith((".dev", "-nightly")):
        return True
    for prefix in ("-rc.", "rc"):
        if rest.startswith(prefix) and rest[len(prefix) :].isdigit():
            return int(rest[len(prefix) :]) in _PRE_KEY_CONTROL_0170_RCS
    return False


def _written_before_key_controls(base: dict) -> bool:
    """Whether a build without Settings' key controls last wrote *base*.

    Only such a file can hold ``agent.kas_api_key_sign_in: false`` as the default a
    whole-document save materialized: v0.14.0 to v0.16 and the 0.17.0 builds before
    rc.4 wrote it on every one (:func:`_stamp_0170_lacks_key_controls`). A 0.17.0
    build from rc.4 on and a 0.18.0 build, a nightly or insider one included, carry
    Stop using key and Remove key, whose ``false`` an earlier pre-release wrote with
    no ack. Such a file may also hold a ``false`` an earlier pre-release wrote on its
    own; the two cannot be told apart, so it keeps its ``false``, the safe side. So
    does a file with no stamp: a hand-written or mounted ``config.json``. The stamp
    sits in ``config.json``, which the agent sandbox seals, unlike the ack sidecar.
    """
    stamp = _stamp(base)
    version = _stamp_release_line(stamp)
    if version is None:
        return False
    if version == (0, 17, 0):
        return _stamp_0170_lacks_key_controls(stamp)
    return version < (0, 17, 0)


def _written_before_memory_index_on(base: dict) -> bool:
    """Whether a build before 0.16.0 last wrote *base*, 0.16.0 pre-releases included:
    only such a file can hold ``memory.index.mode: "off"`` as the default a full
    rewrite materialized (main and its nightly and insider builds said 0.16.0 and
    still shipped ``off``). A file a 0.16.0 release or later wrote, or one with no
    stamp, holds a choice.

    shortcut: a pre-release built after the default turned on reads as before too,
    so on it an ``off`` nobody acknowledged (a hand edit) is replaced once, with the
    restore line; drop the pre-release case once no 0.16.0 pre-release is in use.
    """
    return _stamp_before_release(_stamp(base), (0, 16, 0))


def _written_before_windows_stay(base: dict) -> bool:
    """Whether a build up to 0.19.0 last wrote *base*: only such a file can hold
    ``browser.windows.idle_minutes: 15`` or ``max_open: 4`` as the default a full rewrite
    materialized. 0.19.0 itself is among them: its release line carries those numbers. One that
    `config set` writes is acknowledged as it is written.
    A file with no stamp holds a choice."""
    line = _stamp_release_line(_stamp(base))
    return line is not None and line <= (0, 19, 0)


def _overlay_stt_provider() -> object:
    """``stt.provider`` as ``config.local.json`` states it, or ``_ABSENT``.

    Best-effort, like every other overlay reader: an unreadable or malformed
    overlay says nothing, which leaves the base value standing -- the same answer
    the loader reaches when it warns and skips that file. Only a regular file is
    opened, as the loader does, because this runs inside ``load()`` on the event
    loop and opening a FIFO there would block it.
    """
    # Imported at call time: the loader imports this module.
    from kiro_crew.config.loader import config_local_path, read_endorsed_config_text

    try:
        local_path = config_local_path()
        # A name that exists but is not a regular file (a FIFO) is never opened. A
        # MISSING one is still read: its endorsed copy, if any, is what the load
        # merges, and the reader opens nothing at the name then.
        if local_path.exists() and not local_path.is_file():
            return _ABSENT
        raw = json.loads(read_endorsed_config_text(local_path))
    except (OSError, ValueError, RecursionError):
        # ValueError covers malformed JSON and invalid UTF-8 alike.
        return _ABSENT
    stt = raw.get("stt") if isinstance(raw, dict) else None
    if isinstance(stt, dict) and "provider" in stt:
        return stt["provider"]
    return _ABSENT


#: Rows a load could not judge because the edition had not been installed yet.
#: Boot reloads the config once it is, so the row is judged then
#: (``bootstrap._refresh_stt_for_edition``).
_DEFERRED_ROWS: set[str] = set()


def take_deferred_rows() -> set[str]:
    """Return and forget the rows a pre-boot load left unjudged."""
    rows = set(_DEFERRED_ROWS)
    _DEFERRED_ROWS.clear()
    return rows


def _stt_resolves_auto_locally(base_data: dict) -> bool:
    """Whether the EFFECTIVE ``stt.provider`` runs ``"auto"`` as auto-detection.

    Only the local recogniser auto-detects; every other provider resolves
    ``"auto"`` to ``en-US`` (``SttConfig.effective_language_code``), so there a
    stored ``en-US`` already behaves exactly like the current default.

    The provider is read the way the loader resolves it, with
    ``config.local.json`` deep-merged over the base, because the recogniser that
    runs is the effective one. A base-only read would hide the row on a base
    ``transcribe`` that an overlay ``local`` replaces, and raise it on a base with
    no provider that an overlay ``transcribe`` replaces.
    """
    # Imported at call time: config.sections is the whole schema and its
    # dependencies, and this module is otherwise import-light.
    from kiro_crew import speech_providers
    from kiro_crew.config.sections import STT_PROVIDER_LOCAL, stt_provider_resolution

    provider = _overlay_stt_provider()
    if provider is _ABSENT:
        stt = base_data.get("stt")
        provider = stt.get("provider") if isinstance(stt, dict) else None
    if provider is None and speech_providers.registry_pending():
        # No provider stored, so the edition default picks it, and the edition is
        # not installed yet: the CLI loads config once before boot. Judging now
        # against the built-in default warns about a value the post-boot answer
        # ('kirocrew config defaults') calls fine. Boot reloads and judges it.
        _DEFERRED_ROWS.add("stt.language_code")
        return False
    return stt_provider_resolution(provider) == STT_PROVIDER_LOCAL


def _small_memory_host_applies(_base_data: dict) -> bool:
    """Whether ``"auto"`` differs from a stored 3600 here: only on a small machine.

    Elsewhere ``"auto"`` resolves to 3600 (``embeddings_settings``), so a stored
    3600 already behaves like the default and is not drift.
    """
    # Imported at call time: keeps the embedding runtime out of the loader's import.
    from kiro_crew.embeddings_settings import small_memory_host

    return small_memory_host()


def _stale_unsandboxed_exec_false_applies(_base_data: dict) -> bool:
    """Whether a stored ``agent.sandbox_allow_unsandboxed_exec: false`` may be stale here.

    True only on Windows, read through the loader's own resolver so tests that pin
    the platform verdict pin this row too. Never inside a pod: every pod home is
    fresh, and its seed floor (``pod.runtime._force_seed_agent_security``) writes
    that false on purpose.
    """
    if os.environ.get("KIROCREW_POD") == "1":
        return False
    # Imported at call time: the loader imports this module.
    from kiro_crew.config.loader_document import unsandboxed_exec_platform_default

    return unsandboxed_exec_platform_default()


# The session handle waits min(suspect, hard cap) before acting on a tool stall, so
# the two tool-stall rows only move that window together.
_TOOL_STALL_PAIR_NOTE = (
    "the tool-stall window is the smaller of watchdog.tool_stall_suspect_secs and "
    "watchdog.tool_stall_hard_cap_secs, so while either still holds 3600.0 the window "
    "stays at an hour; adopt both to get the current 5400-second window"
)


# The explicit, versioned registry of superseded defaults. APPEND-ONLY: a future
# default change that existing installs should be told about adds an entry here.
#
# A forgotten entry means that one field's drift goes unreported, which is the
# known cost of an explicit list. It is accepted because the alternative -- deriving
# "was this value chosen or merely materialized" automatically -- is exactly the
# provenance the config layer does not have.
# Both metrics disk caps carry the same caveat: 0 is a real setting, and adopting
# deletes the shards past the new cap.
_METRICS_CAP_NOTE = (
    "0 means no limit and is a supported setting; it only matters while local "
    "metric recording is on, and adopting the new cap deletes the metric shards "
    "past it."
)


SUPERSEDED_DEFAULTS: tuple[SupersededDefault, ...] = (
    # False costs env-declaring servers their pooling, so the default is True.
    #
    # REPORT-ONLY: a stored ``False`` is also the documented opt-out for a server
    # that must not share a backend (``test_a_real_false_still_turns_it_off``), so
    # un-materializing it would turn pooling ON for an operator who turned it off.
    SupersededDefault(
        dotted_key="mcp_gateway.forward_declared_env",
        old_default=False,
        new_default=True,
        changed_in="#4566",
    ),
    # 90.0 is the validator's maximum and the most expensive value: credits scale
    # with context and steepen near the ceiling, so the default is 70.0.
    #
    # REPORT-ONLY: ``test_a_persisted_ceiling_value_is_left_alone`` pins that a
    # stored 90.0 keeps resolving 90.0; maxing the slider out is a deliberate choice,
    # and holding it costs money, not a broken feature.
    SupersededDefault(
        dotted_key="session.autocompact_pct",
        old_default=90.0,
        new_default=70.0,
        changed_in="#4388",
    ),
    # Every provider produces partial results, so streaming defaults to True. A
    # stored False shows text only after the speaker stops.
    #
    # REPORT-ONLY: every user who turns streaming off stores exactly the old
    # default, and ``test_put_persists_streaming`` pins that it survives a load.
    SupersededDefault(
        dotted_key="stt.streaming",
        old_default=False,
        new_default=True,
        changed_in="0.5.0",
    ),
    # A stored turbo still works (it resolves onto large-v3-turbo) but is a 1.6 GB
    # first-use download where base is 148 MB.
    #
    # REPORT-ONLY: the picker offers turbo, so wanting the larger model stores these
    # bytes, and adopting would change transcription accuracy without asking.
    #
    # stt.provider is not registered: a stored retired provider is coerced at parse
    # time, so the stored value does not win and there is no drift.
    SupersededDefault(
        dotted_key="stt.model",
        old_default="turbo",
        new_default="base",
        changed_in="0.5.0",
    ),
    # The budget is nullable and launch-class: 25 s desktop, 90 s managed service.
    #
    # REPORT-ONLY: ``test_explicit_desktop_default_is_preserved_for_managed_service``
    # pins that a managed service storing 25 keeps 25, a supported configuration
    # (``test_legacy_materialized_desktop_default_is_reported_not_rewritten`` too).
    SupersededDefault(
        dotted_key="dashboard.loop_stall_exit_after_secs",
        old_default=25,
        new_default=None,
        changed_in="#6651",
        new_default_display="unset (automatic: 25s desktop / 90s managed service)",
    ),
    # 0 means automatic, which now also resolves to 5 (the five most recently
    # opened Crews, SSH and relay together), so a stored 5 behaves the same.
    #
    # REPORT-ONLY: plausible values are about 1..10, so an operator with five crews
    # who types 5 stores exactly the old default.
    SupersededDefault(
        dotted_key="instances.warm_set_cap",
        old_default=5,
        new_default=0,
        changed_in="#7248",
        new_default_display="0 (automatic: the 5 most recently opened)",
    ),
    # A stored False withdraws session control from every ordinary agent. Crew
    # members and the owner-tab Conductor keep a creator-fenced dispatch bypass
    # unless agent.member_dispatch is also False. False is a supported operator
    # withdrawal, so this stays report-only: Doctor can name the stale-default
    # possibility without overriding an operator's explicit security choice.
    # ``meaning_moved`` puts the ``note`` on the load-path line, so an operator
    # who chose False to withdraw it from every agent reads what still dispatches
    # before choosing ``--keep``.
    SupersededDefault(
        dotted_key="agent.session_control",
        old_default=False,
        new_default=True,
        changed_in="#8375",
        meaning_moved=True,
        note=(
            "false still lets a Bot's DM session and the Conductor in your own "
            "dashboard tab drive the workers they created; set "
            "agent.member_dispatch to false to withdraw that too"
        ),
    ),
    # MCP sharing is on by default so every stdio server shares one backend. A
    # stored False in a file a pre-0.15 build wrote may be the old default a full
    # rewrite wrote out, or the owner's own off from the Settings switch; the bytes
    # are the same. Report-only: an off the owner chose is never turned back on.
    SupersededDefault(
        dotted_key="mcp_gateway.enabled",
        old_default=False,
        new_default=True,
        changed_in="0.15.0",
        note="A shared server's backend runs in the global sandbox (outside it on Windows).",
        applies=_written_before_default_sharing,
    ),
    # A stored 7200 cuts a turn at two hours, below the longest turn the shipped
    # budgets produce, so the agent stops mid-work. auto_adopt: a runaway backstop
    # with a single meaning, so un-materializing it overrides no opt-out.
    SupersededDefault(
        dotted_key="agent.chat_turn_timeout_secs",
        old_default=7200,
        new_default=14400,
        changed_in="#8949",
        auto_adopt=True,
    ),
    # A stored 1800 reaps every subagent at 30 minutes, which is what a wide fan-out
    # of ordinary work exceeds, so the parent collects timeouts instead of results.
    # Report-only since the default became no deadline: adopting removes the stored
    # value, so an unacknowledged 1800 the operator typed would leave every run with no
    # deadline at all, which only the operator decides. Installs adopted before keep
    # their ledger record.
    SupersededDefault(
        dotted_key="agent.subagent_timeout_secs",
        old_default=1800,
        new_default=0,
        new_default_display="0 (no deadline)",
        changed_in="#8891",
    ),
    # A stored 10800 is the deadline the old default put on every subagent. It may
    # be a cap the operator chose, so the row stays report-only: adopting it lifts
    # that deadline, which only the operator decides.
    SupersededDefault(
        dotted_key="agent.subagent_timeout_secs",
        old_default=10800,
        new_default=0,
        new_default_display="0 (no deadline)",
        changed_in="#54932",
    ),
    # A stored 4.0 means 4 GB must stay free AFTER every start, which a 16 GB
    # laptop rarely has, so subagents never leave the queue. No suite pins a stored
    # 4.0 as supported, and the opt-out is 0. One-shot: a 4.0 set back is kept.
    SupersededDefault(
        dotted_key="agent.spawn_min_memory_gb",
        old_default=4.0,
        new_default=2.0,
        changed_in="#15890",
        auto_adopt=True,
    ),
    # False meant the full skills dump on 0.6.0 and earlier; it now selects the
    # short entry naming the eight hottest skills.
    #
    # REPORT-ONLY: False is the supported switch to the short entry. ``meaning_moved``
    # puts the ``note`` on the load-path line too, so keeping False is not mistaken
    # for keeping the 0.6.0 behaviour.
    SupersededDefault(
        dotted_key="skills.lazy_load",
        old_default=False,
        new_default=True,
        changed_in="#12131",
        meaning_moved=True,
        note=(
            "false meant the full skills dump on 0.6.0 and earlier; today it "
            "selects the shorter entry naming only the eight hottest skills, so "
            "keeping it keeps that shorter entry"
        ),
    ),
    # A stored 2.0 is not broken, only slow: a 16-wide fan-out takes half a minute
    # to fill instead of four seconds.
    #
    # REPORT-ONLY: the field is documented as the knob to raise when the host or the
    # provider is the bottleneck, so 2.0 is an ordinary deliberate value.
    SupersededDefault(
        dotted_key="agent.subagent_spawn_stagger_secs",
        old_default=2.0,
        new_default=0.25,
        changed_in="#12203",
    ),
    # A stored 1536 MiB recycles any idle session whose process tree passes it,
    # which an agent with several MCP servers reaches after one heavy turn. A stored
    # 0 is the documented off switch, not drift.
    #
    # REPORT-ONLY: 1536 is an ordinary deliberate ceiling, and holding it is
    # survivable -- a recycled session keeps its history and restarts its process
    # on the next message.
    SupersededDefault(
        dotted_key="session.watchdog_rss_max_mb",
        old_default=1536,
        new_default=4096,
        changed_in="#16393",
    ),
    # The language default is auto-detect. On the local recogniser a stored 'en-US'
    # keeps forcing English, so dictation in any other language is recognised as
    # English. Every other provider resolves 'auto' to 'en-US', so ``applies`` keeps
    # the row quiet there, judged on the effective provider, overlay included.
    #
    # REPORT-ONLY: 'en-US' is a locale an operator picks on purpose, and adopting
    # would change what the recogniser listens for without asking.
    SupersededDefault(
        dotted_key="stt.language_code",
        old_default="en-US",
        new_default="auto",
        changed_in="#9246",
        applies=_stt_resolves_auto_locally,
    ),
    # The gate sends min(this budget, the owner's consented history ceiling), so a
    # stored 0 sends no earlier turns whatever the consent allows.
    #
    # REPORT-ONLY: 0 is a supported way to send less than the owner agreed to. The
    # ``note`` is an adoption caveat, not a moved meaning, so it stays off the
    # load-path line.
    SupersededDefault(
        dotted_key="decisions.history_budget_chars",
        old_default=0,
        new_default=2000,
        changed_in="#12928",
        note=(
            "adopting raises it only up to the history ceiling your decision consent "
            "recorded, and changes nothing where that consent recorded none"
        ),
    ),
    # The four UNKNOWN-verdict watchdog windows; none acts on a session the liveness
    # oracle attests as WORKING. A short stale or silent-think window cancels and
    # regenerates a live think. A short tool-stall window cancels an unattested tool
    # after an hour, and recovery does not re-run it, so its work is lost; 5400
    # clears the task runner's ninety-minute test command.
    #
    # REPORT-ONLY: each window is a knob an operator tightens on purpose (the
    # tool-stall pair has a per-agent override), so a stored value is deliberate.
    #
    # The tool-stall pair is coupled through min(suspect, hard cap), so both rows
    # carry ``_TOOL_STALL_PAIR_NOTE``: adopting one alone does not move the window.
    SupersededDefault(
        dotted_key="watchdog.stale_window_secs",
        old_default=300.0,
        new_default=600.0,
        changed_in="#8949",
    ),
    SupersededDefault(
        dotted_key="watchdog.tool_stall_suspect_secs",
        old_default=3600.0,
        new_default=5400.0,
        changed_in="#8949",
        note=_TOOL_STALL_PAIR_NOTE,
    ),
    SupersededDefault(
        dotted_key="watchdog.tool_stall_hard_cap_secs",
        old_default=3600.0,
        new_default=7200.0,
        changed_in="#8949",
        note=_TOOL_STALL_PAIR_NOTE,
    ),
    SupersededDefault(
        dotted_key="watchdog.model_silent_probe_secs",
        old_default=900.0,
        new_default=1800.0,
        changed_in="#8949",
    ),
    # The session-start gate went from a fixed 2 to "auto" (sized from the host,
    # never below 2). A stored 2 is not broken, only slow on a big host: a burst
    # of starts finishes one per ~1.9 s instead of in parallel.
    #
    # REPORT-ONLY on the stagger's reasoning: the width is the knob an operator
    # lowers when the host or provider is the bottleneck, so 2 is an ordinary
    # deliberate value.
    SupersededDefault(
        dotted_key="agent.session_start_concurrency",
        old_default=2,
        new_default="auto",
        changed_in="#17055",
    ),
    # A stored false asks for a fresh OAuth sign-in to every remote MCP server in
    # every new KAS session, and KAS is the backend an install that never chose one
    # runs, so its owner sees a sign-in that never sticks. auto_adopt: while false
    # was the default the only value an owner had reason to write was true, so a
    # stored false is the materialized default, and no suite pins it. One-shot: a
    # false set back after the adoption is the owner's opt-out and is kept.
    SupersededDefault(
        dotted_key="agent.kas_persist_mcp_sign_in",
        old_default=False,
        new_default=True,
        changed_in="#28630",
        auto_adopt=True,
    ),
    # A stored false leaves a KIRO_API_KEY the gateway starts with unused, and every
    # release from v0.14.0 to v0.17.0-rc.3 wrote it on a whole-document save, the
    # first start included. auto_adopt, by owner decision (the ``docs/decisions/``
    # entry ``a-kiro-api-key-signs-kiro-crew-in-on-every-install-unless-the-owner-turned-it-off``):
    # while false was the
    # default, Settings' key controls were in no release, so a stored false in a file
    # a build before the key controls last wrote is the materialized default. A false
    # in a file a build with them wrote (a nightly's Stop using key wrote it with no ack, and an
    # owner's choice cannot be told from an earlier nightly's default), or in one with
    # no stamp, is kept. One-shot: the false Stop using key, Remove key or a
    # config write saves goes into a file stamped by this build, and a false set
    # back after the adoption is kept.
    SupersededDefault(
        dotted_key="agent.kas_api_key_sign_in",
        old_default=False,
        new_default=True,
        changed_in="#56424",
        auto_adopt=True,
        applies=_written_before_key_controls,
        stamp_bounded=True,
    ),
    # A stored false refuses every KAS agent spawn on Windows. Old full saves
    # (``asdict(agent)``) wrote it on every host without asking, and a stored key
    # outranks the Windows platform default of true. Kiro CLI sessions delegate to
    # kiro-cli's own sandbox and never read the value; KAS sessions do.
    #
    # auto_adopt, on Windows only, by owner decision: with KAS the default, a
    # stored false leaves Crew unable to start any session, whether it was written
    # unasked or on purpose, and kiro-cli confines no KAS process on Windows, so the
    # false bought no isolation there. Adopting gives the posture a new Windows
    # install already has. The one-shot ledger keeps a false set after the
    # adoption, and setup, ``config set`` and Settings saves ack the false they
    # write. Pods and non-Windows hosts are excluded by ``applies``.
    SupersededDefault(
        dotted_key="agent.sandbox_allow_unsandboxed_exec",
        old_default=False,
        new_default=True,
        changed_in="#9758",
        new_default_display="true on Windows",
        auto_adopt=True,
        note=(
            "without this false, agent subprocesses on this Windows host run without "
            "OS isolation, the same as on new installs; old versions saved the false "
            "on every save, and on Windows it blocks every agent session"
        ),
        applies=_stale_unsandboxed_exec_false_applies,
    ),
    # The local metrics disk caps went from 0 (no limit) to 30 days and 100 MB
    # when local recording became on by default. Older builds' first-boot save
    # wrote the whole telemetry section, so most upgraded installs store 0 / 0
    # without having chosen it.
    #
    # REPORT-ONLY: 0 is the documented way to turn each cap off, so a stored 0
    # may be a choice, and adopting a cap prunes shards past it, which cannot be
    # undone. The report says so and the user decides.
    SupersededDefault(
        dotted_key="telemetry.retention_days",
        old_default=0,
        new_default=30,
        changed_in="#22397",
        note=_METRICS_CAP_NOTE,
    ),
    SupersededDefault(
        dotted_key="telemetry.max_total_mb",
        old_default=0,
        new_default=100,
        changed_in="#22397",
        note=_METRICS_CAP_NOTE,
    ),
    # A machine with 16 GiB or less now releases the embedding model after ten idle
    # minutes ("auto"); see docs/request-for-change/rfc-small-machine-embedding-release.md.
    #
    # REPORT-ONLY: an hour is a value an operator sets on purpose, and a stored
    # number is always kept, so the report tells the owner and the owner decides.
    SupersededDefault(
        dotted_key="memory.embedding_idle_evict_secs",
        old_default=3600,
        new_default="auto",
        changed_in="#36969",
        new_default_display='"auto" (600 on a machine with 16 GiB or less)',
        note="a stored number, 3600 included, is kept as your choice; auto picks by memory size",
        applies=_small_memory_host_applies,
    ),
    # Remote Crew went from off to on by default. Old full saves wrote false on
    # every install, so most upgraded installs still store it without having chosen it.
    #
    # REPORT-ONLY: false is also the owner's way to keep this gateway from opening
    # SSH or SSM tunnels to other hosts, and adopting would start doing that without
    # consent. The report says how to turn it on; the owner decides.
    SupersededDefault(
        dotted_key="instances.enabled",
        old_default=False,
        new_default=True,
        changed_in="#39300",
        note=(
            "this setting lets this gateway connect to remote crews over SSH or SSM; "
            "to turn it on, run `kirocrew config set instances.enabled true`, then "
            "restart the gateway"
        ),
    ),
    # The protected copy of app UI scripts went from off to on. Old full saves wrote
    # false on every install, so most upgraded installs store it without having chosen it.
    #
    # REPORT-ONLY: false is also the owner's way to read scripts from the app's
    # folder, so adopting would override an explicit choice. The report says how to
    # turn it on; the owner decides.
    SupersededDefault(
        dotted_key="agent.apps_ui_protected_copy",
        old_default=False,
        new_default=True,
        changed_in="#48798",
        note=(
            "this setting serves app UI scripts from a copy no sandboxed process can "
            "write; to turn it on, run `kirocrew config set agent.apps_ui_protected_copy "
            "true`; it applies on the next script request. The copy follows no link, so "
            "a script reached only through a directory link in ui/ is not served "
            "while it is on"
        ),
    ),
    # A chat's browser window closed after 15 minutes without a step, and an unsent form
    # and a sign-in kept in the tab went with it. It stays open now unless the owner names
    # a time. Whole-document saves wrote the 15 nobody chose into most installs.
    #
    # auto_adopt: with the 15 kept, an upgraded install goes on losing what a person typed.
    # Any other number is the owner's and stays, and so does a 15 set from now on: a Settings
    # save or `config set` acks it, and the adoption is one-shot.
    SupersededDefault(
        dotted_key="browser.windows.idle_minutes",
        old_default=15,
        new_default=None,
        new_default_display="unset (the window stays as long as its chat)",
        changed_in="#63328",
        auto_adopt=True,
        applies=_written_before_windows_stay,
    ),
    # A window stays with its chat, so four places fill up in a day's work and the fifth chat
    # is told the browser is busy.
    #
    # auto_adopt: the same saves wrote the 4. Any other number is the owner's and stays, and
    # so does a 4 that `config set` writes from now on.
    SupersededDefault(
        dotted_key="browser.windows.max_open",
        old_default=4,
        new_default=12,
        changed_in="#63591",
        auto_adopt=True,
        applies=_written_before_windows_stay,
    ),
    # The memory index answers recall from candidates instead of reading every row.
    # Builds before 0.16 shipped it "off" and wrote every default into config.json,
    # so an upgraded install keeps it off with bytes nobody chose. auto_adopt: "off"
    # was the only value those builds offered as the default, and holding it makes
    # every recall on a large store read the whole store. An "off" written since
    # (the stamp is 0.16+, or a Settings save or `config set` acks it) is kept.
    SupersededDefault(
        dotted_key="memory.index.mode",
        old_default="off",
        new_default="on",
        changed_in="0.16.0",
        auto_adopt=True,
        applies=_written_before_memory_index_on,
    ),
    # The lesson origin gate went from off to enforce. Builds before 0.16 wrote
    # "off" into every full save, so an upgraded install keeps lessons from turns
    # no person sent becoming standing rules with bytes nobody chose.
    #
    # REPORT-ONLY: "off" is the documented rollback of the gate, so a stored off may
    # be the owner's choice; the report names it so `--keep` reads as one. No stamp
    # gate: the gateway restamps config.json on start, which would end the report
    # before anyone answered it, so only `--keep` (or a changed value) silences it.
    SupersededDefault(
        dotted_key="memory.lesson_origin_gate",
        old_default="off",
        new_default="enforce",
        changed_in="#48470",
        note=(
            "off is the gate's rollback, and with it lessons from turns no person "
            "sent (another session, an auto-nudge, a cron run) can become standing rules"
        ),
    ),
    # The fact origin gate and the private lesson dedup went from off to enforce. Older
    # full saves wrote "off" for both, so an upgraded install keeps writing facts from
    # turns no person sent, and keeps every copy of a lesson, with bytes nobody chose.
    #
    # REPORT-ONLY, no stamp gate, for the reasons of memory.lesson_origin_gate above.
    SupersededDefault(
        dotted_key="memory.fact_origin_gate",
        old_default="off",
        new_default="enforce",
        changed_in="#53167",
        note=(
            "off is the gate's rollback, and with it facts about you (pref.* and user.*) "
            "can be written from turns no person sent"
        ),
    ),
    SupersededDefault(
        dotted_key="memory.member_lesson_dedup",
        old_default="off",
        new_default="enforce",
        changed_in="#53167",
        note=(
            "off is the dedup's rollback, and with it a private store keeps every copy "
            "of a lesson it already holds"
        ),
    ),
    # Four memory stages went from off to enforce in the 0.14 line (kind routing, lesson
    # fold and rule authority order, then the relevance rule). A config.json a build
    # before it wrote holds "off" for each, so an upgraded install keeps the old blocks
    # with bytes nobody chose.
    #
    # REPORT-ONLY, no stamp gate, for the reasons of memory.lesson_origin_gate above.
    SupersededDefault(
        dotted_key="memory.kind_routing",
        old_default="off",
        new_default="enforce",
        changed_in="#40085",
        note=(
            "off is the stage's rollback, and with it consolidation writes status notes "
            "(a ticket, a CI run, a next step) as facts"
        ),
    ),
    SupersededDefault(
        dotted_key="memory.lesson_fold",
        old_default="off",
        new_default="enforce",
        changed_in="#40085",
        note=(
            "off is the fold's rollback, and with it the rule block keeps every copy of "
            "a near-duplicate rule"
        ),
    ),
    SupersededDefault(
        dotted_key="memory.rule_authority_order",
        old_default="off",
        new_default="enforce",
        changed_in="#40085",
        note=(
            "off is the order's rollback, and with it the rule block lists rules by "
            "relevance, not the ones you taught first"
        ),
    ),
    SupersededDefault(
        dotted_key="memory.relevance_rule",
        old_default="off",
        new_default="enforce",
        changed_in="#43098",
        note=(
            "off is the rule's rollback, and with it a word of one or two letters "
            "admits findings and activity into a new session"
        ),
    ),
)


def _split_dotted(dotted_key: str) -> tuple[tuple[str, ...], str]:
    """Split ``"<section>[.<subsection>...].<field>"`` into its sections and field.

    ``agent.subagent_timeout_secs`` is ``(("agent",), "subagent_timeout_secs")``;
    ``memory.index.mode`` is ``(("memory", "index"), "mode")``. A malformed key (no
    section, or an empty part) raises so a bad registry entry fails loudly in tests
    rather than silently reporting nothing in production.
    """
    parts = dotted_key.split(".")
    if len(parts) < 2 or not all(parts):
        raise ValueError(
            "superseded-default key must be '<section>[.<subsection>...].<field>': "
            + repr(dotted_key)
        )
    return tuple(parts[:-1]), parts[-1]


def _section_of(data: dict, sections: tuple[str, ...]) -> dict | None:
    """The nested object *sections* names in *data*, or ``None`` when one is missing."""
    node: object = data
    for name in sections:
        node = node.get(name) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else None


#: Name of the acknowledgment file inside the data home. Its own file rather than
#: a block in ``config.json``: a ``to_dict()`` rewrite carries only schema fields,
#: so an ack stored in the config document would be dropped by the very
#: materialization behaviour this module exists to report on.
ACK_FILE_NAME = "superseded_acked.json"


class AckPathRefused(OSError):
    """The acknowledgment path is not a plain file we may read or replace.

    An ``OSError`` subclass on purpose: every caller already has to handle a failed
    write on a read-only or full data home, and this is the same class of refusal.
    """


#: Ceiling on the acknowledgment file. The map holds one small entry per registry
#: row, so anything larger is not this file; capping the read keeps a single
#: ``os.read`` bounded, which is what lets it run on the config-load path.
ACK_MAX_BYTES = 64 * 1024


def ack_file_path() -> Path:
    """Return the acknowledgment file's path inside the data home.

    ``config_dir`` is imported lazily for the same reason ``config_path`` is: the
    loader imports this module, so a module-level import would be a cycle.
    """
    from kiro_crew.config.loader import config_dir  # circular import

    return config_dir() / ACK_FILE_NAME


def _read_ack_document() -> object:
    """Read and parse the acknowledgment file, or return ``None``.

    **This runs on the config-load path, which is an event-loop path**, so the read
    must not be able to block indefinitely. The file lives at a path the agent can
    name, and ``open()`` on a FIFO waits for a writer forever -- that would wedge
    the gateway, not merely delay it. Three things keep the read bounded:

    * ``lstat`` refuses anything that is not a REGULAR file, links included;
    * the open carries ``O_NONBLOCK`` and ``O_NOFOLLOW`` where the platform has
      them, so a leaf swapped after the ``lstat`` fails or returns immediately
      instead of waiting;
    * ``fstat`` re-checks the OPENED object and the size, then a single capped
      ``os.read`` finishes it.

    Returns ``None`` for every refusal and every read error. An ack suppresses one
    report line and changes nothing about how config resolves, so the worst
    consequence of ignoring an unreadable file is that the operator is told again.

    The ADOPTION half of the same document cannot be that relaxed: reading an
    unreadable ledger as empty re-enables a one-shot adoption over a value the
    operator restored. :func:`_read_ack_document_status` is the tri-state read that
    tells "no file" apart from "file we could not read", and the adoption path fails
    CLOSED on the latter.
    """
    document, _readable = _read_ack_document_status()
    return document


def _read_ack_document_status() -> tuple[object, bool]:
    """``(parsed document, readable)`` for the sidecar.

    ``readable`` is False only when a file IS there and we could not turn it into a
    document -- a refused shape, a failed read, malformed JSON. A file that simply
    does not exist is ``(None, True)``: nothing was recorded, which is a complete and
    trustworthy answer.

    The distinction exists for exactly one caller. An ack read may treat both cases
    as "says nothing" because the cost is one extra report line. An adoption read may
    not: "no ledger" means never adopted, while "unreadable ledger" means unknown,
    and acting on unknown as if it were never is what deletes a restored value a
    second time.
    """
    path = ack_file_path()
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None, True
    except OSError as e:
        logger.debug("Cannot stat superseded-default sidecar: %s", e)
        return None, False
    if not stat.S_ISREG(st.st_mode) or st.st_size > ACK_MAX_BYTES:
        logger.debug("Ignoring superseded-default acknowledgments: not a plain small file")
        return None, False
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        logger.debug("Ignoring unreadable superseded-default acknowledgments: %s", e)
        return None, False
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_size > ACK_MAX_BYTES:
            return None, False
        raw = os.read(fd, ACK_MAX_BYTES)
    except OSError as e:
        logger.debug("Ignoring unreadable superseded-default acknowledgments: %s", e)
        return None, False
    finally:
        os.close(fd)
    try:
        return json.loads(raw.decode("utf-8")), True
    except (ValueError, RecursionError) as e:
        # Covers both failure modes without restating them: UnicodeDecodeError and
        # json.JSONDecodeError are both ValueError subclasses.
        logger.debug("Ignoring malformed superseded-default acknowledgments: %s", e)
        return None, False


def _map_from_document(raw: object, section: str) -> dict[str, object]:
    """Extract one ``{dotted key: value}`` map from a parsed document.

    Tolerates every other shape for the same reason the read does: this file only
    decides whether a line is printed or an adoption already happened, so a
    document it cannot understand is treated as saying nothing.
    """
    if not isinstance(raw, dict):
        return {}
    found = raw.get(section)
    if not isinstance(found, dict):
        return {}
    return {k: v for k, v in found.items() if isinstance(k, str)}


#: Top-level keys inside the sidecar. ``acked`` is what the operator affirmed;
#: ``adopted`` is what the load path already auto-adopted once. They share one file
#: (and therefore one lock, one bounded read, and one link-refusing write) because
#: both answer the same question about the same registry row, and a second file
#: would be a second thing to lose.
ACK_SECTION = "acked"
ADOPTED_SECTION = "adopted"


def _acked_from_document(raw: object) -> dict[str, object]:
    """Extract the ack map from a parsed document, tolerating any other shape."""
    return _map_from_document(raw, ACK_SECTION)


def acked_superseded() -> dict[str, object]:
    """Return ``{dotted key: acked value}`` from the acknowledgment file.

    Fails SOFT on every problem -- see :func:`_read_ack_document`. That soft read is
    also why the file carries no schema version: any shape it cannot understand is
    already handled, so a version field would have no reader.
    """
    return _acked_from_document(_read_ack_document())


def adopted_superseded() -> dict[str, object]:
    """Return ``{dotted key: the value that was un-materialized}`` already adopted.

    This is the record that makes auto-adoption ONE-SHOT, and it is the whole reason
    an automatic rewrite is safe here at all. Without it, an operator who
    deliberately sets a key back to the old default would have it removed again on
    the next load, forever -- the tool overriding a live choice, which is exactly
    what the report-only design existed to avoid. With it, the rewrite happens at
    most once per key per install and every later value is the operator's.

    Fails SOFT like the ack read. The consequence of losing the file is bounded and
    known: a key could auto-adopt a second time, which un-materializes a value the
    operator may have restored. What keeps that bounded is the ORDER of the two
    writes: the record lands here BEFORE the removal is attempted, and a failed
    record aborts the adoption -- so the map can name a key whose removal then
    failed (a missed improvement, still reported as drift), but never the reverse.
    See :func:`record_adoptions` for why that side of the window was chosen.

    Rendered by ``kirocrew doctor`` and ``kirocrew config defaults`` through
    :func:`adoption_summary`, because the load-path WARNING that announced the
    removal is one line in one gateway log; this map is what an operator reads a
    week later to learn what changed in their file and how to put it back.
    """
    return _map_from_document(_read_ack_document(), ADOPTED_SECTION)


def adopted_superseded_if_readable() -> dict[str, object] | None:
    """The ``adopted`` map, or ``None`` when the sidecar exists but cannot be read.

    The fail-CLOSED read every one-shot adoption decides from: "no file" is a
    complete answer (nothing was ever adopted), while "a file we could not read"
    is unknown, and treating unknown as never re-arms the one-shot over a value
    the operator restored.
    """
    document, readable = _read_ack_document_status()
    return _map_from_document(document, ADOPTED_SECTION) if readable else None


#: The one ledger entry written by a migration rather than by a registry row:
#: ``config.migration``'s legacy ``skills.lazy_load`` rewrite records the stored
#: ``False`` it removes here, so ``doctor`` and ``kirocrew config defaults`` replay it
#: like any other adoption. The ``skills.lazy_load`` registry row has the same key
#: and old value, so :func:`adoption_summary` vouches for the entry through that row,
#: and the marker-first residual (record landed, config write failed) leaves a value
#: that row still lists as drift.
LEGACY_LAZY_LOAD_ADOPTION: tuple[str, object] = ("skills.lazy_load", False)


def _sidecar_holds_unparsable_data() -> bool:
    """True when the sidecar leaf is a PLAIN FILE we could not turn into a document.

    Separates the two reasons a read fails, because they call for opposite answers.
    Bytes in a plain file are the operator's ledger and must not be overwritten
    sight-unseen. A leaf that is not a plain file -- a planted symlink, a FIFO, a
    directory -- holds no ledger of ours, and the write path deliberately renames
    OVER it rather than following it; refusing there would turn "anyone who can
    create this path" into a permanent block on acks and adoptions.

    Reads one ``lstat``. Called under the sidecar lock, so the leaf cannot change
    between this check and the write that follows it in any way that matters: the
    rename-over-leaf is what makes the link case safe regardless.
    """
    try:
        st = os.lstat(ack_file_path())
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def _update_map(
    section: str,
    mutate: Callable[[dict[str, object]], dict[str, object]],
    *,
    wait_for_lock: bool = True,
) -> dict[str, object]:
    """Read-modify-write one *section* of the sidecar under the file's own lock.

    The whole transaction runs inside one lock hold, so two concurrent ``--keep``
    calls cannot both read the same map and have the second replacement drop the
    first operator's acknowledgment.

    *wait_for_lock* must be False on any caller that can run on the asyncio
    event-loop thread. The config LOAD path is one: a blocking acquire there stalls
    every gateway request and the heartbeat for as long as another writer keeps the
    lock. With False the acquire is single-shot and raises ``BlockingIOError`` at
    once instead, which the load path treats as "defer to the next load" -- correct,
    because a held lock means another writer is mid-write and its bytes are exactly
    what must not be clobbered. A CLI caller keeps the wait: it has no loop to stall
    and no later retry.

    **The section not being mutated is carried through unchanged.** Both maps live
    in one document, so a write that serialized only its own section would silently
    delete the other -- an adoption record dropped that way would let a key
    auto-adopt a second time over a value the operator had restored.

    **The write never RESOLVES the leaf.** ``write_config_atomically`` deliberately
    follows a link, because symlinking ``config.json`` into a dotfiles repo is a
    supported setup; here that would let a link planted at this path redirect the
    write onto an arbitrary file. ``atomic_write`` renames a fresh temp file OVER
    the leaf instead, so even a link swapped in after the check below is replaced
    rather than followed -- the check reports the condition, the rename is what
    makes it unexploitable.

    **An UNREADABLE sidecar refuses the write instead of rebuilding it.** Both maps
    are serialized from one read, so a document that could not be parsed would be
    replaced by one built from two empty maps -- and silently dropping the ADOPTED map
    re-arms the one-shot over a value the operator restored. Refusing keeps the
    unreadable bytes for a human to inspect.

    Raises ``OSError`` (including :class:`AckPathRefused` for a link or an unreadable
    document and, on a contended ``wait_for_lock=False`` acquire, ``BlockingIOError``)
    on any filesystem refusal; callers turn that into a controlled CLI error or a
    deferral rather than a traceback.
    """
    path = ack_file_path()
    if platform_compat.is_link_or_junction(path):
        raise AckPathRefused(f"refusing to write through a link at {ACK_FILE_NAME}")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / (path.name + ".lock")
    fd = platform_compat.open_create_or_existing(str(lock_path), os.O_RDWR, 0o600)
    try:
        with platform_compat.file_lock(fd, exclusive=True, wait=wait_for_lock):
            document, readable = _read_ack_document_status()
            if not readable and _sidecar_holds_unparsable_data():
                # REFUSE rather than rebuild, but ONLY for a plain file whose bytes
                # we could not parse. Both maps are serialized from this read, so
                # such a document would be replaced by one built from two empty
                # maps -- and silently dropping the ADOPTED map re-arms the one-shot
                # over a value the operator restored, which is the outcome the
                # ledger exists to prevent. A refusal keeps those bytes for a human
                # to inspect, and every caller already handles OSError.
                #
                # A leaf that is NOT a plain file (a planted symlink, a FIFO) is the
                # opposite case and must NOT refuse: it holds no ledger of ours, and
                # the design deliberately REPLACES it by renaming over it rather
                # than following it. Refusing there would let anyone who can create
                # a path permanently block both acks and adoptions.
                raise AckPathRefused(
                    f"{ACK_FILE_NAME} is a plain file whose contents could not be "
                    "read; refusing to replace it and lose the adoption ledger"
                )
            sections = {
                ACK_SECTION: _map_from_document(document, ACK_SECTION),
                ADOPTED_SECTION: _map_from_document(document, ADOPTED_SECTION),
            }
            updated = dict(mutate(sections[section]))
            sections[section] = updated
            body = {name: values for name, values in sections.items() if values}
            # ``acked`` is always present even when empty: it is the shape every
            # reader before the adoption ledger existed was written against.
            body.setdefault(ACK_SECTION, sections[ACK_SECTION])
            atomic_write(path, json.dumps(body, indent=2) + "\n", mode=0o600)
            return updated
    finally:
        os.close(fd)


def _update_acked(mutate: Callable[[dict[str, object]], dict[str, object]]) -> dict[str, object]:
    """Read-modify-write the acknowledgment map. See :func:`_update_map`."""
    return _update_map(ACK_SECTION, mutate)


def write_acked_superseded(acked: dict[str, object]) -> None:
    """Replace the acknowledgment file's map with *acked*, under its lock."""
    _update_acked(lambda _existing: acked)


def record_acks(dotted_keys: list[str]) -> list[str]:
    """Acknowledge the CURRENTLY stored values for *dotted_keys*; return the keys.

    The config document is re-read and re-checked for drift **under its own lock**,
    not taken from the caller's earlier snapshot: a value changed between the listing
    and this call would otherwise be acknowledged at its superseded snapshot, which
    then silently suppresses the report for a value the operator never affirmed. A
    key that is not drifted is skipped rather than acked.

    The ack write happens inside that same config lock hold, so the recorded value
    cannot be stale by the time it lands. Lock order is config-then-ack at the only
    site that nests them.
    """
    from kiro_crew.config.loader import config_path, update_config_locked  # circular import

    recorded: list[str] = []

    def _under_config_lock(config_doc: dict) -> None:
        still_drifted = {e.dotted_key for e in superseded_default_drift(config_doc, acked={})}
        values: dict[str, object] = {}
        for dotted in dotted_keys:
            if dotted not in still_drifted:
                continue
            stored = _stored_value(config_doc, dotted)
            if stored is not _ABSENT:
                values[dotted] = stored
        if values:
            _update_acked(lambda existing: {**existing, **values})
            recorded.extend(values)
        return None  # read-only: mutate returning None writes no config

    update_config_locked(config_path(), mutate=_under_config_lock, stamp_meta=False)
    return recorded


def drop_acks(dotted_keys: list[str]) -> None:
    """Forget the acknowledgments for *dotted_keys*, under the file's lock.

    Called after an adopt: the acked value is gone, so keeping the entry
    would silence a genuinely deliberate choice made later. A no-op when none of the
    keys is acked, so an adopt on a never-acked key does not touch the file at all.
    """
    if not any(k in acked_superseded() for k in dotted_keys):
        return
    drop = set(dotted_keys)
    _update_acked(lambda existing: {k: v for k, v in existing.items() if k not in drop})


def ack_explicit_write(dotted_key: str, value: object) -> bool:
    """Acknowledge *value* when an operator explicitly writes an auto-adopting old default.

    A Settings save is the operator's answer, exactly as ``--keep`` is. Without the
    ack, saving the round value an ``auto_adopt`` row names as its ``old_default``
    (a two-hour turn limit, say) reads on the next load as a materialized default,
    and the one-shot adoption deletes it -- silently replacing a choice made seconds
    earlier. Recording the value as acknowledged takes it out of drift, which is
    the filter :func:`auto_adoptable` applies first.

    Only ``auto_adopt`` rows are acked. A report-only row loses nothing on load, so
    its report keeps working the way it always has. Nor is a ``stamp_bounded`` row
    whose ``applies`` is False for this build's stamp: the write itself keeps the
    value, so the ledger is not touched, and one that cannot be read does not stop
    the write.

    The caller must hold the config write lock and call this BEFORE the config
    write, the same config-then-ack order :func:`record_acks` uses. A failure
    propagates (``OSError``, including :class:`AckPathRefused`) so the caller
    abandons the write: a value saved without its ack is the one the next load
    would delete. If the ack lands and the config write then fails, the ack only
    holds back adoption of that exact value, which is what the operator asked for.

    Returns True when an ack was recorded.
    """
    for entry in SUPERSEDED_DEFAULTS:
        if entry.dotted_key != dotted_key or not entry.auto_adopt:
            continue
        if type(value) is not type(entry.old_default) or value != entry.old_default:
            return False
        if entry.stamp_bounded and not _applies_to_this_build(entry):
            return False
        _update_acked(lambda existing: {**existing, dotted_key: value})
        return True
    return False


def _applies_to_this_build(entry: SupersededDefault) -> bool:
    """Whether *entry* can adopt a value from a ``config.json`` this build stamped."""
    from kiro_crew import __version__

    return entry.applies is None or entry.applies({"meta": {"lastTouchedVersion": __version__}})


def ack_explicit_write_tree(dotted_key: str, value: object) -> None:
    """:func:`ack_explicit_write` for *value* and, when it is a section, every key in it.

    A whole-section write (``config set memory '{...}'``, a Settings save of one
    section) carries ``memory.index.mode`` as a child, not as the key it names. Same
    caller contract: under the config lock, before the write, and a failure aborts it.
    """
    ack_explicit_write(dotted_key, value)
    if isinstance(value, dict):
        for child, child_value in value.items():
            ack_explicit_write_tree(f"{dotted_key}.{child}", child_value)


def _stored_value(base_data: dict, dotted_key: str) -> object:
    """Return what *base_data* stores at *dotted_key*, or ``_ABSENT``."""
    sections, field = _split_dotted(dotted_key)
    section_data = _section_of(base_data, sections)
    if section_data is None or field not in section_data:
        return _ABSENT
    return section_data[field]


def stored_value_or_none(base_data: dict, dotted_key: str) -> object:
    """Return what *base_data* stores at *dotted_key*, or ``None`` when absent.

    The ``None``-mapping wrapper around :func:`_stored_value` for callers outside
    this module, which have no use for the ``_ABSENT`` sentinel: the adoption ledger
    records what a key held, and a key that held nothing was never adopted. Exported
    so the loader does not carry a second spelling of the same lookup.
    """
    found = _stored_value(base_data, dotted_key)
    return None if found is _ABSENT else found


def _is_acked(entry: SupersededDefault, stored: object, acked: dict[str, object]) -> bool:
    """True when *stored* is the exact value the operator acknowledged for *entry*.

    Type is compared as well as value, for the same reason detection does: ``bool``
    is an ``int`` subclass, so an acked ``0`` must not silence a stored ``False``.
    """
    if entry.dotted_key not in acked:
        return False
    ack = acked[entry.dotted_key]
    return type(stored) is type(ack) and stored == ack


def drift_is_acked(entry: SupersededDefault, acked: dict[str, object]) -> bool:
    """Whether the operator acknowledged the value a drifted *entry* reports.

    A drifted entry's stored value is its ``old_default``. A key can have one row per
    old default (a limit that moved twice), and an acknowledgment answers the one value
    it was given for, so the key alone does not say: an operator who kept an old 100 and
    later stores 1000 has not affirmed the 1000.
    """
    return _is_acked(entry, entry.old_default, acked)


def superseded_default_drift(
    base_data: dict, acked: dict[str, object] | None = None
) -> list[SupersededDefault]:
    """Return the registered entries whose STORED value is the superseded default.

    *base_data* must be the stored base document (``config.json`` alone), never the
    view produced by merging ``config.local.json`` over it. The overlay is a
    separate user-owned file applied at read time; a value it supplies is the
    operator's live choice and says nothing about what the base has materialized,
    so reporting on the merged view would both miss real drift in the base and
    describe a value the base does not hold.

    *acked* is the acknowledgment map; passing ``None`` reads the acknowledgment
    file. Pass ``{}`` to get the unacknowledged truth -- what an operator asking
    "what am I still holding?" wants to see even for values they already affirmed.

    An entry is reported only when the stored value equals ``old_default`` with the
    same type -- ``bool`` is an ``int`` subclass, so requiring the type as well
    keeps a stored ``0`` from being read as ``False``. An absent section, an absent
    key, or any other value is not drift: those already resolve to the current
    dataclass default at parse time, which is the desired outcome. Nor is a row
    whose ``applies`` predicate rejects the install: there the old and new defaults
    behave the same, so there is nothing to adopt.

    Reads *base_data* (and, unless *acked* is supplied, the acknowledgment file;
    and, for a stored value an ``applies`` predicate has to judge, the
    ``config.local.json`` field that predicate decides on) and returns a list.
    Nothing is mutated; no config is written.
    """
    if acked is None:
        acked = acked_superseded()
    drifted: list[SupersededDefault] = []
    for entry in SUPERSEDED_DEFAULTS:
        sections, field = _split_dotted(entry.dotted_key)
        section_data = _section_of(base_data, sections)
        if section_data is None or field not in section_data:
            continue
        stored = section_data[field]
        if type(stored) is not type(entry.old_default) or stored != entry.old_default:
            continue
        if entry.applies is not None and not entry.applies(base_data):
            continue
        if _is_acked(entry, stored, acked):
            continue
        drifted.append(entry)
    return drifted


#: Set by :func:`hold_auto_adoption`; read by :func:`auto_adoptable`.
_adoption_held = False


def hold_auto_adoption(held: bool = True) -> None:
    """Adopt nothing, and write nothing back, on this process's loads while held.

    For ``kirocrew config defaults``, where an operator answers these rows by name:
    the CLI loads the config several times before the command runs, and if one of
    those loads adopted first, ``--keep`` could never keep the stored value. Any
    other write-back would restamp the file, and the old stamp is what
    ``memory.index.mode``'s ``applies`` reads. ``--adopt`` writes by name itself.
    The CLI entry point releases it when the command returns.
    """
    global _adoption_held
    _adoption_held = held


def adoption_held() -> bool:
    """Whether :func:`hold_auto_adoption` holds this process's loads."""
    return _adoption_held


def auto_adoptable(
    base_data: dict,
    *,
    acked: dict[str, object] | None = None,
    adopted: dict[str, object] | None = None,
) -> list[SupersededDefault]:
    """Return the drifted entries this install may un-materialize automatically.

    Three filters, and each one is a separate reason a rewrite would be wrong:

    * the entry must be DRIFTED -- the stored value equals ``old_default``, type
      included, which is what :func:`superseded_default_drift` decides;
    * the entry must carry ``auto_adopt`` -- the per-key statement that the old
      value has no second meaning a rewrite could override;
    * the key must not already be in the adoption ledger -- adoption is one-shot, so
      a value the operator set back to the old default after we adopted once is
      theirs and stays.

    An ACKED key is excluded by the drift filter itself: an affirmed value is the
    operator's answer, and answering is precisely what makes it not drift. That
    ordering matters -- ``--keep`` must be able to pre-empt an adoption that has not
    happened yet, not merely silence the line about it.

    Reads only. Both maps may be supplied to keep this pure in tests; ``None`` reads
    the sidecar -- and an UNREADABLE sidecar returns nothing rather than treating it
    as empty. Reading a ledger we could not parse as "nothing was ever adopted"
    re-arms the one-shot over a value the operator restored, which is the one outcome
    the ledger exists to prevent; declining to adopt this load costs at most a
    deferral to the next one.

    Returns nothing while :func:`hold_auto_adoption` holds.
    """
    if _adoption_held:
        return []
    if adopted is None:
        adopted = adopted_superseded_if_readable()
        if adopted is None:
            logger.warning(
                "Not adopting any superseded default this load: %s exists but could "
                "not be read, so an already-adopted key cannot be told from a value "
                "the operator restored",
                ACK_FILE_NAME,
            )
            return []
    return [
        entry
        for entry in superseded_default_drift(base_data, acked=acked)
        if entry.auto_adopt and entry.dotted_key not in adopted
    ]


def record_adoptions(values: dict[str, object]) -> dict[str, object]:
    """Record ``{dotted key: the value about to be un-materialized}`` as ADOPTED.

    Written BEFORE the removal, and a failure propagates so the caller abandons the
    adoption entirely. The order is the whole design, and it is chosen for its WORST
    CASE, because ``config.json`` and this sidecar are two files with no shared
    transaction -- one of the two windows below is unavoidable:

    * **marker first** (this): the marker can be durable while the removal failed. The
      key is then never adopted again, so the operator keeps the value they already
      had, the drift report still names it, and ``kirocrew config defaults --adopt``
      applies it by hand. A missed improvement.
    * **removal first**: the removal can land while the marker did not. Nothing
      suppresses a future adoption, so if the operator later RESTORES that value on
      purpose, the next load deletes it again -- and being deleted twice is precisely
      what the one-shot guarantee exists to prevent. A destroyed choice.

    A missed improvement is recoverable by one documented command; a destroyed choice
    is not recoverable at all, and no ordering, retry or compensating write removes
    the window -- each only moves it onto another write that can fail the same way.
    So the marker goes first and the failure lands on the harmless side.

    The lock acquire is SINGLE-SHOT (``wait_for_lock=False``). The only caller is the
    config-load migration, which runs on the asyncio event-loop thread in places, and
    a blocking acquire there stalls the gateway for as long as another writer holds
    the sidecar. A contended acquire raises ``BlockingIOError`` instead, which is the
    deferral the surrounding migration already knows how to take.

    The value is recorded rather than a bare key so the ledger says what was taken
    away, which is what a ``doctor`` line or a bug report needs.
    """
    return _update_map(
        ADOPTED_SECTION, lambda existing: {**existing, **values}, wait_for_lock=False
    )


@dataclass(frozen=True)
class CoercedValue:
    """One stored value the loader must REPLACE at parse time, not merely override.

    Distinct from :class:`SupersededDefault`, and the difference decides what an
    operator can do about it. A superseded default is a value that still works and
    still wins, so it may be a deliberate choice and must not be rewritten. A
    coerced value cannot win: the loader replaces it because it names something that
    does not exist, so there is no choice to preserve -- which makes removing it
    unambiguously safe, and makes affirming it meaningless.

    Left in place it is inert bytes that buy nothing and cost a warning on every
    single load, forever, because a load never writes.

    ``is_coerced`` rides on the ENTRY rather than living in the detector's loop, so
    appending a retirement is genuinely sufficient. A detector that switched on
    ``dotted_key`` instead would leave an appended entry silently unreported -- no
    test goes red, the operator just keeps getting a warning nothing can clear.
    """

    dotted_key: str
    #: What the loader replaces the stored value WITH, given that value. A
    #: callable rather than one string because the answer can depend on the value
    #: (a retired speech provider becomes ``local``, an unknown one ``off``), and
    #: ``--adopt`` must materialize exactly that answer rather than delete the key:
    #: deletion resolves to the section DEFAULT, which is not always what the
    #: stored value resolved to, and an adoption that changes the effective
    #: setting is the one thing the command promises never to do.
    resolves_to: Callable[[object], str]
    #: Section default for the key, so an adoption whose resolution IS the default
    #: can delete the key (an absent key resolves to it) rather than write it. A
    #: callable when the absent-key answer can move at runtime (an edition's
    #: ``default_stt()``): deleting the key must land where the stored value did.
    default: "str | Callable[[], str]"
    reason: str
    is_coerced: Callable[[object], bool]

    def adopted_value(self, stored: object) -> str | None:
        """What ``--adopt`` should leave in the file for *stored*: a value to
        write, or ``None`` to delete the key because the default already answers."""
        resolved = self.resolves_to(stored)
        default = self.default() if callable(self.default) else self.default
        return None if resolved == default else resolved


def _stt_provider_default() -> str:
    """What an absent ``stt.provider`` resolves to, the edition's default included."""
    from kiro_crew.config.sections_stt import default_stt_provider  # circular import

    return default_stt_provider()


def _stt_provider_is_coerced(value: object) -> bool:
    """Ask the section that owns ``stt.provider`` whether *value* is inert.

    The judgment of what is selectable belongs there, so the surface offering to
    remove a value cannot come to disagree with the loader about which providers are
    dispatchable. Imported lazily: the loader pulls this module into its own import
    chain, so a module-level ``sections`` import would be a cycle.
    """
    from kiro_crew.config.sections import stt_provider_is_coerced  # circular import

    return stt_provider_is_coerced(value)


def _stt_provider_resolution(value: object) -> str:
    """What the loader runs for a stored ``stt.provider`` of *value*.

    The loader's own rule, not a restatement of it: a retired name resolves to
    ``local`` and anything else to ``off``, and ``--adopt`` writes whichever the
    loader would have chosen so the effective provider does not move. The pure
    resolver, not the validating wrapper: adoption is a decision about the value,
    not a load, so the load-time notice is not wanted here.
    """
    from kiro_crew.config import sections  # circular import

    return sections.stt_provider_resolution(value)


#: Stored values the loader coerces. One entry today; append as retirements land.
COERCED_VALUES: tuple[CoercedValue, ...] = (
    CoercedValue(
        dotted_key="stt.provider",
        resolves_to=_stt_provider_resolution,
        default=_stt_provider_default,
        reason=(
            "names a retired speech provider (voice input runs on 'local') or an "
            "unknown one (no recogniser runs, as if it were 'off')"
        ),
        is_coerced=_stt_provider_is_coerced,
    ),
)


def coerced_value_drift(base_data: dict) -> list[tuple[CoercedValue, object]]:
    """Return ``(entry, stored value)`` for each registered key the loader coerces."""
    found: list[tuple[CoercedValue, object]] = []
    for entry in COERCED_VALUES:
        sections, field = _split_dotted(entry.dotted_key)
        section_data = _section_of(base_data, sections)
        if section_data is None or field not in section_data:
            continue
        stored = section_data[field]
        if entry.is_coerced(stored):
            found.append((entry, stored))
    return found


def coercion_summary(entry: CoercedValue, stored: object) -> str:
    """One line describing a coerced stored value and the only useful answer to it."""
    resolved = entry.resolves_to(stored)
    return (
        f"{entry.dotted_key} is stored as {stored!r}, which {entry.reason}. "
        f"The stored value cannot take effect; it runs as {resolved!r}, and adopting "
        f"writes that so the setting stops changing under a warning on every load."
    )


def adopt_coerced_keys(base_data: dict, entries: list[tuple[CoercedValue, object]]) -> list[str]:
    """Materialize each coerced key as what it resolves to, in place; return them.

    A resolution equal to the section default is written as the ABSENCE of the key
    (an absent key resolves to the default); any other resolution is written as the
    value itself. Either way the loader runs the same provider before and after,
    which is what makes adoption safe to offer for a value the operator may not
    understand. Mutates the dict the CALLER read under its own lock.
    """
    adopted: list[str] = []
    for entry, stored in entries:
        sections, field = _split_dotted(entry.dotted_key)
        section_data = _section_of(base_data, sections)
        if section_data is None or field not in section_data:
            continue
        replacement = entry.adopted_value(stored)
        if replacement is None:
            del section_data[field]
        else:
            section_data[field] = replacement
        adopted.append(entry.dotted_key)
    return adopted


def drop_drifted_keys(base_data: dict, dotted_keys: list[str]) -> list[str]:
    """Remove *dotted_keys* from *base_data* in place; return the ones removed.

    Removal is how a stored value is un-materialized: the loader resolves an absent
    key as ``data.get(key, DEFAULT)``, so the current default applies from the next
    load and the next full rewrite materializes it. Mutates the dict the CALLER
    read under its own lock; this function opens nothing.

    An emptied section is left in place -- an empty object resolves identically to
    an absent one, and removing it would widen the diff for no gain.
    """
    removed: list[str] = []
    for dotted in dotted_keys:
        sections, field = _split_dotted(dotted)
        section_data = _section_of(base_data, sections)
        if section_data is not None and field in section_data:
            del section_data[field]
            removed.append(dotted)
    return removed


def _terminal_safe(value: object) -> str:
    """Render *value* so a string out of the sidecar cannot drive the terminal.

    The ledger is a plain file the agent sandbox can write, so every string read
    back out of it is untrusted input headed for the operator's terminal, where ESC
    and BEL start and end sequences the terminal EXECUTES rather than displays (an
    OSC 52 writes the clipboard, silently). Control characters are escaped rather
    than stripped so the value stays diagnosable. ``str.isprintable()`` is False for
    exactly the C0/C1 range plus the separators and format characters, and True for
    ordinary text in any script, so a real key or value is unharmed.
    """
    return "".join(ch if ch.isprintable() else f"\\x{ord(ch):02x}" for ch in str(value))


def adoption_summary(dotted_key: str, removed: object) -> str:
    """One line describing an auto-adopted key, shared by ``doctor`` and the CLI.

    Worded as a record of what happened plus the exact undo, and nothing else: the
    loader's WARNING at adoption time carries the same two facts, and this is the
    on-demand replay of it for an operator who did not see that log line. It says
    the key was removed from ``config.json`` and no more -- ``config.local.json``
    may still carry it, so "the default now applies" would be false there -- and it
    does not claim the operator never chose *removed*, which the mechanism cannot
    know. It also allows for the marker-first window: the ledger entry lands BEFORE
    the removal, so an entry whose config write then failed describes a value that
    is still stored (and still listed as drift, which is how the operator tells).

    Both fields come from the sidecar, a plain file the agent sandbox can write, so
    both are untrusted output. Two rules follow. Every character printed is passed
    through :func:`_terminal_safe`. And the pasteable restore command is built ONLY
    from registry literals: the entry is matched against ``SUPERSEDED_DEFAULTS`` by
    key and by exact value (type included), and the command names the registry's own
    key and value rather than the sidecar's bytes. No quoting scheme is portable
    across every shell the operator might paste into (POSIX quoting leaves
    ``cmd.exe`` metacharacters live), so a value the registry does not vouch for gets
    no command at all -- it is shown, escaped, as unrecognised.
    """
    key = _terminal_safe(dotted_key)
    shown = _terminal_safe(repr(removed))
    vouched = next(
        (
            entry
            for entry in SUPERSEDED_DEFAULTS
            if entry.dotted_key == dotted_key
            and type(removed) is type(entry.old_default)
            and removed == entry.old_default
        ),
        None,
    )
    if vouched is None:
        return (
            f"{key}: auto-adoption recorded for stored value {shown}, which no registered "
            f"default explains; no restore command is offered for it"
        )
    # A bool is spelled as JSON, the way config.json and every doc spell it.
    old = vouched.old_default
    typed = json.dumps(old) if isinstance(old, bool) else old
    note = f" Note: {vouched.note}." if vouched.note else ""
    return (
        f"{key}: stored value {shown} was removed from config.json on upgrade (if that "
        f"write failed the value is still stored and still listed as drift).{note} "
        f"Restore it with: kirocrew config set {vouched.dotted_key} {typed}"
    )


def drift_summary(entry: SupersededDefault) -> str:
    """One line describing *entry*'s drift, shared by the log and ``doctor``.

    Kept in one place so the two surfaces cannot drift into describing the same
    condition differently, and worded as a statement of fact plus the operator's
    options -- this mechanism does not know whether the stored value was chosen
    deliberately, and must not imply the value is wrong.

    The remedy names the value in JSON spelling (``true``, ``null``, ``"auto"``),
    because ``config.json`` is where the operator types it and a Python ``True``
    there is invalid JSON. A row's ``note`` is appended, so every surface that
    renders the row also says what the stored value now means.
    """
    new_default = entry.new_default_display or repr(entry.new_default)
    adoption = (
        "removing the key or setting it to JSON null"
        if entry.new_default is None
        else f"removing the key or setting it to {json.dumps(entry.new_default)}"
    )
    text = (
        f"{entry.dotted_key} is stored as {entry.old_default!r}, which was the default "
        f"before {entry.changed_in} changed it to {new_default}. An install that "
        f"predates that change keeps the old value because a stored value beats the "
        f"default. If {entry.old_default!r} was not a deliberate choice, {adoption} "
        f"adopts the current default."
    )
    return f"{text} Note: {entry.note}." if entry.note else text


def render_doctor_section(issues: list[str]) -> None:
    """Print the ``Stored Defaults`` section of ``kirocrew doctor``.

    Reads ``config.json`` DIRECTLY rather than the resolved config, and does not
    merge ``config.local.json``: the question is what the base file has
    materialized, and the resolved view cannot answer it -- a stored value and the
    same value arriving from the current default are indistinguishable once parsed.

    Drift is informational and does NOT become an issue. This cannot tell a stale
    materialized default from a deliberate opt-out (on disk they are identical), so
    presenting it as something to fix would be telling operators to undo their own
    choices. It prints what is stored, what the current default is, and which
    release changed it, and leaves the decision with them. An unreadable or
    non-object config IS an issue: that is unambiguously wrong.

    An acknowledged entry is shown here rather than suppressed. An ack answers the
    UNSOLICITED load-path line; ``doctor`` is the question "what does this install
    still hold?", and hiding an affirmed value would make the answer wrong.

    ``config_path`` is imported lazily because ``config.loader`` imports this
    module, directly and through ``config.migration`` (which owns the load-path
    warning), so a module-level import would be a cycle.
    """
    from kiro_crew.config.loader import config_path, read_config_text  # circular import

    print("\nStored Defaults")
    # The adoption ledger is rendered FIRST, before config.json is even opened: an
    # adopted key is by construction not drift (its stored value is gone), so
    # it would otherwise never appear here -- and a missing or unreadable config
    # must not hide what an earlier load removed from it. This is the surface
    # ``record_adoptions`` promises the record on.
    for dotted, removed in sorted(adopted_superseded().items()):
        print(f"  adopted:     ℹ️  {adoption_summary(dotted, removed)}")
    path = config_path()
    try:
        raw = json.loads(read_config_text(path))
    except FileNotFoundError:
        print("  drift:       ✅ no config file yet (current defaults apply)")
        return
    except (OSError, ValueError, RecursionError) as e:
        print(f"  drift:       ⚠️  could not read {path}: {e}")
        issues.append("stored defaults unreadable")
        return
    if not isinstance(raw, dict):
        print(f"  drift:       ⚠️  {path} is not a JSON object")
        issues.append("stored defaults unreadable")
        return

    # Acked entries are LISTED, not hidden: an operator reading doctor is asking
    # what the install still holds, and an affirmed value is part of that answer.
    # Only the load-path line is silenced by an ack, because that one is unsolicited.
    acked = acked_superseded()
    drifted = superseded_default_drift(raw, acked={})
    coerced = coerced_value_drift(raw)
    if not drifted and not coerced:
        print("  drift:       ✅ no stored value holds a superseded default")
        return
    unacked = 0
    for entry in drifted:
        if drift_is_acked(entry, acked):
            print(f"  drift:       ✅ acknowledged as intentional: {drift_summary(entry)}")
        else:
            unacked += 1
            print(f"  drift:       ℹ️  {drift_summary(entry)}")
    for centry, stored in coerced:
        unacked += 1
        print(f"  coerced:     ℹ️  {coercion_summary(centry, stored)}")
    if unacked:
        print("  fix:         kirocrew config defaults --adopt      (take the current defaults)")
        print("  keep:        kirocrew config defaults --keep       (affirm yours, stop reporting)")
