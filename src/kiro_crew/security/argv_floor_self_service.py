"""The service-manager self floor: systemctl or launchctl taking this gateway's service down.

A service manager stops, restarts or removes the gateway's own unit or launchd job
just as the product CLI's own stop does, so it is refused the same way: on the parsed,
dequoted argv, with the manager as a program token the way the by-name kill floor finds
one, through the frames the CLI subcommand floors read (``_self_subcommand_frames``).
The manager's words are read in its own grammar -- systemctl's value-taking options are
consumed before the verb, launchctl has none -- and the unit or target must name the
gateway's own service as a complete name or a pattern matching one, so a different unit
sharing a prefix is not a match. A kill through either manager stays with the kill floor.

``kiro_crew.security.argv_floor`` serves every name defined here. This module reads the
shell reader and the self floor's frame walk below it, and nothing else of the floor.
"""

from __future__ import annotations

from fnmatch import fnmatchcase

from . import shell_normalizer as _shell_normalizer
from .argv_floor_self import (
    _matches_self_subcommand,
    _self_cli_operands,
    _self_floor_can_fire,
    _self_subcommand_frames,
)
from .shell_normalizer import _argv_programs, _data_consumer_exempt

#: The service managers whose verbs this floor reads.
_SERVICE_MANAGER_PROGRAMS: frozenset[str] = frozenset({"systemctl", "launchctl"})

#: Every long option systemctl's ``--help`` and man page show (systemd 255), plus
#: ``capsule`` from later releases, so an abbreviation resolves the way getopt_long does.
_SYSTEMCTL_LONG_OPTIONS: frozenset[str] = frozenset(
    (
        "after all before boot-loader-entry boot-loader-menu capsule check-inhibitors "
        "drop-in dry-run fail failed firmware-setup force full global help host image "
        "image-policy job-mode kill-value kill-whom legend lines machine marked message "
        "mkdir no-ask-password no-block no-pager no-reload no-wall no-warn now output "
        "plain preset-mode property quiet read-only reboot-argument recursive reverse "
        "root runtime show-transaction show-types signal state system timestamp type "
        "user value version wait what when with-dependencies"
    ).split()
)

#: The long options shown with a required ``=VALUE``: each consumes the next word.
_SYSTEMCTL_VALUE_LONG_OPTIONS: frozenset[str] = frozenset(
    (
        "boot-loader-entry boot-loader-menu capsule check-inhibitors drop-in host image "
        "image-policy job-mode kill-value kill-whom legend lines machine message output "
        "preset-mode property reboot-argument root signal state timestamp type what when"
    ).split()
)

#: Short options that take a value, and the ones that take none, as systemctl spells them.
_SYSTEMCTL_VALUE_SHORTS: frozenset[str] = frozenset("tpPsHMnoC")
_SYSTEMCTL_FLAG_SHORTS: frozenset[str] = frozenset("halrTiqf")

# The floor reads lowered text, so ``-H`` (a value) arrives as ``-h`` (a flag) and ``-T``
# (a flag) as ``-t`` (a value). A lowered letter whose two cases disagree is read both
# ways, and the command is refused when either reading takes the gateway down.
_LOWERED_VALUE_SHORTS = frozenset(c.lower() for c in _SYSTEMCTL_VALUE_SHORTS)
_LOWERED_FLAG_SHORTS = frozenset(c.lower() for c in _SYSTEMCTL_FLAG_SHORTS)
_AMBIGUOUS_SHORTS = _LOWERED_VALUE_SHORTS & _LOWERED_FLAG_SHORTS
_SHORT_VALUE_READINGS: tuple[frozenset[str], ...] = tuple(
    (_LOWERED_VALUE_SHORTS - _AMBIGUOUS_SHORTS) | chosen
    for chosen in (
        frozenset(),
        _AMBIGUOUS_SHORTS,
        *(frozenset({letter}) for letter in sorted(_AMBIGUOUS_SHORTS)),
    )
)

#: Verbs that stop, restart or freeze a unit (the gateway's unit has no ``ExecReload``,
#: so every reload-or-restart form restarts it).
_SYSTEMCTL_DOWN_VERBS: frozenset[str] = frozenset(
    (
        "stop condstop freeze restart try-restart condrestart reload-or-restart "
        "try-reload-or-restart reload-or-try-restart condreload force-reload"
    ).split()
)

#: Verbs that take a unit down only with ``--now``.
_SYSTEMCTL_NOW_VERBS: frozenset[str] = frozenset({"disable", "mask"})

#: The gateway's own unit, by every name systemctl accepts for it.
_GATEWAY_UNIT_FILES: frozenset[str] = frozenset({"kirocrew.service", "kirocrew-gateway.service"})
_GATEWAY_UNIT_NAMES: frozenset[str] = _GATEWAY_UNIT_FILES | frozenset(
    {"kirocrew", "kirocrew-gateway"}
)

_LAUNCHCTL_DOWN_VERBS: frozenset[str] = frozenset({"bootout", "unload", "remove", "stop"})

#: The gateway's launchd label, and the plist file named after it.
_GATEWAY_LAUNCHD_TARGETS: frozenset[str] = frozenset(
    {"dev.kirocrew.gateway", "dev.kirocrew.gateway.plist"}
)


def _systemctl_long_option(name: str) -> "str | None":
    """The long option *name* names: itself, or the one option it is a unique prefix of."""
    if name in _SYSTEMCTL_LONG_OPTIONS:
        return name
    matches = [option for option in _SYSTEMCTL_LONG_OPTIONS if option.startswith(name)]
    return matches[0] if name and len(matches) == 1 else None


def _systemctl_reading(
    words: "list[str]", value_shorts: "frozenset[str]", unresolved_takes_value: bool
) -> "tuple[list[str], set[str]]":
    """systemctl's non-option words in order, and the long options it was given.

    A long option the table resolves to no single option takes the next word only with
    *unresolved_takes_value*: the installed systemctl may resolve it to either kind.
    """
    positional: "list[str]" = []
    options: "set[str]" = set()
    consume = options_done = False
    for word in words:
        if consume:
            consume = False
        elif options_done or not word.startswith("-") or word == "-":
            positional.append(word)
        elif word == "--":
            options_done = True
        elif word.startswith("--"):
            name, eq, _value = word[2:].partition("=")
            option = _systemctl_long_option(name)
            if option is not None:
                options.add(option)
            takes = option in _SYSTEMCTL_VALUE_LONG_OPTIONS if option else unresolved_takes_value
            consume = not eq and takes
        else:
            for k, letter in enumerate(word[1:], start=2):
                if letter in value_shorts:
                    consume = k == len(word)
                    break
    return positional, options


def _names_gateway_unit(word: str, names: "frozenset[str]", files: "frozenset[str]") -> bool:
    """*word* is one of *names*, or a pattern (``*``, ``?``, ``[``) matching one of *files*."""
    if word in names:
        return True
    return any(c in word for c in "*?[") and any(fnmatchcase(name, word) for name in files)


def _systemctl_takes_gateway_down(words: "list[str]") -> bool:
    for value_shorts in _SHORT_VALUE_READINGS:
        for unresolved_takes_value in (False, True):
            positional, options = _systemctl_reading(words, value_shorts, unresolved_takes_value)
            if not positional:
                continue
            verb, units = positional[0], positional[1:]
            now = verb in _SYSTEMCTL_NOW_VERBS and "now" in options
            down = verb in _SYSTEMCTL_DOWN_VERBS or now
            if down and any(
                _names_gateway_unit(u, _GATEWAY_UNIT_NAMES, _GATEWAY_UNIT_FILES) for u in units
            ):
                return True
    return False


def _is_launchctl_option_group(word: str) -> bool:
    letters = word[1:]
    return word.startswith("-") and letters.isascii() and letters.isalpha()


def _launchctl_takes_gateway_down(words: "list[str]") -> bool:
    if not words or (words[0] not in _LAUNCHCTL_DOWN_VERBS and words[0] != "kickstart"):
        return False
    kills = words[0] != "kickstart"
    targets = _GATEWAY_LAUNCHD_TARGETS
    for word in words[1:]:
        if _is_launchctl_option_group(word):
            kills = kills or "k" in word
        elif kills and _names_gateway_unit(word.rsplit("/", 1)[-1], targets, targets):
            return True
    return False


def _is_self_service_manager_stop(text_lower: str) -> bool:
    """systemctl or launchctl stopping, restarting or removing this gateway's own service."""
    if not _self_floor_can_fire(text_lower):
        return False
    for tokens in _self_subcommand_frames(text_lower):
        programs = _argv_programs(tokens)
        disqualified: "bool | None" = None
        for i, token in enumerate(tokens):
            manager = _shell_normalizer._program_basename(token)
            if manager not in _SERVICE_MANAGER_PROGRAMS:
                continue
            if disqualified is None:
                disqualified = _shell_normalizer._data_consumer_command_disqualified(tokens)
            if _data_consumer_exempt(i, token, programs, tokens, command_disqualified=disqualified):
                continue
            reads = (
                _systemctl_takes_gateway_down
                if manager == "systemctl"
                else _launchctl_takes_gateway_down
            )
            # A word empty only after expansion passes '' quoted, nothing unquoted.
            if any(
                reads(_self_cli_operands(tokens, i, glued_words=g, keep_options=True, keep_empty=e))
                for g in (False, True)
                for e in (False, True)
            ):
                return True
    return False


def _is_self_service_disable(text_lower: str) -> bool:
    """``kirocrew service disable`` behind interposed shell dressing.

    It stops the gateway's service and keeps it from starting at boot or login,
    so it belongs with the stop family, beside ``service uninstall``. Its help forms
    alone (``service``, ``disable`` and ``--help`` or ``-h`` in any order, nothing
    else) stop nothing and are allowed, per invocation: a refused invocation beside it in the
    same command is still refused. Kept here because ``argv_floor_self`` is at its
    line cap.
    """
    # The help words in any order (`service disable --help`, `service --help disable`,
    # `--help service disable`): argparse prints a help and exits before any action.
    # Nothing else may ride along, so a help flag beside another word is still refused.
    help_flags = ("--help", "-h")

    def is_help_form(words: "list[str]") -> bool:
        rest = [w for w in words if w not in help_flags]
        return rest == ["service", "disable"] and len(rest) < len(words)

    def stops_service(words: "list[str]") -> bool:
        operands = [w for w in words if w and not w.startswith("-")]
        return operands[:2] == ["service", "disable"] and not is_help_form(words)

    return _matches_self_subcommand(text_lower, ("service", "disable"), stops_service)
