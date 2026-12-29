"""Target/input policy and egress redaction for computer use.

Pure decision logic — no ctypes, no I/O, no platform calls. Every function here
is a *deny* gate: it either returns ``None`` (nothing to say) or a refusal
sentence. Nothing in this module can widen access.

Why this module carries so much weight: computer use is structurally invisible
to every other security plane in KiroCrew. ``is_sensitive_path`` cannot see a
password field's ``AXValue``; the bash deny rules cannot see a keystroke posted
into a terminal window; the exfil URL scan cannot see a logged-in banking tab
rendered as pixels. The path matchers protect the filesystem the agent reaches
through *tools*; this module is the only thing standing between the agent and
the same data reached through *the operator's own windows*.
"""

from __future__ import annotations

import functools
import unicodedata
from dataclasses import replace

from kiro_crew import security
from kiro_crew.computer_use import app_identity, keymap
from kiro_crew.computer_use.app_identity import (
    ANCHOR_HOST_TITLE,
    ANCHOR_IMAGE_PATH,
    REASON_UNCHECKED,
)
from kiro_crew.computer_use.types import (
    ANCHOR_UNSET,
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_SKY_CLICK,
    CLICK_METHODS,
    DEFAULT_CLICK_METHOD,
    ERR_POINT_REQUIRED,
    ERR_SKY_CLICK_BUTTON,
    ERR_UNKNOWN_CLICK_METHOD,
    ERR_UNKNOWN_MOUSE_BUTTON,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTONS,
    PLATFORM_WINDOWS,
    REFUSAL_ACCESSIBILITY_NEEDS_INDEX,
    REFUSAL_CLICK_TARGET_AMBIGUOUS,
    REFUSAL_CLICK_TARGET_MISSING,
    REFUSAL_DENIED_APP,
    REFUSAL_SECURE_TARGET,
    REFUSAL_TEXT_SENSITIVE,
    AppRef,
    DeniedApp,
    ElementRec,
    KeyParseError,
    PolicyConfig,
)
from kiro_crew.platform import redact_via_context

# ── Categories (stable ids: they appear in the dashboard payload and in tests) ──
CATEGORY_KIROCREW_SELF = "kirocrew_self"
CATEGORY_OS_AUTHORIZATION = "os_authorization"
CATEGORY_TERMINAL = "terminal"

# ── The built-in target denylist (a FLOOR — code, not configuration) ──
#
# Matching is by bundle-id PREFIX (so a helper process under a blocked bundle is
# covered too) OR by a process-name SUBSTRING (the Windows and Linux drivers may
# only ever learn a process name, and macOS reports one for unbundled binaries).
# BOTH comparisons are case-insensitive on BOTH sides — entries below are written
# in whatever case Apple ships (``com.apple.userNotificationCenter``), and
# ``denied_rule_for`` lowercases the table entry as well as the subject. Comparing
# only a lowercased subject against a mixed-case entry made that one row
# unmatchable, which is a security row that reads as protection and does nothing.
# ``extra_denied_apps`` can only ADD to this list. Exactly one row, ``terminal``, can
# be lifted, by an operator's ``allowed_apps`` entry (``_admits_terminal``). The other
# rows have no override, so they cannot be edited away from the dashboard or by a
# prompt-injected agent.
#
# Honest scope statement: this list
# is *enumerable*, not provably complete. An app that embeds a shell without a
# recognizable bundle id — a terminal pane inside an IDE, an in-app JS console —
# is not covered, and nothing stands behind the list for it: there is no governance
# ruleset for apps, and the built-in command rows of the input-text scan below ship
# off.
#
# The app list's note (``types.UNLISTED_APPS_NOTE``) names blocked targets by kind, not
# by row, so a row added to this table needs no new wording there.
_DENIED_BUNDLE_PREFIXES: tuple[DeniedApp, ...] = (
    DeniedApp(
        category=CATEGORY_KIROCREW_SELF,
        # Refused because driving it would let the agent change its own ceiling, which
        # is not a judgement call about the operator's own machine.
        #
        # KiroCrew's Settings UI is where the computer-use primary enable lives, and
        # that enable is on the keystone precisely so the AGENT cannot reach it (the
        # keystone sits behind ``security._SENSITIVE_HOME_DIRS``). If the agent could
        # DRIVE our own window, it would click that toggle itself — and every other
        # security control on the same page — which routes around the keystone
        # entirely. Refusing our own bundle is what keeps "the operator, out of band,
        # is the only one who can widen this" true.
        #
        # Beyond the rows of this table, the denylist deliberately covers nothing --
        # not password managers or System Settings: on a personal machine the agent is
        # trusted with the desktop, and a shipped list of "apps you may not automate"
        # was both incomplete by construction and in the operator's way.
        reason=(
            "KiroCrew's own dashboard can change the agent's security settings, "
            "which must only be done by the operator out-of-band"
        ),
        bundle_prefixes=("com.amazon.kiro.crew", "dev.kiro.crew"),
        name_substrings=("kiro crew", "kirocrew"),
        # The dashboard is ALSO reachable as a browser tab, where the app identity
        # is Chrome's or Safari's and the two lists above cannot fire. The window
        # title is the only signal that survives that hosting, so it carries the
        # same rule. Substrings, not exact strings: the tab title takes a badge
        # prefix ("(3) Kiro Crew") and popouts a "<label> — Kiro Crew" suffix. A
        # renamed bot's tab shows ``dashboard.bot_name`` instead, which
        # ``denied_rule_for`` matches beside this table (``_shows_bot_name``).
        title_substrings=("kiro crew", "kirocrew"),
    ),
    DeniedApp(
        category=CATEGORY_OS_AUTHORIZATION,
        # An administrator sign-in, an elevation consent and a privacy permission prompt
        # each exist to get a decision from the person at the machine, so answering one
        # is never the agent's task. A password box in one is already refused as a
        # secure field (``check_input_target``); this row refuses the prompt as a
        # target, so its Allow, OK and Yes buttons, which need no password, cannot be
        # addressed either. Program PREFIXES only (``_program_subjects``), never a title
        # or a display name: a prompt is known by the program that draws it, and a
        # document or a browser tab can be named anything. Every row runs on every
        # platform, so a program whose own bundle id or file name starts with an entry
        # is refused on each of them, and so is a launch request, which has only a name.
        # Fail-safe either way: an entry that names nothing leaves that window as
        # drivable as it was, and one that names too much refuses visibly. The macOS ids
        # were read from the bundles' own ``Info.plist``; the Windows and Linux entries
        # are published program names, not checked on a live listing, and whether a
        # synthetic press reaches each prompt is not measured. A window whose program
        # the driver cannot name is not matched. shortcut: GNOME draws its polkit prompt
        # inside gnome-shell, which no identity can name without refusing the shell, so
        # only the secure-field refusal covers it; name it once a driver can tell them apart.
        reason="it matches the built-in list of system sign-in and permission prompt programs",
        program_prefixes=(
            # macOS bundle ids
            "com.apple.SecurityAgent",
            "com.apple.accessibility.universalAccessAuthWarn",
            "com.apple.UserNotificationCenter",
            # Windows program files
            "consent.exe",
            "credentialuibroker.exe",
            # Linux polkit agents, by executable name
            "polkit-",
            "lxpolkit",
            "lxqt-policykit-agent",
            "xfce-polkit",
        ),
    ),
    DeniedApp(
        category=CATEGORY_TERMINAL,
        # A terminal runs each line typed into it as the operator, outside the agent's
        # OS sandbox, so one keystroke there is an arbitrary command that the sandbox's
        # read-only seal on the keystone files does not reach. The launch guards refuse
        # to START the ones they name for that reason (``launch_macos._REFUSED_BUNDLES``,
        # ``launch_windows._REFUSED_EXECUTABLES``, ``launch_linux.ERR_TERMINAL``); this
        # row refuses one that is open and, through both launch checks, the launch of
        # any it names. The one row an operator can lift (``_admits_terminal``), it MUST
        # stay the last row: ``denied_rule_for`` answers the first row that matches, so
        # a lift never passes over another row. Program PREFIXES only, as the row above:
        # a bare word is listed only when it is not an ordinary word, because each one
        # also refuses a program whose own name starts with it. shortcut: Linux
        # terminals named by an ordinary word (kitty, foot, terminator) are left out;
        # add one with an exact-name match if it is wanted. Missed, with nothing behind
        # the row: a terminal run by an interpreter, an unlisted Flatpak id, a renamed
        # copy, a terminal inside another app (an IDE's panel), and one whose program
        # the driver cannot read (another account's on Linux, such as one under sudo).
        reason="a terminal runs typed commands outside the agent's sandbox",
        program_prefixes=(
            # macOS bundle ids
            "com.apple.Terminal",
            "com.googlecode.iterm2",
            "com.mitchellh.ghostty",
            "net.kovidgoyal.kitty",
            "com.github.wez.wezterm",
            "org.alacritty",
            "dev.warp.Warp",
            "co.zeit.hyper",
            # Windows program files
            "windowsterminal.exe",
            "openconsole.exe",
            "conhost.exe",
            "cmd.exe",
            "powershell.exe",
            "powershell_ise.exe",
            "pwsh.exe",
            "mintty.exe",
            "git-bash.exe",
            "git-cmd.exe",
            "bash.exe",
            "sh.exe",
            "wsl.exe",
            # Linux executable names and Flatpak ids
            "gnome-terminal",
            "org.gnome.Terminal",
            "kgx",
            "org.gnome.Console",
            "ptyxis",
            "app.devsuite.Ptyxis",
            "konsole",
            "org.kde.konsole",
            "xterm",
            "uxterm",
            "xfce4-terminal",
            "mate-terminal",
            "lxterminal",
            "qterminal",
            "tilix",
            "com.gexperts.Tilix",
            "urxvt",
            "rxvt",
            "alacritty",
            "wezterm",
        ),
    ),
)


def blocked_app_categories() -> tuple[dict[str, str], ...]:
    """The denylist as ``({category, reason}, ...)`` for the Settings panel.

    Read-only on purpose: the panel explains the floor, it does not edit it.
    """
    return tuple({"category": d.category, "reason": d.reason} for d in _DENIED_BUNDLE_PREFIXES)


def _fold(text: str) -> str:
    """*text* lowercased, without invisible format characters, whitespace collapsed."""
    visible = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return " ".join(visible.split()).lower()


def _shows_bot_name(title: str, bot_name: str) -> bool:
    """Whether *title* shows *bot_name* where the dashboard tab puts it.

    The shell titles its tab ``[(N) ][<label> — ]<product>``: every catalog's
    ``app.tab_title`` puts `` — `` before the product, and the product is the bot name,
    after the instance label when one is set. The browser then appends its own suffix
    (`` - Google Chrome``, Edge's `` and 2 more pages - Personal - Microsoft Edge``).
    So the name matches after that separator, ending the title or followed by a space,
    or, on a title with no label (after the badge), as the whole title or followed by
    `` - ``, `` — `` or `` and ``. Never as a bare substring: a short name
    such as "Atlas" would refuse an unrelated "Atlas notes - Notepad". Both sides are
    folded the same way, so neither a space the browser keeps (a no-break space) nor
    the direction marks a right-to-left browser wraps a title in can make them differ.
    """
    name = _fold(bot_name)
    if not name:
        return False
    title = _fold(title)
    marker = f"— {name}"
    if title.endswith(marker) or f"{marker} " in title:
        return True
    if title.startswith("("):
        close = title.find(") ")
        if close > 1 and title[1:close].isdigit():
            title = title[close + 2 :]
    return title == name or title.startswith((f"{name} - ", f"{name} — ", f"{name} and "))


def denied_rule_for(app: AppRef, bot_name: str = "") -> DeniedApp | None:
    """Return the built-in denylist rule matching *app*, or ``None``.

    THREE independent signals, any one of which denies — a driver may know the
    bundle id, the process name, or only one of the two, and the third covers the
    case where none of them is ours at all:

    * ``bundle_prefixes`` / ``name_substrings`` / ``program_prefixes`` — the app's own
      identity, the last by the program alone (:func:`_program_subjects`);
    * ``title_substrings`` — the resolved WINDOW TITLE. Load-bearing for the
      self-target rule: KiroCrew's dashboard served into a browser tab presents
      Chrome's (or Safari's) bundle id and process name, so identity matching cannot
      see it, and the agent could drive our own Settings UI — clicking the very
      toggle the keystone exists to keep out of its reach.

    Deliberately a SUBSTRING test on the title rather than an exact match: the tab
    title carries a badge prefix (``(3) Kiro Crew``) and a page suffix
    (``… — Kiro Crew``), and popout frames prepend their own label.

    The known false-positive cost, stated rather than discovered: any window whose
    title merely CONTAINS "kiro crew" is refused — a code editor with this repo open,
    a browser reading this very PR — and, with a renamed bot, any window titled
    ``… — <bot name>`` or holding ``— <bot name> ``, and, after an optional ``(N) ``
    badge, titled ``<bot name>`` or starting ``<bot name> - ``, ``<bot name> — `` or
    ``<bot name> and `` (so is launching an app of that name). That is accepted
    because the failure directions are not
    symmetric. Refusing an unrelated window is visible and recoverable (the
    refusal names the target); failing to refuse our own dashboard silently hands the
    agent its own security settings. A title is also the only signal available — the
    driver has no page URL: ``AXURL`` is read only for what a desktop agent's request names.

    *bot_name* is the operator's ``dashboard.bot_name`` (:func:`_shows_bot_name`).

    A Windows ref (:data:`ANCHOR_IMAGE_PATH` or :data:`ANCHOR_HOST_TITLE`) is read with
    more subjects, never fewer: the bundle prefixes and name substrings also run against
    its TITLE, which is where a hosted window carries its identity, and an image-path
    ref adds the file name of the program the kernel reports for it
    (:func:`_deny_subjects`).
    """
    if app.program_bundle_id and not app.bundle_id:
        # A macOS program in a ``.bundle`` that is not an application: the rows read
        # that bundle's id as its bundle id. Nothing but a deny reads the field.
        app = replace(app, bundle_id=app.program_bundle_id)
    bundles, names, title = _deny_subjects(app)
    programs = _program_subjects(app)
    for rule in _DENIED_BUNDLE_PREFIXES:
        if any(prog.startswith(p.lower()) for prog in programs for p in rule.program_prefixes):
            return rule
        # Both sides are lowercased. Lowercasing only the *subject* was a real
        # defect: ``com.apple.userNotificationCenter`` is stored mixed-case (that
        # is how Apple ships the bundle id), so no lowercased bundle could ever
        # start with it and that denylist row silently matched nothing. A table
        # entry that cannot fire is worse than a missing one — it reads as
        # protection during review. ``TestDenylistCaseFolding`` walks the whole
        # table, so a future mixed-case entry cannot silently do nothing either.
        if any(bundle.startswith(p.lower()) for bundle in bundles for p in rule.bundle_prefixes):
            return rule
        if any(sub.lower() in name for name in names for sub in rule.name_substrings):
            return rule
        if title and any(sub.lower() in title for sub in rule.title_substrings):
            return rule
        if rule.category == CATEGORY_KIROCREW_SELF and _shows_bot_name(title, bot_name):
            return rule
    return None


def _deny_subjects(app: AppRef) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    """``(bundle subjects, name subjects, title)`` the deny paths test *app* by.

    The bundle id, name and title are always subjects. A Windows ref adds its title to
    the bundle and name subjects: a window named like a host but not treated as one
    carries its file name in ``bundle_id`` and ``name``, while a hosted window carries
    its title there, so every rule that would match the title in those fields matches
    it either way. An image-path ref adds the reported program file's name to both
    lists, so a deny by name also matches a process whose own module list names it
    differently. Empty subjects are dropped.
    """
    bundle = (app.bundle_id or "").strip().lower()
    name = (app.name or "").strip().lower()
    title = (app.window_title or "").strip().lower()
    bundles = [bundle]
    names = [name]
    if app.anchor in (ANCHOR_IMAGE_PATH, ANCHOR_HOST_TITLE):
        bundles.append(title)
        names.append(title)
    if app.anchor == ANCHOR_IMAGE_PATH:
        program = app_identity.program_file_name(app.image_path)
        bundles.append(program)
        names.append(program)
    return tuple(b for b in bundles if b), tuple(n for n in names if n), title


def _program_subjects(app: AppRef) -> tuple[str, ...]:
    """The bundle id and program file name of *app*: the program, never a title.

    A row's ``program_prefixes`` are matched against these only, so a document named
    like an entry does not make its window match.
    """
    # A hosted Windows window has neither: its ``bundle_id`` is its title, its file the host's.
    bundle = "" if app.anchor == ANCHOR_HOST_TITLE else (app.bundle_id or "").strip().lower()
    image = app.image_path if app.anchor == ANCHOR_IMAGE_PATH else ""
    return tuple(s for s in (bundle, app_identity.program_file_name(image)) if s)


def title_is_denied(title: str, bot_name: str = "") -> bool:
    """Whether *title* alone trips the built-in denylist's title rule.

    Exposed for the window-enumeration layer, which must decide WHICH window of a
    multi-window process to surface. Input is delivered per-PID
    (``CGEventPostToPid``), so if any window of a process is our own dashboard the
    whole process has to refuse. ``floors.representative_window``, which every
    driver that keeps one window per process calls, therefore prefers a denied
    title over an innocuous one rather than keeping whichever window the window
    server happened to list first.

    Lives here, next to the table it reads, so the enumeration layer cannot drift
    from the policy layer's idea of a denied title. *bot_name* is the same configured
    name :func:`denied_rule_for` takes.
    """
    subject = (title or "").strip().lower()
    if not subject:
        return False
    return any(
        sub.lower() in subject for rule in _DENIED_BUNDLE_PREFIXES for sub in rule.title_substrings
    ) or _shows_bot_name(subject, bot_name)


def title_is_refused(title: str, cfg: PolicyConfig) -> bool:
    """Does *title* alone refuse a window: by the built-in rule, or by the operator's blocks?

    For telling one window of an app from its others. The allow-list never reads a title, so
    it is left out, and with it the identity check its entries need.
    """
    window = AppRef(name="", pid=0, window_title=title)
    blocks = replace(cfg, allowed_apps=())
    return check_app(window, blocks, verify_anchor=None) is not None


def check_app(
    app: AppRef,
    cfg: PolicyConfig,
    *,
    verify_anchor: "app_identity.AnchorVerifier | None" = None,
) -> str | None:
    """Refuse *app* as a computer-use target, or return ``None`` to allow it.

    Order is deliberate and tightest-first:

    1. the built-in denylist, a floor. No operator list overrides it, except that the
       ``terminal`` row yields to an ``allowed_apps`` entry that names the terminal
       exactly (:func:`_admits_terminal`);
    2. the operator's ``extra_denied_apps`` additions;
    3. the operator's ``allowed_apps`` allow-list, when non-empty.

    Evaluating the floor first means an operator cannot accidentally allow-list
    their way past it, and an empty allow-list means "everything not denied"
    rather than "nothing" — the allow-list is an optional narrowing, not the
    primary enable (that lives on the keystone state file).
    An admitted terminal still passes steps 2 and 3 like any other app.

    *verify_anchor* is the dispatch's identity check (``service.anchor_verifier``). An
    allowed-apps entry that matches by name is honoured only when that check answers
    ``None`` for *app*; see :func:`_allow_refusal`. It is consulted only after an entry
    matched, so an empty list or a name outside it costs no check.
    """
    rule = denied_rule_for(app, cfg.bot_name)
    if rule is not None and not _admits_terminal(rule, app, cfg.allowed_apps):
        return REFUSAL_DENIED_APP.format(app=app.bundle_id or app.name, reason=rule.reason)

    bundle = (app.bundle_id or "").strip().lower()
    name = (app.name or "").strip().lower()
    title = (app.window_title or "").strip().lower()
    # A deny-only subject: a Windows program file, or the id of a macOS ``.bundle``.
    program = (
        app_identity.program_file_name(app.image_path)
        if app.anchor == ANCHOR_IMAGE_PATH
        else (app.program_bundle_id or "").strip().lower()
    )
    for pattern in cfg.extra_denied_apps:
        # The TITLE is matched for a DENY only, never for the allow-list below. Deliberately
        # asymmetric, for the same reason the built-in floor reads ``title_substrings``:
        # a packaged app fronted by ``ApplicationFrameHost`` is named by its window title and
        # by nothing else an operator can see, so a deny that ignored the title could not
        # express "not the Store". Broadening a DENY fails safe.
        #
        # The allow-list must NOT read it. A window title is chosen by the application (and
        # often by the document it opened), so allowing on a title would let any app satisfy
        # an allow-list by naming itself after a permitted one — widening the one control an
        # operator uses to narrow. The known cost is the mirror of the built-in title rule's:
        # an unrelated window whose title happens to contain a denied pattern is refused,
        # which is visible and recoverable, where the reverse is neither.
        if _matches_operator_pattern(pattern, bundle, name, title) or (
            _matches_operator_pattern(pattern, program, "")
        ):
            return REFUSAL_DENIED_APP.format(
                app=app.bundle_id or app.name,
                reason="added to the blocked list by the operator",
            )

    if not cfg.allowed_apps:
        return None
    reason = _allow_refusal(app, cfg.allowed_apps, bundle, name, verify_anchor)
    if reason is None:
        return None
    return REFUSAL_DENIED_APP.format(app=app.bundle_id or app.name, reason=reason)


def _admits_terminal(rule: DeniedApp, app: AppRef, allowed: tuple[str, ...]) -> bool:
    """Whether the operator's allow-list names the terminal *rule* refused *app* as.

    Only the ``terminal`` row yields, and only to an entry that EQUALS one of its
    identifiers, case-folded, and that *app*'s own identity starts with: the bundle
    id, or for a Windows image-path ref the name of the program file Windows reports.
    A substring of an identifier (a vendor prefix such as ``com.apple.``) admits
    nothing, unlike the ordinary allow match (:func:`_matches_operator_pattern`).
    Neither a title nor a hosted window's title-as-identity is read, and a launch
    target is not admitted: an entry lets the agent drive a terminal that is open,
    never start one. ``True`` only passes over the built-in row: the app still has to
    clear the operator's deny list, then the allow-list's own match and the driver's
    program check when the call carries one (:func:`_allow_refusal`).
    """
    if rule.category != CATEGORY_TERMINAL:
        return False
    named = {entry.strip().lower() for entry in allowed} & {
        prefix.lower() for prefix in rule.program_prefixes
    }
    if app.anchor == ANCHOR_IMAGE_PATH:
        identity = app_identity.program_file_name(app.image_path)
    elif app.anchor == ANCHOR_UNSET:
        identity = (app.bundle_id or "").strip().lower()
    else:
        identity = ""
    return any(identity.startswith(entry) for entry in named)


def _allow_refusal(
    app: AppRef,
    allowed: tuple[str, ...],
    bundle: str,
    name: str,
    verify_anchor: "app_identity.AnchorVerifier | None",
) -> str | None:
    """Why a non-empty *allowed* list does not cover *app*, or ``None`` when it does.

    The entry is matched by name first, exactly as before (bundle id or display name,
    never the title). An image-path ref must ALSO match by the file name of the program
    Windows reports for it, so a display name can never stand in for the program file;
    when no path was reported the name match stands only to pick the refusal, which the
    check below then gives. A name outside the list is refused without asking anyone.

    After a match, every ref asks *verify_anchor*, and only ``None`` allows. With no
    verifier, an unanchored ref keeps the plain name match (the in-process callers that
    never had one), while an anchored ref is refused: a ref that names its program file
    is never trusted without the check that reads it.
    """
    matched = any(_matches_operator_pattern(pattern, bundle, name) for pattern in allowed)
    if matched and app.anchor == ANCHOR_IMAGE_PATH and app.image_path:
        file_name, stem = app_identity.anchored_names(app.image_path)
        matched = any(_matches_operator_pattern(pattern, file_name, stem) for pattern in allowed)
    if not matched:
        return "not in the operator's allowed-apps list"
    if verify_anchor is None:
        if app.anchor == ANCHOR_UNSET:
            return None
        return REASON_UNCHECKED
    return app_identity.checked(verify_anchor, app)


def typed_text_denied(
    session_key: str,
    *,
    agent: str = "",
    app_context: str = "",
    enabled_ids: "frozenset[str]" = frozenset(),
) -> list[str]:
    """The deny set for typed text: the rows the owner turned on plus every pin that applies.

    *enabled_ids* are the built-in rows the owner turned on
    (``hooks.owner_enabled_builtin_ids``); every built-in row ships off.

    The tool gate checks a computer-use call under the ``mcp`` scope only, so a
    bound profile's ``commands`` deny plane never sees the typed text. Its pins are
    added here next to the ceiling's, so a pin-only row a profile pins still
    refuses. Resolving the profile can walk the profile store, so it runs only off
    the event loop (``tools.dispatch_tool`` is blocking and runs on a worker
    thread). On the loop, for a deny-all or fallback profile, or when resolution
    fails, every pin-only row is included: fail closed, as before those rows
    became pin-only. ``PlatformCompositionError`` propagates, as it does from
    ``dispatch_tool``.
    """
    from kiro_crew.platform import governance_profiles as profiles
    from kiro_crew.platform.context import PlatformCompositionError
    from kiro_crew.security.denied_rules import PIN_ONLY_DENIED_RULES

    pin_only = {rule.id for rule in PIN_ONLY_DENIED_RULES}
    try:
        # A profile that failed to load may have pinned them with its bind lost.
        pins = security.pinned_builtin_command_ids() | security.unloadable_profile_pin_ids()
        if profiles._on_event_loop():
            pins |= pin_only
        else:
            profile = profiles.resolve_active_scope(session_key, agent=agent, app=app_context)
            if profile is not None and (
                profile.name.startswith("_deny_all") or profile.fallback_reason
            ):
                pins |= pin_only
            elif profile is not None:
                patterns = profile.pinned_command_patterns()
                pins |= security._resolved_pin_ids(patterns, "profile-pin")
    except PlatformCompositionError:
        raise
    except Exception:
        pins = pin_only
    return security.compute_effective_denied(
        security.BUILTIN_DENIED_RULES, (), False, (), pins, enabled_ids=enabled_ids
    )


def check_input_target(
    app: AppRef,
    rec: ElementRec | None,
    text: str,
    cfg: PolicyConfig,
    *,
    session_key: str | None = None,
    agent: str = "",
    app_context: str = "",
) -> str | None:
    """Refuse an input action, or return ``None`` to allow it.

    Two independent layers, in order:

    1. **Secure-target refusal.** A macOS password box reports
       ``role='AXTextField'`` with ``subrole='AXSecureTextField'``, so
       ``ElementRec.secure`` (set from BOTH attributes by the driver) is the
       only reliable signal. Writing into it would let the agent set — or, with
       a follow-up read, learn — a credential.
    2. **Text scan.** Free text destined for another application is run through
       the same generic matchers the bash gate uses. This is explicitly a
       SECOND layer, not the primary control: the maintainers' own position
       (recorded in ``security.py``) is that chasing shell-parser completeness
       in a text matcher is a losing game, which is why :func:`check_app` refuses a
       terminal unless the allow-list admits it. The residual false-positive risk (prose
       that happens to look like a destructive command) is accepted: these
       patterns are command-shaped, and refusing to type is recoverable while
       typing ``rm -rf`` into a shell is not.

    The *app* argument is not re-checked here — :func:`check_app` runs first at
    the single dispatch chokepoint — but it is taken so refusals can name the
    target, and so a future per-app input rule has a home.

    The text scan applies the built-in rules the owner turned on and the pins in
    force. With *session_key* it also applies the pins of the profile bound to
    that session (:func:`typed_text_denied`); without it, only the ceiling's.
    """
    if rec is not None and rec.secure:
        return REFUSAL_SECURE_TARGET.format(
            index=rec.index,
            app=app.bundle_id or app.name,
            subrole=rec.subrole or rec.role,
        )
    if not text:
        return None

    # The built-in rules the owner turned on plus the pins that apply, as the tool
    # gate enforces them: every built-in row ships off, and one the owner turned on
    # for the commands the agent runs is refused here too, typed into somebody
    # else's window. The owner's own ``user_added`` patterns are not applied.
    from kiro_crew.hooks import owner_enabled_builtin_ids

    owner_on = owner_enabled_builtin_ids()
    denied = (
        security.default_effective_denied(enabled_ids=owner_on)
        if session_key is None
        else typed_text_denied(
            session_key, agent=agent, app_context=app_context, enabled_ids=owner_on
        )
    )
    enabled_ids = security.enabled_rule_ids(denied)
    reason = security.is_sensitive_bash_command(text, enabled_ids=enabled_ids)
    if reason:
        return REFUSAL_TEXT_SENSITIVE.format(app=app.bundle_id or app.name, reason=reason)
    reason = security.audit_bash_exfiltration(text, enabled_ids=enabled_ids)
    if reason:
        return REFUSAL_TEXT_SENSITIVE.format(app=app.bundle_id or app.name, reason=reason)
    reason = security.is_denied(text, denied_regexes=denied)
    if reason:
        return REFUSAL_TEXT_SENSITIVE.format(app=app.bundle_id or app.name, reason=reason)
    return None


def check_click_target(
    element_index: "int | None",
    point: "tuple[float, float] | None",
) -> str | None:
    """Refuse an ambiguous or targetless click, or return ``None``.

    Exactly ONE of (``element_index`` | ``x`` + ``y``) must be supplied. Both
    failures are REFUSED rather than resolved by a precedence rule, and that is a
    deliberate choice in both directions:

    * **both given** — the two name different targets (an element's press action
      versus a screen point), and there is no reading of the caller's intent that
      picks one. Silently preferring the index would make a model that meant the
      coordinates act somewhere else entirely, in a live application, with no
      signal that it happened.
    * **neither given** — there is nothing to click. The reference implementation
      makes ``element_index`` optional and coordinates optional independently, so
      an omission is expressible; here it is refused with the fix named.

    Pure argument shape, so it lives beside the other refusals rather than in the
    schema: ``validate_tool_args`` checks fields independently and has no
    cross-field vocabulary, and the in-process entry point must be bounded too.
    """
    has_point = point is not None
    has_index = element_index is not None
    if has_point and has_index:
        return REFUSAL_CLICK_TARGET_AMBIGUOUS
    if not has_point and not has_index:
        return REFUSAL_CLICK_TARGET_MISSING
    return None


def check_click_method(
    method: str,
    *,
    element_index: "int | None",
    point: "tuple[float, float] | None",
) -> str | None:
    """Refuse a click method that cannot address the target given, or ``None``.

    Two shape rules, both of which would otherwise surface as a confusing driver
    failure rather than as a legible argument error:

    * ``accessibility`` presses a specific control (``AXPress``), so it REQUIRES an
      ``element_index`` — there is no coordinate form of an accessibility action;
    * every other concrete method delivers a mouse event at a POINT, so it requires
      ``x`` + ``y``.

    ``auto`` is exempt: it is resolved from whatever the caller supplied
    (:func:`resolve_click_method`), which is the entire reason it is the default.
    """
    if method == CLICK_METHOD_AUTO:
        return None
    if method not in CLICK_METHODS:
        return ERR_UNKNOWN_CLICK_METHOD.format(method=method)
    if method == CLICK_METHOD_ACCESSIBILITY:
        return None if element_index is not None else REFUSAL_ACCESSIBILITY_NEEDS_INDEX
    if point is None:
        return ERR_POINT_REQUIRED.format(method=method)
    return None


def check_method_button(method: str, button: str) -> str | None:
    """Refuse a (method, button) pair the method cannot actually perform.

    Today this is one rule: ``sky_click`` is a LEFT-button recipe. Its private event
    sequence was reverse-engineered for a left click, and the button number is one
    field among nine — there is no evidence the rest of the recipe (the primer pair,
    the focus-flag record) is button-agnostic, and inventing a right-click variant
    would be guessing at undocumented ABI.

    Refusing is the only honest option, and the reason it is a REFUSAL rather than a
    silent downgrade is the same reason the accessibility menu ladder never falls
    back to a press: turning "open the context menu" into "activate the control" is
    a DIFFERENT gesture than the one requested, and it can destroy data. The
    previous behaviour built the recipe with the left-button codes regardless of
    what the caller asked for, so a right-click request through this method
    activated the control instead — silently, and on a background window the
    operator cannot see.

    Checked HERE, at the dispatch chokepoint, so the refusal is uniform with every
    other argument check and reaches the model as a legible message naming the
    working alternative. :mod:`macos_skylight` re-checks it as defence in depth,
    since that module is reachable from tests and from any future call site.
    """
    if method == CLICK_METHOD_SKY_CLICK and button != MOUSE_BUTTON_LEFT:
        return ERR_SKY_CLICK_BUTTON.format(button=button)
    return None


def resolve_click_method(
    method: str,
    *,
    element_index: "int | None",
    point: "tuple[float, float] | None",
) -> str:
    """Turn a requested method (possibly ``auto``) into a CONCRETE one.

    ``auto`` prefers ``accessibility`` when an element was named and falls back to
    ``app_post`` when a point was: the accessibility path needs no pointer, no
    coordinate transform and no window geometry, so it is both safer and more
    reliable, and the app-scoped mouse path is the next-best thing for a target
    that has no addressable element.

    **``auto`` NEVER resolves to ``global``.** That is a load-bearing invariant with
    its own test, not a preference: ``global`` warps the operator's physical cursor,
    and an implicit resolution onto it would let a model take the mouse without ever
    naming the method. Since the separate pointer opt-in was removed this is the
    ONLY thing standing between an ordinary click and the operator's cursor, so it
    matters more now, not less. A model that wants the pointer must say so.

    Called AFTER :func:`check_click_target` and :func:`check_click_method`, so a
    concrete method arriving here is already known to match its target shape and an
    ``auto`` has at least one of the two forms.
    """
    if method != CLICK_METHOD_AUTO:
        return method
    if element_index is not None:
        return CLICK_METHOD_ACCESSIBILITY
    if point is not None:
        return CLICK_METHOD_APP_POST
    # Unreachable via the dispatcher (``check_click_target`` refused the empty
    # case). Falling back to the default rather than raising keeps this a total
    # function for the in-process caller; ``check_click_method`` then refuses.
    return DEFAULT_CLICK_METHOD


def check_mouse_button(button: str) -> str | None:
    """Refuse an unknown mouse button, or return ``None``.

    Refused rather than defaulted to left for the same reason ``keymap.parse_key``
    refuses an unknown modifier: silently substituting a different button sends a
    DIFFERENT gesture than requested into a live application, and a right-click
    that quietly becomes a left-click can activate something instead of opening a
    context menu.
    """
    return None if button in MOUSE_BUTTONS else ERR_UNKNOWN_MOUSE_BUTTON.format(button=button)


# ── Windows chords whose effect is on the user's whole desktop ──
#
# On Windows a key press goes to the session, not to one window: the shell acts on
# these chords whichever window holds focus, so pressing one "in" the target app
# hides, switches or covers the user's own apps instead. Refused on Windows before any
# input, whatever the driver, and no setting turns this off. Each spelling is the
# chord ``keymap.parse_spec`` returns, so an alias (``option+tab``, ``cmd+esc``) or an
# implied shift (``win+M``) is the same chord as its row. ``win`` alone is not a key
# the grammar names, so ``parse_spec`` already refuses it. Other ``win`` chords keep
# the focus route.
CHORD_EFFECT_SHOW_DESKTOP = "hide or show every window on the user's desktop"
CHORD_EFFECT_SWITCH_APP = "switch the user's front app"
CHORD_EFFECT_VIRTUAL_DESKTOP = "switch, add or close a virtual desktop"
CHORD_EFFECT_TASKBAR_LAUNCH = "start a taskbar app"
CHORD_EFFECT_SYSTEM_SURFACE = "open a system surface over the user's app"
CHORD_EFFECT_LOCK = "lock the session"


def _digits(spec: str) -> tuple[str, ...]:
    """*spec* (``win+ctrl+{}``) for each taskbar slot key ``0`` to ``9``."""
    return tuple(spec.format(digit) for digit in "0123456789")


SESSION_CHORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (CHORD_EFFECT_SHOW_DESKTOP, ("win+d", "win+m", "win+shift+m", "win+comma", "win+home")),
    (
        CHORD_EFFECT_SWITCH_APP,
        (
            "alt+tab",
            "alt+shift+tab",
            "alt+esc",
            "alt+shift+esc",
            "ctrl+alt+tab",
            "win+tab",
            "win+t",
            "win+b",
            *_digits("win+{}"),
            *_digits("win+ctrl+{}"),
        ),
    ),
    (
        CHORD_EFFECT_VIRTUAL_DESKTOP,
        ("win+ctrl+left", "win+ctrl+right", "win+ctrl+d", "win+ctrl+f4"),
    ),
    (CHORD_EFFECT_TASKBAR_LAUNCH, (*_digits("win+shift+{}"), *_digits("win+ctrl+shift+{}"))),
    (
        CHORD_EFFECT_SYSTEM_SURFACE,
        (
            "ctrl+esc",
            "ctrl+shift+esc",
            *(f"win+{key}" for key in "ersqxianvghkpuc"),
            "win+shift+s",
            "win+space",
            "win+period",
            "win+ctrl+enter",
            "win+alt+d",
            *_digits("win+alt+{}"),
        ),
    ),
    (CHORD_EFFECT_LOCK, ("win+l",)),
)

#: The refusal for one of :data:`SESSION_CHORDS`, naming its effect.
REFUSAL_SESSION_CHORD = (
    "refusing {key} in '{app}': on Windows this chord would {effect}, not act in this "
    "app, so nothing was sent. Do it through the app's own controls by element_index, "
    "or ask the user to do it"
)


@functools.lru_cache(maxsize=1)
def _session_chord_effects() -> "dict[keymap.KeySpec, str]":
    """:data:`SESSION_CHORDS` keyed by the chord each spelling parses to. Built on first
    use, so a bad row fails every Windows key press that reads it, closed, rather than
    every import."""
    return {keymap.parse_spec(spec): effect for effect, specs in SESSION_CHORDS for spec in specs}


def check_session_chord(key: str, platform_id: str, app: AppRef) -> str | None:
    """Refuse a Windows chord whose effect is on the user's whole desktop, or ``None``.

    Only on Windows (*platform_id* is the backend's): there a key press reaches the
    shell whichever window holds focus. A spec the grammar refuses is left to that
    refusal. Only a bad row of the table raises (a ``KeyParseError``), which refuses
    the key press rather than letting every chord through.

    The grammar reads a capital letter as shift (``win+L`` is win+shift+l), but the
    caller named the row's chord, and this table refuses, so a spec is also read in
    lowercase.
    """
    if platform_id != PLATFORM_WINDOWS:
        return None
    effects = _session_chord_effects()
    try:
        effect = effects.get(keymap.parse_spec(key))
    except KeyParseError:
        return None
    if effect is None and key != key.lower():
        effect = effects.get(keymap.parse_spec(key.lower()))
    if effect is None:
        return None
    return REFUSAL_SESSION_CHORD.format(key=key, app=app.bundle_id or app.name, effect=effect)


def redact_result(text: str) -> str:
    """Final egress pass for every rendered result.

    Routes through the platform credential/exfil seam
    (``platform.redact_via_context``) rather than calling ``security.redact``
    directly, so a loaded companion's extra credential and cookie patterns
    apply. Fail-closed on a composition error is the shim's own behavior — we
    deliberately do not catch it here, because a host that could not compose
    its redaction policy must not silently emit an unredacted accessibility
    tree.

    Every renderer in :mod:`render` ends with this call. Accessibility trees and
    window titles leak real user data — filesystem paths, mounted volume names,
    bundle ids and document names were all observed in live probes — so this is
    not belt-and-suspenders, it is the primary egress control for tree text.
    """
    return redact_via_context(text)


def _matches_operator_pattern(pattern: str, bundle: str, name: str, title: str = "") -> bool:
    """Substring match of an operator-supplied pattern against the given identifiers.

    Substring rather than glob so an operator typing ``terminal`` or
    ``com.apple.`` gets the intuitive (broader) result. Broadening an operator's
    *deny* entry is safe; for the allow-list it is the operator's own explicit
    choice, and the built-in floor is evaluated first regardless.

    *title* is the window title and defaults to ``""`` — supplied by the DENY path and
    deliberately not by the allow-list, because a title is chosen by the application. See
    :func:`check_app` for why that asymmetry is the safe direction.
    """
    pat = pattern.strip().lower()
    if not pat:
        return False
    return (
        (bool(bundle) and pat in bundle)
        or (bool(name) and pat in name)
        or (bool(title) and pat in title)
    )
