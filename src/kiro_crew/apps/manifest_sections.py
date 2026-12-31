"""The typed ``app.json`` blocks other than ``contributes``.

One dataclass per block -- ``crons``, ``ui``, ``backend`` and its ``hooks``,
``permissions``, ``setup``, ``dependencies``, ``platform``, ``publishProvider`` and
``notifications`` -- each with the ``from_dict`` / ``to_dict`` pair ``AppManifest``
composes and, where a block has rules of its own, a ``validate``. Parsing is defensive by
contract: a wrong JSON type degrades to the field's empty value, and a value that would
silently change meaning is recorded so validation can refuse it. The ``l10n`` block is
:mod:`kiro_crew.apps.manifest_l10n`, whose names are served from here as well.

Served through :mod:`kiro_crew.apps.manifest`, which callers and tests import and patch;
this module never imports it.
"""

from __future__ import annotations

import logging
import re
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from kiro_crew.apps.app_hosts import frame_origin_refusal
from kiro_crew.apps.desktop_capabilities import declared_capabilities
from kiro_crew.apps.manifest_l10n import (  # noqa: F401 - served from here and the facade
    _L10N_QUOTED_CHARS,
    _L10N_QUOTED_KEYS,
    L10N_LOCALE_RE,
    L10N_TEXT_CAPS,
    MAX_L10N_HIGHLIGHT_CHARS,
    MAX_L10N_HIGHLIGHTS,
    MAX_L10N_LOCALES,
    MAX_L10N_WARNINGS,
    L10nConfig,
    L10nEntry,
    _l10n_quoted,
)
from kiro_crew.apps.manifest_names import KEBAB_RE
from kiro_crew.apps.user_session_reach import declared_verbs

if TYPE_CHECKING:
    from kiro_crew.apps.chat_launch import ChatLaunch


logger = logging.getLogger(__name__)


@dataclass
class CronEntry:
    """A scheduled agent job declared by an app."""

    name: str = ""
    every: int = 0  # seconds between runs (0 = use cron_expr)
    cron_expr: str = ""  # cron expression (alternative to every)
    agent: str = ""  # agent name to run
    message: str = ""  # prompt message for the agent
    command: str = ""  # shell command for direct execution (bypasses LLM)
    script: str = ""  # Python callable path (file.py:func) for direct execution (bypasses LLM)
    # "on_schedule": the job calls the app's own backend.hooks.on_schedule in the
    # gateway, with no agent, command or script (``cron_service.fields.check_hook_job``).
    hook: str = ""
    # The keys a hook entry names that a hook job cannot carry, in manifest order;
    # reported by validate(), never serialized.
    hook_refused_keys: list[str] = field(default_factory=list)
    # Extended fields for advanced scheduling
    agent_sequence: list[str] = field(default_factory=list)  # ordered list of agents to run
    env: dict[str, str] = field(default_factory=dict)  # environment variables for the job
    persistent_session: bool = True  # whether to carry context between runs
    silent: bool = False  # suppress dashboard notifications
    # IANA zone the schedule and skip_dates are evaluated in (e.g.
    # "America/New_York"). Empty falls back to the gateway config's timezone and
    # then to UTC, so a job whose hour is only meaningful in one zone -- market
    # hours, a regional business-day digest -- must name it here. A per-USER zone
    # is not manifest data: an app that schedules against its user's local time
    # passes ``timezone`` to ``ctx.cron.add_job`` instead.
    timezone: str = ""
    # Calendar dates (YYYY-MM-DD, evaluated in ``timezone``) the job must not
    # fire on -- e.g. a publisher's own holiday list.
    skip_dates: list[str] = field(default_factory=list)
    # Subprocess bound for a ``command``/``script`` job, in seconds. 0 = the
    # scheduler default (30s script, 300s command).
    timeout: int = 0
    # Per-wake execution budget, in seconds (1..86400). 0 = the scheduler
    # default. On a command/script job it must cover ``timeout`` plus cleanup;
    # the same create-time check the cron SDK applies runs at validate().
    timeout_secs: int = 0
    # Fire exactly on the schedule instead of after the scheduler's random start
    # delay (up to 59 minutes on a daily job), for a job whose time the user
    # chose on purpose -- a report wanted ready at 06:50, not near 07:40.
    strict_schedule: bool = False
    # Consecutive failed runs before the scheduler pauses the job (0..10000).
    # None = the scheduler default of 5; 0 = never pause, for the one job an
    # app cannot recover without, such as the job that re-arms its other jobs.
    # A job that keeps failing past the default still backs off (5 minutes,
    # doubling to an hour) until a run succeeds.
    auto_pause_after_failures: int | None = None
    # Consecutive failed runs before the failure alert is sent (1..10000).
    # None = the scheduler default of 1. 0 is refused: "never alert" is silent.
    alert_after_failures: int | None = None
    # Schedule-page folder NAME to file the job in (names, not ids: a manifest
    # is portable across installs, and folder ids are minted per-machine by the
    # dashboard). Resolved against existing folders at registration; a name
    # with no matching folder registers the job ungrouped with a logged
    # warning, and re-files it on the next enable once the folder exists.
    # Empty = ungrouped. Registration re-applies this on every enable, so the
    # assignment survives the disable/enable delete-and-recreate cycle that
    # loses a folder set by hand on an app cron.
    folder: str = ""
    # When False the cron is registered in a paused state (visible in the
    # dashboard Schedule view, resumable) instead of firing on install/enable.
    # Apps that need user configuration before their crons are useful ship
    # them disabled and enable/resume once configured.
    enabled: bool = True
    # Parse-time type violation: manifest "enabled" was present but not a JSON
    # boolean (e.g. the string "false", which bool() would coerce truthy —
    # silently re-creating the fires-unconfigured bug). Reported as a
    # validation error; never serialized.
    enabled_type_invalid: bool = False
    # Names of container/numeric fields whose manifest value was PRESENT and
    # non-null but of the wrong JSON type. Parsing degrades them to the field's
    # empty value so /api/apps/register cannot 500, and validate() reports each
    # one -- erasing a wrong-typed value SILENTLY would be its own bug: an
    # author who wrote ``skip_dates`` as one date string instead of an array
    # asked for a skip, and dropping it without a word lets the job fire on the
    # excluded date. Same shape as enabled_type_invalid; never serialized.
    type_invalid_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name}
        if self.every:
            d["every"] = self.every
        if self.cron_expr:
            d["cron_expr"] = self.cron_expr
        if self.agent:
            d["agent"] = self.agent
        if self.message:
            d["message"] = self.message
        if self.command:
            d["command"] = self.command
        if self.script:
            d["script"] = self.script
        if self.hook:
            d["hook"] = self.hook
        if self.agent_sequence:
            d["agent_sequence"] = self.agent_sequence
        if self.env:
            d["env"] = self.env
        if self.timezone:
            d["timezone"] = self.timezone
        if self.skip_dates:
            d["skip_dates"] = self.skip_dates
        if self.folder:
            d["folder"] = self.folder
        # Present only when set, like the calendar fields: signing_payload
        # folds to_dict() into the signed body, so an unset value must not
        # change an already-signed manifest's payload.
        if self.timeout:
            d["timeout"] = self.timeout
        if self.timeout_secs:
            d["timeout_secs"] = self.timeout_secs
        if self.strict_schedule:
            d["strict_schedule"] = True
        if self.auto_pause_after_failures is not None:
            d["auto_pause_after_failures"] = self.auto_pause_after_failures
        if self.alert_after_failures is not None:
            d["alert_after_failures"] = self.alert_after_failures
        if not self.persistent_session:
            d["persistent_session"] = False
        if self.silent:
            d["silent"] = True
        if not self.enabled:
            d["enabled"] = False
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CronEntry:
        def _str_or_empty(v: Any) -> str:
            return v if isinstance(v, str) else ""

        # app.json is third-party, hand-editable input reached from
        # /api/apps/register, so a wrong JSON TYPE must not raise:
        # `data.get(key, [])` defends only the ABSENT key, and an explicit
        # `"skip_dates": null` (or a scalar, or an object) returns that value,
        # after which the comprehension raises TypeError / AttributeError out of
        # from_dict and surfaces as an HTTP 500 rather than a validation error.
        # Two distinct cases, deliberately treated differently:
        #   * null == "not set" -> the empty value, no error (mirrors
        #     _str_or_empty, and JSON null is how generators spell "absent").
        #   * present, non-null, WRONG type -> the empty value AND a recorded
        #     violation, because silently erasing it would drop a skip date the
        #     author asked for and let the job fire on that date.
        invalid: list[str] = []

        def _list_or_empty(key: str, v: Any) -> list[Any]:
            if isinstance(v, list):
                return v
            if v is not None:
                invalid.append(key)
            return []

        def _dict_or_empty(key: str, v: Any) -> dict[Any, Any]:
            if isinstance(v, dict):
                return v
            if v is not None:
                invalid.append(key)
            return {}

        def _int_or_zero(key: str, v: Any) -> int:
            # bool is an int subclass, so `"every": true` would pass isinstance
            # and coerce to a 1-second interval; it is a type slip, not a
            # schedule. 0 is already the "not set, use cron_expr" value.
            if isinstance(v, bool):
                invalid.append(key)
                return 0
            try:
                return int(v)
            except (TypeError, ValueError, OverflowError):
                # OverflowError is the infinity case: json.loads accepts
                # `"every": 1e1000000` and yields float('inf'), which int()
                # refuses. NaN lands in ValueError. A merely ENORMOUS finite
                # value is not caught here and does not need to be -- it is a
                # valid int, and compute_next_run_ts already absorbs it into
                # "next run unknown" rather than raising.
                if v is not None:
                    invalid.append(key)
                return 0

        def _str_or_flagged(key: str, v: Any) -> str:
            # `timezone` gets the recording treatment that plain _str_or_empty
            # does not, because discarding it silently reproduces the very bug
            # this field exists to fix: validation would pass, the job would
            # persist timezone="" and fire in the fallback zone (UTC on a fresh
            # install), and the author would see a schedule running on the wrong
            # calendar day with nothing anywhere saying why. A discarded `agent`
            # or `message` degrades visibly; a discarded zone does not.
            if isinstance(v, str):
                return v
            if v is not None:
                invalid.append(key)
            return ""

        def _bool_or_false(key: str, v: Any) -> bool:
            # Strict like ``enabled``: the string "false" is truthy, and reading
            # it as True would drop the start delay an author never gave up.
            if isinstance(v, bool):
                return v
            if v is not None:
                invalid.append(key)
            return False

        def _int_or_none(key: str, v: Any) -> int | None:
            # None is "not set", which 0 cannot be here: 0 turns the pause off.
            # A float is refused rather than truncated, so 0.5 never reads as 0.
            if v is None:
                return None
            if isinstance(v, bool) or not isinstance(v, int):
                invalid.append(key)
                return None
            return v

        entry = cls(
            name=_str_or_empty(data.get("name")),
            every=_int_or_zero("every", data.get("every", 0)),
            cron_expr=_str_or_empty(data.get("cron_expr")),
            agent=_str_or_empty(data.get("agent")),
            message=_str_or_empty(data.get("message")),
            command=_str_or_flagged("command", data.get("command")),
            script=_str_or_flagged("script", data.get("script")),
            agent_sequence=[
                str(a) for a in _list_or_empty("agent_sequence", data.get("agent_sequence"))
            ],
            env={str(k): str(v) for k, v in _dict_or_empty("env", data.get("env")).items()},
            timezone=_str_or_flagged("timezone", data.get("timezone")),
            skip_dates=[str(d) for d in _list_or_empty("skip_dates", data.get("skip_dates"))],
            folder=_str_or_empty(data.get("folder")),
            timeout=_int_or_zero("timeout", data.get("timeout", 0)),
            timeout_secs=_int_or_zero("timeout_secs", data.get("timeout_secs", 0)),
            persistent_session=bool(data.get("persistent_session", True)),
            silent=bool(data.get("silent", False)),
            strict_schedule=_bool_or_false("strict_schedule", data.get("strict_schedule")),
            auto_pause_after_failures=_int_or_none(
                "auto_pause_after_failures", data.get("auto_pause_after_failures")
            ),
            alert_after_failures=_int_or_none(
                "alert_after_failures", data.get("alert_after_failures")
            ),
            # STRICT boolean: "enabled" gates whether a cron fires at all, so a
            # type slip (the string "false" is truthy) must not silently
            # re-enable a disabled-by-design cron. Non-boolean values are
            # flagged and rejected by AppManifest.validate(); the value falls
            # back to True only so the flagged manifest still round-trips.
            enabled=(data["enabled"] if isinstance(data.get("enabled"), bool) else True),
            enabled_type_invalid=("enabled" in data and not isinstance(data["enabled"], bool)),
        )
        entry.type_invalid_fields = invalid
        entry.hook = _str_or_flagged("hook", data.get("hook"))
        if entry.hook:
            from kiro_crew.cron_service.fields import HOOK_JOB_REFUSED_FIELDS

            entry.hook_refused_keys = [k for k in HOOK_JOB_REFUSED_FIELDS if k in data]
        return entry

    def script_spec_error(self) -> str:
        """Why ``script`` is not a ``"<path>.py:<func>"`` spec, or ``""``.

        Registration runs an app's script cron only from a ``.py`` file in its
        own bundle, and refuses any other spec with a warning in the gateway log
        alone, so the shape is checked here too, where install and update report.
        """
        if not self.script:
            return ""
        path, sep, func = self.script.rpartition(":")
        if sep and path.lower().endswith(".py") and func.isidentifier():
            return ""
        return (
            f"cron entry {self.name!r}: script {self.script!r} must be 'path.py:func', a "
            "Python file in the app and the function to call (e.g. 'scripts/tick.py:run'); "
            "a shell command goes in 'command' instead"
        )


@dataclass
class UIPage:
    """A frontend page contributed by an app."""

    route: str = ""  # URL path, e.g. /apps/oncall-watchtower
    label: str = ""  # sidebar display text
    icon: str = ""  # lucide icon name or emoji
    iconUrl: str = ""  # custom icon image path relative to ui/ dir  # noqa: N815
    # Optional INACTIVE-state variant of iconUrl (a muted/dark rendering shown when
    # the nav row is not the active route — matches how lucide nav icons gray out).
    iconInactiveUrl: str = ""  # noqa: N815
    # Per-page JS bundle path, resolved against the app's ``ui`` directory like
    # ``UIConfig.entry`` below, because one static route serves both.
    entryPoint: str = ""  # noqa: N815
    mountFunction: str = "mount"  # exported function name  # noqa: N815
    # The query parameter this page reads a file's absolute path from, so the file
    # viewer's "Open in <app>" can hand it one (seam level 21; app-kit-platform.md).
    opensPathParam: str = ""  # noqa: N815
    # The frame the host draws around this page: "none" (today's look, the default) or
    # "container" (the Work-container box: card fill, 1px border, 10px corners, a gap around
    # it, and the app-background token reads as the card colour inside).
    frame: str = "none"

    def opens_path_param_errors(self) -> list[str]:
        """``opensPathParam`` must sit in a link unencoded: ``website/src/apps/pathOpener.ts``.

        The grammar is that file's ``PATH_PARAM_RE``, capped at 64 characters; the
        dashboard re-checks it.
        """
        if not self.opensPathParam or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.opensPathParam):
            return []
        return [f"ui page opensPathParam must be 1-64 of A-Z a-z 0-9 _ -: {self.opensPathParam!r}"]

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "route": self.route,
            "label": self.label,
        }
        if self.icon:
            d["icon"] = self.icon
        if self.iconUrl:
            d["iconUrl"] = self.iconUrl
        if self.iconInactiveUrl:
            d["iconInactiveUrl"] = self.iconInactiveUrl
        if self.entryPoint:
            d["entryPoint"] = self.entryPoint
        if self.mountFunction != "mount":
            d["mountFunction"] = self.mountFunction
        if self.opensPathParam:
            d["opensPathParam"] = self.opensPathParam
        if self.frame != "none":
            d["frame"] = self.frame
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UIPage:
        return cls(
            route=str(data.get("route", "")),
            label=str(data.get("label", "")),
            icon=str(data.get("icon", "")),
            iconUrl=str(data.get("iconUrl", "")),  # noqa: N815
            iconInactiveUrl=str(data.get("iconInactiveUrl", "")),  # noqa: N815
            entryPoint=str(data.get("entryPoint", "")),  # noqa: N815
            mountFunction=str(data.get("mountFunction", "mount")),  # noqa: N815
            opensPathParam=str(data.get("opensPathParam", "")),  # noqa: N815
            # Anything but the exact value "container" reads as no frame, so a hand-edited
            # manifest never fails install over a look.
            frame="container" if data.get("frame") == "container" else "none",
        )


# Overlay ids and the host slots they replace are kebab-case slugs: they key the
# frontend overlay registry, so the grammar is deliberately narrower than a page
# route (no dots, no path separators, no leading dash).
_OVERLAY_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\Z")


@dataclass
class UIOverlay:
    """A global overlay surface contributed by an app.

    An overlay is not routed: it floats above whatever the user is looking at
    and is opened by a gesture the host owns, so it carries no sidebar
    placement and no URL. ``id`` keys the frontend overlay registry the same way
    :class:`UIPage`'s ``route`` keys the builtin component registry.

    ``replaces`` names the host overlay slot this app takes over while it is
    enabled (e.g. ``"quick-search"``), and is required: the host opens an overlay
    only through a slot it owns, so a declaration without one can never be shown.
    Whether the named slot exists is decided by the frontend registry, which
    reports an unknown slot rather than vanishing silently -- the same posture as
    an unroutable page route.
    """

    id: str = ""
    replaces: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "replaces": self.replaces}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UIOverlay:
        return cls(
            id=str(data.get("id", "")),
            replaces=str(data.get("replaces", "")),
        )


@dataclass
class UISidebar:
    """Sidebar placement config for app pages."""

    section: str = "Apps"
    order: int = 10

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.section != "Apps":
            d["section"] = self.section
        if self.order != 10:
            d["order"] = self.order
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UISidebar:
        return cls(
            section=str(data.get("section", "Apps")),
            order=_sidebar_order(data.get("order", 10)),
        )


def _sidebar_order(raw: Any) -> int:
    """``ui.sidebar.order`` as an int; a value int() cannot take (``null``, ``"top"``,
    NaN) keeps the default 10 instead of failing the whole manifest."""
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return 10


@dataclass
class UIConfig:
    """Frontend configuration for an app."""

    # ESM bundle path resolved against the app's ``ui`` directory, e.g.
    # "dist/index.mjs" is the file at ``<app root>/ui/dist/index.mjs``. One static
    # route (``/apps/<name>/ui/<entry>``) serves every entry an app declares, so a
    # leading ``ui/`` here would resolve to ``ui/ui/``.
    entry: str = ""
    pages: list[UIPage] = field(default_factory=list)
    overlays: list[UIOverlay] = field(default_factory=list)
    sidebar: UISidebar = field(default_factory=UISidebar)
    # Placeholder shape the dashboard shows while the bundle loads, from
    # ``"loading": {"layout": "<name>"}``. A closed set of names the dashboard
    # draws from its own skeleton pieces (``AppLoadingFallback.tsx``); an app never
    # supplies markup or styles. Empty means undeclared, which the dashboard
    # renders as "page", the skeleton every app had before the field existed.
    loading_layout: str = ""
    loading_logo: str = ""  # ``loading.logo``: an image path in ``ui/`` drawn above the label
    # Exact ``https://host`` origins the app's pages may frame, from
    # ``"frameSources"``. The gateway adds them to the dashboard ``frame-src`` while
    # the app is enabled and trusted (``apps/frame_sources.py``).
    frameSources: list[str] = field(default_factory=list)  # noqa: N815
    #: ``frameSources`` present but not a list of strings. Not serialized.
    bad_frame_sources: bool = False
    # ESM module, under the same ``ui/`` base as ``entry``, whose default export the
    # dashboard mounts on every load once the owner approves it
    # (``apps.startup_modules``). Empty means undeclared.
    startup: str = ""

    # Names `ui.loading.layout` may take. Mirrors ``APP_LOADING_LAYOUTS`` in
    # ``website/src/components/AppLoadingFallback.tsx``.
    LOADING_LAYOUTS: ClassVar[frozenset[str]] = frozenset({"page", "rail", "centered", "split"})
    MAX_FRAME_SOURCES: ClassVar[int] = 8

    def frame_source_errors(self) -> list[str]:
        """Validation errors of ``ui.frameSources``; empty when it is valid or absent."""
        if self.bad_frame_sources:
            return ["ui.frameSources must be an array of https origins"]
        errors: list[str] = []
        if len(self.frameSources) > self.MAX_FRAME_SOURCES:
            errors.append(
                f"ui.frameSources: {len(self.frameSources)} entries exceeds the limit of "
                f"{self.MAX_FRAME_SOURCES}"
            )
        for origin in self.frameSources:
            if refusal := frame_origin_refusal(origin):
                errors.append(f"ui.frameSources entry is {refusal}: {origin!r}")
        if len(set(self.frameSources)) != len(self.frameSources):
            errors.append("ui.frameSources repeats an entry")
        return errors

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.entry:
            d["entry"] = self.entry
        declared = {"layout": self.loading_layout, "logo": self.loading_logo}
        if loading := {k: v for k, v in declared.items() if v}:
            # Emitted only when declared, so a manifest without it keeps producing
            # the identical dict (and the identical signed payload).
            d["loading"] = loading
        if self.startup:
            # Only when declared, for the same signed-payload reason as `loading`.
            d["startup"] = self.startup
        if self.pages:
            d["pages"] = [p.to_dict() for p in self.pages]
        if self.overlays:
            d["overlays"] = [o.to_dict() for o in self.overlays]
        if self.frameSources:
            d["frameSources"] = list(self.frameSources)
        sidebar_d = self.sidebar.to_dict()
        if sidebar_d:
            d["sidebar"] = sidebar_d
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UIConfig:
        # A non-list `pages` (a hand-edited `null`) is returned by `get` instead of
        # the default, the same hazard `overlays` guards below.
        raw_pages = data.get("pages", [])
        pages = [
            UIPage.from_dict(p)
            for p in (raw_pages if isinstance(raw_pages, list) else [])
            if isinstance(p, dict)
        ]
        # A hand-edited manifest can carry `"overlays": null` (or a string, or a
        # number): the key is present, so `get` returns that value rather than the
        # default and iterating it would raise out of install validation.
        raw_overlays = data.get("overlays", [])
        overlays = (
            [UIOverlay.from_dict(o) for o in raw_overlays if isinstance(o, dict)]
            if isinstance(raw_overlays, list)
            else []
        )
        sidebar_raw = data.get("sidebar", {})
        sidebar = UISidebar.from_dict(sidebar_raw) if isinstance(sidebar_raw, dict) else UISidebar()
        raw_frames = data.get("frameSources", [])
        frames_ok = isinstance(raw_frames, list) and all(isinstance(o, str) for o in raw_frames)
        return cls(
            entry=str(data.get("entry", "")),
            pages=pages,
            overlays=overlays,
            sidebar=sidebar,
            loading_layout=cls._parse_loading_layout(data.get("loading")),
            loading_logo=cls._parse_loading_logo(data.get("loading")),
            frameSources=list(raw_frames) if frames_ok else [],
            bad_frame_sources=not frames_ok,
            # A non-string (a hand-edited `null` or number) reads as undeclared.
            startup=data["startup"] if isinstance(data.get("startup"), str) else "",
        )

    @classmethod
    def _parse_loading_layout(cls, raw: Any) -> str:
        """Return the declared loading layout, or ``""`` for anything not exactly valid.

        Total, like the rest of ``from_dict``: a hand-edited manifest can hold
        ``null``, a string, a list, or a layout in the wrong case, and none of those
        may raise out of install validation. Each one is dropped, which the dashboard
        reads as the default "page" skeleton. Matching is exact (no case folding or
        trimming) so the stored value is always one the dashboard recognises verbatim.
        """
        if not isinstance(raw, dict):
            return ""
        layout = raw.get("layout")
        # Exact type, not isinstance: a str subclass can override __eq__/__hash__
        # and pass a set lookup with a value the dashboard would not recognise.
        if type(layout) is str and layout in cls.LOADING_LAYOUTS:
            return layout
        return ""

    @staticmethod
    def _parse_loading_logo(raw: Any) -> str:
        """The declared logo, or ``""`` for a path ``handle_app_ui_file`` answers 400 for."""
        logo = raw.get("logo") if isinstance(raw, dict) else None
        if type(logo) is not str or logo.startswith("/") or ".." in logo:
            return ""
        return "" if "\\" in logo or ":" in logo else logo


@dataclass
class HooksConfig:
    """Python entry points for gateway lifecycle integration.

    Each field is a dotted module path in the format ``module.path:callable_name``,
    resolved relative to the app's directory via the module_loader.
    """

    routes: str = ""  # e.g. "backend.routes:register_routes"
    on_startup: str = ""  # e.g. "backend.hooks:on_startup"
    on_shutdown: str = ""  # e.g. "backend.hooks:on_shutdown"
    #: Called with ``(ctx, event)`` when a browser tab the app's own agent opened
    #: finishes playing (``dashboard/handlers/browser_media_watch.py``).
    on_browser_media_ended: str = ""  # e.g. "backend.hooks:on_media_ended"
    #: Called with ``(ctx, event)`` once, with the first automatic title of a session
    #: one of the app's ``sessionCreateItems`` rows created
    #: (``dashboard/app_title_notice.py``).
    on_session_title_ready: str = ""  # e.g. "backend.hooks:on_title_ready"
    #: Called with ``(ctx, event)`` by each run of the app's hook cron jobs
    #: (``"hook": "on_schedule"``, ``cron_service/service/run_execution.py``).
    on_schedule: str = ""  # e.g. "backend.watch:on_schedule"

    # Validation pattern: dotted identifiers separated by colon
    _HOOK_PATH_RE = re.compile(
        r"^[a-zA-Z_][a-zA-Z0-9_]*(\.[a-zA-Z_][a-zA-Z0-9_]*)*:[a-zA-Z_][a-zA-Z0-9_]*$"
    )

    def validate(self) -> list[str]:
        """Validate hook path formats. Returns list of errors."""
        errors: list[str] = []
        for field_name in (
            "routes",
            "on_startup",
            "on_shutdown",
            "on_browser_media_ended",
            "on_session_title_ready",
            "on_schedule",
        ):
            value = getattr(self, field_name)
            if value and not self._HOOK_PATH_RE.match(value):
                errors.append(
                    f"backend.hooks.{field_name} must be in format "
                    f"'module.path:callable_name', got: {value!r}"
                )
        return errors

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.routes:
            d["routes"] = self.routes
        if self.on_startup:
            d["on_startup"] = self.on_startup
        if self.on_shutdown:
            d["on_shutdown"] = self.on_shutdown
        if self.on_browser_media_ended:
            d["on_browser_media_ended"] = self.on_browser_media_ended
        if self.on_session_title_ready:
            d["on_session_title_ready"] = self.on_session_title_ready
        if self.on_schedule:
            d["on_schedule"] = self.on_schedule
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HooksConfig:
        return cls(
            routes=str(data.get("routes", "")),
            on_startup=str(data.get("on_startup", "")),
            on_shutdown=str(data.get("on_shutdown", "")),
            on_browser_media_ended=str(data.get("on_browser_media_ended", "")),
            on_session_title_ready=str(data.get("on_session_title_ready", "")),
            on_schedule=str(data.get("on_schedule", "")),
        )


@dataclass
class BackendConfig:
    """Backend process configuration for an app."""

    entryPoint: str = ""  # e.g. backend/app.py or dist/main.js  # noqa: N815
    port: str = "auto"  # "auto" or a specific port number
    healthCheck: str = "/health"  # health check endpoint path  # noqa: N815
    routes: str = ""  # base route path, e.g. /api/apps/oncall-watchtower
    type: str = ""  # "python", "asgi", "node", "exec", or "" (auto-detect)
    # Opt in to a request-bound principal claim from the gateway's reverse proxy.
    # Only the literal JSON boolean true enables it: a string or a number keeps
    # the default off, so a malformed manifest never widens what a backend trusts.
    signedPrincipal: bool = False  # noqa: N815
    # Opt in to an app web origin: the gateway serves this backend at
    # ``http://<name>.apps.localhost:<dashboard port>`` (apps/app_web_origin.py).
    # Same strict parse as signedPrincipal: only the JSON boolean true turns it on.
    webOrigin: bool = False  # noqa: N815
    hooks: HooksConfig = field(default_factory=HooksConfig)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.entryPoint:
            d["entryPoint"] = self.entryPoint
        if self.port != "auto":
            d["port"] = self.port
        if self.healthCheck != "/health":
            d["healthCheck"] = self.healthCheck
        if self.routes:
            d["routes"] = self.routes
        if self.type:
            d["type"] = self.type
        if self.signedPrincipal:
            d["signedPrincipal"] = True
        if self.webOrigin:
            d["webOrigin"] = True
        hooks_d = self.hooks.to_dict()
        if hooks_d:
            d["hooks"] = hooks_d
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BackendConfig:
        hooks_raw = data.get("hooks", {})
        hooks = HooksConfig.from_dict(hooks_raw) if isinstance(hooks_raw, dict) else HooksConfig()
        return cls(
            entryPoint=str(data.get("entryPoint", "")),  # noqa: N815
            port=str(data.get("port", "auto")),
            healthCheck=str(data.get("healthCheck", "/health")),  # noqa: N815
            routes=str(data.get("routes", "")),
            type=str(data.get("type", "")),
            signedPrincipal=data.get("signedPrincipal") is True,  # noqa: N815
            webOrigin=data.get("webOrigin") is True,  # noqa: N815
            hooks=hooks,
        )


def _granted_list(value: Any) -> list[str]:
    """The entries of a list-valued GRANT, or nothing if it is not a list.

    A JSON scalar must NOT be coerced. `[str(x) for x in value]` over a STRING
    iterates its characters, so `"exposeToApps": "*"` would yield `["*"]` -- the
    wildcard -- and any string containing `*` or `/` produces that token too:
    `"api": "/api/chat"` gives the prefix `"/"`, which `app_token_path_allowed`
    matches against every path. A malformed grant has to deny, the same direction
    the boolean grants below fail in.
    """
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if v]


#: The entries ``permissions.bots`` may hold; ``apps.bot_grants`` grants only these.
#: ``"tools"`` is read only behind the ``bot_chat_app_tools`` preview
#: (``kiro_crew.bot_chat_app_tools``).
BOT_SCOPE_NAMES = ("read", "wake", "tools")


def _bot_scopes(value: Any) -> list[str]:
    """The known ``permissions.bots`` entries, each once, in manifest order."""
    out: list[str] = []
    for entry in _granted_list(value):
        if entry in BOT_SCOPE_NAMES and entry not in out:
            out.append(entry)
    return out


#: The staged grant family the Bot scopes are stored under (``point_grants``).
BOT_GRANT_FAMILY = "bots"
BOT_GRANT_FAMILIES = (BOT_GRANT_FAMILY,)


def bot_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The ``bots`` family a manifest's ``permissions`` (parsed or a raw dict) declares."""
    raw = (
        permissions.get("bots")
        if isinstance(permissions, dict)
        else getattr(permissions, "bots", None)
    )
    return {BOT_GRANT_FAMILY: _bot_scopes(raw)}


@dataclass
class Permissions:
    """Declared permissions for an app."""

    api: list[str] = field(default_factory=list)  # allowed API path prefixes
    events: list[str] = field(default_factory=list)  # allowed WebSocket event types
    mcpTools: list[str] = field(default_factory=list)  # noqa: N815
    storage: bool = False
    network: bool = False
    memory: str = ""  # "", "app-scoped", or "shared"
    cron: bool = False
    #: May send turns, choose response options, approve or deny pending tool
    #: requests, and change approval modes for user-owned sessions.
    sessionApproval: bool = False  # noqa: N815
    #: Widens ``sessionApproval`` to a member's pinned DM thread (the live
    #: ``member-*`` slot the owner opened): the same four actions, nothing else
    #: about the Bot. Grants nothing without ``sessionApproval``, and a
    #: manifest that newly declares it re-opens that grant's consent. Declared
    #: rather than implied so "which apps can speak to my Bots" is
    #: answerable from the manifest.
    memberThreads: bool = False  # noqa: N815
    #: May spawn a background agent through the host's subagent manager.
    #: Declared rather than implicit so "which apps can start an agent" is
    #: auditable from the manifest instead of from an app's import graph.
    spawn: bool = False
    #: May run durable background jobs through the host's Job SDK, and gains the
    #: shared ``_jobs/*`` HTTP surface under its own namespace. Declared for the
    #: same reason as ``spawn``: "which apps can start work that outlives the
    #: page that started it" must be answerable from the manifest.
    jobs: bool = False
    #: May raise a ``crewmate.import`` owner card through ``ctx.crewmate``. The
    #: card creates nothing until the owner presses it.
    proposeCrewmate: bool = False  # noqa: N815
    #: May run turns of agents on sessions under its own key prefix through
    #: ``ctx.turns``: tool-gated under this app's identity, admitted as Crew
    #: automation. Declared for the same reason as ``spawn``.
    agentTurns: bool = False  # noqa: N815
    #: May open and drive dashboard chat slots under its own key prefix through
    #: ``ctx.chat_slots`` (``apps/chat_slot_sdk.py``): turns through the host's
    #: chat runner, its queue, stop, archive and AutoNudge loops on those slots.
    #: Shown at the trust prompt.
    chatSlots: bool = False  # noqa: N815
    #: May start long-lived sandboxed children of its own through
    #: ``ctx.start_sandboxed_child`` / ``backend_sdk.start_sandboxed_child``
    #: (``apps/backend_sdk/children.py``): bounded, redacted output and a stop that
    #: ends only that child's tree. Read on every start; shown at the trust prompt.
    sandboxedChildren: bool = False  # noqa: N815
    #: Keeps the chats this app creates under its own id as their mode out of the
    #: session lists (``apps/hidden_sessions.py``). Shown on the app's detail page.
    #: Hides a list row only: approvals and questions still reach the owner.
    hiddenSessions: bool = False  # noqa: N815
    #: The one shape of the person's chat its page may create or reopen through
    #: ``POST /api/chat/slots`` without declaring that path: a key prefix, the
    #: agents, an optional folder and the memory modes (``apps/chat_launch.py``).
    #: Shown at the trust prompt. ``None`` when absent or malformed.
    chatLaunch: ChatLaunch | None = None  # noqa: N815
    #: May hold a bounded, audited auto-approve grant on the app's OWN worker
    #: slots through ``ctx.auto_approve`` (``apps/worker_auto_approve.py``).
    #: Shown at the trust prompt and held back on a widening update like a new
    #: API path; never above the approval ceiling.
    workerAutoApprove: bool = False  # noqa: N815
    #: The session-tool verbs (``"read"``, ``"send"``) the owner's own chats may use
    #: on the sessions this app owns (``apps/user_session_reach.py``). Empty = none,
    #: which is the default. Shown at the trust prompt and held back on a widening
    #: update like a new API path.
    reachableByUserSessions: list[str] = field(default_factory=list)  # noqa: N815
    #: What the app's hosted desktop windows may ask the shell for
    #: (``"screenCapture"``, ``"localFiles"``, ``"gatewayChoice"``;
    #: ``apps/desktop_capabilities.py``). Empty = none, which is the default. Shown at
    #: the trust prompt and held back on a widening update like a new API path.
    desktopCapabilities: list[str] = field(default_factory=list)  # noqa: N815
    #: Pages the app's OWN agent sessions may drive the ``browser`` tool on without a
    #: per-step approval: ``https://<host>`` plus a path pattern each
    #: (``apps/browser_sites.py``). Never approved by an install: the owner approves
    #: them on the app's page. Validated by ``AppManifest.validate``.
    browserSites: list[str] = field(default_factory=list)  # noqa: N815
    #: ``browserSites`` present but not a list of strings. Not serialized.
    bad_browser_sites: bool = False
    #: The app's own agent may only open and read pages on its ``browserSites``: every
    #: op that is not class ``read`` is refused for its sessions, whoever approved it
    #: (``apps/browser_sites.py``). A restriction, so any value but ``false`` keeps it
    #: on; validation refuses a value that is not a boolean, and ``browserRecipes``.
    browserReadOnly: bool = False  # noqa: N815
    #: ``browserReadOnly`` present but not a boolean. Not serialized.
    bad_browser_read_only: bool = False
    #: Kiro BFF operations the gateway may call for the app as the signed-in person,
    #: by exact name (``apps/kiro_operations.py``). A staged grant family: an update
    #: that adds a name waits for the owner. Validated by ``AppManifest.validate``.
    kiroOperations: list[str] = field(default_factory=list)  # noqa: N815
    #: ``kiroOperations`` present but not a list of strings. Not serialized.
    bad_kiro_operations: bool = False
    #: Connection tools the gateway may call for the app with Crew's sign-in, as an
    #: object of slug to exact tool names, kept raw (``apps/connection_call_grants.py``
    #: parses and validates it). A staged grant family the owner approves.
    connectionCalls: dict[str, Any] = field(default_factory=dict)  # noqa: N815
    #: ``connectionCalls`` present but not an object. Not serialized.
    bad_connection_calls: bool = False
    #: Fixed click steps on CSS selectors the gateway runs on the app's own agent's
    #: browser tab, kept raw (``apps/browser_recipes.py`` parses them). Never approved
    #: by an install: the owner approves them on the app's page. Validated by
    #: ``AppManifest.validate``.
    browserRecipes: list[Any] = field(default_factory=list)  # noqa: N815
    #: ``browserRecipes`` present but not a list. Not serialized.
    bad_browser_recipes: bool = False
    #: The verbs (``"view"``, ``"read"``, ``"act"``) the app may use on the browser
    #: tabs of its own slots through ``ctx.browser`` (``apps/browser_sdk.py``). Empty =
    #: none, which is the default. Never approved by an install: the owner approves
    #: each verb on the app's page. Behind the ``app_browser_sdk`` feature preview.
    browser: list[str] = field(default_factory=list)
    #: Takes inbound webhook deliveries on its own routes, governed as the
    #: ``webhooks`` source named by the app's name (``webhook_sources``) and asked
    #: through ``ctx.webhook_source``. Reaches nothing new: it lets the policy
    #: answer for the app, and it is shown at the trust prompt.
    webhookSource: bool = False  # noqa: N815
    #: Bot scopes (``apps.bot_grants``): ``"read"`` lists the Bots the owner ticked
    #: for this app with their status and goals, ``"wake"`` sends one of them the
    #: gateway's fixed wake line, ``"tools"`` mounts the MCP servers the app offers in
    #: ``contributes.botChatServers`` on that Bot's own chat (``bot_chat_app_tools``).
    #: Any other entry is dropped. A staged grant family,
    #: so an update that adds a scope waits for the owner.
    bots: list[str] = field(default_factory=list)
    #: May list the operator's MCP server and tool names, and probe one the operator turned
    #: on, through ``ctx.mcp_inventory`` (``apps/mcp_inventory_sdk.py``). Shown at the trust
    #: prompt.
    mcpInventory: bool = False  # noqa: N815
    #: The ``gh`` commands the gateway may run for the app with the person's ``gh``
    #: login through ``ctx.github_cli`` (``apps/github_cli_sdk.py``): ids of the frozen
    #: catalog (``apps/github_cli_commands.py``), unknown ones dropped. A staged grant
    #: family: an install approves them, an update that adds one waits for the owner.
    #: Shown at the trust prompt.
    githubCli: list[str] = field(default_factory=list)  # noqa: N815
    #: The Crew API scopes of the App's installed grant (``apps/crew_api_grant.py``); staged.
    crewApi: list[str] = field(default_factory=list)  # noqa: N815
    #: The AWS CLI operations ``ctx.aws_cli`` may run (``apps/aws_cli_sdk.py``), each
    #: ``"<service> <operation>"`` from the frozen table in ``apps/aws_cli_operations.py``:
    #: the gateway's chokepoint, a window on a staging directory the gateway cut, and paid
    #: calls only under the operator's recorded consent. Read on every call; shown at the
    #: trust prompt.
    awsCli: list[str] = field(default_factory=list)  # noqa: N815
    #: ``awsCli`` present but not a list of strings. Not serialized.
    bad_aws_cli: bool = False
    #: The Dynamic Workflows the app ships (``workflows/<id>.py``) and may run as itself
    #: through ``ctx.workflows`` (``apps/workflows_sdk.py``): their ids, invalid ones and
    #: repeats dropped (``apps/app_workflows.py``). A staged grant family: an install
    #: approves them, an update that adds one waits for the owner. Shown at the trust
    #: prompt.
    workflows: list[str] = field(default_factory=list)
    #: May create Bots of its own, run their turns and retire them, never another Bot,
    #: through ``ctx.members`` (``apps/app_members_sdk.py``). A staged grant family
    #: (``apps/members_grant.py``): shown at the trust prompt, held on an update that
    #: adds it, read on every call.
    members: bool = False
    #: May run a pooled agent task unattended through ``ctx.turns.pool().run(...,
    #: unattended=True)`` (``apps/agent_turn_unattended.py``). A staged grant family
    #: (``apps/unattended_grant.py``): shown at the trust prompt, held on an update that
    #: adds it, read before every unattended task.
    unattended: bool = False
    #: May post and edit its own messages in a Slack channel the owner configured, and
    #: reply under a thread it started, through ``ctx.slack`` (``apps/slack_sdk.py``).
    #: A staged grant family (``apps/slack_grant.py``): shown at
    #: the trust prompt, held on an update that adds it, read on every call.
    slack: bool = False
    #: May read a running pod's API, and mint the pod's sign-in token for the owner's own
    #: request, each only for a pod pinned to the checkout it names, through ``ctx.pods``
    #: (``apps/pods_sdk.py``); on a Linux host without systemd also list pods, read their
    #: status and logs, and start, restart and delete them through ``ctx.pods.cli``
    #: (level 107). A staged grant family (``apps/pods_grant.py``): shown at the trust
    #: prompt, held on an update that adds it, read on every call.
    pods: bool = False
    #: May read a pull request and its checks through ``ctx.source`` (``apps/source_sdk.py``).
    #: A staged grant family like ``pods`` (``apps/pull_requests_grant.py``).
    pullRequests: bool = False  # noqa: N815
    #: May list, launch and remove remote hosts through core's cloud launcher, only hosts
    #: it launched and inside the owner's ``app_hosts`` limits, through ``ctx.hosts``
    #: (``apps/hosts_sdk.py``). A staged grant family like ``pods`` (``apps/hosts_grant.py``).
    hosts: bool = False
    #: May make webhook connections to its own Bots and chats, and list, rotate and remove
    #: only those, through ``ctx.webhook_connections`` (``apps/webhook_connections_sdk.py``).
    #: Not ``webhookSource``, which is a route of its own. A staged grant family like
    #: ``pods`` (``apps/webhook_connections_grant.py``).
    webhookConnections: bool = False  # noqa: N815
    #: The gateway's own records the app reads or edits, each an entry of the frozen
    #: table in ``apps/host_data_grants.py`` (the deploy profile registry, the artifact
    #: library). An explicit-only staged family; read on every call; shown at the trust
    #: prompt.
    hostData: list[str] = field(default_factory=list)  # noqa: N815
    #: ``hostData`` present but not a list of strings. Not serialized.
    bad_host_data: bool = False
    #: The harness guarantees the app's runs may require (``ctx.spawn.run(require=)``,
    #: ``apps/harness_requirements.py``). An explicit-only staged family, shown at the
    #: trust prompt; an unknown name is kept here and grants nothing.
    harnessRequirements: list[str] = field(default_factory=list)  # noqa: N815
    #: ``harnessRequirements`` present but not a list of strings. Not serialized.
    bad_harness_requirements: bool = False
    # WS cross-app visibility opt-in: app names (or ["*"]) allowed to use
    # slots:app:<this-app> / subagent:app:<this-app> declarations to observe
    # this app's slots and subagents. Empty list = no cross-app visibility.
    exposeToApps: list[str] = field(default_factory=list)  # noqa: N815
    #: The declared keys no field above reads, which grant nothing. Not serialized.
    unknown_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.api:
            d["api"] = self.api
        if self.events:
            d["events"] = self.events
        if self.mcpTools:
            d["mcpTools"] = self.mcpTools
        if self.storage:
            d["storage"] = True
        if self.network:
            d["network"] = True
        if self.memory:
            d["memory"] = self.memory
        if self.cron:
            d["cron"] = True
        if self.sessionApproval:
            d["sessionApproval"] = True
        if self.memberThreads:
            d["memberThreads"] = True
        if self.spawn:
            d["spawn"] = True
        if self.jobs:
            d["jobs"] = True
        if self.proposeCrewmate:
            d["proposeCrewmate"] = True
        if self.agentTurns:
            d["agentTurns"] = True
        if self.chatSlots:
            d["chatSlots"] = True
        if self.sandboxedChildren:
            d["sandboxedChildren"] = True
        if self.hiddenSessions:
            d["hiddenSessions"] = True
        if self.chatLaunch is not None:
            d["chatLaunch"] = self.chatLaunch.to_dict()
        if self.workerAutoApprove:
            d["workerAutoApprove"] = True
        if self.reachableByUserSessions:
            d["reachableByUserSessions"] = self.reachableByUserSessions
        if self.desktopCapabilities:
            d["desktopCapabilities"] = self.desktopCapabilities
        if self.browserSites:
            d["browserSites"] = list(self.browserSites)
        if self.browserReadOnly:
            d["browserReadOnly"] = True
        if self.kiroOperations:
            d["kiroOperations"] = list(self.kiroOperations)
        if self.connectionCalls:
            d["connectionCalls"] = dict(self.connectionCalls)
        if self.browserRecipes:
            d["browserRecipes"] = list(self.browserRecipes)
        if self.browser:
            d["browser"] = list(self.browser)
        if self.webhookSource:
            d["webhookSource"] = True
        if self.bots:
            d["bots"] = self.bots
        if self.mcpInventory:
            d["mcpInventory"] = True
        if self.githubCli:
            d["githubCli"] = list(self.githubCli)
        if self.crewApi:
            d["crewApi"] = list(self.crewApi)
        if self.awsCli:
            d["awsCli"] = list(self.awsCli)
        if self.workflows:
            d["workflows"] = list(self.workflows)
        if self.members:
            d["members"] = True
        if self.unattended:
            d["unattended"] = True
        if self.slack:
            d["slack"] = True
        if self.pods:
            d["pods"] = True
        if self.pullRequests:
            d["pullRequests"] = True
        if self.hosts:
            d["hosts"] = True
        if self.webhookConnections:
            d["webhookConnections"] = True
        if self.hostData:
            d["hostData"] = list(self.hostData)
        if self.harnessRequirements:
            d["harnessRequirements"] = list(self.harnessRequirements)
        if self.exposeToApps:
            d["exposeToApps"] = self.exposeToApps
        return d

    def list_errors(self) -> list[str]:
        """Validation errors of the list-valued grants ``browserSites``, ``kiroOperations``
        and ``browserRecipes`` (``permission_list_errors``)."""
        # Deferred: the validators stay off an MCP server's pre-list import budget.
        from kiro_crew.apps.permission_list_errors import list_grant_errors  # noqa: PLC0415

        return list_grant_errors(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any], app_name: str = "") -> Permissions:
        # *app_name* is the manifest's own name, which ``chatLaunch.ownKey`` is judged
        # against; without it such a declaration reads as nothing.
        #
        # `is True`, not `bool(...)`, for every CAPABILITY GRANT below. `bool()` on a
        # JSON value that is not a boolean grants on anything truthy — and the
        # string `"false"` is truthy, so a manifest that writes `"spawn": "false"`
        # meaning to DENY would have been handed the capability to launch
        # unattended agents. Requiring the literal `true` means a malformed or
        # unexpected value denies, which is the direction a grant must fail in.
        #
        # Note this is the opposite coercion from a RESTRICTION (see
        # `admission.require_signature`): there, an unexpected value must keep the
        # restriction ON. Same defect class, mirrored fix — the safe default
        # follows what the field grants or withholds, not the field's type.
        #
        # The chat launch parser is imported here, not at the top: every MCP server
        # imports this module before it lists its tools but parses no manifest there,
        # and `test_mcp_listing_import_budget.py` caps the modules that listing loads.
        # The browser verb reader is deferred for the same reason.
        from kiro_crew.apps.app_workflows import declared_workflows
        from kiro_crew.apps.browser_sdk import declared_verbs as browser_verbs
        from kiro_crew.apps.chat_launch import parse_chat_launch
        from kiro_crew.apps.crew_api_grant import declared_scopes as crew_api_scopes
        from kiro_crew.apps.github_cli_commands import declared_commands as github_cli_commands

        raw_sites = data.get("browserSites", [])
        sites_ok = isinstance(raw_sites, list) and all(isinstance(e, str) for e in raw_sites)
        raw_ops = data.get("kiroOperations", [])
        ops_ok = isinstance(raw_ops, list) and all(isinstance(e, str) for e in raw_ops)
        raw_calls = data.get("connectionCalls", {})
        calls_ok = isinstance(raw_calls, dict)
        raw_aws = data.get("awsCli", [])
        aws_ok = isinstance(raw_aws, list) and all(isinstance(e, str) for e in raw_aws)
        raw_host = data.get("hostData", [])
        host_ok = isinstance(raw_host, list) and all(isinstance(e, str) for e in raw_host)
        raw_reqs = data.get("harnessRequirements", [])
        reqs_ok = isinstance(raw_reqs, list) and all(isinstance(e, str) for e in raw_reqs)
        raw_recipes = data.get("browserRecipes", [])
        recipes_ok = isinstance(raw_recipes, list)
        return cls(
            api=_granted_list(data.get("api")),
            events=_granted_list(data.get("events")),
            mcpTools=_granted_list(data.get("mcpTools")),  # noqa: N815
            storage=data.get("storage") is True,
            network=data.get("network") is True,
            memory=str(data.get("memory", "")),
            cron=data.get("cron") is True,
            sessionApproval=data.get("sessionApproval") is True,  # noqa: N815
            memberThreads=data.get("memberThreads") is True,  # noqa: N815
            spawn=data.get("spawn") is True,
            jobs=data.get("jobs") is True,
            proposeCrewmate=data.get("proposeCrewmate") is True,  # noqa: N815
            agentTurns=data.get("agentTurns") is True,  # noqa: N815
            chatSlots=data.get("chatSlots") is True,  # noqa: N815
            sandboxedChildren=data.get("sandboxedChildren") is True,  # noqa: N815
            hiddenSessions=data.get("hiddenSessions") is True,  # noqa: N815
            chatLaunch=parse_chat_launch(data.get("chatLaunch"), app_name),  # noqa: N815
            workerAutoApprove=data.get("workerAutoApprove") is True,  # noqa: N815
            reachableByUserSessions=declared_verbs(data.get("reachableByUserSessions")),
            desktopCapabilities=declared_capabilities(data.get("desktopCapabilities")),
            browserSites=list(raw_sites) if sites_ok else [],  # noqa: N815
            bad_browser_sites=not sites_ok,
            # A restriction: present and anything but ``false`` keeps it on.
            browserReadOnly=(  # noqa: N815
                "browserReadOnly" in data and data["browserReadOnly"] is not False
            ),
            bad_browser_read_only=not isinstance(data.get("browserReadOnly", False), bool),
            kiroOperations=list(raw_ops) if ops_ok else [],  # noqa: N815
            bad_kiro_operations=not ops_ok,
            connectionCalls=dict(raw_calls) if calls_ok else {},  # noqa: N815
            bad_connection_calls=not calls_ok,
            browserRecipes=list(raw_recipes) if recipes_ok else [],  # noqa: N815
            bad_browser_recipes=not recipes_ok,
            browser=browser_verbs(data.get("browser")),
            webhookSource=data.get("webhookSource") is True,  # noqa: N815
            bots=_bot_scopes(data.get("bots")),
            mcpInventory=data.get("mcpInventory") is True,  # noqa: N815
            githubCli=github_cli_commands(data.get("githubCli")),  # noqa: N815
            crewApi=crew_api_scopes(data.get("crewApi")),  # noqa: N815
            awsCli=list(raw_aws) if aws_ok else [],  # noqa: N815
            bad_aws_cli=not aws_ok,
            workflows=declared_workflows(data.get("workflows")),
            members=data.get("members") is True,
            unattended=data.get("unattended") is True,
            slack=data.get("slack") is True,
            pods=data.get("pods") is True,
            pullRequests=data.get("pullRequests") is True,  # noqa: N815
            hosts=data.get("hosts") is True,
            webhookConnections=data.get("webhookConnections") is True,  # noqa: N815
            hostData=list(raw_host) if host_ok else [],  # noqa: N815
            bad_host_data=not host_ok,
            harnessRequirements=list(raw_reqs) if reqs_ok else [],  # noqa: N815
            bad_harness_requirements=not reqs_ok,
            exposeToApps=_granted_list(data.get("exposeToApps")),  # noqa: N815
            # The ``bad_*`` fields and this one are parse state, not manifest keys.
            unknown_keys=sorted(
                k
                for k in data
                if k not in cls.__dataclass_fields__ or k.startswith("bad_") or k == "unknown_keys"
            ),
        )


#: Seconds an ``onEnable`` / ``onDisable`` script gets when the manifest names none.
LIFECYCLE_SCRIPT_TIMEOUT_DEFAULT = 30
#: Most seconds a manifest may give ``onEnable`` / ``onDisable``: the same 300s the
#: install transaction gives ``onInstall`` (``registry_pipeline/install.py``). Both
#: scripts run while the app's lifecycle lock is held, so a larger value would let a
#: manifest hold the enable or disable request and every same-app operation behind it.
LIFECYCLE_SCRIPT_TIMEOUT_MAX = 300


def lifecycle_timeout_error(field_name: str, value: Any) -> str:
    """Return why ``value`` can never be a ``setup.<field_name>``, or ``""``.

    Compatibility rule: everything the old bare ``int()`` accepted still parses, so
    a manifest that installs today keeps installing. The only values refused are the
    ones ``int()`` raised on, which already failed the install with a parse error:
    a string that is not an integer (``"abc"``, ``"1.5"``), an explicit ``null``,
    a list or object, and a NaN or infinite number. A value that parses but is out
    of range, a bool or a fraction is clamped instead (:func:`clamp_lifecycle_timeout`).
    """
    try:
        int(value)
    except (TypeError, ValueError, OverflowError):
        return (
            f"setup.{field_name} must be a number of seconds "
            f"(1-{LIFECYCLE_SCRIPT_TIMEOUT_MAX}), got {value!r}"
        )
    return ""


@dataclass
class SetupConfig:
    """Installation and setup configuration for an app."""

    # `onInstall` runs during a registry install AND again on every registry update:
    # `handle_update_app` re-enters `install_from_registry`, which runs the script
    # before the installed copy is created. A local-path install does not run it.
    # Keep it idempotent.
    onInstall: str = ""  # shell command, registry install + every registry update  # noqa: N815
    # `onUpdate` is declared and round-trips but NOTHING dispatches it (see the
    # declared-not-wired paragraph in docs/system-specs/modules/app-kit-platform.md
    # and test/test_setup_hooks_contract.py). Put update-time work in `onEnable`,
    # which an update of an enabled app re-runs, or in `onInstall`.
    onUpdate: str = ""  # declared, not executed: no code path dispatches it  # noqa: N815
    onUninstall: str = ""  # shell command run before removing app files  # noqa: N815
    onEnable: str = ""  # run on enable, and after an enabled app's update  # noqa: N815
    onDisable: str = ""  # shell command run when app is disabled  # noqa: N815
    # onEnable / onDisable / onUninstall run through the system bash and are NOT run
    # on native Windows (no `/bin/bash`): the runner refuses them with an
    # unsupported-platform reason before any spawn. (`onInstall` runs in the
    # separate install transaction and is not covered by that refusal.) See
    # docs/app-kit/manifest-reference.md ("setup — Lifecycle Scripts").
    # Seconds as `int()` reads the manifest value, NOT clamped: `setup` is signed
    # (AppManifest.signing_payload), so the parsed value must stay what the publisher
    # signed. lifecycle_timeout_seconds clamps it to 1..LIFECYCLE_SCRIPT_TIMEOUT_MAX
    # where the script runs.
    onEnableTimeout: int = LIFECYCLE_SCRIPT_TIMEOUT_DEFAULT  # noqa: N815
    onDisableTimeout: int = LIFECYCLE_SCRIPT_TIMEOUT_DEFAULT  # noqa: N815
    configSchema: dict[str, Any] = field(default_factory=dict)  # noqa: N815
    # One error per timeout `int()` cannot read. Parsing keeps the default in its
    # place so nothing raises, and validate() refuses the manifest. Never serialized.
    timeout_errors: list[str] = field(default_factory=list, compare=False, repr=False)

    def validate(self) -> list[str]:
        """Return an error for each lifecycle-script timeout that is not a number."""
        return list(self.timeout_errors)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.onInstall:
            d["onInstall"] = self.onInstall
        if self.onUpdate:
            d["onUpdate"] = self.onUpdate
        if self.onUninstall:
            d["onUninstall"] = self.onUninstall
        if self.onEnable:
            d["onEnable"] = self.onEnable
        if self.onDisable:
            d["onDisable"] = self.onDisable
        if self.onEnableTimeout != LIFECYCLE_SCRIPT_TIMEOUT_DEFAULT:
            d["onEnableTimeout"] = self.onEnableTimeout
        if self.onDisableTimeout != LIFECYCLE_SCRIPT_TIMEOUT_DEFAULT:
            d["onDisableTimeout"] = self.onDisableTimeout
        if self.configSchema:
            d["configSchema"] = self.configSchema
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SetupConfig:
        timeouts: dict[str, int] = {}
        timeout_errors: list[str] = []
        for key in ("onEnableTimeout", "onDisableTimeout"):
            raw = data.get(key, LIFECYCLE_SCRIPT_TIMEOUT_DEFAULT)
            error = lifecycle_timeout_error(key, raw)
            if error:
                timeout_errors.append(error)
                timeouts[key] = LIFECYCLE_SCRIPT_TIMEOUT_DEFAULT
            else:
                timeouts[key] = int(raw)
        return cls(
            onInstall=str(data.get("onInstall", "")),  # noqa: N815
            onUpdate=str(data.get("onUpdate", "")),  # noqa: N815
            onUninstall=str(data.get("onUninstall", "")),  # noqa: N815
            onEnable=str(data.get("onEnable", "")),  # noqa: N815
            onDisable=str(data.get("onDisable", "")),  # noqa: N815
            onEnableTimeout=timeouts["onEnableTimeout"],  # noqa: N815
            onDisableTimeout=timeouts["onDisableTimeout"],  # noqa: N815
            configSchema=dict(data.get("configSchema", {})),  # noqa: N815
            timeout_errors=timeout_errors,
        )


@dataclass
class CapabilityDependencies:
    """Capability-manager-provided dependencies (MCP servers, skills, agents).

    Resolved through the ``CapabilityManager`` CPP seam, NOT a named external
    binary — the edition owns which package manager (if any) backs these and its
    invocation grammar.  The public edition ships no capability manager, so these
    entries are reported as unresolved rather than installed.
    """

    mcp: list[Any] = field(default_factory=list)  # str or {"id": str, "managedBy": str}
    skills: list[Any] = field(default_factory=list)
    agents: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.mcp:
            d["mcp"] = self.mcp
        if self.skills:
            d["skills"] = self.skills
        if self.agents:
            d["agents"] = self.agents
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CapabilityDependencies:
        # A non-list value (`"mcp": null`, a string) degrades to no entries rather
        # than raising or splitting into characters.
        mcp, skills, agents = (data.get(k, []) for k in ("mcp", "skills", "agents"))
        return cls(
            mcp=list(mcp) if isinstance(mcp, list) else [],
            skills=list(skills) if isinstance(skills, list) else [],
            agents=list(agents) if isinstance(agents, list) else [],
        )


@dataclass
class Dependencies:
    """External dependencies that Kiro Crew should resolve during install.

    ``managedBy`` controls the default installation strategy:
      - ``"gateway"``: Kiro Crew resolves each dependency through the edition's
        ``CapabilityManager`` seam
      - ``"app"``: Kiro Crew only checks existence, does not install

    Individual entries can override via object format:
    ``{"id": "some-mcp", "managedBy": "app"}``

    The wire key is ``capabilities``.  ``aim`` is accepted as a DEPRECATED read
    alias so manifests authored against the pre-rename schema keep loading; it is
    never re-emitted by :meth:`to_dict`, so a round-trip migrates the manifest.

    ``commands`` are REQUIRED host executables — a missing one is reported as a
    missing dependency.  ``optionalCommands`` are probed and reported but never
    block: an app that works without them, or that can provision its own copy,
    declares them here.  Two manifests in-tree already used the key while the
    dataclass silently dropped it (``papyrus`` round-tripped to ``{}``,
    ``issue_radar`` lost ``glab``), so the requirement was invisible to every
    consumer — that is the bug this field closes, not a new feature.
    """

    managedBy: str = "gateway"  # noqa: N815
    capabilities: CapabilityDependencies = field(default_factory=CapabilityDependencies)
    commands: list[str] = field(default_factory=list)
    optionalCommands: list[str] = field(default_factory=list)  # noqa: N815

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.managedBy != "gateway":
            d["managedBy"] = self.managedBy
        cap_d = self.capabilities.to_dict()
        if cap_d:
            d["capabilities"] = cap_d
        if self.commands:
            d["commands"] = self.commands
        if self.optionalCommands:
            d["optionalCommands"] = self.optionalCommands
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Dependencies:
        raw = data.get("capabilities")
        if not isinstance(raw, dict):
            # Deprecated alias — read-only, never written back.
            raw = data.get("aim")
        capabilities = (
            CapabilityDependencies.from_dict(raw)
            if isinstance(raw, dict)
            else CapabilityDependencies()
        )
        return cls(
            managedBy=str(data.get("managedBy", "gateway")),  # noqa: N815
            capabilities=capabilities,
            # `or []`, not just a `[]` default: an explicit `"commands": null` in a
            # manifest satisfies `.get`'s default and then fails to iterate, so the
            # install endpoint answered an unhandled TypeError as a 500 rather than a
            # validation error. A hand-written or generated app.json can carry a JSON
            # null for an absent list, and a manifest parser reads UNTRUSTED input —
            # it must degrade to "empty", never crash. Both lines, since the
            # pre-existing `commands` had the identical shape.
            commands=[str(c) for c in (data.get("commands") or [])],
            optionalCommands=[str(c) for c in (data.get("optionalCommands") or [])],  # noqa: N815
        )


@dataclass
class ClientInstallConfig:
    """Instructions for installing an app on the user's local machine.

    Used when Kiro Crew runs remotely (e.g. cloud desktop) and the app
    requires a specific local platform (e.g. macOS for Electron apps).
    """

    shell: str = ""  # one-liner for the user to run in their terminal
    postInstall: str = (
        ""  # command to run after install (e.g. "open ~/Applications/Mochi.app")  # noqa: N815
    )

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.shell:
            d["shell"] = self.shell
        if self.postInstall:
            d["postInstall"] = self.postInstall
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClientInstallConfig:
        return cls(
            shell=str(data.get("shell", "")),
            postInstall=str(data.get("postInstall", "")),  # noqa: N815
        )


@dataclass
class PlatformConfig:
    """Platform requirements and install mode for an app.

    ``os`` declares which platforms the app can run on.
    ``installMode`` controls how the App Store handles installation:

    - ``"server"`` (default): Kiro Crew clones + installs on the server.
    - ``"client"``: Must be installed on the user's local machine.
      When Kiro Crew is on an incompatible platform, the App Store shows
      copy-paste terminal instructions instead of running the install.

    ``requiresDesktopApp`` is a different axis from ``os``: ``os`` constrains
    the machine the GATEWAY runs on, while this constrains the SURFACE the user
    is viewing from. An app sets it when its UI needs capabilities only the
    Electron shell provides (native always-on-top windows, global shortcuts,
    tray, screen capture) and would be broken or pointless in a browser tab.
    The App Store surfaces the requirement and withholds the enable action from
    browser sessions.

    It is a UX gate, not a security boundary: the browser marker
    (``window.kirocrew.isElectron``, set by the shell's preload) is client-side
    and therefore spoofable. Nothing security-relevant may depend on it — an app
    whose BACKEND must not run outside the desktop needs a real server-side
    check, not this flag.
    """

    os: list[str] = field(default_factory=lambda: ["macos", "linux"])
    arch: list[str] = field(default_factory=list)  # empty = any arch
    installMode: str = "server"  # "server" | "client"  # noqa: N815
    clientInstall: ClientInstallConfig = field(default_factory=ClientInstallConfig)  # noqa: N815
    requiresDesktopApp: bool = False  # noqa: N815
    # A present, non-null ``os`` that is not a list (``"os": "windows"``). Parsing
    # sets ``os`` to empty so nothing raises and no platform matches, and
    # validate() refuses it: ``os`` restricts where the app runs, so it must
    # never widen. Never serialized.
    os_type_invalid: Any = field(default=None, compare=False, repr=False)
    # Map user-friendly OS names to sys.platform values.
    #
    # ``windows`` is in both directions because Kiro Crew itself supports Windows
    # natively (see ``docs/guides/windows-install.md``): without the row, ``"windows"``
    # was not even EXPRESSIBLE in a manifest — a declaring app silently never
    # matched — and ``current_os()`` fell through to the raw ``"win32"``, which is
    # not one of the user-friendly names any manifest or UI compares against.
    #
    # The default below stays ``["macos", "linux"]``. Widening it would silently
    # promise Windows on behalf of every existing app, and an app opts in by
    # naming ``windows`` itself.
    _OS_TO_PLATFORM = {"macos": "darwin", "linux": "linux", "windows": "win32"}
    _PLATFORM_TO_OS = {"darwin": "macos", "linux": "linux", "win32": "windows"}

    # The values ``installMode`` takes. Both install gates test ``== "client"``, so any
    # other spelling is read as ``"server"``.
    _INSTALL_MODES = ("server", "client")

    def supports_platform(self, sys_platform: str) -> bool:
        """Check if this platform config supports the given sys.platform value."""
        return sys_platform in {self._OS_TO_PLATFORM.get(o, o) for o in self.os}

    @staticmethod
    def current_os() -> str:
        """Return the user-friendly OS name for the current platform."""
        return PlatformConfig._PLATFORM_TO_OS.get(sys.platform, sys.platform)

    def validate(self) -> list[str]:
        """Return an error for each ``platform`` value no gate recognises.

        ``supports_platform`` resolves an ``os`` name through ``_OS_TO_PLATFORM`` and passes a
        name without a row through unchanged, so ``"Windows"``, ``"win"`` or ``"windows "``
        equals no ``sys.platform`` and the gate answers no for the platform its author named.
        The platform strings themselves (``"win32"``, ``"darwin"``) match only through that
        pass-through and are refused too: a manifest names an OS by its row.
        ``installMode`` has the same shape: ``"Client"`` is not ``"client"``, so the app
        installs as a server app. The error names the accepted values.
        """
        errors: list[str] = []
        if self.os_type_invalid is not None:
            errors.append(
                f"platform.os: unknown value {self.os_type_invalid!r} "
                f"(expected a list of {', '.join(self._OS_TO_PLATFORM)})"
            )
        for name in self.os:
            if name not in self._OS_TO_PLATFORM:
                errors.append(
                    f"platform.os: unknown value {name!r} "
                    f"(expected one of {', '.join(self._OS_TO_PLATFORM)})"
                )
        if self.installMode not in self._INSTALL_MODES:
            errors.append(
                f"platform.installMode: unknown value {self.installMode!r} "
                f"(expected one of {', '.join(self._INSTALL_MODES)})"
            )
        return errors

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.os != ["macos", "linux"]:
            d["os"] = self.os
        if self.arch:
            d["arch"] = self.arch
        if self.installMode != "server":
            d["installMode"] = self.installMode
        ci = self.clientInstall.to_dict()
        if ci:
            d["clientInstall"] = ci
        if self.requiresDesktopApp:
            d["requiresDesktopApp"] = True
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlatformConfig:
        ci_raw = data.get("clientInstall", {})
        ci = (
            ClientInstallConfig.from_dict(ci_raw)
            if isinstance(ci_raw, dict)
            else ClientInstallConfig()
        )
        # `null` reads as unset and keeps the absent-key default. Any other
        # non-list fails closed: an empty `os` supports no platform, so a reader
        # that never calls validate() (the enable path's supports_platform check)
        # cannot run the app where its author restricted it, and the value is
        # recorded for validate() to refuse. A non-list `arch` degrades to empty
        # (any arch).
        os_raw = data.get("os")
        if os_raw is None:
            os_names: list[Any] = ["macos", "linux"]
        else:
            os_names = os_raw if isinstance(os_raw, list) else []
        arch_raw = data.get("arch", [])
        return cls(
            os=[str(o) for o in os_names],
            arch=[str(a) for a in arch_raw] if isinstance(arch_raw, list) else [],
            installMode=str(data.get("installMode", "server")),  # noqa: N815
            requiresDesktopApp=bool(data.get("requiresDesktopApp", False)),  # noqa: N815
            clientInstall=ci,  # noqa: N815
            os_type_invalid=(
                os_raw if os_raw is not None and not isinstance(os_raw, list) else None
            ),
        )


@dataclass
class PublishProviderConfig:
    """Declares an external publish destination this app contributes to the core
    artifact-page publish registry (design §1.3, Route B).

    Core aggregates the **enabled + configured** providers via
    ``GET /api/publish-providers`` and renders a publish action per provider on the
    artifact page. Core never imports app code — it only reads this declaration and
    calls ``endpoint``. ``configFile`` / ``configuredField`` let core resolve the
    "configured" state by reading the app's own persisted config (under the app's
    ``data/`` dir) without invoking the app.
    """

    id: str = ""  # stable provider id, e.g. "deploy-web-aws"
    label: str = ""  # action label, e.g. "Publish to public web (your AWS)"
    icon: str = ""  # lucide icon name
    endpoint: str = (
        ""  # app backend route the artifact page posts to (e.g. /api/apps/deploy-web/deploy)
    )
    kinds: list[str] = field(default_factory=list)  # supported artifact kinds (empty = all)
    setupRoute: str = ""  # UI route to the app's setup/console page  # noqa: N815
    configFile: str = "config.json"  # relative to <app_dir>/data/  # noqa: N815
    configuredField: str = (
        ""  # field in configFile that must be non-empty to count as configured  # noqa: N815
    )
    # A present, non-null ``kinds`` that is not a list (``"kinds": "html"``). Empty
    # ``kinds`` means every kind, so a wrong type must not degrade to it: the
    # provider serializes to nothing and no reader offers it. Never serialized.
    kinds_type_invalid: Any = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        if self.kinds_type_invalid is not None:
            return {}
        d: dict[str, Any] = {}
        if self.id:
            d["id"] = self.id
        if self.label:
            d["label"] = self.label
        if self.icon:
            d["icon"] = self.icon
        if self.endpoint:
            d["endpoint"] = self.endpoint
        if self.kinds:
            d["kinds"] = self.kinds
        if self.setupRoute:
            d["setupRoute"] = self.setupRoute
        if self.configFile != "config.json":
            d["configFile"] = self.configFile
        if self.configuredField:
            d["configuredField"] = self.configuredField
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PublishProviderConfig:
        kinds_raw = data.get("kinds")
        if kinds_raw is None:
            kinds_raw = []
        return cls(
            id=str(data.get("id", "")),
            label=str(data.get("label", "")),
            icon=str(data.get("icon", "")),
            endpoint=str(data.get("endpoint", "")),
            kinds=[str(k) for k in kinds_raw if k] if isinstance(kinds_raw, list) else [],
            setupRoute=str(data.get("setupRoute", "")),  # noqa: N815
            configFile=str(data.get("configFile", "config.json")),  # noqa: N815
            configuredField=str(data.get("configuredField", "")),  # noqa: N815
            kinds_type_invalid=None if isinstance(kinds_raw, list) else kinds_raw,
        )


@dataclass
class NotificationChannel:
    """A producer-declared notification channel (RFC local notification bus, Phase 2)."""

    id: str = ""  # kebab-case, unique within the app
    name: str = ""  # human-readable display name for settings UI
    icon: str = ""  # lucide icon name (optional)
    defaultPriority: str = "default"  # "critical" | "default" | "passive"  # noqa: N815

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "name": self.name}
        if self.icon:
            d["icon"] = self.icon
        if self.defaultPriority != "default":
            d["defaultPriority"] = self.defaultPriority
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NotificationChannel:
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            icon=str(data.get("icon", "")),
            defaultPriority=str(data.get("defaultPriority", "default")),  # noqa: N815
        )


# Maximum declared channels per app (RFC "Channel registry"): keeps the
# per-channel settings surface bounded; raising later is free, lowering after
# apps ship with more is a breaking change.
MAX_NOTIFICATION_CHANNELS = 8

_CHANNEL_PRIORITIES = ("critical", "default", "passive")


@dataclass
class NotificationsConfig:
    """Notification channel declarations for an app."""

    channels: list[NotificationChannel] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        if not self.channels:
            return {}
        return {"channels": [c.to_dict() for c in self.channels]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NotificationsConfig:
        # A non-list value (`"channels": null`) is returned by `get` instead of the
        # default; iterating it would raise out of the parse.
        raw = data.get("channels", [])
        channels = [
            NotificationChannel.from_dict(c)
            for c in (raw if isinstance(raw, list) else [])
            if isinstance(c, dict)
        ]
        return cls(channels=channels)

    def validate(self) -> list[str]:
        errors: list[str] = []
        if len(self.channels) > MAX_NOTIFICATION_CHANNELS:
            errors.append(
                f"notifications.channels: at most {MAX_NOTIFICATION_CHANNELS} channels "
                f"per app, got {len(self.channels)}"
            )
        seen: set[str] = set()
        for ch in self.channels:
            if not ch.id:
                errors.append("notifications.channels: channel missing required field: id")
                continue
            # fullmatch, not match: KEBAB_RE ends in `$`, which also matches
            # just before a trailing newline, so `match` accepts an id with one
            # trailing. The id is joined into a channel name ("<app>.<id>") and
            # used as a subscription key, so the newline survives into both.
            if not KEBAB_RE.fullmatch(ch.id):
                errors.append(f"notifications.channels: channel id must be kebab-case: {ch.id!r}")
            if ch.id in seen:
                errors.append(f"notifications.channels: duplicate channel id: {ch.id!r}")
            seen.add(ch.id)
            if not ch.name:
                errors.append(f"notifications.channels: channel {ch.id!r} missing name")
            if ch.defaultPriority not in _CHANNEL_PRIORITIES:
                errors.append(
                    f"notifications.channels: channel {ch.id!r} defaultPriority must be "
                    f"one of {_CHANNEL_PRIORITIES}, got {ch.defaultPriority!r}"
                )
        return errors
