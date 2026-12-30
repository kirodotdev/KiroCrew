"""How the git/tar self-target floor reads a command that git or tar carries.

Split out of ``argv_floor_git_tar`` to keep that file under the 1,600-line working target.
A command value git or tar runs (a ``GIT_SSH_COMMAND`` value, a config value, an ``ext::``
payload, an invoked alias) is judged in ``argv_floor_git_tar`` by two reads this module
holds: the literal self-host read with no DNS (``_value_names_literal_self``) and the
re-entry of the whole argv-floor dispatcher on the command (``_reenter_floors``), which
threads the re-entry chain (``_REENTRY_CHAIN``) and the read's carried-character budget.
It also holds the config key and the environment variables that hand git a transport,
editor or pager command, the cut of the environment a re-entered command is given
(``_env_for_reentry``) and the ``GIT_CONFIG_PARAMETERS`` entries git hands a child
(``_child_config_parameters``). A change to how a carried command is read or re-entered
goes here; a new carrier of a command git or tar runs goes in ``argv_floor_git_tar``.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the ssh floor, the
tar and git grammars and the shared word cap below it; ``argv_floor_git_tar`` imports back
the names it reads.
"""

from __future__ import annotations

import shlex
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from .argv_floor_git_grammar import _config_entries, _git_remote_targets_self
from .argv_floor_git_tar_parallel import _GIT_TAR_WORD_CAP
from .argv_floor_hosts import _FQDN_PENDING_OFF
from .argv_floor_ssh import (
    _FUNCTION_BIND_CAP,
    _LITERAL_HOSTS,
    _command_value_names_self_endpoint,
    _ssh_floor_source_text,
    _unmask_separators,
)
from .argv_floor_tar import _READ_MEMO
from .shell_normalizer import _decode_shell_quoted_literals

if TYPE_CHECKING:
    from collections.abc import Iterable


# The config key (lower-cased) that hands git an arbitrary ssh-replacement
# command, and the environment variables that choose a transport command
# (``SVN_SSH`` is the one ``git svn`` runs for ``svn+ssh://``).
_GIT_SSHCOMMAND_CONFIG_PREFIX = "core.sshcommand="
_GIT_SSH_ENV_NAMES: frozenset[str] = frozenset(
    {"git_proxy_command", "git_ssh", "git_ssh_command", "svn_ssh"}
)
# The variables git runs through a shell in place of ``core.editor``, ``sequence.editor``,
# ``core.pager`` and ``diff.external``, with its fallbacks ``VISUAL``, ``EDITOR`` and
# ``PAGER``; apart from ``_GIT_SSH_ENV_NAMES``, whose names are also a substring signal.
_GIT_COMMAND_ENV_NAMES: frozenset[str] = frozenset(
    {
        *("editor", "git_editor", "git_external_diff", "git_pager"),
        *("git_sequence_editor", "pager", "visual"),
    }
)


# A value word longer than this is not split into every glued-option suffix:
# the literal reader answers "may be self" and the ssh floor's own reading of
# the value decides.  No real ssh option bundle comes near it.
_VALUE_WORD_SUFFIX_CAP = 256


# The most characters of carried commands one read reads, summed over every
# command value it reads literally (``_value_names_literal_self``) and every
# command it re-enters the dispatcher on (``_reenter_floors``), nested reads
# included: eight times ``MAX_SCANNABLE_COMMAND_CHARS``.  A rebuilt alias command
# carries the whole environment it runs in, so a command line of many git
# commands that share a large exported environment and each invoke a different
# alias would otherwise re-read that environment once per command.  A read past
# it is refused (fail closed).  A value or command read again on the same chain
# is answered from ``_READ_MEMO`` and counts once.
_CARRIED_READ_CHAR_BUDGET = 8 * 20 * 1024


def _value_names_literal_self(value: str) -> "bool | None":
    """True if a command *value* names a LITERAL self host anywhere in it.

    A WIDE literal read with no DNS: the value is read through the ssh floor's
    source pre-walk (``_ssh_floor_source_text``: static substitutions, same-line
    assignments), its ANSI-C quoting is resolved and its quotes removed, then
    every word -- and, for an option word, every glued suffix (``-Jlocalhost``,
    ``-4vJlocalhost``) -- is checked by the ssh floor's literal endpoint reader
    (``_operand_targets_self(..., dns=False)`` plus its ``:`` / ``=`` / ``,``
    fragments).  A word, or an option word's ``=`` value, is also read as a git
    remote (``_git_remote_targets_self``, literal too), so a carried
    ``git+ssh://``, bracketed or ``%``-encoded self remote is seen.  It only
    narrows: ``_command_value_dials_self`` still needs a floor to refuse the
    value.  A value of more than ``_GIT_TAR_WORD_CAP`` words is not read: the
    answer is None, and ``_command_value_dials_self`` refuses it.  Within a read
    the answer is kept per value (``_READ_MEMO``), so a value inherited by many
    commands is read once, and a value read past ``_CARRIED_READ_CHAR_BUDGET``
    is not read either (None).
    """
    memo = _READ_MEMO.get()
    key = ("literal", value)
    if memo is not None:
        if key in memo:
            kept: "bool | None" = memo[key]
            return kept
        spent = memo.get(("carried-chars",), 0) + len(value)
        memo[("carried-chars",)] = spent
        if spent > _CARRIED_READ_CHAR_BUDGET:
            return None
    text = _unmask_separators(_ssh_floor_source_text(value))
    text = _decode_shell_quoted_literals(text)
    text = text.replace('"', "").replace("'", "").replace("\\", "")
    # An ``ext::`` payload carried inside the value embeds a space as ``% ``;
    # reading it as a plain space keeps the host before it a word of its own.
    text = text.replace("% ", " ")
    words = text.split()
    verdict: "bool | None" = None
    if len(words) <= _GIT_TAR_WORD_CAP:
        # Literal only: a jump host or forward spec is no pending-refused dial.
        pending_off = _FQDN_PENDING_OFF.set(True)
        try:
            verdict = any(_value_word_names_literal_self(word) for word in words)
        finally:
            _FQDN_PENDING_OFF.reset(pending_off)
    if memo is not None:
        memo[key] = verdict
    return verdict


def _value_word_names_literal_self(word: str) -> bool:
    """True if one de-quoted *word* of a command value names a literal self host.

    ``_value_names_literal_self``'s reading of each word: a plain word as an
    endpoint or a git remote; an option word by its ``=`` value as a git remote
    and by every glued suffix as an endpoint, and one longer than
    ``_VALUE_WORD_SUFFIX_CAP`` as "may be self".  Reading every suffix of an
    option word costs the square of its length, so within a read that answer is
    kept per word (``_READ_MEMO``): an option word many values carry is read once.
    """
    if not word.startswith("-"):
        return _command_value_names_self_endpoint(word) or _git_remote_targets_self(word)
    bare = word.lstrip("-")
    if len(bare) > _VALUE_WORD_SUFFIX_CAP:
        return True
    memo = _READ_MEMO.get()
    key = ("option-word", bare)
    if memo is not None and key in memo:
        kept: bool = memo[key]
        return kept
    _, sep, attached = bare.partition("=")
    verdict = bool(sep and _git_remote_targets_self(attached)) or any(
        _command_value_names_self_endpoint(bare[start:]) for start in range(len(bare))
    )
    if memo is not None:
        memo[key] = verdict
    return verdict


#: Where the floor read in progress sits inside commands carried by other commands:
#: ``(depth, alias names expanded, command texts re-entered)`` along the current
#: chain only.  ``_reenter_floors`` threads it, since the dispatcher takes a string.
_REENTRY_CHAIN: "ContextVar[tuple[int, frozenset[str], frozenset[str]]]" = ContextVar(
    "git_tar_floor_reentry_chain", default=(0, frozenset(), frozenset())
)


#: The floors a value re-entered only for the off-Linux own-name window may refuse it
#: under: that re-entry is there for the host it dials, not for what else it runs.
_DIAL_RULES = frozenset({"sandbox-escape-ssh-self", "sandbox-escape-git-tar-self"})


def _reenter_floors(
    command: str, *, alias: "str | None" = None, literal: bool = False, dial_only: bool = False
) -> bool:
    """True if the argv-floor dispatcher refuses *command*, which this git/tar command runs.

    *command* is a whole command line a git or tar invocation hands to a shell or
    runs as its transport (a command value), or the git invocation an invoked
    ordinary alias becomes.  It is read by the SAME dispatcher ``is_denied`` runs
    on an agent's whole command (``deny_gate._reentered_floor_hit``: every
    self-protection argv floor, row-backed ones only while the operator's row set
    enables them, the hit reported under the inner row's own id), so a floor added
    there reads carried commands too.  Re-entry is bounded by the ssh
    floor's named-body expansion limit, ``_FUNCTION_BIND_CAP``: a chain deeper
    than that, an alias name already expanded on this chain (*alias*) or a
    command text already re-entered on it is a loop git itself would reject, and
    is refused (fail closed), as is a dispatcher that raises on the command.
    Within a read (``_READ_MEMO``) a command no floor refused is not re-entered
    again on the same chain, and a read that has read more than
    ``_CARRIED_READ_CHAR_BUDGET`` characters of carried commands is refused
    (fail closed).  Only a refusal-free answer is kept: a refusal reports the
    inner row's hit (``_reentered_floor_hit``), so it is always read afresh.
    A *literal* read, and every read nested in it, reads hosts with no DNS
    (``argv_floor_ssh._LITERAL_HOSTS``).  A *dial_only* read counts only a refusal
    under ``_DIAL_RULES``.
    """
    state = _REENTRY_CHAIN.get()
    depth, aliases, commands = state
    literal = literal or _LITERAL_HOSTS.get()
    if depth >= _FUNCTION_BIND_CAP or command in commands:
        return True
    if alias is not None:
        if alias in aliases:
            return True
        aliases = aliases | {alias}
    memo = _READ_MEMO.get()
    key = ("reentry", command, alias, state, literal, dial_only)
    if memo is not None:
        if key in memo:
            return False
        spent = memo.get(("carried-chars",), 0) + len(command)
        memo[("carried-chars",)] = spent
        if spent > _CARRIED_READ_CHAR_BUDGET:
            return True
    from .deny_gate import _reentered_floor_hit

    chain = _REENTRY_CHAIN.set((depth + 1, aliases, commands | {command}))
    hosts = _LITERAL_HOSTS.set(literal)
    try:
        rules = _DIAL_RULES if dial_only else None
        refused = _reentered_floor_hit(command, rules=rules) is not None
    except Exception:  # incl. RecursionError: an unreadable carried command
        return True
    finally:
        _REENTRY_CHAIN.reset(chain)
        _LITERAL_HOSTS.reset(hosts)
    if not refused and memo is not None:
        memo[key] = False
    return refused


def _env_for_reentry(env: "dict[str, list[str]]", *referencing: str) -> "dict[str, list[str]]":
    """*env* cut to the names a re-entered command can actually read.

    A rebuilt alias command or a carried command line re-enters the whole
    dispatcher as text, so the environment leading it is re-parsed on every
    re-entry.  Only a variable that STEERS a transport -- the ``GIT_SSH*``
    commands, the editor and pager commands git runs, the numbered and
    ``GIT_CONFIG_PARAMETERS`` git config, tar's ``TAR_OPTIONS``/``TAPE`` -- or a
    variable the command NAMES (``$VAR`` or a ``--config-env`` target, found by
    its lower-cased name in *referencing*) can change a self-dial verdict.  An
    unreferenced ordinary export (a ``PATH``-like value) cannot, so dropping it
    keeps every real self-dial while bounding the work: a large unrelated
    ``export`` is not re-parsed once per alias (the ~27 s nine-alias worst case).
    """
    haystack = " ".join(referencing).lower()
    return {
        name: values
        for name, values in env.items()
        if name in _GIT_SSH_ENV_NAMES
        or name in _GIT_COMMAND_ENV_NAMES
        or name in ("git_config_parameters", "git_config_count", "tar_options", "tape")
        or name.startswith(("git_config_key_", "git_config_value_"))
        or name in haystack
    }


def _child_config_parameters(
    overrides: "Iterable[tuple[str, str]]", env: "dict[str, list[str]]"
) -> "tuple[str, ...]":
    """The sq-quoted ``GIT_CONFIG_PARAMETERS`` entries git hands a child, one per value.

    The values under each ``--config-env`` name are de-quoted once per call
    (*values*), and within a read (``_READ_MEMO``) the entries are kept per
    override list and those values, so the many git commands one exported
    numbered config reaches build its keys-by-values product once, not once each.
    """
    overrides = tuple(overrides)
    values: "dict[tuple[object, ...], Any]" = {}
    entries = [_config_entries(option, config, env, values) for option, config in overrides]
    memo = _READ_MEMO.get()
    key = ("child-parameters", overrides, tuple((k, tuple(v)) for k, v in values.items()))
    if memo is not None and key in memo:
        kept: "tuple[str, ...]" = memo[key]
        return kept
    carried = tuple(
        shlex.quote(entry[0] + "=" + value)
        for entry in entries
        if entry is not None
        for value in entry[1]
    )
    if memo is not None:
        memo[key] = carried
    return carried
