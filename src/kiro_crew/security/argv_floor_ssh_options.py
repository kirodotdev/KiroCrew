"""The ssh-family option grammar the ssh self-target floor reads an argv with.

Split out of ``argv_floor_ssh`` to keep that file under the 1,600-line working target. This
module holds which option letters take a value per verb, which ``-o`` keys route the
connection or run a local command, the readers that ask whether a ProxyJump chain, a
remote-forward spec or a ProxyCommand-style value dials this host, and the two rsync
environment variables whose value rsync runs as a command. A new ssh-family option goes
here.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the host verdicts
in ``argv_floor_hosts`` and the operand reader in ``argv_floor_ssh_operand``, both below it;
``argv_floor_ssh`` re-exports these names, so every caller keeps importing them from there.
"""

from __future__ import annotations

import re

from .argv_floor_hosts import _host_is_self
from .argv_floor_ssh_operand import _operand_targets_self

# ssh options whose VALUE is a forward/bind spec or a login name, not a
# destination this process connects to from here (lowered text collapses
# ``-L``/``-l`` and ``-W``/``-w``): ``-L``/``-R``/``-D``/``-W`` forward specs
# name listen addresses and far-side hops, ``-b`` a local bind address, and
# ``-l`` a login name.  Every value except ``-R``'s is exempt from the
# fail-closed operand check — ``ssh -L 127.0.0.1:8080:db:5432 far-host`` is
# the recommended way to reach a remote service and must stay allowed.  The
# ``-R`` destination is dialed FROM HERE, so its spec IS checked
# (``_remote_forward_value_targets_self``); ``-J`` deliberately stays checked
# too: the jump connection originates from THIS machine.
_SSH_FORWARD_OPT_LETTERS: frozenset[str] = frozenset("lrdwb")


# ssh_config keywords that SET the destination.  ``-o hostname=…`` rewrites
# the host the positional operand merely aliases, and ``-o proxyjump=…``
# opens a connection of its own — so a self value in either is a self
# connection regardless of the operand.  Generic ``opt=value`` spellings
# (rsync ``--exclude=localhost``) name data, not a destination.
_SSH_ROUTING_OPTION_KEYS: tuple[str, ...] = ("hostname", "proxyjump")


# ssh_config keywords whose VALUE is a command line ssh runs LOCALLY, not a
# host.  ``-o proxycommand="ssh localhost x"`` and ``-o localcommand=…`` both
# exec their value on THIS machine, so a value that itself opens a channel to
# this host is a self connection; ``-o knownhostscommand=…`` likewise runs its
# value locally (to print known_hosts lines), so it is scanned the same way.
# scp/sftp forward ``-o`` to ssh, so the same hole reaches them.  The value is
# checked by recursing the whole floor on it.
_SSH_COMMAND_OPTION_KEYS: tuple[str, ...] = ("proxycommand", "localcommand", "knownhostscommand")


# OpenSSH's valueless short flags, case-folded (the floor lowercases the whole
# command line once at entry).  getopt lets these BUNDLE in front of an option
# letter -- ``-voHostname=x`` is ``-v`` + ``-o Hostname=x`` -- so a glued
# ``o``/``j`` is still the option letter after this prefix.  Value-taking
# letters (``-l``, ``-p``, ...) are NOT here: they consume the rest of the
# token as their argument.  A folded twin whose uppercase takes a value
# (``-Q``, ``-M``) can only ADD a denial of a spelling ssh itself rejects,
# never an allow.
_SSH_VALUELESS_SHORT_FLAGS = "1246acfgkmnqstvxy"


# Case-folded option letters that CONSUME the next token as their value, PER
# VERB.  The walk itself stays table-free and fail-closed -- these
# sets only decide whether the token AFTER an option keeps HOST POSITION and
# whether it consumes the ssh/sftp positional slot.  The source is case-folded,
# so where upper and lower case disagree on valueness the letter is IN the
# set, i.e. treated as VALUE-TAKING: a value token mistaken for the positional
# CONSUMES the slot and the real host after it is never checked at all
# (``sftp -R 64 localhost``), while a host token mistaken for a value leaves
# the slot pending, so every later token still gets the full checks --
# over-checking is this floor's safe direction.  (Treating such a letter as
# valueless and betting that "the DNS layer still covers a host after it" does
# not survive the consumption path.)  scp/rsync have no positional slot in
# this walk, so they need no entry.
_VERB_VALUE_TAKING_OPT_LETTERS: "dict[str, frozenset[str]]" = {
    "ssh": frozenset("bcdefijlmopqrsw"),
    "sftp": frozenset("bcdfijloprsx"),
}


# Folded letters whose two cases DISAGREE on valueness: the letter
# stays in the value set above (so the slot is not consumed by mistake), but
# the swallowed token ALSO keeps full host-position checks — both candidate
# destinations are over-checked, this floor's safe direction.  ssh: c/C, f/F,
# m/M, q/Q, s/S.  sftp: c/C, f/F, p/P, r/R.
_VERB_FOLD_AMBIGUOUS_OPT_LETTERS: "dict[str, frozenset[str]]" = {
    "ssh": frozenset("cfmqs"),
    "sftp": frozenset("cfpr"),
}


def _proxyjump_value_targets_self(value: str) -> bool:
    """True if any hop in a ProxyJump chain names this host.

    A ProxyJump value is a COMMA-SEPARATED chain (``localhost,far``); ssh dials
    the first hop directly from HERE, so a self-host anywhere in the chain is a
    self dial.  Each hop is checked (fail-closed): over-blocking a later hop is
    the safe direction, and it keeps this simple.  The WHOLE value is checked
    too (round-10): a brace alternation's own comma (``local{h,}ost``) is torn
    by the hop split, and only the unsplit spelling resolves back to the word
    bash glues together.
    """
    if _operand_targets_self(value):
        return True
    return any(_operand_targets_self(hop) for hop in value.split(","))


def _remote_forward_value_targets_self(value: str) -> bool:
    """True if a remote-forward (``-R`` / RemoteForward) spec dials THIS host.

    ``-R`` is the one forward whose DESTINATION is dialed FROM HERE: the far
    sshd listens, and each accepted connection is handed back for THIS client
    to connect to ``host:hostport`` locally -- so ``-R 2222:localhost:22``
    gives remote users the local unsandboxed sshd.  Branch table for
    ``_SSH_FORWARD_OPT_LETTERS`` (the others stay exempt): ``-L``/``-D``
    destinations are dialed from the FAR side (its loopback is the far
    machine), ``-w`` names tun devices, ``-b`` a local source bind -- none
    dials a destination from here.  Spec shapes, colon-split OUTSIDE
    brackets: ``[bind:]port:host:hostport`` (3-4 fields) checks the host
    field as a connection target (DNS-classified like any host value);
    ``[bind:]port`` (1-2 fields) is reverse-SOCKS, where the REMOTE chooses
    every local dial destination -- loopback included -- so it fails closed.
    The config spelling ``RemoteForward listen dest`` is whitespace-joined
    onto ``:`` first, which reduces it to the same shape.
    """
    spec = ":".join(value.strip().strip("\"'").split())
    fields: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(spec):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0:
            fields.append(spec[start:i])
            start = i + 1
    fields.append(spec[start:])
    if len(fields) <= 2:
        return True
    dest = fields[-2].strip().strip("[]")
    return bool(dest) and _operand_targets_self(dest)


def _command_value_names_self_endpoint(value: str) -> bool:
    """True if a ProxyCommand-style value names a LITERAL self endpoint.

    The value is a local command line whose network endpoint decides where
    the outer session lands (round-26): ``nc 127.0.0.1 22`` relays the whole
    session to the local sshd with no ssh-family verb for the recursion to
    see.  Each whitespace word is checked as a connection operand, and its
    bracketed groups and separator-split fragments, all LITERALLY (``dns=False``,
    ``dns_fallback=False``), so option words like ``-connect``, socat's ``TCP``
    address prefix or an unresolved proxy (``-x proxy.example.com:3128``) cannot
    fail closed, and a resolvable alias inside a transport (``nc myalias 22``,
    ``-connect myalias:22``) stays the documented alias residual the interim
    tier does not close.
    """
    for word in value.split():
        stripped = word.strip("\"'")
        if not stripped or stripped.startswith("-"):
            continue
        if _operand_targets_self(stripped, host_position=False, dns=False):
            return True
        for group in re.findall(r"\[([^\]]*)\]", stripped):
            if _host_is_self(group, dns_fallback=False):
                return True
        without_brackets = re.sub(r"\[[^\]]*\]", "", stripped)
        for frag in re.split(r"[:=,]", without_brackets):
            if frag and _host_is_self(frag, dns_fallback=False):
                return True
    return False


# rsync execs TWO env-var command values FROM HERE: ``RSYNC_RSH`` (its remote
# shell, exactly as ``-e``/``--rsh``) and ``RSYNC_CONNECT_PROG`` (its
# daemon-mode proxy for reaching ``rsync://`` / ``host::module``
# destinations).  A LEADING assignment (``RSYNC_RSH='ssh localhost' rsync …``)
# rides BEFORE the verb, where the operand walk in ``_is_ssh_to_self`` never
# sees it.  The captured value is a command line rsync execs FROM HERE, so it
# recurses the floor.  Tokens reach the walk lowercased; IGNORECASE keeps the
# match robust regardless.  The remote-shell env vars of OTHER verbs
# (``GIT_SSH_COMMAND`` and the like) stay a documented residual, deliberately
# out of this floor's scope.
_RSYNC_RSH_ASSIGN_RE = re.compile(r"^(rsync_rsh|rsync_connect_prog)=(.+)$", re.IGNORECASE)


def _rsync_rsh_assignment(stripped_tok: str) -> "tuple[str, str] | None":
    """``(name, value)`` of a ``RSYNC_RSH=`` / ``RSYNC_CONNECT_PROG=`` word, else None."""
    assign = _RSYNC_RSH_ASSIGN_RE.match(stripped_tok)
    if assign is None:
        return None
    return assign.group(1), assign.group(2).strip("\"'")


def _is_rsync_rsh_name(name: str) -> bool:
    """True for the two rsync env names whose bare ``export`` the walk models."""
    return name in ("rsync_rsh", "rsync_connect_prog")
