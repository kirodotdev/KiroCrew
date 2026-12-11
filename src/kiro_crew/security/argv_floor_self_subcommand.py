"""The product CLI's own privileged subcommands, one floor predicate per verb.

Each predicate refuses the product CLI as the argv's own program with its leading
subcommand words, behind interposed global options and the shell dressing the self floor
reads (``_matches_self_subcommand``). ``restart``, ``update``, ``gateway restart``,
``stop``, ``service uninstall``, ``cloud <destructive>``, ``skills authority-retire``,
``cron remove`` and ``grants approve|resume`` each run a privileged self-action.

``kiro_crew.security.argv_floor`` serves every name defined here. This module reads the
self floor's subcommand matcher below it, and nothing else of the floor.
"""

from __future__ import annotations

from .argv_floor_self import _matches_self_subcommand

_SELF_CLOUD_DESTRUCTIVE_VERBS: frozenset[str] = frozenset(
    {"destroy", "stop", "start", "launch", "connect", "tunnel", "login", "logout"}
)
_SELF_GRANTS_OWNER_VERBS: frozenset[str] = frozenset({"approve", "resume"})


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


def _is_self_service_disable(text_lower: str) -> bool:
    """``kirocrew service disable`` behind interposed shell dressing.

    It stops the gateway's service and keeps it from starting at boot or login,
    so it belongs with the stop family, beside ``service uninstall``.
    """
    return _matches_self_subcommand(text_lower, ("service", "disable"))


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
    """``kirocrew grants approve|resume`` (an app's credential, a paused grant back)."""
    return _matches_self_subcommand(
        text_lower, ("grants", _SELF_GRANTS_OWNER_VERBS), _grants_words_reach_owner_verb
    )
