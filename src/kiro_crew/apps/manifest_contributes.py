"""The ``contributes`` block: rows an app adds to surfaces the host renders.

Session controls in the composer, Command Bar commands and the one argument a command
may collect, chat side-panel tabs, file-menu rows, link previews, message actions,
link opening, composer actions and selection actions, plus ``Contributes``, which holds
them. Every contribution is declarative data the host interprets -- no app code crosses
into a host surface -- and the dashboard reader mirrors the caps and grammars it relies on
(``contributedCommands.ts``, ``panelTabRegistry.ts``, ``fileMenuContributions.tsx``), so
a change to a mirrored one is a change to both sides.

Served through :mod:`kiro_crew.apps.manifest`, which callers and tests import and patch;
this module never imports it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.apps.app_hosts import HOST_RE as _HOST_RE
from kiro_crew.apps.app_hosts import host_list_errors, normalize_host
from kiro_crew.apps.manifest_guide_targets import GuideTargetsConfig
from kiro_crew.apps.manifest_memory_providers import MemoryProvidersConfig
from kiro_crew.apps.manifest_release_notes import ReleaseNotesConfig
from kiro_crew.apps.manifest_session_create import SessionCreateItemsConfig

#: Hard cap on session controls per app. A control here renders inside the
#: composer, on the path of every turn — an app must not be able to crowd the
#: bar out. Apps needing more configuration have a page for it.
MAX_SESSION_CONTROLS_PER_APP = 2

#: Control ids are kebab-case like app names: they appear in a React key, in
#: per-control persistence, and potentially in a URL, so the charset is bounded.
_SESSION_CONTROL_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: A status route is a path *within* the app's own backend, so it is deliberately
#: not a URL: no scheme, no host, no query. The dashboard appends the session
#: identity itself, which stops an app from pointing the poll at another origin.
_SESSION_CONTROL_STATUS_PATH_RE = re.compile(r"^[a-z0-9][a-z0-9/_-]{0,63}$")


def _normalize_status_path(raw: Any) -> str:
    """Normalize a declared ``statusPath`` without laundering a cross-origin URL.

    A single leading slash is a harmless way to write a relative route, so it is
    stripped. A ``//`` prefix is not: that is a protocol-relative URL naming
    another host, and stripping its slashes would turn ``//evilhost/x`` into
    ``evilhost/x`` — which satisfies the route allowlist and reads like an
    ordinary relative path. Such a value is returned unchanged so that
    validation refuses it and the install fails with the real reason, rather
    than silently accepting a rewritten one.

    A host containing a dot happened to be refused anyway, because ``.`` is
    outside the allowlist. A dotless one was not, which is why the guard has to
    be explicit rather than incidental.
    """
    text = str(raw)
    if text.startswith("//"):
        return text
    return text.lstrip("/")


@dataclass
class SessionControlContribution:
    """A compact control an app contributes to the session (composer) bar.

    The slot exists because per-session app configuration has nowhere else to
    live: without it an app contributes a sidebar page and nothing else, so a
    setting scoped to "this chat" has to be set on a separate page against an
    opaque session key the app cannot even discover.

    Rendered by the dashboard as a lazily-imported ESM module, exactly like a
    page, so the existing import map (react, the app SDK) and the single-React
    guarantee apply unchanged. The component is handed the active session's
    identity as props — that is the whole point of the slot.

    ``statusPath`` is optional and lets the chip carry state *before* it is
    opened. Without it a control can only report anything once its module is
    lazily imported, which is on first click — so a per-session setting looks
    unset until you go looking for it. The dashboard GETs
    ``<the app's own route base>/<statusPath>?session_key=…`` and reads
    ``{state, tooltip}``, where state is ``ok`` | ``warn`` | ``none``.

    That base depends on how the app serves its backend, because the two are
    mounted at different prefixes: an app with in-gateway hook routes answers
    under ``/api/apps/<app>/``, while an app running its own backend PROCESS is
    reverse-proxied at ``/apps/<app>/api/``. The dashboard picks the prefix from
    the manifest rather than trusting a declared one, so a control does not have
    to know which it is.
    """

    id: str = ""  # stable per-app identifier, e.g. "env-picker"
    entryPoint: str = ""  # ESM bundle path relative to ui/  # noqa: N815
    label: str = ""  # accessible name; also the tooltip
    icon: str = ""  # lucide icon name
    statusPath: str = ""  # optional backend route reporting per-session chip state  # noqa: N815

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "entryPoint": self.entryPoint}
        if self.label:
            d["label"] = self.label
        if self.icon:
            d["icon"] = self.icon
        if self.statusPath:
            d["statusPath"] = self.statusPath
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionControlContribution:
        return cls(
            id=str(data.get("id", "")),
            entryPoint=str(data.get("entryPoint", "")),  # noqa: N815
            label=str(data.get("label", "")),
            icon=str(data.get("icon", "")),
            statusPath=_normalize_status_path(data.get("statusPath", "")),  # noqa: N815
        )


# A contributed command's id keys the Command Bar row and its usage record, so the
# grammar is the same narrow kebab slug the overlay registry uses -- no dots, no
# path separators, no leading dash.
# Both patterns below are applied with `.fullmatch()`, never `.match()`. Python's `$`
# also matches immediately BEFORE a trailing newline, so `.match()` accepts
# `"approve-all\n"` and `"github.com\n"` -- while JavaScript's `$` without the `m` flag
# does not, so `contributedCommands.ts` rejects exactly those. That asymmetry is the
# drift shape this contract has already been bitten by three times: the manifest
# installs clean and the launcher then shows nothing, with no error the app author sees.
_COMMAND_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

#: A contributed command's ``agent``: a bare config stem. Byte-for-byte the pattern
#: `contributedCommands.ts` clamps against (used with ``fullmatch``, see the note
#: above), so a value the launcher would drop is refused at install instead of
#: silently running the command on the dashboard default.
_COMMAND_AGENT_RE = re.compile(r"[A-Za-z0-9._-]{1,120}")

#: Longest accepted argument host allowlist. The list is scanned per keystroke, and
#: one longer than this is a manifest bug rather than a real allowlist.
_MAX_ARGUMENT_HOSTS = 20

#: A literal hostname, optionally with a leading dot meaning "this domain or any
#: subdomain of it". Fixed and host-owned: it is never built from manifest input.

#: Most commands one app may contribute, mirroring `MAX_COMMANDS_PER_APP` in
#: `contributedCommands.ts`. Not a layout limit -- the group is display-capped anyway
#: -- but a bound on how much work one app can add to ranking on every keystroke.
_MAX_COMMANDS_PER_APP = 20

#: Bounds on hidden match aliases, mirroring `MAX_KEYWORDS` / `MAX_KEYWORD` in
#: `contributedCommands.ts`. The launcher's ranking walks every keyword on every
#: keystroke, so an unbounded list is paid per character typed, not once per render.
_MAX_KEYWORDS = 30
_MAX_KEYWORD = 60
#: Longest accepted row label, mirroring `MAX_TITLE` in `contributedCommands.ts`.
_MAX_TITLE = 120

#: Longest accepted prompt template. The prompt is sent to an agent as if the user
#: typed it; a template past this length is a document, not a command.
_MAX_PROMPT_TEMPLATE = 4000

#: The placeholder a prompt template uses to interpolate the collected argument.
ARGUMENT_TOKEN = "{argument}"  # noqa: S105 - a template placeholder, not a secret

# A panel-tab id keys the frontend side-panel tab registry and is joined into the
# persisted tab kind ``app:<app_name>:<id>``, so it is a narrow storage-safe slug --
# no dots, no path separators, no leading digit. Applied with ``.fullmatch()`` for the
# reason spelled out for ``_COMMAND_SLUG_RE`` above: ``.match()`` would accept a
# trailing newline that the persisted kind then carries into localStorage.
_PANEL_TAB_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")

#: Most side-panel tabs one app may contribute, mirroring ``MAX_PANEL_TABS_PER_APP`` in
#: ``panelTabRegistry.ts``. The strip is a fixed-width surface shared with the built-in
#: tabs, so this bounds how much of it one app can claim -- and, like the command caps
#: above, it is enforced on BOTH sides: a cap only the manifest enforces would let the
#: read path render the overflow, and one only the reader enforces is a silent
#: truncation the app author is never told about.
_MAX_PANEL_TABS_PER_APP = 8

#: Most file-menu rows one app may contribute, mirroring `MAX_FILE_MENU_ITEMS_PER_APP`
#: in `fileMenuContributions.tsx`. Lower than the command cap because these rows are not
#: a searchable list: every one of them lands in three menus a reader opens by hand, and
#: a menu long enough to scroll is worse than a missing row. Enforced on both sides --
#: a cap only the manifest enforces truncates silently in the menu instead.
_MAX_FILE_MENU_ITEMS_PER_APP = 10

#: The file-menu surfaces a contributed row may attach to. Data rather than a branch, so
#: adding a surface is this line plus a render site, never an evaluator edit.
FILE_MENU_SURFACES = frozenset({"file-overflow", "tree-context", "folder-row"})

#: The node kinds a `when.kinds` filter may name.
_FILE_MENU_KINDS = frozenset({"file", "dir"})


def _mirrored_len(text: str) -> int:
    """Length in UTF-16 code units -- what JavaScript's ``.length`` counts.

    Every cap above is mirrored by a constant in ``contributedCommands.ts`` compared
    against ``.length``, and the two languages do not agree on what a character is:
    Python counts CODE POINTS, JavaScript counts UTF-16 units, so anything outside the
    BMP counts once here and twice there. A 100-emoji title is 100 to ``len()`` and 200
    to the launcher, which passed the manifest and was then dropped by the renderer --
    the app installed clean and the row never appeared. This file already says of the
    title cap that "a cap that only one side enforces is not a cap"; that holds for the
    UNIT as well as for the number, so the caps are measured the host's way.
    UNPAIRED surrogates are why this passes ``surrogatepass``: JSON can carry a lone
    ``\\ud800`` escape, ``json.loads`` accepts it, and a plain ``utf-16-le`` encode then
    raises ``UnicodeEncodeError`` -- so a manifest would CRASH validation instead of
    being told what is wrong with it. With the flag the count still matches the host
    exactly: a lone surrogate is one unit in both languages, an astral character two.
    """
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


@dataclass
class CommandArgument:
    """The ONE value a contributed command collects before it can act.

    Deliberately singular. Raycast-style multi-argument tokens are a real feature,
    but every argument is another thing the reader must get right before a command
    that writes somewhere fires, and one value covers the cases this contribution
    point exists for (a link, a query, an identifier). A second argument is an
    additive change to this class, not a rewrite of it.

    The argument is checkable BEFORE the command runs -- the collected text is
    spliced into an instruction handed to an agent with tools, so "anything the
    reader pasted" is not an acceptable domain.

    ``kind`` names one of a FIXED set of matchers the host implements. It is
    deliberately not a regex, and that is the whole design of this field. An earlier
    revision let the manifest ship its own ``pattern``; a regex is a small program,
    and running a third party's program against the field on every keystroke, on the
    thread that draws the launcher, is a hang the reader cannot escape -- ``^(a+)+$``
    and ``^(a|aa)+$`` are both under ten characters and both exponential, and neither
    Python nor JavaScript can interrupt a synchronous match. Fencing that off with
    syntactic checks was attempted and abandoned: the checks can only ever recognize
    shapes, so each one invites the next hostile pattern that it does not cover.

    So the manifest DESCRIBES what it wants and the host decides how to check it.
    ``url`` parses with the runtime's own URL parser (linear, no backtracking) and
    then applies ``hosts``; ``text`` accepts any non-empty value. Both run in time
    proportional to the input no matter what the manifest says. Adding a kind is a
    change to this file -- which is exactly the point: the vocabulary is ours.

    The cost is precision, and it is a real cost. A pattern could demand
    ``/pull/<n>`` specifically; ``kind="url"`` with ``hosts=["github.com"]`` accepts
    any URL on that host and leaves what the link DENOTES to the agent reading it.
    That is the right split -- the host is the wrong place to encode another
    product's URL taxonomy, and it cannot do so safely.
    """

    #: Matchers the host implements. Extending this is a deliberate host change.
    KINDS = ("url", "text")

    placeholder: str = ""
    hint: str = ""
    kind: str = "text"
    hosts: list[str] = field(default_factory=list)
    patternError: str = ""
    #: Whether the source manifest carried the retired ``pattern`` key. Kept so
    #: ``validate`` can refuse a stale-contract app loudly instead of silently
    #: dropping an unknown key and running on the loosest matcher. Not serialized --
    #: it describes the INPUT, not the contract.
    saw_pattern: bool = False
    #: Whether the source manifest carried a ``hosts`` that was not a list. Kept for the
    #: same reason as ``saw_pattern``: the coerced value is indistinguishable from a
    #: deliberate empty list, and empty means ANY host. Not serialized.
    bad_hosts: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.placeholder:
            d["placeholder"] = self.placeholder
        if self.hint:
            d["hint"] = self.hint
        if self.kind:
            d["kind"] = self.kind
        if self.hosts:
            d["hosts"] = list(self.hosts)
        if self.patternError:
            d["patternError"] = self.patternError
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommandArgument:
        hosts_raw = data.get("hosts", [])
        return cls(
            placeholder=str(data.get("placeholder", "")),
            hint=str(data.get("hint", "")),
            kind=str(data.get("kind", "text")),
            hosts=(
                [str(h).strip().lower() for h in hosts_raw if str(h).strip()]
                if isinstance(hosts_raw, list)
                else []
            ),
            patternError=str(data.get("patternError", "")),
            saw_pattern="pattern" in data,
            # A `hosts` that is present but not a list would otherwise coerce to the
            # empty list -- which does not mean "no opinion", it means "any host". The
            # author wrote a restriction and would get none, silently, with autoSend
            # still on. Recorded here and refused in validate() rather than dropped.
            bad_hosts="hosts" in data and not isinstance(hosts_raw, list),
        )


@dataclass
class CommandContribution:
    """One command an app contributes to the host's Command Bar.

    This is the seam that lets a command row live OUTSIDE this repository: the app
    declares what the row says and what it does, and the host renders and runs it.
    It is deliberately DECLARATIVE -- a title, an optional argument, and a prompt
    template -- and carries no code. An app that could ship a function into the
    launcher would be running third-party JavaScript inside the host's own
    surface, on every keystroke, with the reader's session; declaring data the
    host interprets is the same trade the overlay registry already makes by
    resolving ``id`` against components compiled into the bundle rather than
    loading one from the app.

    ``prompt`` is the command's action: activating it opens a NEW session seeded
    with this text. ``autoSend`` asks the host to send it immediately rather than
    leaving it in the composer -- see the module spec for what the host shows the
    reader before it does.

    ``icon`` names a glyph from the host's own set. An arbitrary URL or inline SVG
    is refused: the launcher is not a place to load remote images from, and a glyph
    that must be fetched cannot render in a surface that promises to issue no
    request.
    """

    id: str = ""
    title: str = ""
    subtitle: str = ""
    icon: str = ""
    keywords: list[str] = field(default_factory=list)
    prompt: str = ""
    autoSend: bool = False
    #: Agent the seeded session is created with; empty means the dashboard default.
    #: Must name one of this app's OWN ``agents`` (checked by ``AppManifest.validate``)
    #: -- the prompt is app-authored, so it may not borrow a host agent's grants.
    agent: str = ""
    argument: CommandArgument | None = None
    #: Whether the manifest's ``argument`` was present but not an object. Same shape as
    #: ``Contributes.bad_commands``, and the one place where erasing it also DIVERGES
    #: from the host: the frontend distinguishes "no argument" from "argument declared
    #: but broken" and drops the whole row for the latter, so coercing to ``None`` here
    #: installs a manifest whose command the launcher then refuses to render. Not
    #: serialized -- it describes the INPUT.
    bad_argument: bool = False

    def erases_a_restriction(self) -> bool:
        """Whether serializing this would emit something LOOSER than the input.

        The refusal flags deliberately describe the input rather than the contract, so
        they are not serialized -- but ``list_apps()`` reads a manifest off disk and
        re-serializes it with no ``validate()`` in between. For a manifest edited after
        install that is the whole gap: ``pattern`` and a scalar ``hosts`` both vanish,
        and what reaches the dashboard is a well-formed argument on the DEFAULT matcher
        -- ``text``, any host -- so the frontend's mirror of these refusals has nothing
        left to fire on and the value goes to the agent unchecked.

        A malformed ``kind`` or a non-hostname ``hosts`` entry is NOT listed here: those
        survive serialization verbatim, so the frontend still sees and refuses them.
        """
        if self.bad_argument:
            return True
        arg = self.argument
        return arg is not None and (arg.saw_pattern or arg.bad_hosts)

    def to_dict(self) -> dict[str, Any]:
        if self.erases_a_restriction():
            # Emitting nothing costs this app its row on a surface whose install path
            # already refused it loudly. Emitting a rejection MARKER instead would put
            # the safe outcome behind the reader's dashboard understanding a new field,
            # and a dashboard that did not would read the permissive matcher -- the
            # failure this exists to prevent. So it fails closed here.
            return {}
        d: dict[str, Any] = {"id": self.id, "title": self.title, "prompt": self.prompt}
        if self.subtitle:
            d["subtitle"] = self.subtitle
        if self.icon:
            d["icon"] = self.icon
        if self.keywords:
            d["keywords"] = list(self.keywords)
        if self.autoSend:
            d["autoSend"] = True
        if self.agent:
            d["agent"] = self.agent
        if self.argument is not None:
            arg_d = self.argument.to_dict()
            if arg_d:
                d["argument"] = arg_d
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommandContribution:
        arg_raw = data.get("argument")
        keywords_raw = data.get("keywords", [])
        agent_raw = data.get("agent")
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            subtitle=str(data.get("subtitle", "")),
            icon=str(data.get("icon", "")),
            keywords=[str(k) for k in keywords_raw] if isinstance(keywords_raw, list) else [],
            prompt=str(data.get("prompt", "")),
            # Identity against the JSON boolean, NOT ``bool(...)``: every non-empty
            # string is truthy, so ``"autoSend": "false"`` would coerce to True and
            # then serialize back as ``true`` -- a manifest that reads as disabled
            # silently enabling the one capability that sends text on the reader's
            # behalf. Only the literal ``true`` turns it on.
            autoSend=data.get("autoSend") is True,
            agent=agent_raw if isinstance(agent_raw, str) else "",
            argument=CommandArgument.from_dict(arg_raw) if isinstance(arg_raw, dict) else None,
            # A present-but-not-an-object ``argument`` would otherwise coerce to "no
            # argument declared", which is a DIFFERENT command rather than an invalid
            # one. An explicit ``null`` is treated as absent, matching the host.
            bad_argument=(
                "argument" in data and arg_raw is not None and not isinstance(arg_raw, dict)
            ),
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        where = f"contributes.commands[{self.id or '?'}]"
        if not self.id:
            errors.append("contributes.commands: entry missing id")
        elif not _COMMAND_SLUG_RE.fullmatch(self.id):
            errors.append(
                f"{where}: id must be lowercase alphanumeric with dashes, got {self.id!r}"
            )
        if len(self.keywords) > _MAX_KEYWORDS:
            # The launcher's ranking walks every keyword of every row on every keystroke,
            # so this is the one declared field whose cost is paid per character typed.
            # Mirrors `MAX_KEYWORDS` in `contributedCommands.ts`, which drops the overflow
            # -- refused here so the author is told rather than silently trimmed.
            errors.append(
                f"{where}: {len(self.keywords)} keywords exceeds the limit of " f"{_MAX_KEYWORDS}"
            )
        for kw in self.keywords:
            if _mirrored_len(kw) > _MAX_KEYWORD:
                errors.append(
                    f"{where}: keyword exceeds {_MAX_KEYWORD} characters " f"({_mirrored_len(kw)})"
                )
                break
        if self.agent and not _COMMAND_AGENT_RE.fullmatch(self.agent):
            # A bare config stem: no separator (which would escape the agents dir),
            # and exactly the set `contributedCommands.ts` accepts. Whether it names
            # one of THIS app's agents is checked by `AppManifest.validate`, which is
            # where the app's own `agents` are known.
            errors.append(
                f"{where}: agent must match [A-Za-z0-9._-] and be 1-120 characters, "
                f"got {self.agent!r}"
            )
        if not self.title:
            errors.append(f"{where}: missing title")
        elif _mirrored_len(self.title) > _MAX_TITLE:
            # Mirrors `MAX_TITLE` in `contributedCommands.ts`. Missing here originally,
            # which meant an over-long title passed the manifest and was then dropped by
            # the frontend -- the command vanished from the launcher with the app author
            # having seen no error on install, the worst of both validators.
            errors.append(
                f"{where}: title exceeds {_MAX_TITLE} characters " f"({_mirrored_len(self.title)})"
            )
        if self.subtitle and _mirrored_len(self.subtitle) > _MAX_TITLE:
            # Mirrors the frontend's cap. The subtitle is SEARCHED -- `rankRootRows` runs
            # `fuzzyMatch` over it on every keystroke -- so it belongs with the title and
            # keyword bounds rather than with the untouched display fields.
            errors.append(
                f"{where}: subtitle exceeds {_MAX_TITLE} characters "
                f"({_mirrored_len(self.subtitle)})"
            )
        if not self.prompt:
            # A command with no prompt has no action. There is no other verb yet, so
            # this is a broken row rather than a differently-shaped one.
            errors.append(f"{where}: missing prompt")
        elif _mirrored_len(self.prompt) > _MAX_PROMPT_TEMPLATE:
            errors.append(
                f"{where}: prompt exceeds {_MAX_PROMPT_TEMPLATE} characters "
                f"({_mirrored_len(self.prompt)})"
            )
        interpolates = ARGUMENT_TOKEN in self.prompt
        if self.bad_argument:
            # Reported INSTEAD of the two "declares no argument" errors below, which are
            # both true of the parsed value and both misleading about the manifest: they
            # tell an author who visibly wrote an ``argument`` that they wrote none.
            errors.append(
                f"{where}: argument must be an object -- a non-object value reads as a "
                "command with no argument, which the host treats as a different command "
                "rather than a broken one and refuses to render at all"
            )
        elif self.argument is None:
            if interpolates:
                errors.append(
                    f"{where}: prompt interpolates {ARGUMENT_TOKEN} but the command "
                    "declares no argument"
                )
            if self.autoSend:
                # The host's consent mechanism for autoSend is the resolved-prompt
                # preview, and that preview lives in the ARGUMENT state. A command
                # with no argument never enters it, so autoSend there would send
                # app-authored text to a tool-enabled agent with nothing shown to the
                # reader at all. Refused rather than silently downgraded, so the app
                # author learns the rule instead of wondering why it did not fire.
                errors.append(
                    f"{where}: autoSend requires an argument -- the host shows the "
                    "resolved prompt in the argument field before sending, and a "
                    "command with no argument never reaches that step"
                )
        else:
            if not interpolates:
                # The reader is asked for a value the command then ignores -- always a
                # mistake, and a confusing one, because the command still runs.
                errors.append(
                    f"{where}: declares an argument but the prompt never uses " f"{ARGUMENT_TOKEN}"
                )
            errors.extend(self._validate_matcher(where))
        return errors

    def _validate_matcher(self, where: str) -> list[str]:
        errors: list[str] = []
        arg = self.argument
        if arg is None:
            return errors
        if arg.saw_pattern:
            # An app written against the revision of this contract that accepted its
            # own regex. Refused rather than migrated: `pattern` is an unknown key now,
            # so ignoring it would leave the argument on the default `text` matcher --
            # accepting ANY non-empty string -- while the app still declares autoSend
            # and still believes its pattern is guarding the value. Failing loudly is
            # the only outcome that does not quietly widen what reaches the agent.
            errors.append(
                f"{where}: argument.pattern is no longer accepted -- declare "
                f"argument.kind ({', '.join(CommandArgument.KINDS)}) instead, because "
                "the host implements the matcher and a manifest cannot supply one"
            )
        if arg.bad_hosts:
            errors.append(
                f"{where}: argument.hosts must be an array of hostnames -- a non-array "
                "value would erase the restriction rather than apply it, and an empty "
                "allowlist means ANY host"
            )
        if arg.kind not in CommandArgument.KINDS:
            errors.append(
                f"{where}: argument.kind must be one of "
                f"{', '.join(CommandArgument.KINDS)} (got {arg.kind!r})"
            )
        if arg.hosts and arg.kind != "url":
            errors.append(f"{where}: argument.hosts applies only to kind 'url'")
        if len(arg.hosts) > _MAX_ARGUMENT_HOSTS:
            errors.append(
                f"{where}: argument.hosts exceeds {_MAX_ARGUMENT_HOSTS} entries "
                f"({len(arg.hosts)})"
            )
        for name in ("placeholder", "hint", "patternError"):
            # The last app-supplied strings with no bound. Not searched, so they cost
            # LAYOUT rather than per-keystroke work: an outsized hint or patternError
            # pushes the resolved-prompt preview and the footer around, and that preview
            # is the consent surface for autoSend. Mirrors the frontend's cap, which
            # refuses the command outright.
            value = getattr(arg, name, "")
            if _mirrored_len(value) > _MAX_TITLE:
                errors.append(
                    f"{where}: argument.{name} exceeds {_MAX_TITLE} characters "
                    f"({_mirrored_len(value)})"
                )
        for host in arg.hosts:
            # A host is compared literally against the parsed URL's hostname, so
            # anything that is not a hostname cannot match and is a manifest bug worth
            # naming rather than silently never matching. A leading dot is allowed and
            # means "this domain or any subdomain".
            if not _HOST_RE.fullmatch(host):
                errors.append(f"{where}: argument.hosts entry is not a hostname ({host!r})")
        return errors


@dataclass
class PanelTabConfig:
    """One chat side-panel tab an app contributes.

    Declarative for the same reason a command is: core reads this and mounts
    ``entry`` through the in-process ESM app host that ``ui.pages`` already use --
    it never imports app code, and no live component crosses the app boundary. The
    frontend keys the tab on ``app:<app_name>:<id>``, which is what lets a tab
    survive a reload and disappear cleanly when the app is disabled.
    """

    id: str = ""  # stable tab id, unique within the app
    title: str = ""  # strip label
    menuLabel: str = ""  # '+' menu row label  # noqa: N815
    menuDescription: str = ""  # one-line description shown in the launcher  # noqa: N815
    icon: str = ""  # lucide icon name, resolved by the reader against lucide-react
    # ESM entry mounted as the tab body, resolved against the app's ``ui`` directory
    # -- the same base ``ui.entry`` uses, because the reader mounts both through the
    # one static route (``/apps/<name>/ui/<entry>``). So ``panel.mjs`` is the file at
    # ``<app root>/ui/panel.mjs``, and a leading ``ui/`` would resolve to ``ui/ui/``.
    entry: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.id:
            d["id"] = self.id
        if self.title:
            d["title"] = self.title
        if self.menuLabel:
            d["menuLabel"] = self.menuLabel
        if self.menuDescription:
            d["menuDescription"] = self.menuDescription
        if self.icon:
            d["icon"] = self.icon
        if self.entry:
            d["entry"] = self.entry
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PanelTabConfig:
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            menuLabel=str(data.get("menuLabel", "")),  # noqa: N815
            menuDescription=str(data.get("menuDescription", "")),  # noqa: N815
            icon=str(data.get("icon", "")),
            entry=str(data.get("entry", "")),
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        where = f"contributes.panelTabs[{self.id or '?'}]"
        if not self.id:
            errors.append("contributes.panelTabs: entry missing id")
        elif not _PANEL_TAB_ID_RE.fullmatch(self.id):
            errors.append(f"{where}: id must be a storage-safe slug ({self.id!r})")
        for name, value in (
            ("title", self.title),
            ("menuLabel", self.menuLabel),
            ("entry", self.entry),
        ):
            if not value:
                errors.append(f"{where}: missing {name}")
        # `menuDescription` is capped alongside the two required labels because the
        # launcher card renders it: an uncapped one would be the single field an app
        # could use to blow out that surface's layout.
        for name, value in (
            ("title", self.title),
            ("menuLabel", self.menuLabel),
            ("menuDescription", self.menuDescription),
        ):
            if _mirrored_len(value) > _MAX_TITLE:
                got = _mirrored_len(value)
                errors.append(f"{where}: {name} exceeds {_MAX_TITLE} characters ({got})")
        # `entry` traversal is checked in `AppManifest.validate`, which is the only
        # scope that knows the app root -- see `_app_path_refusal` there.
        return errors


#: One link-preview provider per app. The host runs one hover detector for every
#: provider, and a link matches the FIRST provider whose hosts list it, so a second
#: provider in the same app would only ever shadow or be shadowed by the first.
MAX_LINK_PREVIEWS_PER_APP = 1
#: Plain-text patterns per provider, and the longest pattern source. Every pattern
#: of every enabled app scans every rendered chat message, so both are small. The
#: dashboard refuses a pattern whose backtracking it cannot bound before it ever
#: meets message text (`website/src/linkPreview/textPatterns.ts`).
MAX_LINK_PREVIEW_TEXT_PATTERNS = 16
MAX_LINK_PREVIEW_TEXT_PATTERN_LEN = 200
#: JavaScript regex flags an entry may carry; `g` is implied. No repeats.
_TEXT_PATTERN_FLAGS_RE = re.compile(r"^(?!.*(.).*\1)[giu]*$")
_TEXT_PATTERN_KEYS = frozenset({"pattern", "flags", "id", "defaultOff"})


@dataclass
class LinkPreviewConfig:
    """A link-preview provider: the app shows its own card when a link is hovered.

    The host owns detection -- which links, the hover delay, leave and dismissal --
    and never runs app code until a link on one of ``hosts`` is hovered. Then it
    creates a sandboxed, opaque-origin frame (``apps/app_frame.py``) that
    imports ``entry`` and calls the module's ``activate(ctx)`` once; the returned
    provider receives ``show`` with the hovered URL or text and the anchor's rect,
    ``leave`` and ``hide``, over ``postMessage``. The card never runs in the
    dashboard's document.

    Declarative for the reason ``panelTabs`` is: core reads ``hosts`` without
    importing app code, so a disabled or broken app costs nothing on hover.
    """

    id: str = ""  # stable id, unique within the app
    # ESM module, relative to the app's ``ui`` directory (same base as ``ui.entry``).
    entry: str = ""
    # Exact hostnames, or a leading dot for "this domain and every subdomain"
    # (``.example.dev``). https links only; the host refuses every other scheme.
    hosts: list[str] = field(default_factory=list)
    #: ``hosts`` present but not a list. Not serialized.
    bad_hosts: bool = False
    # Optional: plain text in chat messages that also opens a card, as
    # ``{"pattern": <JS regex source>, "flags"?: "giu" subset, "id"?: <slug>,
    # "defaultOff"?: bool}``. The host wraps each match in a hoverable span (never
    # a link) and, on hover, hands the provider the matched text. ``id`` is what the
    # app's module names when it switches patterns off (``ctx.setTextPatternsOff``).
    textPatterns: list[dict[str, Any]] = field(default_factory=list)  # noqa: N815
    #: ``textPatterns`` present but not a list, or an entry that was not an object
    #: of two strings. Not serialized.
    bad_text_patterns: bool = False
    # Optional: hand the module the hovered URL whole. By default the host strips
    # the query and fragment, which can carry signed tokens or other secrets.
    fullUrl: bool = False  # noqa: N815
    #: ``fullUrl`` present but not a boolean. Not serialized.
    bad_full_url: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.id:
            d["id"] = self.id
        if self.entry:
            d["entry"] = self.entry
        if self.hosts:
            d["hosts"] = list(self.hosts)
        if self.textPatterns:
            # Serialized, so it is part of the signing payload: a pattern decides
            # which text in a transcript the app's module is shown.
            d["textPatterns"] = [dict(p) for p in self.textPatterns]
        if self.fullUrl:
            d["fullUrl"] = True
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LinkPreviewConfig:
        raw_hosts = data.get("hosts", [])
        raw_patterns = data.get("textPatterns", [])
        patterns: list[dict[str, Any]] = []
        bad_patterns = "textPatterns" in data and not isinstance(raw_patterns, list)
        for p in raw_patterns if isinstance(raw_patterns, list) else []:
            if (
                isinstance(p, dict)
                and "pattern" in p
                and set(p) <= _TEXT_PATTERN_KEYS
                and all(isinstance(p[k], str) for k in ("pattern", "flags", "id") if k in p)
                and isinstance(p.get("defaultOff", False), bool)
            ):
                patterns.append({k: p[k] for k in sorted(p)})
            else:
                bad_patterns = True
        return cls(
            id=str(data.get("id", "")),
            entry=str(data.get("entry", "")),
            # Normalized (lowercase, no trailing dot, IDNA), so what is matched, signed
            # and granted is one form. A value that does not normalize is kept
            # lowercased for ``validate`` to refuse by name.
            hosts=(
                [normalize_host(h) or str(h).lower() for h in raw_hosts]
                if isinstance(raw_hosts, list)
                else []
            ),
            bad_hosts="hosts" in data and not isinstance(raw_hosts, list),
            textPatterns=patterns,
            bad_text_patterns=bad_patterns,
            fullUrl=data.get("fullUrl") is True,
            bad_full_url="fullUrl" in data and not isinstance(data.get("fullUrl"), bool),
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        where = f"contributes.linkPreviews[{self.id or '?'}]"
        if not self.id:
            errors.append("contributes.linkPreviews: entry missing id")
        elif not _PANEL_TAB_ID_RE.fullmatch(self.id):
            errors.append(f"{where}: id must be a storage-safe slug ({self.id!r})")
        if not self.entry:
            errors.append(f"{where}: missing entry")
        # A provider fires on its hosts' links, its text patterns, or both; with
        # neither it would install clean and never fire.
        errors.extend(
            host_list_errors(
                where,
                self.hosts,
                self.bad_hosts,
                None,
                required=not self.textPatterns and not self.bad_text_patterns,
            )
        )
        if self.bad_full_url:
            errors.append(f"{where}: fullUrl must be true or false")
        if self.bad_text_patterns:
            errors.append(
                f"{where}: textPatterns must be an array of "
                "{pattern, flags?, id?, defaultOff?} objects"
            )
        if len(self.textPatterns) > MAX_LINK_PREVIEW_TEXT_PATTERNS:
            errors.append(
                f"{where}: {len(self.textPatterns)} textPatterns exceeds the limit of "
                f"{MAX_LINK_PREVIEW_TEXT_PATTERNS}"
            )
        for i, tp in enumerate(self.textPatterns):
            source = tp["pattern"]
            if not source:
                errors.append(f"{where}: textPatterns[{i}] pattern is empty")
            elif len(source) > MAX_LINK_PREVIEW_TEXT_PATTERN_LEN:
                errors.append(
                    f"{where}: textPatterns[{i}] pattern exceeds "
                    f"{MAX_LINK_PREVIEW_TEXT_PATTERN_LEN} characters"
                )
            if not _TEXT_PATTERN_FLAGS_RE.fullmatch(tp.get("flags", "")):
                errors.append(f"{where}: textPatterns[{i}] flags must be a subset of 'giu'")
            if "id" in tp and not _PANEL_TAB_ID_RE.fullmatch(tp["id"]):
                errors.append(f"{where}: textPatterns[{i}] id must be a storage-safe slug")
        # `entry` traversal is checked in `AppManifest.validate` (needs the app root).
        return errors


#: Message actions per app. Every action of every enabled app adds a row to each
#: message's More menu, so the count is small.
MAX_MESSAGE_ACTIONS_PER_APP = 2
#: The longest message text an action can be handed, in UTF-16 units (what the
#: dashboard measures). Also the default.
MAX_MESSAGE_ACTION_CHARS = 32000
#: The longest menu label, in UTF-16 units.
_MAX_MESSAGE_ACTION_TITLE = 40
#: Which messages an action may be offered on. Each role is its own grant: a user
#: message can hold what the user pasted, an assistant reply what the agent read.
MESSAGE_ACTION_ROLES = ("assistant", "user")
#: How the message reaches the frame: the rendered plain text, or the markdown
#: source. ``markdown`` is a wider grant (it carries link targets and anything the
#: renderer hides).
MESSAGE_ACTION_FORMATS = ("plain", "markdown")
#: Popover bounds in CSS px, and the defaults.
_MESSAGE_ACTION_POPOVER_WIDTH = (200, 480, 360)
_MESSAGE_ACTION_POPOVER_HEIGHT = (120, 600, 480)
_MESSAGE_ACTION_KEYS = frozenset({"id", "title", "entry", "roles", "format", "maxChars", "popover"})
_POPOVER_KEYS = frozenset({"width", "maxHeight"})


def _strict_int(value: Any) -> int | None:
    """``value`` when it is a JSON integer (never a bool or a float), else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass
class MessageActionConfig:
    """A button on one chat message: the app gets that one message's text.

    The host draws the item in the message's More menu, labelled with the app's
    name. On a click it opens a popover anchored to the message and creates a
    sandboxed, opaque-origin frame in it (``apps/app_frame.py``) that imports
    ``entry`` and calls the module's ``activate(ctx)`` once; the returned handler's
    ``invoke`` receives that message's text, as rendered plain text unless
    ``format`` is ``markdown``. No other message, no session identity and no DOM
    ever reach the frame. Copy and Open are buttons the host draws under the frame.

    ``roles`` and ``format`` are grants (``apps/message_action_grants.py``): an
    update that adds ``user`` or switches to ``markdown`` waits for the owner.
    """

    id: str = ""  # stable id, unique within the app
    title: str = ""  # the menu label
    # ESM module, relative to the app's ``ui`` directory (same base as ``ui.entry``).
    entry: str = ""
    roles: list[str] = field(default_factory=lambda: ["assistant"])
    format: str = "plain"
    maxChars: int = MAX_MESSAGE_ACTION_CHARS  # noqa: N815
    popoverWidth: int = _MESSAGE_ACTION_POPOVER_WIDTH[2]  # noqa: N815
    popoverMaxHeight: int = _MESSAGE_ACTION_POPOVER_HEIGHT[2]  # noqa: N815
    #: Field names present with the wrong JSON type, and unknown keys. A wrong
    #: type is refused, never coerced. Not serialized.
    bad_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        # Every field, defaults included: the serialized entry is signed, and what
        # it grants (roles, format) must read the same whether or not it was spelled.
        d: dict[str, Any] = {}
        if self.id:
            d["id"] = self.id
        if self.title:
            d["title"] = self.title
        if self.entry:
            d["entry"] = self.entry
        d["roles"] = list(self.roles)
        d["format"] = self.format
        d["maxChars"] = self.maxChars
        d["popover"] = {"width": self.popoverWidth, "maxHeight": self.popoverMaxHeight}
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MessageActionConfig:
        bad: list[str] = sorted(f"unknown key {k!r}" for k in set(data) - _MESSAGE_ACTION_KEYS)
        out = cls()
        for key in ("id", "title", "entry", "format"):
            if key not in data:
                continue
            if isinstance(data[key], str):
                setattr(out, key, data[key])
            else:
                bad.append(key)
        if "roles" in data:
            roles = data["roles"]
            if isinstance(roles, list) and all(isinstance(r, str) for r in roles):
                out.roles = list(roles)
            else:
                bad.append("roles")
        if "maxChars" in data:
            n = _strict_int(data["maxChars"])
            if n is None:
                bad.append("maxChars")
            else:
                out.maxChars = n
        if "popover" in data:
            pop = data["popover"]
            if not isinstance(pop, dict) or set(pop) - _POPOVER_KEYS:
                bad.append("popover")
            else:
                for key, attr in (("width", "popoverWidth"), ("maxHeight", "popoverMaxHeight")):
                    if key not in pop:
                        continue
                    n = _strict_int(pop[key])
                    if n is None:
                        bad.append(f"popover.{key}")
                    else:
                        setattr(out, attr, n)
        out.bad_fields = bad
        return out

    def validate(self) -> list[str]:
        errors: list[str] = []
        where = f"contributes.messageActions[{self.id or '?'}]"
        for bad in self.bad_fields:
            errors.append(
                f"{where}: {bad}"
                if bad.startswith("unknown")
                else f"{where}: {bad} has the wrong type"
            )
        if not self.id:
            errors.append("contributes.messageActions: entry missing id")
        elif not _PANEL_TAB_ID_RE.fullmatch(self.id):
            errors.append(f"{where}: id must be a storage-safe slug ({self.id!r})")
        if not self.title:
            errors.append(f"{where}: missing title")
        elif _mirrored_len(self.title) > _MAX_MESSAGE_ACTION_TITLE:
            got = _mirrored_len(self.title)
            errors.append(f"{where}: title exceeds {_MAX_MESSAGE_ACTION_TITLE} characters ({got})")
        if not self.entry:
            errors.append(f"{where}: missing entry")
        if not self.roles:
            errors.append(f"{where}: roles must list at least one of {list(MESSAGE_ACTION_ROLES)}")
        for role in self.roles:
            if role not in MESSAGE_ACTION_ROLES:
                errors.append(f"{where}: unknown role {role!r}")
        if len(set(self.roles)) != len(self.roles):
            errors.append(f"{where}: roles repeats an entry")
        if self.format not in MESSAGE_ACTION_FORMATS:
            errors.append(f"{where}: format must be one of {list(MESSAGE_ACTION_FORMATS)}")
        if not 1 <= self.maxChars <= MAX_MESSAGE_ACTION_CHARS:
            errors.append(f"{where}: maxChars must be 1 to {MAX_MESSAGE_ACTION_CHARS}")
        for name, value, (lo, hi, _default) in (
            ("popover.width", self.popoverWidth, _MESSAGE_ACTION_POPOVER_WIDTH),
            ("popover.maxHeight", self.popoverMaxHeight, _MESSAGE_ACTION_POPOVER_HEIGHT),
        ):
            if not lo <= value <= hi:
                errors.append(f"{where}: {name} must be {lo} to {hi}")
        # `entry` traversal is checked in `AppManifest.validate` (needs the app root).
        return errors


#: One link-open entry per app, for the reason there is one link-preview provider:
#: a click opens the FIRST app that claims the link's host.
MAX_LINK_OPEN_PER_APP = 1
#: Host patterns per entry; the click handler tests every claimed link against them.
_MAX_LINK_OPEN_HOSTS = 64


@dataclass
class LinkOpenConfig:
    """A link-open entry: a plain click on a claimed link can open it in the app.

    The host owns the click. A plain left click on an ``https:`` link in a chat
    message whose host one of ``hosts`` claims is held, and the host asks whether to
    open it in the app or in the browser; "Always" remembers the answer for this
    entry and that one host. Opening in the app creates a sandboxed, opaque-origin
    frame (``apps/app_frame.py``, registered by ``apps/link_open_frame.py``) in a
    host-drawn dialog, which imports ``entry`` and calls the module's ``activate(ctx)``; the returned provider's ``open`` receives
    that one URL. Every other click, and every link nobody claims, behaves as it
    did. An entry with ``page`` instead of ``entry`` opens no frame: the host routes
    to the app's own dashboard page with the URL in the ``page.param`` query
    parameter.

    Declarative for the reason ``linkPreviews`` is: core reads ``hosts`` without
    importing app code, so a disabled or broken app costs nothing on a click.
    """

    id: str = ""  # stable id, unique within the app
    # ESM module, relative to the app's ``ui`` directory (same base as ``ui.entry``).
    entry: str = ""
    # ``page.param``: the query parameter of the app's page that carries the URL.
    # Exactly one of ``entry`` and ``page``.
    page_param: str = ""
    #: ``page`` present but not ``{"param": <string>}``. Not serialized.
    bad_page: bool = False
    # Exact hostnames, or a leading dot for "this domain and every subdomain".
    # https links only. Same rules as ``linkPreviews.hosts`` (``app_hosts``).
    hosts: list[str] = field(default_factory=list)
    #: ``hosts`` present but not a list. Not serialized.
    bad_hosts: bool = False
    # Optional: hand the module the clicked URL whole. By default the host strips
    # the query and fragment, which can carry signed tokens or other secrets.
    fullUrl: bool = False  # noqa: N815
    #: ``fullUrl`` present but not a boolean. Not serialized.
    bad_full_url: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.id:
            d["id"] = self.id
        if self.entry:
            d["entry"] = self.entry
        if self.page_param:
            d["page"] = {"param": self.page_param}
        if self.hosts:
            d["hosts"] = list(self.hosts)
        if self.fullUrl:
            d["fullUrl"] = True
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LinkOpenConfig:
        raw_hosts = data.get("hosts", [])
        page = data.get("page")
        param = page.get("param") if isinstance(page, dict) and set(page) == {"param"} else None
        page_ok = isinstance(param, str)
        return cls(
            id=str(data.get("id", "")),
            entry=str(data.get("entry", "")),
            page_param=param if isinstance(param, str) else "",
            bad_page="page" in data and not page_ok,
            # Normalized, as ``LinkPreviewConfig`` does, so what is matched, signed and
            # granted is one form.
            hosts=(
                [normalize_host(h) or str(h).lower() for h in raw_hosts]
                if isinstance(raw_hosts, list)
                else []
            ),
            bad_hosts="hosts" in data and not isinstance(raw_hosts, list),
            fullUrl=data.get("fullUrl") is True,
            bad_full_url="fullUrl" in data and not isinstance(data.get("fullUrl"), bool),
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        where = f"contributes.linkOpen[{self.id or '?'}]"
        if not self.id:
            errors.append("contributes.linkOpen: entry missing id")
        elif not _PANEL_TAB_ID_RE.fullmatch(self.id):
            errors.append(f"{where}: id must be a storage-safe slug ({self.id!r})")
        if self.bad_page:
            errors.append(f'{where}: page must be {{"param": <name>}}')
        elif self.page_param and not _PANEL_TAB_ID_RE.fullmatch(self.page_param):
            errors.append(f"{where}: page.param must be a storage-safe slug ({self.page_param!r})")
        if self.entry and self.page_param:
            errors.append(f"{where}: declare entry or page, not both")
        elif not self.entry and not self.page_param and not self.bad_page:
            errors.append(f"{where}: missing entry")
        # The rule every host-claiming point shares (``app_hosts``).
        errors.extend(host_list_errors(where, self.hosts, self.bad_hosts, _MAX_LINK_OPEN_HOSTS))
        if self.bad_full_url:
            errors.append(f"{where}: fullUrl must be true or false")
        # `entry` traversal is checked in `AppManifest.validate` (needs the app root).
        return errors


#: Composer actions per app. Each is a row in the composer's "+" menu, a menu every
#: enabled app shares, so the cap keeps one app from crowding the others out.
MAX_COMPOSER_ACTIONS_PER_APP = 2
#: A row's label: short, because it shares the "+" menu with the host's own rows.
MAX_COMPOSER_ACTION_TITLE = 40
_COMPOSER_ACTION_ICON_RE = re.compile(r"^[A-Z][A-Za-z0-9]{0,39}$")
_COMPOSER_ACTION_POPOVER = {"width": (200, 480), "maxHeight": (120, 600)}
_COMPOSER_ACTION_KEYS = frozenset({"id", "title", "icon", "entry", "popover"})
#: The longest string an action field may hold, in characters. Checked before the
#: value is kept: path normalization would accept a padded ``entry`` such as
#: ``"./" * 500000 + "a.mjs"`` and then serve all of it.
MAX_COMPOSER_ACTION_STRING = 512


@dataclass
class ComposerActionConfig:
    """A button in the composer's "+" menu: the app returns text, the person sends it.

    On a click the host opens a sandboxed, opaque-origin frame (the shared frame model,
    ``apps/app_frame.py``) that imports ``entry`` and calls the module's
    ``invoke`` once. The app is handed nothing from the composer: not the draft, not
    the selection, not the session. It offers text; the host inserts it only into
    an empty composer, and only text that would resolve nothing (no command,
    mention, skill or path), and never sends it.
    """

    id: str = ""
    title: str = ""
    icon: str = ""
    # ESM module, relative to the app's ``ui`` directory (same base as ``ui.entry``).
    entry: str = ""
    #: The frame popover's width and greatest height, in CSS pixels.
    popover: dict[str, int] = field(default_factory=dict)
    #: Field names present with the wrong JSON type, or unknown. Not serialized.
    bad_fields: list[str] = field(default_factory=list)
    #: String fields longer than ``MAX_COMPOSER_ACTION_STRING``; never kept. Not serialized.
    long_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.id:
            d["id"] = self.id
        if self.title:
            d["title"] = self.title
        if self.icon:
            d["icon"] = self.icon
        if self.entry:
            d["entry"] = self.entry
        if self.popover:
            d["popover"] = dict(self.popover)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ComposerActionConfig:
        bad = sorted(k for k in data if k not in _COMPOSER_ACTION_KEYS)
        strings: dict[str, str] = {}
        long: list[str] = []
        for key in ("id", "title", "icon", "entry"):
            value = data.get(key, "")
            if isinstance(value, str) and len(value) > MAX_COMPOSER_ACTION_STRING:
                long.append(key)
                strings[key] = ""
            elif isinstance(value, str):
                strings[key] = value
            else:
                # Refused, never coerced: ``str(5)`` would install as a working id.
                bad.append(key)
                strings[key] = ""
        popover_raw = data.get("popover", {})
        popover: dict[str, int] = {}
        if not isinstance(popover_raw, dict) or set(popover_raw) - set(_COMPOSER_ACTION_POPOVER):
            bad.append("popover")
        else:
            for key, value in popover_raw.items():
                if isinstance(value, bool) or not isinstance(value, int):
                    bad.append("popover")
                    break
                popover[key] = value
        return cls(
            id=strings["id"],
            title=strings["title"],
            icon=strings["icon"],
            entry=strings["entry"],
            popover=popover,
            bad_fields=bad,
            long_fields=long,
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        where = f"contributes.composerActions[{self.id or '?'}]"
        for name in self.bad_fields:
            errors.append(f"{where}: {name} is not a known field of the right type")
        for name in self.long_fields:
            errors.append(f"{where}: {name} exceeds {MAX_COMPOSER_ACTION_STRING} characters")
        if not self.id:
            errors.append("contributes.composerActions: entry missing id")
        elif not _PANEL_TAB_ID_RE.fullmatch(self.id):
            errors.append(f"{where}: id must be a storage-safe slug ({self.id!r})")
        if not self.title:
            errors.append(f"{where}: missing title")
        elif _mirrored_len(self.title) > MAX_COMPOSER_ACTION_TITLE:
            got = _mirrored_len(self.title)
            errors.append(f"{where}: title exceeds {MAX_COMPOSER_ACTION_TITLE} characters ({got})")
        if self.icon and not _COMPOSER_ACTION_ICON_RE.fullmatch(self.icon):
            errors.append(f"{where}: icon must be a glyph name ({self.icon!r})")
        if not self.entry:
            errors.append(f"{where}: missing entry")
        for key, (lo, hi) in _COMPOSER_ACTION_POPOVER.items():
            if key in self.popover and not lo <= self.popover[key] <= hi:
                errors.append(f"{where}: popover.{key} must be between {lo} and {hi}")
        # `entry` traversal is checked in `AppManifest.validate` (needs the app root).
        return errors


#: Selection actions per app. Each one is a row in the selection toolbar of every
#: chat reply, so an app cannot crowd it.
MAX_SELECTION_ACTIONS_PER_APP = 2
#: The most selected text any item is handed, in UTF-16 units.
MAX_SELECTION_TEXT = 8000
_MAX_SELECTION_TITLE = 40
#: Where a selection can come from. A source is a typed adapter in the dashboard
#: (`website/src/selectionActions/selectionSources.ts`), never generic DOM selection,
#: and a new one widens the grant.
SELECTION_SOURCES = ("chat",)
#: What a frame may offer for the host's own buttons (Copy, Open).
SELECTION_EFFECTS = ("copy", "open")
#: A name in the host glyph set (``website/src/components/AppIcon.tsx``, e.g. ``Star``);
#: an unknown name draws the host's own glyph.
_SELECTION_ICON_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,63}$")
_SELECTION_POPOVER_WIDTH = (200, 480, 360)
_SELECTION_POPOVER_HEIGHT = (120, 600, 480)


def _int_field(data: dict[str, Any], key: str, default: int, bad: list[str]) -> int:
    """An integer field, or ``default`` when absent. A bool or a float is refused."""
    if key not in data:
        return default
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        bad.append(key)
        return default
    return value


def _name_list(
    data: dict[str, Any], key: str, default: tuple[str, ...], bad: list[str]
) -> list[str]:
    """A list of strings, or ``default`` when absent. Any other shape is refused."""
    if key not in data:
        return list(default)
    value = data[key]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        bad.append(key)
        return []
    return list(value)


@dataclass
class SelectionActionConfig:
    """An item an app adds to the toolbar over text the user selected in a chat reply.

    The host owns the trigger: the user selects text in one message and picks the
    item. Only then does the host create a sandboxed, opaque-origin frame
    (``apps/link_preview_frame.py``, the frame every frame-backed point shares)
    that imports ``entry`` and calls ``activate(ctx)``; the returned handler gets
    ``invoke`` with the selected text and nothing else. The frame cannot write the
    clipboard or open a window: it offers a value for the host's Copy or Open
    button (``effects``).
    """

    id: str = ""
    title: str = ""
    #: A host glyph-set name (``AppIcon``); an unknown one draws the host glyph.
    icon: str = ""
    #: ESM module, relative to the app's ``ui`` directory (same base as ``ui.entry``).
    entry: str = ""
    sources: list[str] = field(default_factory=lambda: list(SELECTION_SOURCES))
    #: The item shows only for a selection of at least ``minLength`` units, and is
    #: handed at most ``maxLength`` (the rest is cut and ``truncated`` set).
    minLength: int = 1  # noqa: N815
    maxLength: int = MAX_SELECTION_TEXT  # noqa: N815
    effects: list[str] = field(default_factory=list)
    popoverWidth: int = _SELECTION_POPOVER_WIDTH[2]  # noqa: N815
    popoverMaxHeight: int = _SELECTION_POPOVER_HEIGHT[2]  # noqa: N815
    #: Fields present with the wrong JSON type. Not serialized.
    bad_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        # Every field is written in its resolved form, so the signing payload and
        # the grant read one shape whether a default was spelled out or not.
        d: dict[str, Any] = {}
        if self.id:
            d["id"] = self.id
        if self.title:
            d["title"] = self.title
        if self.icon:
            d["icon"] = self.icon
        if self.entry:
            d["entry"] = self.entry
        d["sources"] = list(self.sources)
        d["minLength"] = self.minLength
        d["maxLength"] = self.maxLength
        d["effects"] = list(self.effects)
        d["popover"] = {"width": self.popoverWidth, "maxHeight": self.popoverMaxHeight}
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SelectionActionConfig:
        bad: list[str] = []
        for key in ("id", "title", "icon", "entry"):
            if key in data and not isinstance(data[key], str):
                bad.append(key)
        raw_popover = data.get("popover", {})
        if not isinstance(raw_popover, dict):
            bad.append("popover")
            raw_popover = {}
        return cls(
            id=data["id"] if isinstance(data.get("id"), str) else "",
            title=data["title"] if isinstance(data.get("title"), str) else "",
            icon=data["icon"] if isinstance(data.get("icon"), str) else "",
            entry=data["entry"] if isinstance(data.get("entry"), str) else "",
            sources=_name_list(data, "sources", SELECTION_SOURCES, bad),
            minLength=_int_field(data, "minLength", 1, bad),
            maxLength=_int_field(data, "maxLength", MAX_SELECTION_TEXT, bad),
            effects=_name_list(data, "effects", (), bad),
            popoverWidth=_int_field(raw_popover, "width", _SELECTION_POPOVER_WIDTH[2], bad),
            popoverMaxHeight=_int_field(
                raw_popover, "maxHeight", _SELECTION_POPOVER_HEIGHT[2], bad
            ),
            bad_fields=bad,
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        where = f"contributes.selectionActions[{self.id or '?'}]"
        # Refused rather than coerced: a wrong-typed field would install as its
        # default, which is a different item from the one the author wrote.
        for key in self.bad_fields:
            errors.append(f"{where}: {key} has the wrong type")
        if not self.id:
            errors.append("contributes.selectionActions: entry missing id")
        elif not _PANEL_TAB_ID_RE.fullmatch(self.id):
            errors.append(f"{where}: id must be a storage-safe slug ({self.id!r})")
        if not self.title:
            errors.append(f"{where}: missing title")
        elif _mirrored_len(self.title) > _MAX_SELECTION_TITLE:
            errors.append(f"{where}: title exceeds {_MAX_SELECTION_TITLE} characters")
        if self.icon and not _SELECTION_ICON_RE.fullmatch(self.icon):
            errors.append(f"{where}: icon must be a host icon name ({self.icon!r})")
        if not self.entry:
            errors.append(f"{where}: missing entry")
        if not self.sources:
            errors.append(f"{where}: sources must name at least one source")
        for source in self.sources:
            if source not in SELECTION_SOURCES:
                errors.append(
                    f"{where}: unknown source {source!r} (expected one of {list(SELECTION_SOURCES)})"
                )
        if len(set(self.sources)) != len(self.sources):
            errors.append(f"{where}: sources repeats an entry")
        for effect in self.effects:
            if effect not in SELECTION_EFFECTS:
                errors.append(
                    f"{where}: unknown effect {effect!r} (expected some of {list(SELECTION_EFFECTS)})"
                )
        if len(set(self.effects)) != len(self.effects):
            errors.append(f"{where}: effects repeats an entry")
        for key, value in (("minLength", self.minLength), ("maxLength", self.maxLength)):
            if not 1 <= value <= MAX_SELECTION_TEXT:
                errors.append(f"{where}: {key} must be 1 to {MAX_SELECTION_TEXT}")
        if self.minLength > self.maxLength:
            errors.append(f"{where}: minLength exceeds maxLength")
        lo, hi, _ = _SELECTION_POPOVER_WIDTH
        if not lo <= self.popoverWidth <= hi:
            errors.append(f"{where}: popover.width must be {lo} to {hi}")
        lo, hi, _ = _SELECTION_POPOVER_HEIGHT
        if not lo <= self.popoverMaxHeight <= hi:
            errors.append(f"{where}: popover.maxHeight must be {lo} to {hi}")
        # `entry` traversal is checked in `AppManifest.validate` (needs the app root).
        return errors


@dataclass
class FileMenuWhen:
    """Declarative visibility predicate for a contributed file-menu row.

    Evaluated by the host, never a live callback across the app boundary -- an app
    bundle is loaded at runtime and cannot register a function into a menu the host
    renders. An empty field is "no constraint on this axis"; every present field must
    match (AND), and the same predicate is mirrored in ``fileMenuContributions.tsx``
    because the host decides visibility on both the render and the dispatch side.
    """

    #: Lowercase, dot-stripped extensions: ``["md", "py"]``.
    extensions: list[str] = field(default_factory=list)
    #: Subset of :data:`_FILE_MENU_KINDS`.
    kinds: list[str] = field(default_factory=list)
    #: Whether ``extensions`` / ``kinds`` were present but not lists. Same reason as
    #: ``CommandArgument.bad_hosts``: coercing to ``[]`` does not mean "no opinion", it
    #: means "match everything", so an author who wrote a restriction would silently get
    #: none. Not serialized.
    bad_fields: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.extensions:
            d["extensions"] = self.extensions
        if self.kinds:
            d["kinds"] = self.kinds
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FileMenuWhen:
        ext_raw = data.get("extensions", [])
        kinds_raw = data.get("kinds", [])
        return cls(
            # A leading dot is normalized off so `.md` and `md` name the same file, and
            # the case is folded here so the render side can compare literally.
            extensions=[
                str(e).lower().lstrip(".")
                for e in (ext_raw if isinstance(ext_raw, list) else [])
                if e
            ],
            kinds=[str(k) for k in (kinds_raw if isinstance(kinds_raw, list) else []) if k],
            bad_fields=("extensions" in data and not isinstance(ext_raw, list))
            or ("kinds" in data and not isinstance(kinds_raw, list)),
        )


@dataclass
class FileMenuItemConfig:
    """One row an app contributes to a file, tree, or folder menu.

    Endpoint-dispatched like :class:`CommandContribution` is prompt-dispatched: the host
    reads this declaration, renders the row itself, and POSTs the file's PATH to
    ``endpoint`` when the row is activated. It never imports app code and holds no live
    callback, which is what makes the seam reachable by an app installed at runtime
    rather than only by a build-time composition root.
    """

    id: str = ""
    #: Row label. An app-owned literal: the host has no catalog key for a row it does
    #: not know about.
    label: str = ""
    #: Icon name resolved against the host's icon set (see ``AppIcon``).
    icon: str = ""
    #: The app's own route the row POSTs to, under ``/api/apps/<app>/``. The allowlist
    #: is enforced by the host at dispatch, not by this structural check.
    endpoint: str = ""
    surfaces: list[str] = field(default_factory=list)
    when: FileMenuWhen = field(default_factory=FileMenuWhen)
    #: Whether ``surfaces`` was present but not a list -- an erased restriction rather
    #: than an absent one, so it is refused instead of coerced. Not serialized.
    bad_surfaces: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.id:
            d["id"] = self.id
        if self.label:
            d["label"] = self.label
        if self.icon:
            d["icon"] = self.icon
        if self.endpoint:
            d["endpoint"] = self.endpoint
        if self.surfaces:
            d["surfaces"] = self.surfaces
        when_d = self.when.to_dict()
        if when_d:
            d["when"] = when_d
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FileMenuItemConfig:
        when_raw = data.get("when", {})
        surfaces_raw = data.get("surfaces", [])
        return cls(
            id=str(data.get("id", "")),
            label=str(data.get("label", "")),
            icon=str(data.get("icon", "")),
            endpoint=str(data.get("endpoint", "")),
            surfaces=[
                str(s) for s in (surfaces_raw if isinstance(surfaces_raw, list) else []) if s
            ],
            when=(
                FileMenuWhen.from_dict(when_raw)
                if isinstance(when_raw, dict)
                else FileMenuWhen(bad_fields=True)
            ),
            bad_surfaces="surfaces" in data and not isinstance(surfaces_raw, list),
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        where = f"contributes.fileMenuItems[{self.id or '?'}]"
        if not self.id:
            errors.append("contributes.fileMenuItems: entry missing id")
        elif not _COMMAND_SLUG_RE.fullmatch(self.id):
            # Shares the command slug's grammar deliberately: both are app-owned ids
            # mirrored by a frontend regex, and two patterns that must agree while being
            # spelled separately is the exact drift that grammar's comment already names.
            errors.append(f"{where}: id must be a lowercase kebab slug")
        if not self.label:
            errors.append(f"{where}: missing label")
        elif _mirrored_len(self.label) > _MAX_TITLE:
            errors.append(
                f"{where}: label exceeds {_MAX_TITLE} characters ({_mirrored_len(self.label)})"
            )
        if _mirrored_len(self.icon) > _MAX_TITLE:
            errors.append(
                f"{where}: icon exceeds {_MAX_TITLE} characters ({_mirrored_len(self.icon)})"
            )
        if not self.endpoint:
            errors.append(f"{where}: missing endpoint")
        if self.bad_surfaces:
            errors.append(
                f"{where}: surfaces must be an array -- a non-array value passes as empty "
                "and the row then appears in no menu, with no error its author can see"
            )
        elif not self.surfaces:
            errors.append(f"{where}: must name at least one surface")
        for surface in self.surfaces:
            if surface not in FILE_MENU_SURFACES:
                errors.append(
                    f"{where}: unknown surface {surface!r} "
                    f"(expected one of {sorted(FILE_MENU_SURFACES)})"
                )
        if self.when.bad_fields:
            errors.append(
                f"{where}: when.extensions and when.kinds must be arrays -- a non-array "
                "value passes as unfiltered, so the row would show everywhere the author "
                "meant to restrict it"
            )
        for node_kind in self.when.kinds:
            if node_kind not in _FILE_MENU_KINDS:
                errors.append(
                    f"{where}: when.kinds has unknown kind {node_kind!r} "
                    f"(expected one of {sorted(_FILE_MENU_KINDS)})"
                )
        return errors


@dataclass
class Contributes:
    """What an app adds to host surfaces it does not own.

    Separate from ``ui`` on purpose: ``ui`` is where an app declares surfaces of
    its OWN (a page, an overlay it supplies a component for), while a contribution
    is a row inside a surface the host renders and controls. Keeping them apart is
    what lets an app with no page, no bundle and no backend -- a manifest and a
    skill -- still reach the launcher.
    """

    commands: list[CommandContribution] = field(default_factory=list)
    #: Side-panel tabs. Unlike a command, a tab does carry a bundle (``entry``), but it
    #: is still a contribution rather than ``ui``: the strip, the persistence and the
    #: mounting are the host's, and the app only says which body to put in one slot.
    panelTabs: list[PanelTabConfig] = field(default_factory=list)  # noqa: N815
    #: Rows an app adds to the file-editor overflow, workspace-tree context, and folder
    #: menus. Same contract as ``commands`` two fields up -- declared, host-rendered,
    #: dispatched to the app's own endpoint -- so it carries the same malformed-input
    #: flags rather than coercing quietly.
    fileMenuItems: list[FileMenuItemConfig] = field(default_factory=list)  # noqa: N815
    #: Whether the source manifest's ``commands`` was present but not a list. Same reason
    #: as ``CommandArgument.bad_hosts``: coercing to ``[]`` is indistinguishable from a
    #: deliberate empty list, so the declaration would pass validation and then vanish
    #: from ``to_dict`` -- the author sees no error and no rows. Not serialized.
    bad_commands: bool = False
    #: Whether the manifest's ``contributes`` itself was present but not an object.
    #: Outermost case of the same shape. Not serialized.
    bad_block: bool = False
    #: How many ENTRIES of a well-formed ``commands`` array were not objects. The array
    #: being a list is not enough: silently filtering out a single bad element would
    #: let an app declaring five commands with one typo install with four and no
    #: warning.
    #: Counted rather than flagged so the error can say how many vanished. Not
    #: serialized.
    dropped_commands: int = 0
    sessionControls: list[SessionControlContribution] = field(default_factory=list)  # noqa: N815
    #: Whether the manifest's ``sessionControls`` was present but not a list. Same reason
    #: as ``bad_commands``: coercing to ``[]`` reads as a deliberate empty list, so the
    #: declaration would install clean and then never render a chip. Not serialized.
    bad_session_controls: bool = False
    #: Whether the source manifest's ``panelTabs`` was present but not a list, and how
    #: many entries of a well-formed array were not objects. Same reasoning as the two
    #: ``commands`` flags above, and the failure is if anything quieter here: a tab that
    #: never parses leaves no row in the ``+`` menu, no card in the launcher and no
    #: error, which reads exactly like an app that simply has no panel. Not serialized.
    bad_panel_tabs: bool = False
    dropped_panel_tabs: int = 0
    #: ``fileMenuItems`` present but not a list. Not serialized.
    bad_file_menu_items: bool = False
    #: How many entries of a well-formed ``fileMenuItems`` array were not objects. Not
    #: serialized.
    dropped_file_menu_items: int = 0
    linkPreviews: list[LinkPreviewConfig] = field(default_factory=list)  # noqa: N815
    #: ``linkPreviews`` present but not a list / entries that were not objects. Same
    #: reasoning as the flags above. Not serialized.
    bad_link_previews: bool = False
    dropped_link_previews: int = 0
    messageActions: list[MessageActionConfig] = field(default_factory=list)  # noqa: N815
    #: ``messageActions`` present but not a list / entries that were not objects.
    #: Same reasoning as the flags above. Not serialized.
    bad_message_actions: bool = False
    dropped_message_actions: int = 0
    selectionActions: list[SelectionActionConfig] = field(default_factory=list)  # noqa: N815
    #: ``selectionActions`` present but not a list / entries that were not objects.
    #: Not serialized.
    bad_selection_actions: bool = False
    dropped_selection_actions: int = 0
    composerActions: list[ComposerActionConfig] = field(default_factory=list)  # noqa: N815
    #: ``composerActions`` present but not a list / entries that were not objects.
    #: Same reasoning as the flags above. Not serialized.
    bad_composer_actions: bool = False
    dropped_composer_actions: int = 0
    linkOpen: list[LinkOpenConfig] = field(default_factory=list)  # noqa: N815
    #: ``linkOpen`` present but not a list / entries that were not objects. Not
    #: serialized.
    bad_link_open: bool = False
    dropped_link_open: int = 0
    #: Memory providers the app's backend serves (``manifest_memory_providers``).
    memoryProviders: MemoryProvidersConfig = field(  # noqa: N815
        default_factory=MemoryProvidersConfig
    )
    #: Rows in the Sessions New menu (``manifest_session_create``); the endpoint's
    #: namespace is checked in ``AppManifest.validate``, which knows the app's name.
    sessionCreateItems: SessionCreateItemsConfig = field(  # noqa: N815
        default_factory=SessionCreateItemsConfig
    )
    #: Controls on the app's page a guide may point at (``manifest_guide_targets``).
    guideTargets: GuideTargetsConfig = field(default_factory=GuideTargetsConfig)  # noqa: N815
    #: MCP servers this app offers to a Bot's own chat (``kiro_crew.bot_chat_app_tools``):
    #: each ``{"agent", "server"}`` names a server one of the app's own agents declares.
    #: Nothing mounts from this alone: the owner approves the ``tools`` Bot scope and
    #: ticks the Bot (``apps.bot_grants``).
    #: shortcut: the entry is read from that agent's rendered spec, so the app keeps an
    #: agent that declares it; move to a top-level declaration that no ordinary session
    #: mounts once an app needs a server with no agent of its own.
    botChatServers: list[dict[str, str]] = field(default_factory=list)  # noqa: N815
    #: ``botChatServers`` present but not a list of ``{agent, server}`` strings. Not serialized.
    bad_bot_chat_servers: bool = False
    #: The app's changelog for the host's release-notes dialog. Never serialized, so
    #: never signed: ``manifest_release_notes`` says why.
    releaseNotes: ReleaseNotesConfig = field(default_factory=ReleaseNotesConfig)  # noqa: N815

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        # A command that would serialize looser than it was declared emits ``{}`` and is
        # dropped here, so the read path cannot hand the dashboard a restriction-free
        # copy of an argument the manifest refused.
        commands = [c.to_dict() for c in self.commands]
        kept = [c for c in commands if c]
        if kept:
            d["commands"] = kept
        if self.sessionControls:
            d["sessionControls"] = [c.to_dict() for c in self.sessionControls]
        tabs = [t.to_dict() for t in self.panelTabs]
        kept_tabs = [t for t in tabs if t]
        if kept_tabs:
            d["panelTabs"] = kept_tabs
        items = [i.to_dict() for i in self.fileMenuItems]
        kept_items = [i for i in items if i]
        if kept_items:
            d["fileMenuItems"] = kept_items
        previews = [p.to_dict() for p in self.linkPreviews]
        kept_previews = [p for p in previews if p]
        if kept_previews:
            d["linkPreviews"] = kept_previews
        if self.messageActions:
            d["messageActions"] = [a.to_dict() for a in self.messageActions]
        if self.selectionActions:
            d["selectionActions"] = [a.to_dict() for a in self.selectionActions]
        if self.composerActions:
            # Serialized, so signed: an entry is an ESM module the frame imports.
            d["composerActions"] = [a.to_dict() for a in self.composerActions]
        opens = [o.to_dict() for o in self.linkOpen]
        kept_opens = [o for o in opens if o]
        if kept_opens:
            d["linkOpen"] = kept_opens
        if self.memoryProviders.providers:
            d["memoryProviders"] = self.memoryProviders.to_list()
        if self.sessionCreateItems.items:
            d["sessionCreateItems"] = self.sessionCreateItems.to_list()
        if self.guideTargets.items:
            d["guideTargets"] = self.guideTargets.to_list()
        if self.botChatServers:
            d["botChatServers"] = [dict(s) for s in self.botChatServers]
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Contributes:
        raw = data.get("commands", [])
        entries = raw if isinstance(raw, list) else []
        # Same defensive shape-guard as commands: a present-but-non-list
        # `sessionControls` must not raise out of install validation.
        raw_controls = data.get("sessionControls", [])
        controls = (
            [
                # A non-dict ENTRY is kept as an empty placeholder rather than
                # dropped. `validate()` promises a malformed control is refused at
                # install time instead of surfacing as a broken chat, and an entry
                # discarded here is reported as nothing at all — the app installs
                # clean and the control simply never appears. The placeholder fails
                # the required-field checks, which is that promised refusal.
                (
                    SessionControlContribution.from_dict(c)
                    if isinstance(c, dict)
                    else SessionControlContribution()
                )
                for c in raw_controls
            ]
            if isinstance(raw_controls, list)
            else []
        )
        tabs_raw = data.get("panelTabs", [])
        tab_entries = tabs_raw if isinstance(tabs_raw, list) else []
        items_raw = data.get("fileMenuItems", [])
        item_entries = items_raw if isinstance(items_raw, list) else []
        previews_raw = data.get("linkPreviews", [])
        preview_entries = previews_raw if isinstance(previews_raw, list) else []
        actions_raw = data.get("messageActions", [])
        action_entries = actions_raw if isinstance(actions_raw, list) else []
        selection_raw = data.get("selectionActions", [])
        selection_entries = selection_raw if isinstance(selection_raw, list) else []
        composer_raw = data.get("composerActions", [])
        composer_entries = composer_raw if isinstance(composer_raw, list) else []
        opens_raw = data.get("linkOpen", [])
        open_entries = opens_raw if isinstance(opens_raw, list) else []
        chat_raw = data.get("botChatServers", [])
        chat_servers = [
            {"agent": s["agent"], "server": s["server"]}
            for s in (chat_raw if isinstance(chat_raw, list) else [])
            if isinstance(s, dict)
            and isinstance(s.get("agent"), str)
            and isinstance(s.get("server"), str)
            and s["agent"]
            and s["server"]
        ]
        return cls(
            botChatServers=chat_servers,
            bad_bot_chat_servers="botChatServers" in data
            and (not isinstance(chat_raw, list) or len(chat_servers) != len(chat_raw)),
            messageActions=[
                MessageActionConfig.from_dict(a) for a in action_entries if isinstance(a, dict)
            ],
            bad_message_actions="messageActions" in data and not isinstance(actions_raw, list),
            dropped_message_actions=sum(1 for a in action_entries if not isinstance(a, dict)),
            selectionActions=[
                SelectionActionConfig.from_dict(a) for a in selection_entries if isinstance(a, dict)
            ],
            bad_selection_actions="selectionActions" in data
            and not isinstance(selection_raw, list),
            dropped_selection_actions=sum(1 for a in selection_entries if not isinstance(a, dict)),
            composerActions=[
                ComposerActionConfig.from_dict(a) for a in composer_entries if isinstance(a, dict)
            ],
            bad_composer_actions="composerActions" in data and not isinstance(composer_raw, list),
            dropped_composer_actions=sum(1 for a in composer_entries if not isinstance(a, dict)),
            linkOpen=[LinkOpenConfig.from_dict(o) for o in open_entries if isinstance(o, dict)],
            bad_link_open="linkOpen" in data and not isinstance(opens_raw, list),
            dropped_link_open=sum(1 for o in open_entries if not isinstance(o, dict)),
            linkPreviews=[
                LinkPreviewConfig.from_dict(p) for p in preview_entries if isinstance(p, dict)
            ],
            bad_link_previews="linkPreviews" in data and not isinstance(previews_raw, list),
            dropped_link_previews=sum(1 for p in preview_entries if not isinstance(p, dict)),
            commands=[CommandContribution.from_dict(c) for c in entries if isinstance(c, dict)],
            panelTabs=[PanelTabConfig.from_dict(t) for t in tab_entries if isinstance(t, dict)],
            fileMenuItems=[
                FileMenuItemConfig.from_dict(i) for i in item_entries if isinstance(i, dict)
            ],
            bad_commands="commands" in data and not isinstance(raw, list),
            dropped_commands=sum(1 for c in entries if not isinstance(c, dict)),
            sessionControls=controls,
            bad_session_controls="sessionControls" in data and not isinstance(raw_controls, list),
            bad_panel_tabs="panelTabs" in data and not isinstance(tabs_raw, list),
            dropped_panel_tabs=sum(1 for t in tab_entries if not isinstance(t, dict)),
            bad_file_menu_items="fileMenuItems" in data and not isinstance(items_raw, list),
            dropped_file_menu_items=sum(1 for i in item_entries if not isinstance(i, dict)),
            memoryProviders=MemoryProvidersConfig.from_value(data.get("memoryProviders")),
            sessionCreateItems=SessionCreateItemsConfig.from_value(data.get("sessionCreateItems")),
            guideTargets=GuideTargetsConfig.from_value(data.get("guideTargets")),
            releaseNotes=ReleaseNotesConfig.from_value(data.get("releaseNotes")),
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.bad_block:
            errors.append(
                "contributes must be an object -- a non-object value validates as "
                "contributing nothing and then disappears from the serialized "
                "manifest, so the app author sees neither an error nor any rows"
            )
        if self.bad_commands:
            errors.append(
                "contributes.commands must be an array -- a non-array value passes as "
                "empty and then disappears from the serialized manifest, so the app "
                "author sees neither an error nor any rows"
            )
        if self.bad_session_controls:
            errors.append(
                "contributes.sessionControls must be an array -- a non-array value "
                "passes as empty and then disappears from the serialized manifest, so "
                "the app author sees neither an error nor any chip"
            )
        if self.dropped_commands:
            errors.append(
                f"contributes.commands: {self.dropped_commands} entr"
                f"{'y' if self.dropped_commands == 1 else 'ies'} "
                "must be an object -- a non-object entry is filtered out before "
                "validation, so the app installs with the remaining rows and its "
                "author is never told one was dropped"
            )
        if len(self.commands) > _MAX_COMMANDS_PER_APP:
            # Mirrors the frontend's slice. A cap that only one side enforces is a
            # silent truncation: the manifest installs clean and the launcher drops
            # the overflow, with no error its author can see.
            errors.append(
                f"contributes.commands: {len(self.commands)} commands exceeds the "
                f"limit of {_MAX_COMMANDS_PER_APP}"
            )
        seen: set[str] = set()
        for cmd in self.commands:
            errors.extend(cmd.validate())
            if cmd.id:
                if cmd.id in seen:
                    # Two rows with one id: the second silently wins the frecency
                    # record and one of them becomes unreachable by usage.
                    errors.append(f"contributes.commands: duplicate id {cmd.id!r}")
                seen.add(cmd.id)
        if self.bad_panel_tabs:
            errors.append(
                "contributes.panelTabs must be an array -- a non-array value passes as "
                "empty and then disappears from the serialized manifest, so the app "
                "author sees neither an error nor a tab"
            )
        if self.dropped_panel_tabs:
            errors.append(
                f"contributes.panelTabs: {self.dropped_panel_tabs} entr"
                f"{'y' if self.dropped_panel_tabs == 1 else 'ies'} "
                "must be an object -- a non-object entry is filtered out before "
                "validation, so the app installs with the remaining tabs and its "
                "author is never told one was dropped"
            )
        if len(self.panelTabs) > _MAX_PANEL_TABS_PER_APP:
            # Mirrors the reader's slice in `panelTabRegistry.ts`, for the reason the
            # command cap above spells out: enforced on one side only, the overflow is
            # dropped by whichever side is stricter and nobody is told.
            errors.append(
                f"contributes.panelTabs: {len(self.panelTabs)} tabs exceeds the "
                f"limit of {_MAX_PANEL_TABS_PER_APP}"
            )
        tab_ids: set[str] = set()
        for tab in self.panelTabs:
            errors.extend(tab.validate())
            if tab.id:
                if tab.id in tab_ids:
                    # Two tabs with one id collapse onto a single persisted kind, so the
                    # second is unreachable and the first answers for both.
                    errors.append(f"contributes.panelTabs: duplicate id {tab.id!r}")
                tab_ids.add(tab.id)
        if self.bad_file_menu_items:
            errors.append(
                "contributes.fileMenuItems must be an array -- a non-array value passes "
                "as empty and then disappears from the serialized manifest, so the app "
                "author sees neither an error nor any rows"
            )
        if self.dropped_file_menu_items:
            errors.append(
                f"contributes.fileMenuItems: {self.dropped_file_menu_items} entr"
                f"{'y' if self.dropped_file_menu_items == 1 else 'ies'} "
                "must be an object -- a non-object entry is filtered out before "
                "validation, so the app installs with the remaining rows and its "
                "author is never told one was dropped"
            )
        if len(self.fileMenuItems) > _MAX_FILE_MENU_ITEMS_PER_APP:
            errors.append(
                f"contributes.fileMenuItems: {len(self.fileMenuItems)} items exceeds the "
                f"limit of {_MAX_FILE_MENU_ITEMS_PER_APP}"
            )
        seen_items: set[str] = set()
        for item in self.fileMenuItems:
            errors.extend(item.validate())
            if item.id:
                if item.id in seen_items:
                    # Two rows with one id: the dispatch key is the id, so the second
                    # row's activation would target the first row's endpoint.
                    errors.append(f"contributes.fileMenuItems: duplicate id {item.id!r}")
                seen_items.add(item.id)
        if self.bad_link_previews:
            errors.append(
                "contributes.linkPreviews must be an array -- a non-array value passes "
                "as empty and then disappears from the serialized manifest, so the app "
                "author sees neither an error nor any card"
            )
        if self.dropped_link_previews:
            errors.append(
                f"contributes.linkPreviews: {self.dropped_link_previews} entr"
                f"{'y' if self.dropped_link_previews == 1 else 'ies'} must be an object"
            )
        if len(self.linkPreviews) > MAX_LINK_PREVIEWS_PER_APP:
            errors.append(
                f"contributes.linkPreviews: {len(self.linkPreviews)} providers exceeds the "
                f"limit of {MAX_LINK_PREVIEWS_PER_APP}"
            )
        for preview in self.linkPreviews:
            errors.extend(preview.validate())
        if self.bad_message_actions:
            errors.append(
                "contributes.messageActions must be an array -- a non-array value passes "
                "as empty and then disappears from the serialized manifest, so the app "
                "author sees neither an error nor any button"
            )
        if self.dropped_message_actions:
            errors.append(
                f"contributes.messageActions: {self.dropped_message_actions} entr"
                f"{'y' if self.dropped_message_actions == 1 else 'ies'} must be an object"
            )
        if len(self.messageActions) > MAX_MESSAGE_ACTIONS_PER_APP:
            errors.append(
                f"contributes.messageActions: {len(self.messageActions)} actions exceeds the "
                f"limit of {MAX_MESSAGE_ACTIONS_PER_APP}"
            )
        action_ids: set[str] = set()
        for action in self.messageActions:
            errors.extend(action.validate())
            if action.id:
                if action.id in action_ids:
                    # The id keys the grant and the frame's point: two would share both.
                    errors.append(f"contributes.messageActions: duplicate id {action.id!r}")
                action_ids.add(action.id)
        if self.bad_composer_actions:
            errors.append(
                "contributes.composerActions must be an array -- a non-array value passes "
                "as empty and then disappears from the serialized manifest, so the app "
                "author sees neither an error nor any row"
            )
        if self.dropped_composer_actions:
            errors.append(
                f"contributes.composerActions: {self.dropped_composer_actions} entr"
                f"{'y' if self.dropped_composer_actions == 1 else 'ies'} must be an object"
            )
        if len(self.composerActions) > MAX_COMPOSER_ACTIONS_PER_APP:
            errors.append(
                f"contributes.composerActions: {len(self.composerActions)} actions exceeds "
                f"the limit of {MAX_COMPOSER_ACTIONS_PER_APP}"
            )
        composer_ids: set[str] = set()
        for composer in self.composerActions:
            errors.extend(composer.validate())
            if composer.id:
                if composer.id in composer_ids:
                    # One id is one grant entry and one frame route: the second would
                    # answer for the first.
                    errors.append(f"contributes.composerActions: duplicate id {composer.id!r}")
                composer_ids.add(composer.id)
        if self.bad_link_open:
            errors.append(
                "contributes.linkOpen must be an array -- a non-array value passes as "
                "empty and then disappears from the serialized manifest, so the app "
                "author sees neither an error nor any effect on a click"
            )
        if self.dropped_link_open:
            errors.append(
                f"contributes.linkOpen: {self.dropped_link_open} entr"
                f"{'y' if self.dropped_link_open == 1 else 'ies'} must be an object"
            )
        if len(self.linkOpen) > MAX_LINK_OPEN_PER_APP:
            errors.append(
                f"contributes.linkOpen: {len(self.linkOpen)} entries exceeds the "
                f"limit of {MAX_LINK_OPEN_PER_APP}"
            )
        for link_open in self.linkOpen:
            errors.extend(link_open.validate())
        errors.extend(self._validate_selection_actions())
        if self.bad_bot_chat_servers:
            errors.append(
                "contributes.botChatServers must be an array of {agent, server} "
                "objects with non-empty string values"
            )
        errors.extend(self.sessionCreateItems.errors)
        errors.extend(self.guideTargets.errors)
        errors.extend(self.releaseNotes.errors)
        return errors

    def _validate_selection_actions(self) -> list[str]:
        errors: list[str] = []
        if self.bad_selection_actions:
            errors.append(
                "contributes.selectionActions must be an array -- a non-array value "
                "passes as empty, so the app author sees neither an error nor any item"
            )
        if self.dropped_selection_actions:
            errors.append(
                f"contributes.selectionActions: {self.dropped_selection_actions} entr"
                f"{'y' if self.dropped_selection_actions == 1 else 'ies'} must be an object"
            )
        if len(self.selectionActions) > MAX_SELECTION_ACTIONS_PER_APP:
            errors.append(
                f"contributes.selectionActions: {len(self.selectionActions)} items exceeds "
                f"the limit of {MAX_SELECTION_ACTIONS_PER_APP}"
            )
        ids: set[str] = set()
        for action in self.selectionActions:
            errors.extend(action.validate())
            if action.id:
                if action.id in ids:
                    # The id names the grant entry and the frame: two would share both.
                    errors.append(f"contributes.selectionActions: duplicate id {action.id!r}")
                ids.add(action.id)
        return errors
