"""Slack Code: whether each Slack Code switch runs, and the code-channel defaults.

The switches are the ones registered in :data:`kiro_crew.slack_manifest.FEATURES`
(``agent_sessions``, ``code_channels``, and the manifest-only ``slack_mcp``, which has a
toggle and nothing to run); everything here is keyed by that name, so registering
a switch there is all this module needs. Two layers decide whether one runs, and
both are read here so every caller answers "is it on?" the same way:

* the **toggle** -- ``slack.<feature>`` in ``config.json`` (Settings → Messaging
  Channels → Slack). It also decides what the generated app manifest asks Slack for
  (:func:`manifest_features`). Anything that is not a real ``True`` is off. Read
  live, so a flip applies on the next event.
* the **capability** -- whether the installed Slack app can actually use the
  feature: its granted bot scopes (``auth.test``'s ``x-oauth-scopes``, read when
  the Slack socket connects and on every reconnect) include the feature's
  registered scope, and Slack has not answered a call for it with
  ``feature_disabled``, ``missing_scope`` or ``not_allowed_token_type``. Such an
  answer LATCHES the feature off for the process (until the next reconnect
  re-probes): one dashboard notification, one log line, and the runtime falls
  back silently to today's Slack behaviour.

:func:`enabled` is toggle AND capability -- the runtimes call it (through
:func:`agent_sessions_enabled` and :func:`code_channels_enabled`). :func:`available` is the
capability alone, for the settings page.

``code_channel_defaults`` is the folder / agent / model / effort / approval
mode a new code-channel session starts with; :func:`resolve_code_channel_session` applies
the resolution order. The config readers and the resolver are pure; the
capability record is the one piece of process state, guarded by a lock.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from kiro_crew import slack_manifest
from kiro_crew.config.sections_slack import CODE_CHANNEL_APPROVAL_ASK, CODE_CHANNEL_APPROVAL_MODES
from kiro_crew.effort import is_valid_effort

logger = logging.getLogger(__name__)

#: Feature name, the same string as ``slack_manifest.CODE_CHANNELS``.
AGENT_SESSIONS = slack_manifest.AGENT_SESSIONS
CODE_CHANNELS = slack_manifest.CODE_CHANNELS

#: The bot scope each registered feature cannot run without: the manifest's own
#: registry, so a switch registered there is known here with no second list.
REQUIRED_SCOPE: Mapping[str, str] = slack_manifest.FEATURE_SCOPES

#: Slack error codes that mean "this install cannot use the feature": they latch
#: it off rather than being retried on every message.
LATCH_ERRORS = frozenset({"feature_disabled", "missing_scope", "not_allowed_token_type"})

#: ``availability()`` reasons beyond the latch codes.
REASON_SCOPES_UNKNOWN = "scopes_unknown"

#: Sidebar folder ids are ``uuid4().hex[:12]`` (``chat_folders``); an id-shaped
#: reference is matched by id only, never as a folder name.
_FOLDER_ID_LEN = 12
#: Separator of a sidebar folder PATH (``Parent/Child``), the spelling the folder
#: tools and settings take. A display path of folder names, never a filesystem
#: path, so it is the same on every platform.
FOLDER_PATH_SEP = "/"
_HEX = frozenset("0123456789abcdef")

#: The sidebar folder a code channel is filed in when no default folder is set:
#: a top-level folder of this name, matched case-insensitively like any folder
#: path. The resolver never creates it; it reports ``folder_auto_create`` and the
#: runtime creates it through the sidebar's own folder-create path the first time
#: a code channel needs it.
AUTO_FOLDER_NAME = "Code channels"
#: The ``default_agent`` earlier releases created the auto folder with. The auto
#: folder is now created with none, so a code channel with no settings touched
#: runs the owner's default agent. A folder record keeps no edit history, so an
#: auto folder still holding exactly this value is read as never edited: it
#: counts as no folder agent. Any other value, or a cleared one, is the owner's.
#: Read-time only; the stored folder is not rewritten.
LEGACY_AUTO_FOLDER_AGENT = "kirocrew-conductor"


@dataclass(frozen=True)
class CodeChannelDefaults:
    """What a new code-channel session starts with; ``None`` = not set here."""

    folder: str | None = None
    agent: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    #: ``trust_reads`` / ``trust``; ``None`` is ``ask`` (Normal).
    approval_mode: str | None = None
    #: "Always use conductor mode" as it reads for a new code channel
    #: (``slack.conductor_mode``, or the earlier code-channel key while that is
    #: unset); it applies only where conductor mode is offered
    #: (:func:`code_channel_conductor_agent`).
    conductor_mode: bool = False

    @property
    def is_empty(self) -> bool:
        """True when no default is set at all."""
        return not (
            self.folder
            or self.agent
            or self.model
            or self.reasoning_effort
            or self.approval_mode
            or self.conductor_mode
        )


@dataclass(frozen=True)
class ResolvedCodeChannelSession:
    """The effective start state of a new code-channel session.

    ``*_source`` names where each value came from (``"default"``, ``"folder"``,
    ``"slack"``, ``"origin"``, ``"conductor"`` for "Always use conductor mode", or ``""``
    for nothing), so the settings page can
    explain the outcome and a runtime can log it without re-deriving it.
    """

    folder_id: str | None
    agent: str | None
    agent_source: str
    model: str | None
    reasoning_effort: str | None
    project_dir: str | None
    project_source: str
    #: True when a folder default is configured but does not exist.
    folder_missing: bool = False
    #: The sidebar folder's ``Parent/Child`` path, or ``None`` for no folder (a
    #: configured folder that is not in the sidebar, or two top-level
    #: :data:`AUTO_FOLDER_NAME` folders). With no default folder this is
    #: otherwise :data:`AUTO_FOLDER_NAME`, whether or not that folder exists yet.
    folder_path: str | None = None
    #: True when the session belongs in the auto folder and NO top-level folder
    #: of that name exists yet: ``folder_id`` is ``None`` and the runtime must create
    #: :data:`AUTO_FOLDER_NAME` (top level, no ``default_agent``) through the
    #: sidebar's folder-create path, then file the session into the new folder's id.
    folder_auto_create: bool = False
    #: ``ask`` / ``trust_reads`` / ``trust``: the approval mode the session is
    #: created in. Always set, so every reader sees one of the three values.
    approval_mode: str = CODE_CHANNEL_APPROVAL_ASK


def _slack_section(cfg: Any) -> Any:
    """``cfg.slack`` for a full config, or *cfg* itself for a ``SlackConfig``."""
    return getattr(cfg, "slack", cfg)


def toggle(cfg: Any, feature: str) -> bool:
    """A registered switch's toggle (``slack.<feature>``), capability aside.

    An unregistered name, a config without the field, and anything but a real
    ``True`` all read as off. ``slack_mcp`` has a toggle and no capability: it is
    in ``slack_manifest.FEATURES`` and not in ``FEATURE_SCOPES``.
    """
    if feature not in slack_manifest.FEATURES:
        return False
    return getattr(_slack_section(cfg), feature, False) is True


def enabled(cfg: Any, feature: str) -> bool:
    """A registered switch runs: its toggle is on AND the installed app can."""
    return toggle(cfg, feature) and available(feature)


def agent_sessions_enabled(cfg: Any) -> bool:
    """Run Slack threads as agent sessions: the toggle is on AND the app can."""
    return enabled(cfg, AGENT_SESSIONS)


def code_channels_toggle(cfg: Any) -> bool:
    """The Code channels toggle (``slack.code_channels``), capability aside."""
    return toggle(cfg, CODE_CHANNELS)


def code_channels_enabled(cfg: Any) -> bool:
    """Let the agent open code channels: the toggle is on AND the app can."""
    return enabled(cfg, CODE_CHANNELS)


# ── Capability: what the installed Slack app can actually use ──


class _Capabilities:
    """Granted bot scopes and latched refusals for this process."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        #: ``None`` until the connect probe has read them (or when Slack did not say).
        self.granted: frozenset[str] | None = None
        #: feature -> the Slack error that latched it off.
        self.latched: dict[str, str] = {}
        #: features already notified about this process (one notification each).
        self.notified: set[str] = set()
        self.notifier: Callable[[str, str], None] | None = None
        #: Bumped whenever a re-probe lifts latches, so a latch a component keeps
        #: privately (``latch_epoch``) is lifted with the shared ones.
        self.epoch = 0


_CAPS = _Capabilities()


def set_capability_notifier(notifier: Callable[[str, str], None] | None) -> None:
    """Install ``notifier(feature, reason)``, called once per feature per process
    when it latches off (the gateway wires the dashboard notification here)."""
    with _CAPS.lock:
        _CAPS.notifier = notifier


def record_granted_scopes(scopes: Iterable[str] | None) -> None:
    """Record the bot scopes the install holds (``None`` = Slack did not say).

    A ``missing_scope`` latch whose scope is now granted is lifted: the user
    reinstalled with the updated manifest, so the feature may run again.
    """
    granted = frozenset(scopes) if scopes is not None else None
    with _CAPS.lock:
        _CAPS.granted = granted
        if granted is not None:
            for feature, error in list(_CAPS.latched.items()):
                if error == "missing_scope" and REQUIRED_SCOPE.get(feature, "") in granted:
                    del _CAPS.latched[feature]
        listeners = list(_SCOPE_LISTENERS) if granted is not None else []
    for listener in listeners:
        try:
            listener()
        except Exception:
            logger.debug("scope listener failed", exc_info=True)


#: Called (outside the lock) each time the granted scopes are recorded as known.
_SCOPE_LISTENERS: list[Callable[[], None]] = []


def on_scopes_recorded(listener: Callable[[], None]) -> None:
    """Call *listener* whenever the connect probe records the app's scopes.

    For work that waited on the gate (which reads shut while the scopes are
    unknown) and must run once it can open. *listener* must be cheap and must
    not block: it may run on any thread.
    """
    _SCOPE_LISTENERS.append(listener)


def granted_scopes() -> frozenset[str] | None:
    """The bot scopes last recorded, or ``None`` when unknown."""
    with _CAPS.lock:
        return _CAPS.granted


def latch_unavailable(feature: str, error: str) -> bool:
    """Latch *feature* off after Slack answered a call for it with *error*.

    Only the codes in :data:`LATCH_ERRORS` latch; anything else (a transient
    failure, a bad argument) returns ``False`` and changes nothing. The first
    latch of a feature in this process logs one line and notifies once.
    """
    if feature not in REQUIRED_SCOPE or error not in LATCH_ERRORS:
        return False
    with _CAPS.lock:
        first = feature not in _CAPS.latched
        _CAPS.latched[feature] = error
        notify = first and feature not in _CAPS.notified
        if notify:
            _CAPS.notified.add(feature)
        notifier = _CAPS.notifier
    if first:
        logger.warning(
            "Slack %s unavailable (%s): falling back to plain Slack threads", feature, error
        )
    if notify and notifier is not None:
        try:
            notifier(feature, error)
        except Exception:
            logger.debug("Slack capability notification failed", exc_info=True)
    return True


def clear_latch(feature: str | None = None) -> None:
    """Lift one feature's latch, or every latch (a reconnect re-probes from scratch)."""
    with _CAPS.lock:
        if feature is None:
            _CAPS.latched.clear()
            _CAPS.epoch += 1
        else:
            _CAPS.latched.pop(feature, None)


def clear_private_latches() -> None:
    """Lift every latch a component keeps privately (Check again's re-probe).

    A component that latches itself off without the shared latch records
    :func:`latch_epoch` with it and treats the latch as lifted once the epoch moves.
    If Slack still refuses, its next call latches it again.
    """
    with _CAPS.lock:
        _CAPS.epoch += 1


def latch_epoch() -> int:
    """How many times latches were lifted, this process (see :func:`clear_private_latches`)."""
    with _CAPS.lock:
        return _CAPS.epoch


def latched() -> dict[str, str]:
    """Feature -> the Slack error that latched it off, this process."""
    with _CAPS.lock:
        return dict(_CAPS.latched)


def reset_capabilities() -> None:
    """Forget everything (tests; a gateway that drops its Slack connection)."""
    with _CAPS.lock:
        _CAPS.granted = None
        _CAPS.latched.clear()
        _CAPS.notified.clear()
        _CAPS.epoch += 1


def availability(feature: str) -> tuple[bool, str]:
    """``(available, reason)`` for *feature*; reason is '' when available.

    Reasons: a latch code (``feature_disabled`` …), ``missing_scope`` when the
    granted scopes lack the feature's scope, ``scopes_unknown`` before the
    connect probe has read them.
    """
    with _CAPS.lock:
        error = _CAPS.latched.get(feature)
        granted = _CAPS.granted
    if error:
        return False, error
    if granted is None:
        return False, REASON_SCOPES_UNKNOWN
    if REQUIRED_SCOPE.get(feature, "\0") not in granted:
        return False, "missing_scope"
    return True, ""


def available(feature: str) -> bool:
    """The installed app can use *feature* (scope granted, not latched)."""
    return availability(feature)[0]


def code_channels_available() -> bool:
    """The installed app can open code channels (scope granted, not latched)."""
    return available(CODE_CHANNELS)


def manifest_features(cfg: Any) -> frozenset[str]:
    """The Slack Code switches *cfg* turns on, as ``slack_manifest`` feature names.

    The one bridge from config to the toggle-aware manifest: every emitter
    (``kirocrew manifest``, ``GET /api/slack/manifest``, the settings page's
    update panel) passes this to ``slack_manifest.render``.
    """
    # The TOGGLE, never the capability: the manifest is how an install gains the
    # capability, so it must ask for the scopes before they are granted.
    return frozenset(f for f in slack_manifest.FEATURES if toggle(cfg, f))


def _opt_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def code_channel_defaults(cfg: Any) -> CodeChannelDefaults:
    """``slack.code_channel_defaults`` as a frozen value, invalid fields unset."""
    raw = getattr(_slack_section(cfg), "code_channel_defaults", None)
    chosen = always_conductor(cfg)
    effort = _opt_str(getattr(raw, "reasoning_effort", None))
    approval = _opt_str(getattr(raw, "approval_mode", None))
    if approval not in CODE_CHANNEL_APPROVAL_MODES or approval == CODE_CHANNEL_APPROVAL_ASK:
        approval = None
    return CodeChannelDefaults(
        folder=_opt_str(getattr(raw, "folder", None)),
        agent=_opt_str(getattr(raw, "agent", None)),
        model=_opt_str(getattr(raw, "model", None)),
        reasoning_effort=effort if is_valid_effort(effort) else None,
        approval_mode=approval,
        # "Always use conductor mode" once it is chosen; until then the earlier
        # code-channel key, so an install that turned that on keeps its choice.
        # Only a real ``True``: a missing or malformed value reads as off.
        conductor_mode=(getattr(raw, "conductor_mode", None) is True if chosen is None else chosen),
    )


def always_conductor(cfg: Any) -> bool | None:
    """``slack.conductor_mode`` ("Always use conductor mode") as chosen, ``None`` while unset.

    Unset is not off: new code channels then follow the earlier
    ``slack.code_channel_defaults.conductor_mode`` (:func:`code_channel_defaults`).
    A malformed value reads as unset.
    """
    value = getattr(_slack_section(cfg), "conductor_mode", None)
    return value if isinstance(value, bool) else None


def conductor_threads_on(cfg: Any) -> bool:
    """Whether a new Slack thread opens as a Conductor thread: "Always use conductor
    mode" is on in *cfg* AND this build offers conductor mode.

    The earlier code-channel key never counts here, so an install that only updates
    opens no Conductor thread it did not choose.
    """
    return always_conductor(cfg) is True and conductor_mode_offered()


def conductor_mode_offered() -> bool:
    """Whether this build offers conductor mode: every build but LTS.

    The server side of the dashboard's ``crewModeEnabled()``, which reads the same
    edition lock (the LTS build locks Feature previews, and conductor mode with them).
    """
    from kiro_crew.edition_locks import local_enable_locked

    return not local_enable_locked("feature_previews")


def code_channel_conductor_agent(cfg: Any, *, agent_cfg: Any = None) -> str | None:
    """The agent "Always use conductor mode" runs new code channels on, or ``None`` when off.

    On only while :func:`code_channel_defaults` reads it on in *cfg* AND
    this build offers conductor mode; then it is the conductor mode agent
    (:func:`kiro_crew.crew_mode.crew_mode_agent`, ``agent.crew_mode_agent``), read
    from *agent_cfg* when given (a caller whose *cfg* keeps only its own section
    live passes the live config), else from *cfg*.
    """
    if not code_channel_defaults(cfg).conductor_mode or not conductor_mode_offered():
        return None
    from kiro_crew import crew_mode

    return _opt_str(crew_mode.crew_mode_agent(cfg if agent_cfg is None else agent_cfg))


def looks_like_folder_id(ref: str) -> bool:
    """True when *ref* has the shape of a sidebar folder id."""
    return len(ref) == _FOLDER_ID_LEN and set(ref) <= _HEX


def folder_paths(folders: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Map each sidebar folder id to its ``Parent/Child`` path (cycle-safe)."""
    by_id = {str(f.get("id") or ""): f for f in folders if isinstance(f, Mapping) and f.get("id")}
    paths: dict[str, str] = {}
    for fid in by_id:
        segments: list[str] = []
        seen: set[str] = set()
        cur = fid
        while cur and cur in by_id and cur not in seen:
            seen.add(cur)
            segments.append(str(by_id[cur].get("name") or "?"))
            cur = str(by_id[cur].get("parent_id") or "")
        paths[fid] = FOLDER_PATH_SEP.join(reversed(segments))
    return paths


def find_folder(folders: Iterable[Mapping[str, Any]], ref: str | None) -> Mapping[str, Any] | None:
    """The sidebar folder *ref* names -- by id, else by unique ``Parent/Child`` path.

    Path matching is case-insensitive and ignores spaces around ``/``. A path two
    folders share is ambiguous and matches nothing: filing into an arbitrary one of
    them would be a silent guess. Returns ``None`` for an unset or dangling ref.
    """
    if not ref:
        return None
    listed = [f for f in folders if isinstance(f, Mapping) and f.get("id")]
    for folder in listed:
        if str(folder.get("id")) == ref:
            return folder
    if looks_like_folder_id(ref):
        return None
    wanted = FOLDER_PATH_SEP.join(
        seg.strip().lower() for seg in ref.split(FOLDER_PATH_SEP) if seg.strip()
    )
    paths = folder_paths(listed)
    hits = [f for f in listed if paths.get(str(f.get("id")), "").lower() == wanted]
    return hits[0] if len(hits) == 1 else None


def auto_folder_matches(folders: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Every top-level folder named :data:`AUTO_FOLDER_NAME` (case-insensitive)."""
    wanted = AUTO_FOLDER_NAME.lower()
    return [
        f
        for f in folders
        if isinstance(f, Mapping)
        and f.get("id")
        and not f.get("parent_id")
        and str(f.get("name") or "").strip().lower() == wanted
    ]


def find_auto_folder(folders: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The existing top-level :data:`AUTO_FOLDER_NAME` folder, or ``None``.

    Top level only, and only when exactly one matches: the same rule as a
    configured folder path, so two such folders are a guess this refuses to
    make. ``None`` therefore means "none" OR "ambiguous"; the resolver tells the
    two apart with :func:`auto_folder_matches`.
    """
    hits = auto_folder_matches(folders)
    return hits[0] if len(hits) == 1 else None


def folder_project_dir(folders: Iterable[Mapping[str, Any]], folder_id: str | None) -> str | None:
    """Nearest declared ``project_dir`` on *folder_id*'s ancestor chain (unvalidated)."""
    by_id = {str(f.get("id") or ""): f for f in folders if isinstance(f, Mapping)}
    seen: set[str] = set()
    cur = folder_id or ""
    while cur and cur not in seen:
        seen.add(cur)
        folder = by_id.get(cur)
        if folder is None:
            break
        project = folder.get("project_dir")
        # Keep a meaningful trailing space: ``/w/proj `` is not ``/w/proj``.
        if isinstance(project, str) and project.strip():
            return project
        cur = str(folder.get("parent_id") or "")
    return None


def resolve_code_channel_session(
    defaults: CodeChannelDefaults,
    folders: Iterable[Mapping[str, Any]],
    *,
    slack_agent: str | None = None,
    origin_project_dir: str | None = None,
    default_agent_available: bool | None = None,
    conductor_agent: str | None = None,
) -> ResolvedCodeChannelSession:
    """Apply the code-channel resolution order to one new session.

    * folder: ``defaults.folder`` > the auto folder :data:`AUTO_FOLDER_NAME`. A
      configured folder missing from the sidebar is no folder (``folder_missing``),
      not the auto folder: the user chose one, and the settings page says it is
      gone. An auto folder that does not exist yet resolves as if it had been
      created (with no ``default_agent``), with ``folder_auto_create`` set so the
      runtime creates it. Two top-level folders of that name are ambiguous: no
      folder, and nothing to create, so the runtime files the session unfiled
      rather than into either duplicate;
    * agent: with *conductor_agent* (the caller's :func:`code_channel_conductor_agent`:
      "Always use conductor mode" on, where conductor mode is offered) that agent, over
      every other source (``agent_source`` ``"conductor"``). Otherwise
      ``defaults.agent`` > the folder's ``default_agent`` > *slack_agent* (the
      agent Slack already uses for the originating conversation). The auto
      folder's :data:`LEGACY_AUTO_FOLDER_AGENT` counts as no folder agent. A saved
      default the caller found missing (*default_agent_available* ``False``) is
      skipped, as a missing folder is; ``None`` means it could not be checked;
    * model / effort: ``defaults`` only -- unset means the agent's own;
    * approval mode: ``defaults`` only -- unset means ``ask``;
    * project: the folder's ``project_dir`` (nearest ancestor that declares one)
      > *origin_project_dir* (the project the origin thread is bound to) > none.

    Pure: the caller supplies the folder list, and nothing is created here.
    Validation of the project path (sensitive paths, existence) stays with the
    session layer that opens it.
    """
    listed = [f for f in folders if isinstance(f, Mapping)]
    auto_create = False
    if defaults.folder:
        folder = find_folder(listed, defaults.folder)
    else:
        matches = auto_folder_matches(listed)
        folder = matches[0] if len(matches) == 1 else None
        auto_create = not matches
    folder_id = str(folder.get("id")) if folder is not None else None
    if folder is not None:
        folder_agent = _opt_str(folder.get("default_agent"))
        if folder_agent == LEGACY_AUTO_FOLDER_AGENT and folder in auto_folder_matches(listed):
            # The auto folder as an earlier release created it, never edited --
            # however it is reached (the runtime files into it by id once made).
            folder_agent = None
        folder_path: str | None = folder_paths(listed).get(str(folder_id), AUTO_FOLDER_NAME)
    elif auto_create:
        folder_agent, folder_path = None, AUTO_FOLDER_NAME
    else:
        folder_agent, folder_path = None, None

    slack_choice = _opt_str(slack_agent)
    agent: str | None
    if _opt_str(conductor_agent):
        agent, agent_source = _opt_str(conductor_agent), "conductor"
    elif defaults.agent and default_agent_available is not False:
        agent, agent_source = defaults.agent, "default"
    elif folder_agent:
        agent, agent_source = folder_agent, "folder"
    elif slack_choice:
        agent, agent_source = slack_choice, "slack"
    else:
        agent, agent_source = None, ""

    project = folder_project_dir(listed, folder_id)
    if project:
        project_source = "folder"
    elif _opt_str(origin_project_dir):
        project, project_source = _opt_str(origin_project_dir), "origin"
    else:
        project, project_source = None, ""

    return ResolvedCodeChannelSession(
        folder_id=folder_id,
        agent=agent,
        agent_source=agent_source,
        model=defaults.model,
        reasoning_effort=defaults.reasoning_effort,
        project_dir=project,
        project_source=project_source,
        folder_missing=bool(defaults.folder) and folder is None,
        folder_path=folder_path,
        folder_auto_create=auto_create,
        approval_mode=defaults.approval_mode or CODE_CHANNEL_APPROVAL_ASK,
    )
