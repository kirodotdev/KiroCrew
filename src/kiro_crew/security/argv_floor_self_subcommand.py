"""The product CLI's own privileged subcommands, one floor predicate per verb.

Each predicate refuses the product CLI as the argv's own program with its leading
subcommand words, behind interposed global options and the shell dressing the self floor
reads (``_matches_self_subcommand``). ``restart``, ``update``, ``gateway restart``,
``stop``, ``service uninstall``, ``cloud <destructive>``, ``skills authority-retire``,
``cron remove`` and ``grants approve|resume|resume-bot|create-remote|renew-remote`` each
run a privileged self-action.

``kiro_crew.security.argv_floor`` serves every name defined here. The matcher reads the
argvs that run the product CLI once per gate call (``_self_cli_calls``); how a frame is
cut and where its program and operands sit comes from ``argv_floor_self``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import shell_normalizer as _shell_normalizer
from .argv_floor_self import (
    _self_cli_operands,
    _self_floor_can_fire,
    _self_module_flag_scan,
    _self_program_index,
    _self_subcommand_frames,
    reads_quoted_separators,
)
from .argv_floor_self_cli import _operands_lead_with
from .argv_floor_self_python import _SUBMITTED_TEXT
from .call_views import once_per_call, substitution_budget_spent
from .shell_normalizer import _argv_programs, _data_consumer_exempt

if TYPE_CHECKING:
    from collections.abc import Callable

_SELF_CLOUD_DESTRUCTIVE_VERBS: frozenset[str] = frozenset(
    {"destroy", "stop", "start", "launch", "connect", "tunnel", "login", "logout"}
)
_SELF_GRANTS_OWNER_VERBS: frozenset[str] = frozenset(
    {"approve", "resume", "resume-bot", "create-remote", "renew-remote"}
)


def _cli_reading() -> "tuple[object, ...]":
    """What the argvs of a line depend on beside its text: the readings in force, the text as
    it was submitted, and whether a variable was left unresolved for the budget."""
    return (
        _shell_normalizer._reading(),
        _shell_normalizer._mask_reading(),
        _SUBMITTED_TEXT.get(),
        substitution_budget_spent(),
    )


@once_per_call(state=_cli_reading)
def _self_cli_calls(text_lower: str) -> "tuple[tuple[list[str], int], ...]":
    """Where *text_lower* runs the product CLI: each argv that does, with the index its
    operands follow.

    Covers the direct form (``kirocrew`` as the argv program) and the module form
    (``python -m kiro_crew``). Every subcommand floor asks this of the same text and only
    then looks at the operand words, so the argvs are read and searched once per gate call.
    The lists are shared between those floors: read them, never edit them.
    """
    calls: "list[tuple[list[str], int]]" = []
    for tokens in _self_subcommand_frames(text_lower):
        programs = _argv_programs(tokens)
        # Once per FRAME, not once per token, to keep the floor linear in token count.
        scan = _self_module_flag_scan(tokens)
        # Same reason, for the command-level half of ``_data_consumer_exempt``: see
        # ``_is_credential_mint``.
        disqualified: "bool | None" = None
        for i in range(len(tokens)):
            prog_idx = _self_program_index(tokens, i, scan)
            if prog_idx is None:
                continue
            # ``echo kirocrew restart`` / ``echo python -m kiro_crew restart`` print words.
            if disqualified is None:
                disqualified = _shell_normalizer._data_consumer_command_disqualified(tokens)
            if not _data_consumer_exempt(
                prog_idx,
                tokens[prog_idx],
                programs,
                tokens,
                command_disqualified=disqualified,
            ):
                calls.append((tokens, prog_idx))
    return tuple(calls)


@reads_quoted_separators
def _matches_self_subcommand(
    text_lower: str,
    spec: "tuple[object, ...]",
    words_match: "Callable[[list[str]], bool] | None" = None,
) -> bool:
    """True if the product CLI is invoked with leading operand words *spec*.

    Reads the operands after each CLI or module word (:func:`_self_cli_calls`), so the same
    shell de-escaping the regex tier cannot see is caught for both forms -- e.g.
    ``python -m kiro_crew -\\v restart``, which the interpreter-position regex misses.
    With *words_match*, that callable decides instead, given every word the CLI
    receives with its ``-`` words kept, for a grammar whose flags take values.
    """
    if not _self_floor_can_fire(text_lower):
        return False
    for tokens, prog_idx in _self_cli_calls(text_lower):
        for g in (False, True):
            if words_match is None:
                hit = _operands_lead_with(_self_cli_operands(tokens, prog_idx, glued_words=g), spec)
            else:
                words = _self_cli_operands(tokens, prog_idx, glued_words=g, keep_options=True)
                hit = words_match(words)
            if hit:
                return True
    return False


def _is_self_restart(text_lower: str) -> bool:
    """``kirocrew restart`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("restart",))


def _is_self_update(text_lower: str) -> bool:
    """``kirocrew update`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("update",))


def _is_self_gateway_restart(text_lower: str) -> bool:
    """``kirocrew gateway restart`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("gateway", "restart"))


def _is_self_cloud_destructive(text_lower: str) -> bool:
    """``kirocrew cloud <destructive>`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("cloud", _SELF_CLOUD_DESTRUCTIVE_VERBS))


def _is_self_stop(text_lower: str) -> bool:
    """``kirocrew stop`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("stop",))


def _is_self_service_uninstall(text_lower: str) -> bool:
    """``kirocrew service uninstall`` behind interposed shell dressing.

    The ``service uninstall`` subcommand stops the gateway's service and removes it,
    so it belongs with the stop family rather than the restart one.
    """
    return _matches_self_subcommand(text_lower, ("service", "uninstall"))


def _is_self_skills_authority_retire(text_lower: str) -> bool:
    """``kirocrew skills authority-retire`` behind interposed shell dressing."""
    return _matches_self_subcommand(text_lower, ("skills", "authority-retire"))


def _is_self_cron_remove(text_lower: str) -> bool:
    """``kirocrew cron remove`` behind interposed shell dressing."""
    return _matches_self_subcommand(text_lower, ("cron", "remove"))


def _grants_words_reach_owner_verb(words: "list[str]") -> bool:
    """Whether *words* (the CLI's words, ``-`` words kept) can run an owner verb.

    The first operand must be ``grants``. After it, any ``-`` word without ``=`` may
    take the next word as its value, whatever its spelling (``--port``, an argparse
    abbreviation such as ``--po``, a flag this floor does not know), so both readings
    are taken: a word right after such a flag may be skipped as a value, and any other
    operand ends the search. One pass: a word is skippable only right after a flag.
    """
    seen_grants = False
    after_flag = False
    for word in words:
        if not word:
            continue
        if word.startswith("-"):
            after_flag = "=" not in word
            continue
        if not seen_grants:
            if word != "grants":
                return False
            seen_grants = True
        elif word in _SELF_GRANTS_OWNER_VERBS:
            return True
        elif not after_flag:
            return False
        after_flag = False
    return False


def _is_self_grants_approve(text_lower: str) -> bool:
    """``kirocrew grants approve|resume|resume-bot|create-remote|renew-remote`` (an app's
    credential, a paused grant or Bot back, the owner's own credential elsewhere)."""
    return _matches_self_subcommand(
        text_lower, ("grants", _SELF_GRANTS_OWNER_VERBS), _grants_words_reach_owner_verb
    )
