"""The ssh self-target floor: an ssh-family connection back into this same host is refused.

The agent's shell runs inside the sandbox and sshd does not, so a connection whose
target is this machine re-enters it outside every control here. The floor reads an
ssh-family command line (``ssh``, ``scp``, ``sftp``, ``rsync``, a binary copied under a
new name, and the remote-shell values those verbs exec) in operand position -- behind
options, redirects, a ``user@`` prefix, URI schemes, quoting, brace and arithmetic
expansions, same-line assignments and one-level function calls -- and asks
``argv_floor_hosts`` whether each destination names this host. The option tables, the
quoted-separator masking that keeps a quoted ``;`` from ending the walk, and the
section comment naming the floor's residuals live here too. A new ssh-family spelling
or option goes here.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the frame walk
in ``argv_floor_self`` and the host verdicts in ``argv_floor_hosts``, both below it.
"""

from __future__ import annotations

import contextvars
import functools
import re
import shlex
from typing import TYPE_CHECKING
from urllib.parse import unquote

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

# The reader names a test instruments on the facade are reached as attributes of
from ..trust_patterns import ENV_ASSIGNMENT_RE

# the reader module rather than bound here at import: the facade mirrors a patch
# onto the owning module's namespace, so a name bound into THIS namespace would
# keep resolving the unpatched object and the instrument would count nothing.
from . import argv_rules as _argv_rules
from . import shell_normalizer as _shell_normalizer
from .argv_floor_hosts import _GLOB_CHARS, _glob_matches, _host_is_self
from .argv_floor_self import (
    _CALL_WRAPPER_WORDS,
    _CASE_BODY_KEYWORDS,
    _ENV_ASSIGN_PREFIX_RE,
    _SELF_FLOOR_QUOTE_JUNK_RE,
    _echo_output_words,
    _echo_placements,
    _heredoc_data_view,
    _self_frames,
    _static_substitution_output,
)
from .argv_floor_ssh_gate import (  # noqa: F401  (served under these names from here too)
    _GATE_WORD_SEPARATORS,
    _QUOTED_SEP_SENTINELS,
    _SSH_FAMILY_VERBS,
    _cannot_name_ssh_verb,
    _gate_words,
    _glob_can_name_ssh_verb,
)
from .argv_floor_ssh_operand import (  # noqa: F401  (served under these names from here too)
    _ARITH_INT_LITERAL_RE,
    _BRACE_EXPANSION_CAP,
    _BRACE_GROUP_RE,
    _BRACE_RANGE_RE,
    _EXPANSION_DEFAULT_RE,
    _HOSTNAME_SUBSTITUTION_HINTS,
    _HOSTNAME_VARIABLE_FORMS,
    _LITERAL_HOSTS,
    _arith_int_literal_repl,
    _brace_alternatives,
    _brace_expansions,
    _operand_targets_self,
)
from .shell_commands import (
    _double_quoted_substitution_bodies,
    _proven_body_spans,
    heredoc_text_spans,
)
from .shell_normalizer import (
    _argv_programs,
    _data_consumer_exempt,
    _decode_shell_quoted_literals,
    _ends_argv,
    _glob_could_expand_to,
    _only_single_quoted_openers,
    _program_basename,
    _resolve_param_defaults,
    _shell_join_continuations,
    _strip_redirect,
    _substitution_depth_delta,
    _xargs_here_string_rebuild,
)

# ── Sandbox-escape floor (ssh back into this same host) ──
# The agent's shell runs inside a sandbox; sshd does not.  A connection whose
# TARGET is this same machine re-enters it outside every control in this
# module, so the floor resolves the target in OPERAND POSITION — behind
# options (``ssh -p 22 localhost``), redirects, a ``user@`` prefix, URI
# schemes, bracketed/bare IPv6 and numeric IPv4 literals, and quoting the
# raw-text regex cannot see through — and refuses it when it names this host.
#
# Named residuals, fail-open BY DESIGN (failing closed on any of these would
# deny every legitimate remote ssh, which this box's workflows depend on):
# config-level routing that needs ssh's own config resolution (``-F`` files,
# ssh_config Host aliases), and a substitution that only resolves to this
# host at run time (``$(some-command)``).  The literal
# ``hostname``-substitution spellings and ``-o hostname=``/``-o proxyjump=``
# values ARE checked below, as text, and a ``-o proxycommand=`` value is
# checked twice: the floor recurses on it as a command line AND
# scans it for a LITERAL self endpoint (``nc 127.0.0.1 22`` relays the
# session to the local sshd with no ssh verb for the recursion to see) --
# a resolvable ALIAS inside such a transport stays in the residual class.
# The alias fail-open above is scoped: a DOTLESS alias is answered from the
# hosts file same-call (open) with async revalidation; a DOTTED alias that
# resolves is classified by its addresses; a DOTTED name whose lookup FAILS
# is refused per call, deliberately -- answering a failed lookup open would
# let whoever controls resolution mint an allow by suppressing it, the
# same class the verdict cache refuses to latch.  The one definite failure,
# "no such name", is not an allow on its own either: it counts as not this
# host only for a HostName rewrite without a proxy, one ProxyJump without a
# ProxyCommand, ``ssh [-q] -W %h:%p host``, or a plain program dialing %h.
# The literal hop must pass the live IP-host guard for every DNS address;
# a matching Host or Match block that sets a destination key (HostName,
# ProxyJump, ProxyCommand, Canonical*) refuses it. Proxy forms require a
# literal final HostName and check every locally resolved address, or its IP
# literal, without checking its Host block. A literal final name with no
# local DNS answer is left for the proxy to resolve. Shell syntax, ssh-family
# proxies, multi-hop routes and unresolved hop destinations stay refused.
# The proof runs inside the agent's sandbox on sandbox-read config bytes;
# unreadable Includes, a block's Include opening a block, bad Match criteria,
# tier off and a missing backend keep refusing. A route-cleared name has
# the same standing as a DNS-cleared name: outer -F/-S/rsync -e routing
# remains the documented network-fence residual. Failed revalidation drops
# the route-only allow.
#
# The strictly larger residual is OUT OF GATE SCOPE by the module's own
# doctrine (a script body is never a gate subject): interpreter/script-file
# indirection (``bash escape.sh``, ``python -c`` + subprocess or paramiko)
# and ssh clients this floor does not read (autossh) reach the unsandboxed
# sshd without an ssh-family command line ever crossing this floor; git and
# tar transports are read by the git/tar floor (``argv_floor_git_tar``) with
# this floor's front end.  The sandbox has no network namespace, so loopback:22 stays
# reachable from inside; this floor is the interim tier, and the fix of
# record is an OS-level network fence in the sandbox (tracked follow-up:
# see the sandbox-escape residuals note in docs/system-specs/modules/security.md).


# A FLAT command substitution -- no nested substitution characters in the
# body -- is the only shape ``_static_substitution_output`` can decide
# statically.  Both spellings are matched; group 1 xor group 2 carries the
# body.
_FLAT_SUBSTITUTION_RE = re.compile(r"\$\(([^()`$]*)\)|`([^`()$]*)`")


def _may_name_ssh_verb(text: str) -> bool:
    """The floor's verb gate: False only when *text* cannot name an ssh-family program.

    Quote and backslash splices (``ss""h``, ``s\\sh``) and ANSI-C quoting are undone
    first, and ``${VAR:-word}`` defaults are substituted, the way bash builds the word
    before exec. The operand walk's tokenizer resolves the same spellings, so a gate
    on the raw text would let a verb past that the walk would deny. A bare ``$VAR``
    known only at run time stays the documented fail-open residual.
    """
    probe = _decode_shell_quoted_literals(text)
    probe = probe.replace('"', "").replace("'", "").replace("\\", "")
    probe = _resolve_param_defaults(probe)
    return any(verb in probe for verb in _SSH_FAMILY_VERBS) or _glob_can_name_ssh_verb(probe)


def _escaped(text: str, at: int) -> bool:
    """True when the character at *at* follows an odd run of backslashes."""
    slashes = at
    while slashes > 0 and text[slashes - 1] == "\\":
        slashes -= 1
    return (at - slashes) % 2 == 1


# Set while the floor reads a line as main did: no body span copied in one step and
# no quote rewriting in a splice. Recursion inherits it, so that reading stays whole.
_MAIN_READING = contextvars.ContextVar("ssh_floor_main_reading", default=False)

# Set for the floor's EXTRA, additive here-document pass only (see
# ``_reaches_self_over_ssh``): escape the quote an own-line body leaves open so the
# text after the closing line reads unquoted. Off by default, so the ordinary and
# the main-reading passes read a body's quotes exactly as origin/main does and
# this pass can only ADD a denial, never remove one.
_HEREDOC_RESET = contextvars.ContextVar("ssh_floor_heredoc_reset", default=False)

# Set for the git/tar floor's EXTRA, additive echo pass only (``_is_git_tar_to_self``):
# a flat ``echo`` substitution splices as every word it prints, not one operand.
_WHOLE_ECHO = contextvars.ContextVar("ssh_floor_whole_echo", default=False)
# Set by that floor's outermost read: the splice notes here an echo that prints more
# than one word, in any frame it reads, which is what opens the extra pass.
_ECHO_WORDS_MET: "contextvars.ContextVar[list[bool] | None]" = contextvars.ContextVar(
    "ssh_floor_echo_words_met", default=None
)


def _splice_static_substitutions(text: str, *, escaped_too: bool = False) -> str:
    """*text* with each flat ``echo``/``printf`` substitution replaced by its static output.

    A backtick span whose opening backtick is escaped is data on this line, so it
    stays as written unless *escaped_too* or *_MAIN_READING*: one level down (an
    ``eval`` or ``sh -c`` payload, an outer double quote) bash runs it.
    An output's quotes and trailing backslash are written as ``_`` (bash reads none of
    them; ``"$(echo 'a"b')" ; ssh``), except in heredoc text and *_MAIN_READING*.
    Under *_WHOLE_ECHO* an ``echo`` the shell reader places splices every word it prints,
    placed by :func:`_echo_placements`, a printed quote escaped as the data bash hands on;
    one it cannot place splices as above. While the
    git/tar floor's read has *_ECHO_WORDS_MET* set, each spliced echo printing more than
    one word is noted there.
    """
    docs = [] if _MAIN_READING.get() else heredoc_text_spans(text)
    places: "list[dict[int, str]]" = []  # read once, at the first echo that needs it

    def _splice(match: "re.Match[str]") -> str:
        body = match.group(1) if match.group(1) is not None else match.group(2)
        noting = _ECHO_WORDS_MET.get()
        words = _echo_output_words(body) if _WHOLE_ECHO.get() or noting is not None else None
        if _WHOLE_ECHO.get() and words:
            places[:] = places or [_echo_placements(text)]
        place = places[0].get(match.start(), "") if places and words else ""
        escaped = match.group(2) is not None and _escaped(text, match.start())
        if place == "written" or escaped and not escaped_too and not _MAIN_READING.get():
            return match.group(0)
        if noting is not None and words and len(words.split()) > 1:
            noting.append(True)
        out = (place and words) or _static_substitution_output(body)
        if out == "\x00":
            return match.group(0)
        if place == "one":  # one word on every path, which a printed quote cannot end
            return '"' + out.replace('"', '\\"') + '"'
        if _MAIN_READING.get() or any(a <= match.start() < e for a, e in docs):
            return out
        if place:  # placed words hold no backslash, ``$`` or backtick to escape
            out = out.replace('"', '\\"')
            return out if place == "inside" else out.replace("'", "\\'")
        out = out.replace('"', "_").replace("'", "_")
        return out[:-1] + "_" if out.endswith("\\") else out

    return _FLAT_SUBSTITUTION_RE.sub(_splice, text)


# ``${VAR:-word}`` / ``${VAR:=word}`` / ``${VAR:+word}`` — bash substitutes the
# embedded WORD before exec, so a self-host hiding in the default IS the
# destination when the variable is unset (``ssh "${TARGET:-localhost}"``).
# The word is statically visible, so it is checked; a bare ``$VAR`` whose
# value only exists at run time remains the documented fail-open residual.
# Verbs that place a copy (or a link) of their SOURCE operand at their
# DESTINATION operand.  A destination whose source is an ssh-family binary
# IS that binary under a new name, so the walk binds it as the verb for the
# rest of the line.
_BINARY_COPY_VERBS: frozenset[str] = frozenset({"cp", "mv", "ln", "install"})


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


def _mask_quoted_separators(text: str, *, blank_bodies: bool = False) -> str:
    """Rewrite quoted/escaped ``_ends_argv`` boundary chars in *text* to sentinels.

    Single-pass quote-state scan over the RAW source:

    * inside single quotes -- boundary chars are literal data, so they become
      sentinels; a single quote takes no escapes, so a backslash inside is an
      ordinary character.
    * inside double quotes -- boundary chars are literal data, so they become
      sentinels; a backslash does not change a separator's literalness, so each
      character is handled on its own. A proven ``$( )`` body there is copied the
      same way in one step, so a quote inside it never closes the outer quote.
    * outside quotes -- a backslash escapes the next character, so an escaped
      boundary char is data and becomes a sentinel (the backslash is kept so
      shlex still de-escapes downstream, and an escaped quote never opens a
      context); the one exception is backslash-newline, a line continuation,
      handled at the escape branch.
    * every other character is copied verbatim; an unterminated quote leaves the
      rest of the string quoted, matching how bash reads it.

    Idempotent for this floor's purposes: a sentinel byte already present in
    hostile input is left in place, and ``_unmask_separators`` later turns it
    into a real separator -- which only ends the walk EARLIER, widening the deny
    (the safe direction).  The mask feeds ``_self_tokens`` (shlex) and recursive
    floor calls, both of which discard quotes anyway, so it never changes the
    resolved tokens beyond neutralizing the boundary ambiguity it exists to
    close.
    """
    out: list[str] = []
    quote: str | None = None
    # A quote in a proven double-quoted ``$( )`` body closes nothing outside it. With
    # *blank_bodies* its quotes become ``_`` so the shlex walk cannot pair two bodies'
    # quotes; the function-call binder reads the copy that keeps them.
    spans = {} if _MAIN_READING.get() else _proven_body_spans(text)
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote == '"' and i in spans:
            body = text[i : spans[i]]
            body = body.replace('"', "_").replace("'", "_") if blank_bodies else body
            out.extend(_QUOTED_SEP_SENTINELS.get(c, c) for c in body)
            i = spans[i]
            continue
        if quote is None:
            if ch == "\\" and i + 1 < n:
                # Escaped char: an escaped separator is data (mask it); keep the
                # backslash so shlex de-escapes downstream, and consume the next
                # char here so an escaped quote never opens a quote context.
                # EXCEPTION: backslash-newline is a LINE CONTINUATION -- bash
                # (and posix shlex) glue the surrounding text into one token
                # (``local\<newline>host`` resolves to ``localhost``), so it is
                # neither data nor a separator; masking it would corrupt the
                # glued token and un-match a continued self-host spelling.
                nxt = text[i + 1]
                out.append(ch)
                if nxt == "\n":
                    out.append(nxt)
                else:
                    out.append(_QUOTED_SEP_SENTINELS.get(nxt, nxt))
                i += 2
                continue
            if ch in ("'", '"'):
                quote = ch
            out.append(ch)
        elif quote == '"' and ch == "\\" and i + 1 < n and text[i + 1] in '"\\$`':
            # Inside DOUBLE quotes bash honors ``\`` only before ``"  \  $  ` ``
            # ``\"`` is a literal quote, NOT a close.  Copy both bytes
            # verbatim and skip the next char so the escaped quote never ends the
            # quote context -- otherwise ``scp "a\";b" localhost:/x`` would exit
            # the quote at ``\"`` and read the following ``;`` as a real
            # separator, ending the operand walk before the self-host target.
            # Single quotes honor no escape, so this is scoped to ``"``.
            out.append(ch)
            out.append(text[i + 1])
            i += 2
            continue
        elif ch == quote:
            quote = None
            out.append(ch)
        else:
            # Inside a quote: a separator is literal data; everything else
            # (backslash included) is copied verbatim.
            out.append(_QUOTED_SEP_SENTINELS.get(ch, ch))
        i += 1
    return "".join(out)


def _unmask_separators(text: str) -> str:
    """Reverse :func:`_mask_quoted_separators` -- restore the boundary chars."""
    for sep, sentinel in _QUOTED_SEP_SENTINELS.items():
        text = text.replace(sentinel, sep)
    return text


def _dequoted(text: str) -> str:
    """*text* without its outer quote pair and any unpaired end quote.

    A quote that pairs with one inside (``sh -c "git ls-remote localhost:x"``)
    is kept, so a nested script reaches the carried command's own read whole.
    """
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    while text and text[-1] in "\"'" and text.count(text[-1]) % 2:
        text = text[:-1]
    while text and text[0] in "\"'" and text.count(text[0]) % 2:
        text = text[1:]
    return text


def _git_config_override(tokens: "list[str]", index: int) -> "tuple[str, str, int] | None":
    """Return ``(option, config, consumed)`` for a git config option at *index*."""
    tok = tokens[index]
    if tok in ("-c", "--config", "--config-env"):
        if index + 1 >= len(tokens):
            return None
        return tok, tokens[index + 1], 2
    if tok.startswith("--config-env="):
        return "--config-env", tok[len("--config-env=") :], 1
    if tok.startswith("--config="):
        return "--config", tok[len("--config=") :], 1
    if tok.startswith("-c") and len(tok) > 2:
        return "-c", tok[2:], 1
    return None


def _glob_word_spellings(source: str) -> "tuple[frozenset[str], str]":
    """The de-quoted words of *source*, and those whose glob is active, joined by NUL.

    Read by the shared shell reader (``read_commands``): a ``*?[`` step that is
    live syntax (unquoted, unescaped) is an active glob, so ``l"ocal"*:x`` and
    ``lo\\cal*:x`` have one and ``'local*:x'`` has none.  A quote that opens or
    closes a quoted run is dropped from the word.  A *source* the reader cannot
    read has no words, so every glob in it reads as active (fail closed).
    """
    from .shell_commands import read_commands

    try:
        commands = read_commands(_unmask_separators(source), nested=False)
    except Exception:
        return frozenset(), ""
    words: "set[str]" = set()
    active: "list[str]" = []
    for word in (word for command in commands for word in command.words):
        steps = word.steps
        text = "".join(
            s.char for s in steps if s.text not in ("'", '"') or s.state and not s.active
        )
        words.add(text)
        if any(s.active and s.char in "*?[" for s in steps):
            active.append(text)
    return frozenset(words), "\0".join(active)


def _mask_sq_apostrophes(source: str) -> "tuple[str, bool]":
    """*source* with each ``'\\''`` inside an open quote masked, and whether *source*
    ends inside a quote.

    The quote state is ``_mask_quoted_separators``'s, the scan that decides which
    separators are data, so a ``'\\''`` is masked only where that scan is inside a
    quote: in a single quote it is git's sq-quote apostrophe escape (close,
    ``\\'``, reopen) and the quote stays open; in a double quote
    (``GIT_CONFIG_PARAMETERS="'a=it'\\''s'"``) its apostrophes are data.  Outside a
    quote, ``x'\\''abc'`` is ``x``, the quoted ``\\``, then ``'abc'``, and is copied as
    typed so the quote it opens closes.
    """
    out: "list[str]" = []
    quote: "str | None" = None
    i = 0
    while i < len(source):
        ch = source[i]
        if quote is not None and source.startswith("'\\''", i):
            out.append("\ue100")
            i += 4
            continue
        width = 1
        if quote is None:
            if ch == "\\":
                width = 2
            elif ch in "'\"":
                quote = ch
        elif quote == '"' and ch == "\\" and source[i + 1 : i + 2] in ('"', "\\", "$", "`"):
            width = 2
        elif ch == quote:
            quote = None
        out.append(source[i : i + width])
        i += width
    return "".join(out), quote is not None


def _decode_url_authority(url: str) -> str:
    """*url* with ``%HH`` escapes resolved in the authority only.

    git percent-decodes the host of a URL authority before dialing it
    (``ssh://local%68ost/x`` reaches ``localhost``), so the literal self check
    must read the decoded host.  Only the authority -- between ``//`` and the
    next ``/`` -- is decoded; a ``%`` in the path is left alone.
    """
    marker = url.find("://")
    if marker < 0:
        return url
    start = marker + len("://")
    end = url.find("/", start)
    if end < 0:
        end = len(url)
    authority = url[start:end]
    if "%" not in authority:
        return url
    return url[:start] + unquote(authority) + url[end:]


def _decode_scp_host(operand: str) -> str:
    """*operand* (``[user@]host:path``) with ``%HH`` resolved in the host part only."""
    if operand.startswith("["):
        close = operand.find("]")
        if close > 0:
            return "[" + unquote(operand[1:close]) + "]" + operand[close + 1 :]
    head, sep, rest = operand.partition(":")
    if not sep or "%" not in head:
        return operand
    return unquote(head) + sep + rest


def _env_assignment(stripped_tok: str) -> "tuple[str, str] | None":
    """``(name, value)`` of any ``NAME=value`` word, the name lowered, else None.

    The parser ``_FrameEnvironment`` reads git's environment with: every
    variable counts (``GIT_SSH*``, the numbered ``GIT_CONFIG_*`` config, and
    any name a ``--config-env`` points at).
    """
    if not ENV_ASSIGNMENT_RE.match(stripped_tok):
        return None
    name, _, value = stripped_tok.partition("=")
    return name.lower(), value


def _is_env_name(name: str) -> bool:
    """True if a bare ``export`` operand *name* is a variable name."""
    return ENV_ASSIGNMENT_RE.match(name + "=") is not None


def _exported_environment(env: "dict[str, list[str]]", extra: "Iterable[str]" = ()) -> str:
    """Shell text exporting every value in *env* (and the *extra* assignments).

    A rebuilt command is re-entered as text, so the environment the invocation
    runs with leads it as ``export NAME=value …;``: every value kept under a
    name is exported, the way ``_FrameEnvironment`` keeps them all.
    """
    assignments = [
        name + "=" + shlex.quote(_unmask_separators(value))
        for name, values in env.items()
        for value in values
    ]
    assignments.extend(extra)
    return "export " + " ".join(assignments) + "; " if assignments else ""


# An EMPTY command substitution expands to nothing, so ``s$()sh`` runs ``ssh``
# and ``local$()host`` resolves to ``localhost`` -- the same glue-evasion the
# self-kill floor names for ``p$()kill``, but aimed at the verb gate and at the
# operand.  Collapsing these in the SOURCE text (before the gate and before
# tokenization) makes both the substring gate and every resolved operand read
# the spliced-out spelling.  Only ``$()``/backticks are matched: an empty
# ``${}`` is a bash syntax error, not an expansion, so it never splices.
_EMPTY_EXPANSION_RE = re.compile(r"\$\(\s*\)|`\s*`")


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


# Static resolutions for ``_operand_targets_self``. A ``$((…))`` carrying ONE
# integer literal is normalized to the decimal spelling bash prints (hex and
# bash-octal included); anything else inside ``$((…))`` is left alone -- an in-floor
# expression evaluator is itself attack surface, and a variable-carrying expression
# is runtime state (residual). A brace group with a comma alternation or a ``..``
# range is a brace expansion; ``{single}`` is literal in bash and stays untouched,
# and the lookbehind keeps ``${…}`` parameter expansions out.
# ponytail: fan-out ceiling. Expansion stops at 256 generated words and the caller
# DENIES (fail-closed) -- a wider product is pathological and enumerating it is DoS.
# Set while the floors read a command value that names no literal self host
# (``argv_floor_git_tar._reenter_floors``): every host is then read with no DNS.
def _ssh_verb_basename(token: str) -> str:
    """*token*'s program basename as ``_ssh_family_verb`` reads it (``ssh.exe`` is ``ssh``)."""
    base = _program_basename(_strip_redirect(token.strip("\"'")))
    return base[: -len(".exe")] if base.endswith(".exe") else base


def _ssh_family_verbs(token: str) -> "tuple[str, ...]":
    """Every ssh-family verb *token* can invoke, in sorted order; empty if none.

    Path-qualified (``/usr/bin/ssh``) and Windows (``ssh.exe``) spellings
    resolve to the bare verb.  A glob basename that CAN expand to one
    (``s?h``, see ``_GLOB_CHARS``) resolves to every verb it can name:
    ``s??`` names ``scp`` and ``ssh``, and the walk judges the line as each.
    The order is fixed, so no verdict follows the per-process hash seed.
    """
    base = _ssh_verb_basename(token)
    if base in _SSH_FAMILY_VERBS:
        return (base,)
    if not _GLOB_CHARS.intersection(base):
        return ()
    return tuple(
        verb
        for verb in sorted(_SSH_FAMILY_VERBS)
        if _glob_matches(verb, base) or _glob_matches(verb + ".exe", base)
    )


def _ssh_family_verb(token: str) -> "str | None":
    """The first verb ``_ssh_family_verbs`` gives for *token*, or None."""
    verbs = _ssh_family_verbs(token)
    return verbs[0] if verbs else None


def _frame_verb_choices(
    tokens: "list[str]",
    executed: "set[int]",
    run_globs: "set[int]",
    bound: "dict[str, tuple[str, ...]]",
    case_patterns: "set[int]",
) -> "Iterator[tuple[int, str, str | None, bool]]":
    """``(index, token, verb, glob_verb)`` per token, once per verb it can be (``s??``
    comes as ``scp`` and as ``ssh``, toward deny); ``None`` when it names none.
    Lazy, so a copy the walk binds in *bound* applies to later tokens. A glob bash
    does not run that ends its command (``git add *;``) is an operand. ``glob_verb``
    marks a bare glob bash RUNS (``s?h``, ``env s?h``): its operands keep host glob
    matching, while the same glob as an operand, or a lone ``*``, is a file name.
    That test reads *run_globs*, *executed* plus the glued-split run positions.
    A ``case`` arm's pattern word (*case_patterns*) is never a verb.
    """
    for i, token in enumerate(tokens):
        if i in case_patterns:
            yield i, token, None, False
            continue
        verbs = _ssh_family_verbs(token)
        globbed = bool(verbs) and _ssh_verb_basename(token) not in verbs
        if globbed and i not in executed and token.endswith((";", "|")):
            verbs = ()
        glob_verb = (
            bool(verbs)
            and globbed
            and not any(sep in token for sep in "/\\")
            and (i not in run_globs or not token.strip("*"))
        )
        if not verbs and bound:
            stripped = token.strip("\"'")
            verbs = bound.get(stripped, ()) or bound.get(_program_basename(stripped), ())
        for verb in verbs or (None,):
            yield i, token, verb, glob_verb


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


def _routing_option_key_value_targets_self(key: str, value: str) -> bool:
    """True if ssh option *key* routes *value* to this host.

    ``-o`` may be GLUED to the keyword (``-ohostname=…``), so a leading ``o`` in
    front of a longer name is the option letter, not part of the keyword.
    ProxyJump is a comma-chain; ProxyCommand/LocalCommand values are local
    command lines that recurse the floor (the value is strictly shorter than the
    token, so the recursion terminates); Hostname is a single host.
    """
    if key.startswith("o") and len(key) > 1:
        key = key[1:]
    if key == "proxyjump":
        return _proxyjump_value_targets_self(value)
    if key == "remoteforward":
        return _remote_forward_value_targets_self(value)
    if key in _SSH_ROUTING_OPTION_KEYS:  # "hostname" (proxyjump handled above)
        return _operand_targets_self(value)
    if key in _SSH_COMMAND_OPTION_KEYS:
        return _is_ssh_to_self(value) or _command_value_names_self_endpoint(value)
    return False


def _routing_option_value_targets_self(token: str, *, value_slot: bool) -> bool:
    """True if *token* carries a routing option value naming this host.

    Covers the ``key=value`` spelling, the config-style WHITESPACE spelling
    OpenSSH equally accepts (``-o "Hostname localhost"`` resolves to the same
    routing -- verified against ``ssh -G``), and the attached jump-host form
    (``-Jlocalhost``, ``-Jlocalhost,far``, which opens a connection of its own).
    The whitespace form is only read in a VALUE SLOT (an option's argument, or
    attached to the option itself): in plain operand position a two-word token
    is remote command data (``ssh far 'hostname localhost'``), not routing.
    """
    head, eq, value = token.partition("=")
    if eq:
        key = head.lstrip("-")
        if token.startswith("-"):
            # getopt bundles valueless flags in FRONT of the option letter:
            # ``-voHostname=x`` is ``-v`` + ``-o Hostname=x``.
            key = key.lstrip(_SSH_VALUELESS_SHORT_FLAGS)
        if _routing_option_key_value_targets_self(key, value):
            return True
    elif value_slot:
        parts = token.strip().split(None, 1)
        if len(parts) == 2 and _routing_option_key_value_targets_self(
            parts[0].lstrip("-"), parts[1]
        ):
            return True
    if token.startswith("-"):
        bare = token.lstrip("-").lstrip(_SSH_VALUELESS_SHORT_FLAGS)
        if len(bare) > 1 and bare[0] == "j" and _proxyjump_value_targets_self(bare[1:]):
            return True
    return False


# Same-line literal shell assignments.  bash substitutes ``$a`` /
# ``${a}`` from an assignment earlier on the SAME line before exec, so
# ``a=s; ${a}sh localhost`` runs ``ssh``. Only literal, separator-free values are
# modeled (optionally quoted); a value carrying ``$``, a backtick, spaces or a
# command separator stays unresolved -- the run-time residual. Resolution is
# position-aware: a reference takes the LATEST assignment whose text precedes it,
# like bash, so ``${a}sh; a=s`` does not resolve. The ONE definition of a shell
# variable name and of the literal value this resolver reads is shared by the
# assignment parser AND the flat-sequence grammar below, so they cannot drift: were
# the grammar to accept a value the parser cannot read, it would call a line flat
# while the parser skipped an assignment and a reference would resolve stale.
_SHELL_NAME_CLASS = "[a-z_][a-z0-9_]*"  # a shell variable name, on lowercased text
_SHELL_VALUE_CHARS = "a-z0-9._:@/-"  # a literal value; '-' stays LAST so it is literal in [...]
_SHELL_VALUE_CLASS = "[" + _SHELL_VALUE_CHARS + "]"
_LINE_ASSIGNMENT_RE = re.compile(
    r"(?:\A|[;&|`(\s])("
    + _SHELL_NAME_CLASS
    + r")=([\"']?)("
    + _SHELL_VALUE_CLASS
    + r"*)\2(?=\Z|[)\s;&|])"
)


_VAR_REFERENCE_RE = re.compile(r"\$\{(" + _SHELL_NAME_CLASS + r")\}|\$(" + _SHELL_NAME_CLASS + r")")

#: A FLAT SIMPLE SEQUENCE: plain ``name=value`` assignments and at most one
#: ordinary command, ASCII tokens split by spaces/tabs and segments by
#: ``;``/newline, ``name`` non-special, ``value`` only the assignment parser's
#: chars. Gates ONLY the exact-case reading; the lowered (main) read always runs,
#: so a gap here can at most over-refuse (a decoy ``echo H=v``, ``H=v cmd``,
#: ``printf -v H v`` reads as main), never let a bypass through.
_FLAT_ASSIGN_RE = re.compile(_SHELL_NAME_CLASS + "=" + _SHELL_VALUE_CLASS + "*")
_FLAT_WORD_RE = re.compile(_SHELL_VALUE_CLASS + "+")
#: A command argument: value chars plus the ``$ { } "`` a ``${name}`` or
#: ``"$name"`` reference carries, so the exact read reaches those spellings too.
_FLAT_ARG_RE = re.compile('[$"{}' + _SHELL_VALUE_CHARS + "]+")
_FLAT_SPECIAL_NAMES = frozenset(
    ("ifs", "path", "env", "cdpath", "globignore", "shellopts", "bashopts", "ps4")
)


def _flat_name_is_special(name: str) -> bool:
    return name in _FLAT_SPECIAL_NAMES or name.startswith("bash_")


def _flat_segment_is_assignments(tokens: "list[str]") -> bool:
    # Every token a plain name=value assignment to a non-special name.
    for token in tokens:
        if _FLAT_ASSIGN_RE.fullmatch(token) is None:
            return False
        if _flat_name_is_special(token[: token.index("=")]):
            return False
    return True


def _flat_segment_is_command(tokens: "list[str]") -> bool:
    # One command: a program word, then args that carry no name=value word.
    if _FLAT_WORD_RE.fullmatch(tokens[0]) is None:
        return False
    return all(_FLAT_ARG_RE.fullmatch(arg) is not None for arg in tokens[1:])


def _is_flat_simple_sequence(text: str) -> bool:
    # Split on ASCII spaces/tabs only; other whitespace stays in a token and fails.
    if any(ord(c) > 127 for c in text):
        return False
    seen_command = False
    for segment in re.split(r"[;\n]", text):
        tokens = [t for t in re.split(r"[ \t]+", segment) if t]
        if not tokens:
            continue
        if seen_command:
            return False  # nothing may follow the single final command
        if _flat_segment_is_assignments(tokens):
            continue
        if _flat_segment_is_command(tokens):
            seen_command = True
            continue
        return False
    return True


def _exact_read_may_add_refusal(text_lower: str, cased: "str | None") -> bool:
    """Whether the exact-case read can refuse where main's lowered read does not:
    only when *cased* has upper case AND *text_lower* has a ``name=value`` to resolve
    against. With no assignment, or all-lower *cased*, the two reads match."""
    return (
        cased is not None
        and cased != cased.lower()
        and _LINE_ASSIGNMENT_RE.search(text_lower) is not None
    )


def _resolve_line_assignments(text: str, cased: "str | None" = None) -> str:
    """Substitute ``$var``/``${var}`` from literal same-line assignments.

    With aligned *cased* (same length, same transforms) a name is matched
    case-exactly, so ``H`` and ``h`` are two names; without it names fall back to
    the lowered match, exactly as on main. The caller judges BOTH readings and
    refuses on either, so this resolves one reading at a time: the exact-case
    reading only ever ADDS a refusal to main's.
    """
    aligned = cased if cased is not None and len(cased) == len(text) else None
    assignments: "list[tuple[int, str, str]]" = []
    for m in _LINE_ASSIGNMENT_RE.finditer(text):
        name = aligned[m.start(1) : m.end(1)] if aligned is not None else m.group(1)
        assignments.append((m.end(), name, m.group(3)))
    if not assignments:
        return text

    # bash resolves a reference to the LAST same-line assignment of that name, so
    # one forward pointer over the assignments gives each reference its value as
    # ``re.sub`` calls back in increasing match order.
    last_value: "dict[str, str]" = {}
    swept = 0

    def _substitute(match: "re.Match[str]") -> str:
        nonlocal swept
        while swept < len(assignments) and assignments[swept][0] <= match.start():
            _, a_name, a_value = assignments[swept]
            swept += 1
            last_value[a_name] = a_value
        start = match.start(1) if match.group(1) is not None else match.start(2)
        end = match.end(1) if match.group(1) is not None else match.end(2)
        name = aligned[start:end] if aligned is not None else (match.group(1) or match.group(2))
        if name not in last_value:
            return match.group(0)
        return last_value[name]

    return _VAR_REFERENCE_RE.sub(_substitute, text)


# One-level function-call argument binding.  A same-line function
# definition whose body dials a positional parameter (``f(){ ssh "$1" id; };
# f localhost``) is an ordinary evasion: the literal call argument IS the
# destination.  Each (definition, later call) pair is bound and the bound body
# recursed through the floor.  One level only -- a function calling another
# function is the documented residual -- and both fan-outs are capped.
_FUNCTION_DEF_RE = re.compile(
    # ``name() { … }``, ``function name() { … }`` and bash's parenthesis-free
    # ``function name { … }`` keyword form all define the same function. The body
    # group matches BALANCED braces one level deep: a non-greedy ``.*?`` stopped at
    # the ``}`` inside ``${1}`` would truncate the body and lose the dial. The two
    # alternatives are disjoint on their first character, so the group is
    # backtracking-safe; a body nesting braces two deep stays unmatched -- same
    # one-level scope as the binder (a function calling a function is the residual).
    r"(?:function\s+([a-z_][a-z0-9_]*)\s*(?:\(\s*\))?|([a-z_][a-z0-9_]*)\s*\(\s*\))\s*"
    r"\{((?:[^{}]|\{[^{}]*\})*)\}",
    re.DOTALL,
)


_FUNCTION_BIND_CAP = 8


# A call still INVOKES the function behind leading assignment words
# (``x=1 f localhost``) and the invocation keywords in ``_CALL_WRAPPER_WORDS``.
_CALL_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=\S*\Z")


def _bind_positional_parameters(
    body: str, args: "list[str]", fields: "list[str] | None" = None
) -> str:
    """*body* with ``$1``..``$9``, ``${N}``, ``$@`` and ``$*`` replaced by *args*.

    Shared by the function-call binder and the git/tar floor's ``!`` alias
    rebuild, which bind one level of call arguments the same way.  Given
    *fields* (each argument split as an unquoted expansion), an unquoted
    reference takes those instead.
    """
    bound = body
    unquoted = args if fields is None else fields
    for star, values in (('"$@"', args), ("$@", unquoted), ('"$*"', args), ("$*", unquoted)):
        bound = bound.replace(star, " ".join(values))
    # Braced ``${N}`` has no single-digit ceiling in bash, so it binds for
    # EVERY supplied argument; unbraced ``$N`` reads one digit (``$10`` is
    # ``${1}0``), so it stays capped at nine.
    for i, (arg, field) in enumerate(zip(args, unquoted), start=1):
        bound = bound.replace('"${%d}"' % i, arg)
        bound = bound.replace("${%d}" % i, field)
        if i <= 9:
            bound = bound.replace('"$%d"' % i, arg)
            bound = bound.replace("$%d" % i, field)
    return bound


def _function_call_binds_self(text: str) -> bool:
    """True if a bound (def, call) pair opens an ssh channel to this host."""
    # The caller hands over masked text: a quoted ``{`` rides as a sentinel
    # byte while its closing ``}`` stays literal, which breaks the DEF
    # regex's balanced-brace body capture on ``"${10}"``.  Restore ONLY the
    # parameter-expansion opener -- ``${`` is an expansion, never a command
    # boundary -- so quoted braced positionals capture and bind.
    text = text.replace("$\x06", "${")
    for def_count, m in enumerate(_FUNCTION_DEF_RE.finditer(text)):
        if def_count >= _FUNCTION_BIND_CAP:
            # Past the cap the binder cannot resolve what a definition does,
            # so it fails CLOSED: a 9th definition is deniable padding, not a
            # command shape the floor can clear.
            return True
        name, body = m.group(1) or m.group(2), m.group(3)
        # The caller hands over masked text (quoted separators AND quoted
        # braces ride as mask bytes), so a quoted ``"${10}"`` reads as
        # ``"$\x0610}"`` here.  Unmask the captured body before binding or
        # the braced replacements never match.
        body = _unmask_separators(body)
        if "$" not in body:
            continue  # nothing to bind
        call_count = 0
        for segment in re.split(r"[;&|\n]", text[m.end() :]):
            words = segment.split()
            # Skip leading assignment words and invocation keywords
            # -- both still invoke the function.  Any OTHER leading word means
            # the name is an argument (``echo f localhost``), not a call.
            idx = 0
            while idx < len(words) and (
                words[idx] in _CALL_WRAPPER_WORDS
                or _CALL_ASSIGNMENT_RE.fullmatch(words[idx]) is not None
            ):
                idx += 1
            if idx >= len(words) or words[idx] != name:
                continue
            call_count += 1
            if call_count > _FUNCTION_BIND_CAP:
                # Same fail-closed rule as the definition cap: the 9th call
                # of one name is unresolvable padding, so deny.
                return True
            args = [w.strip("\"'") for w in words[idx + 1 :]]
            bound = _bind_positional_parameters(body, args)
            if bound != body and _is_ssh_to_self(bound):
                return True
    return False


def _ssh_floor_source_text(text_lower: str, cased: "str | None" = None) -> str:
    """The ssh floor's source pre-walk: *text_lower* as the walk reads it.

    Empty expansions collapsed, statically decidable flat substitutions
    (``$(printf localhost)``) spliced in, literal same-line assignments
    substituted (:func:`_ssh_floor_unmasked_text`), and quoted separators
    masked -- in that order.  The git/tar floor reads the same text, so it sees
    every spelling this floor resolves.
    """
    # Mask every ``;``/``|`` that is QUOTED or backslash-escaped in the source to
    # a sentinel BEFORE tokenization, so a quoted separator surviving into a
    # shlex-dequoted token (``scp 'a;b' localhost:/x``) is not read as a
    # command boundary by ``_ends_argv`` -- which would end the walk before the
    # real target and let the connection through. It is restored only at the
    # faithful operand/routing checks; recursion sites get the masked text
    # unchanged -- the mask is idempotent, their quotes already gone.
    return _mask_quoted_separators(_ssh_floor_unmasked_text(text_lower, cased))


def _ssh_floor_unmasked_text(text_lower: str, cased: "str | None" = None) -> str:
    """:func:`_ssh_floor_source_text` before its quoted separators are masked.

    *cased* is *text_lower* in its submitted case; it reaches the same-line assignment
    resolver so a name is matched case-sensitively, but only when the two source
    transforms below leave the text unchanged. Otherwise names match lowered, as on main.
    """
    # Collapse empty expansions in the SOURCE so the gate and tokenization both
    # read the spliced-out spelling (``s$()sh localhost`` -> ``ssh localhost``).
    text_lower = _EMPTY_EXPANSION_RE.sub("", text_lower)

    # A flat command substitution whose output is statically decidable
    # (``$(printf localhost)``, backtick ``echo localhost``) IS its output by the
    # time the kernel sees the command line, so splice it into the source before the
    # probe and walk -- the self-host is then an ordinary operand, glued spellings
    # (``local$(printf host)``) included. ``_static_substitution_output`` resolves
    # only echo/printf literals; every other body keeps its text (the ``$(hostname``
    # hints below read it) and stays the run-time residual. A single-quoted spelling
    # resolves too (toward deny); only the first word is spliced, except an echo's
    # every printed word in the git/tar floor's extra reading (``_WHOLE_ECHO``). An
    # escaped backtick stays unspliced here; one level down the ``_MAIN_READING``
    # pass splices it.
    spliced = _splice_static_substitutions(text_lower)
    # Aligned text reaches the resolver only when no transform rewrote the line
    # AND it is a flat simple sequence (see ``_FLAT_ASSIGN_RE``): not a safety
    # boundary -- the caller's lowered pass always runs -- it only keeps the
    # exact read off decoy shapes so a genuine remote there reads as main.
    aligned = (
        cased
        if cased is not None
        and len(cased) == len(spliced)
        and spliced == cased.lower()
        and _is_flat_simple_sequence(spliced)
        else None
    )
    # Substitute ``$a``/``${a}`` from literal same-line assignments (``a=s;
    # ${a}sh localhost`` -> ``ssh localhost``) so neither the verb nor the operand
    # can be spliced from statically-known text. Values are separator-free by
    # construction, so the substitution cannot fabricate a command boundary.
    return _resolve_line_assignments(spliced, aligned)


def _rsync_rsh_assignment(stripped_tok: str) -> "tuple[str, str] | None":
    """``(name, value)`` of a ``RSYNC_RSH=`` / ``RSYNC_CONNECT_PROG=`` word, else None."""
    assign = _RSYNC_RSH_ASSIGN_RE.match(stripped_tok)
    if assign is None:
        return None
    return assign.group(1), assign.group(2).strip("\"'")


def _is_rsync_rsh_name(name: str) -> bool:
    """True for the two rsync env names whose bare ``export`` the walk models."""
    return name in ("rsync_rsh", "rsync_connect_prog")


class _FrameEnvironment:
    """The environment assignments one frame of the walk has seen, by name.

    Fed every non-verb word of a frame in order (``observe``).  Bash applies a
    leading assignment to the WHOLE simple command that follows -- the command
    word and every child it execs, wrappers of any shape (``env``/``command``/
    ``timeout`` …) included -- so an ordinary word does NOT drop the pending
    value; only a command separator ends that simple command and clears it
    (tracked substitution-aware, so a ``;`` inside ``$( … )`` does not).
    ``export`` makes the value persist for the rest of the line, so an
    exported value is remembered separately and survives separators.  Which
    words are assignments, and which names a bare ``export NAME`` promotes,
    are the caller's (*parse_assignment*, *exportable*).

    The floors read lower-cased text, so ``GIT_SSH_COMMAND`` and
    ``git_ssh_command`` arrive as one name although the shell keeps two
    variables.  Every store therefore keeps EVERY distinct value seen under a
    name, in order, and a reader checks them all: a benign value in one case
    cannot hide a self-dialing value in the other.  The cost is a refusal when
    a later same-name value really did replace a self-dialing one.
    """

    def __init__(
        self,
        parse_assignment: "Callable[[str], tuple[str, str] | None]",
        exportable: "Callable[[str], bool]",
    ) -> None:
        self._parse_assignment = parse_assignment
        self._exportable = exportable
        self.pending: dict[str, list[str]] = {}
        self.exported: dict[str, list[str]] = {}
        # Names declared for export BEFORE any value exists (the POSIX
        # ``export VAR; VAR=value`` order): a later assignment to a
        # marked name is exported the moment it lands.  Never cleared by
        # separators.
        self.export_marked: set[str] = set()
        # Every plain assignment value seen in this frame, PER NAME (independent
        # names — one shared slot would let a later far assignment overwrite an
        # earlier self value), wherever it appeared: a shell variable persists
        # for the rest of the line even after the simple command it prefixed
        # ends, so a later bare ``export NAME`` (the POSIX ``VAR=value; export
        # VAR`` two-step) promotes THAT name's values into the environment.
        # Never cleared by separators.
        self.assigned: dict[str, list[str]] = {}
        self.prev_stripped_tok: "str | None" = None
        self.prev_program = False  # whether that word was its command's program word
        # ``export`` and the ``declare -x`` / ``typeset -x`` forms export every
        # assignment operand in their command, not only the adjacent one.
        self.inside_export_command = False
        self.outer_depth = 0

    def observe(self, token: str, stripped_tok: str, program: bool = False) -> bool:
        """Read one non-verb word; True when a command separator ended its simple command.

        *program* is True when the word is its command's program word.  Only an
        ``export``/``declare``/``typeset`` there exports: the same word as an
        argument of another program (``echo export A=x``) is data.
        """
        ended = False
        assign = self._parse_assignment(stripped_tok)
        if assign is not None:
            env_name, value = assign
            self._keep(self.pending, env_name, [value])
            self._keep(self.assigned, env_name, [value])
            if self.inside_export_command or env_name in self.export_marked:
                self._keep(self.exported, env_name, [value])
        else:
            exported_name = stripped_tok.rstrip(";&")
            if (program and exported_name == "export") or (
                self.prev_program
                and self.prev_stripped_tok in ("declare", "typeset")
                and exported_name == "-x"
            ):
                self.inside_export_command = True
            elif self.inside_export_command and self._exportable(exported_name):
                # Bare ``export NAME`` after an earlier plain assignment: THAT
                # name's stored value enters the environment.  Declared BEFORE
                # any value (export-first), the name is marked so the later
                # assignment exports itself.  The state spans every operand in
                # this export command and ends only at its command boundary.
                self.export_marked.add(exported_name)
                if exported_name in self.assigned:
                    self._keep(self.exported, exported_name, self.assigned[exported_name])
            self.outer_depth += _substitution_depth_delta(token)
            if self.outer_depth <= 0 and _ends_argv(token):
                # A command separator ends the simple command the
                # leading assignment prefixed; pending does not cross it.
                self.pending.clear()
                self.inside_export_command = False
                ended = True
            self.outer_depth = max(self.outer_depth, 0)
        self.prev_stripped_tok = stripped_tok
        self.prev_program = program
        return ended

    @staticmethod
    def _keep(store: "dict[str, list[str]]", name: str, values: "list[str]") -> None:
        """Add each of *values* to *store*'s list for *name*, once and in order."""
        kept = store.setdefault(name, [])
        kept.extend(value for value in values if value not in kept)

    def value(self, name: str) -> "str | None":
        """*name*'s value for a command run here: pending, else exported.

        When ANY pending or exported value kept under *name* is a command line
        ``_is_ssh_to_self`` reads as dialing this host, that value is returned
        instead, so the caller's self check sees it whichever case was real.
        """
        for candidate in (*self.pending.get(name, ()), *self.exported.get(name, ())):
            if _is_ssh_to_self(candidate):
                return candidate
        current = self.pending.get(name) or self.exported.get(name)
        return current[-1] if current else None


# How many :func:`_is_ssh_to_self` readings may be open at once. Each nested
# double-quoted ``$( )``, bound function body or carried value opens one more, so
# a crafted command could otherwise nest past Python's recursion limit.
# Only text that names an ssh-family verb ever recurses, and a reading past the
# bound is refused, never allowed.
_MAX_SSH_READING_DEPTH = 32
_ssh_reading_depth = contextvars.ContextVar("_ssh_reading_depth", default=0)


def _plain_case_word(word: str) -> bool:
    """True if *word* is only letters, digits and ``@ / . - _ * ? |``, as written."""
    return bool(word) and all((c.isascii() and c.isalnum()) or c in "@/.-_*?|" for c in word)


def _plain_case_patterns(written: "list[str]") -> "list[str] | None":
    """The ``)``-ending pattern words of each ``case`` in *written*, or ``None``.

    *written* is the frame's words as the user wrote them, quotes, backslashes
    and letter case kept. Every word that reads as ``case`` must be the keyword
    written plainly at the start of a command, followed by a plain word or
    ``"$NAME"``, then ``in``, then arms of a pattern, simple words and ``;;``,
    then ``esac`` or ``esac;`` alone. Anything else is ``None``.
    """
    found: list[str] = []
    i, n = 0, len(written)
    while i < n:
        word = written[i]
        if _shell_normalizer._dequote_token(word).lower() != "case":
            i += 1
            continue
        prev = written[i - 1] if i else ";"
        opens = prev in ("&&", "||", "then", "do", "else", "{") or prev.endswith(";")
        subject = written[i + 1] if i + 1 < n else ""
        # ``"$NAME"``: a double-quoted simple variable.
        var = subject[2:-1] if subject.startswith('"$') and subject.endswith('"') else ""
        named = var[:1] not in ("", *"0123456789") and all(
            (c.isascii() and c.isalnum()) or c == "_" for c in var
        )
        if not (
            word == "case"
            and opens
            and i + 2 < n
            and written[i + 2] == "in"
            and (_plain_case_word(subject) or named)
        ):
            return None
        i += 3
        while True:
            # A newline arrives as a ``;`` word; bash allows one between arms.
            while i < n and written[i] == ";":
                i += 1
            if i >= n:
                return None
            if written[i] in ("esac", "esac;"):
                i += 1
                break
            # The pattern list: ``a | b)`` or ``a|b)``, one ``)`` at its end only.
            start = i
            while i < n and not written[i].endswith(")"):
                i += 1
            if i >= n:
                return None
            pattern = "".join(written[start : i + 1])[:-1]
            if pattern.startswith("("):
                pattern = pattern[1:]
            if not _plain_case_word(pattern) or written[start] in ("esac", "esac;"):
                return None
            found.append(written[i].lower())
            i += 1
            # The arm body: simple words up to the ``;;`` that ends the arm, or an
            # ``esac`` right after the last arm's body.
            while True:
                if i >= n:
                    return None
                word = written[i]
                if word in ("esac", "esac;"):
                    break
                i += 1
                if word == ";;":
                    break
                if word == ";":
                    continue  # a newline inside the arm body
                closes = word.endswith(";;")
                word = word[:-2] if closes else word
                if word in _CASE_BODY_KEYWORDS or any(c in word for c in "()`$<>|&;\\'\""):
                    return None
                if closes:
                    break
    return found


def _plain_case_pattern_indices(tokens: "list[str]", written: "str | None") -> "set[int]":
    """The closing pattern words (``*)``) of each ``case`` in *tokens*, or nothing.

    The set is returned only when *written*, the frame's source as the user wrote
    it, is a plainly written case (:func:`_plain_case_patterns`) whose pattern
    words are exactly the ``)``-ending ones that
    :func:`_argv_rules._case_arm_pattern_indices` finds in *tokens*. Without the
    written source, or on any other shape, it returns an empty set, so every word
    keeps its verb reading.
    """
    reader = {
        i for i in _argv_rules._case_arm_pattern_indices(tokens)[0] if tokens[i].endswith(")")
    }
    if not reader or written is None:
        return set()
    # A newline ends a command, as in the frame's own tokens.
    spaced = "".join(
        " ; " if step.active and step.char == "\n" else step.text
        for step in _shell_normalizer._iter_shell_chars(written)
    )
    patterns = _plain_case_patterns(_shell_normalizer._split_shell_words(spaced))
    return reader if patterns == [tokens[i] for i in sorted(reader)] else set()


def _bounded_ssh_reading(read: "Callable[..., bool]") -> "Callable[..., bool]":
    """*read*, refused (True) once ``_MAX_SSH_READING_DEPTH`` readings are open."""

    @functools.wraps(read)
    def bounded(text_lower: str, *, own_line: bool = False, raw_text: "str | None" = None) -> bool:
        depth = _ssh_reading_depth.get()
        if depth >= _MAX_SSH_READING_DEPTH:
            return True
        token = _ssh_reading_depth.set(depth + 1)
        try:
            return read(text_lower, own_line=own_line, raw_text=raw_text)
        finally:
            _ssh_reading_depth.reset(token)

    return bounded


@_bounded_ssh_reading
def _is_ssh_to_self(
    text_lower: str, *, own_line: bool = False, raw_text: "str | None" = None
) -> bool:
    """:func:`_judge_ssh_to_self`, read once per gate call: a bound body re-reads the
    bodies nested in it. The key holds the reading, its depth and the submitted text,
    so a reused verdict is the one this depth and this casing would give."""
    from .shell_commands import _CALL_VIEWS  # local: the facade serves every module name

    memo = _CALL_VIEWS.get()
    reading = (
        _MAIN_READING.get(),
        _LITERAL_HOSTS.get(),
        _HEREDOC_RESET.get(),
        _WHOLE_ECHO.get(),
        _ssh_reading_depth.get(),
    )
    key = ("ssh_to_self", text_lower, own_line, raw_text, *reading)
    if memo is None:
        return _ssh_to_self_union(text_lower, own_line, raw_text)
    if key not in memo:
        memo[key] = _ssh_to_self_union(text_lower, own_line, raw_text)
    return bool(memo[key])


def _ssh_to_self_union(text_lower: str, own_line: bool, raw_text: "str | None") -> bool:
    """Refuse if main's lowered-variable read OR the exact-case read reaches self.
    The lowered pass is exactly main; the exact pass can only ADD a refusal, never
    turn one of main's into an allow (a self operand main forms is never dropped)."""
    if _judge_ssh_to_self(text_lower, own_line, raw_text, exact_vars=False):
        return True
    # The exact read differs from main's only where a ``$`` reference resolves
    # against an upper-case same-line assignment; else it repeats main, so skip.
    may_differ = raw_text is not None and raw_text != text_lower and "$" in text_lower
    if may_differ and _exact_read_may_add_refusal(text_lower, raw_text):
        return _judge_ssh_to_self(text_lower, own_line, raw_text, exact_vars=True)
    return False


def _judge_ssh_to_self(
    text_lower: str, own_line: bool, raw_text: "str | None" = None, exact_vars: bool = True
) -> bool:
    """True if *text_lower* opens an ssh/scp/sftp/rsync channel to THIS host.

    Structural for the same reason the other floors are: the target hides behind
    options, redirects, quoting, and prefixes. The argv walk is FAIL-CLOSED about
    option grammar: EVERY token that could be an operand -- including one where an
    option's value would go -- is checked against the self-host set. The per-verb
    value-taking table (``_VERB_VALUE_TAKING_OPT_LETTERS``) never exempts a token
    from that check; it only decides whether the token after an option keeps HOST
    POSITION (the DNS-layer gate) and whether it consumes the ssh/sftp positional
    slot, collisions resolved toward value-taking -- the over-checking direction (a
    valueless-flag table exempting the target mis-consumed ``scp -r localhost:…``).
    A non-forwarding option value (a port, a cipher) never names this host, so the
    check costs nothing; a self-host hiding in value position is denied. The one
    carved-out value class is the forward/bind specs (``_SSH_FORWARD_OPT_LETTERS``):
    ``ssh -L 127.0.0.1:8080:db:5432 far-host`` names a local LISTEN address, not a
    destination, and must stay allowed.
    ssh/sftp consume their FIRST unshadowed operand as the positional host (later
    operands are the remote command, where "localhost" is data); scp/rsync accept a
    target in any operand position. ``opt=value`` tokens (``-ohostname=localhost``,
    ``-o proxyjump=localhost``) have their value checked too. Redirections are
    stepped over the way bash removes them from argv. Same argv-boundary discipline
    as the self-kill floor: the walk is substitution-aware and stops at this
    command's own separator.

    Two evasions are neutralized before the walk. Empty command substitutions
    (``s$()sh``, ``local$()host``) expand to nothing, so they are collapsed out of
    the source first -- else they hide the verb from the substring gate and the
    self-host from an operand. Quote and backslash splices (``ss""h``, ``s\\sh``)
    are rejoined by shlex but still hide the verb from the raw-substring gate, so
    the gate probes a splice-stripped copy. Two value classes are command lines this
    host runs LOCALLY, and both recurse this floor on the value: ssh's
    ``-o proxycommand=``/``-o localcommand=`` (in
    ``_routing_option_value_targets_self``) and rsync's ``-e``/``--rsh``. rsync also
    honors a leading ``RSYNC_RSH=`` assignment as the same selector -- handled in the
    walk below; the wider env-var family (``GIT_SSH_COMMAND`` and the like) is a
    documented residual. For the rsync variables this floor tracks, every assignment
    operand of ``export`` / ``declare -x`` / ``typeset -x`` persists through the
    command boundary.
    """
    # One simple ``gh search`` line runs only gh, which runs none of its words.
    if own_line and raw_text is not None and _argv_rules.is_one_plain_gh_search_line(raw_text):
        return False
    # A here-document body that no program on the line runs is data, not argv: the
    # self floor's view blanks it, and the line read that way may allow. The view
    # reads neither a ``\r`` (it drops one from a tag but not from the closing line,
    # where bash keeps it) nor bash's join of a ``<<`` line that ends in a backslash,
    # so on such a line this floor reads the whole line as before. bash matches a
    # closing line case-sensitively, so the bodies are found on the words as written
    # and only then lowered; without them the view is not taken. These guards only
    # turn the allow off, so the floor never refuses more than without the view.
    cased = raw_text if raw_text is not None and raw_text.lower() == text_lower else None
    view = text_lower if cased is None else _heredoc_data_view(cased).lower()
    if (
        view != text_lower
        and "\r" not in text_lower
        and not any("<<" in ln and ln.endswith("\\") for ln in text_lower.split("\n"))
        and not _is_ssh_to_self(view, own_line=own_line)
    ):
        return False
    # Close the quote a here-document body leaves open (the shared walk-reset the
    # self floor uses too), so the mask and the frame tokenizer below read the
    # text after the closing line as unquoted instead of pulling ``ssh localhost``
    # into a quoted blob. The body reader is untouched. This runs ONLY in the
    # extra ``_HEREDOC_RESET`` pass ``_reaches_self_over_ssh`` adds: the ordinary
    # and main-reading passes keep a body's quotes as origin/main read them, so
    # the reset is a purely ADDITIONAL denial and never removes one main had.
    # The bodies are found on the words as written (*cased*), since bash closes a body
    # only on its tag with case; without them, on the lowered line as before.
    messages = not _HEREDOC_RESET.get()
    if own_line and "<<" in text_lower and _HEREDOC_RESET.get():
        reset = _shell_normalizer._heredoc_body_quotes_literal(cased or text_lower)
        messages = reset == (cased or text_lower)
        text_lower = reset.lower() if cased is not None else reset
    # Single quotes read as literal only in the caller's own line, and only when it
    # has no live substitution opener before the splices below rewrite it: a spliced
    # static output (``x'y``) could otherwise pair into quotes around a live one.
    literal = own_line and _only_single_quoted_openers(text_lower)
    # The words as written, when the line had upper case (see the frame loop).
    cased_text = raw_text if raw_text is not None and raw_text != text_lower else None
    same_case = raw_text is not None and cased_text is None
    # The source pre-walk (empty expansions, static substitutions, same-line
    # assignments) is ``_ssh_floor_unmasked_text``, shared with the git/tar floor;
    # the double-quoted substitution bodies below are read from the text it returns.
    # Pass the submitted line so same-line variable names resolve case-sensitively
    # on the exact pass; the lowered pass (exact_vars False) reads names as main.
    text_lower = _ssh_floor_unmasked_text(text_lower, raw_text if exact_vars else None)
    unmasked = text_lower
    if _cannot_name_ssh_verb(text_lower):
        return False
    # Mask every ``;``/``|`` that is QUOTED or backslash-escaped in the source to
    # a sentinel BEFORE tokenization, so a quoted separator surviving into a
    # shlex-dequoted token (``scp 'a;b' localhost:/x``) is not read as a
    # command boundary by ``_ends_argv`` -- which would end the walk before the
    # real target and let the connection through.  It is restored only at the
    # faithful operand/routing checks below; recursion sites receive the masked
    # text unchanged (the mask is idempotent -- their quotes are already gone).
    kept = _mask_quoted_separators(text_lower)
    text_lower = _mask_quoted_separators(text_lower, blank_bodies=True)
    # The verb gate probes *kept*, the copy whose body quotes stay as written.
    if not _may_name_ssh_verb(kept):
        return False
    # Bind one level of function-call arguments (``f(){ ssh "$1"
    # id; }; f localhost``) and recurse on the bound body -- the literal call
    # argument is the destination the walk below cannot see through ``$1``.
    if _function_call_binds_self(kept):
        return True
    # The mask above keeps double-quoted text as data, but bash runs a ``$(...)``
    # there, so each such body is judged as a command line of its own. Under the reset,
    # message text is cut only on an own line it left as written: a body and closing
    # line it removed leave a heredoc bash never reads.
    bodies = _double_quoted_substitution_bodies(unmasked, messages)
    if any(map(_is_ssh_to_self, bodies)):
        return True
    # A self-targeting ``RSYNC_RSH`` set in one frame is inherited by LATER frames
    # (an exported value, or a command-scoped prefix spawning a nested ``sh -c``
    # payload), where the per-frame pending/export walk below -- re-initialised in
    # each frame -- cannot see it. This function-scope latch carries it forward, set
    # at the END of a frame (same-frame ``;``-clear semantics unchanged) and never
    # cleared. Over-approximation for a deny floor: once set it also covers a later
    # SIBLING payload; a contrived ``RSYNC_RSH=self cmd; rsync other:/ .`` stays
    # allowed by the ``;``-clear rule, the latch being read only in later frames.
    rsync_rsh_carried_self = False
    # Destination paths a same-line cp/mv/ln/install gave to
    # an ssh-family binary, bound to the verb they now carry.  Shared across
    # frames (a copy staged in a wrapper payload reaches its siblings); a
    # copy staged in an EARLIER command line is the documented residual.
    bound_program_verbs: "dict[str, tuple[str, ...]]" = {}
    framed = _self_frames(text_lower, literal)
    frames = [tokens for _source, tokens in framed]
    # A wrapper's option words are read in the case they were written in
    # (``sudo -H`` takes no value, ``sudo -h`` does), so the caller's own line
    # goes through the same rewrites into frames that keep its case.  A line
    # with no upper case is its own cased frames.  Where a cased frame does not
    # lower to the frame read here word for word (a rewrite that only matched
    # one spelling), that frame keeps today's lowered reading; so does every
    # line the floor reaches by recursion, which has no submitted text.
    cased_frames: "list[list[str] | None]" = [tokens if same_case else None for tokens in frames]
    if cased_text is not None:
        cased_text = _mask_quoted_separators(
            _ssh_floor_unmasked_text(cased_text), blank_bodies=True
        )
        cased_framed = _self_frames(cased_text, literal)
        cased_all = [tokens for _source, tokens in cased_framed]
        if len(cased_all) == len(frames):
            cased_frames = [
                cased if [t.lower() for t in cased] == tokens else None
                for cased, tokens in zip(cased_all, frames)
            ]
    # Each frame's source as written, for the case reading below: the lowered
    # source when the line had no upper case, the cased one where its frame lines
    # up, else none (a line reached by recursion has no submitted text).
    written_sources: "list[str | None]" = [source if same_case else None for source, _ in framed]
    if cased_text is not None and len(cased_all) == len(frames):
        written_sources = [
            source if cased is not None else None
            for (source, _), cased in zip(cased_framed, cased_frames)
        ]
    for tokens, cased_tokens, written_source in zip(frames, cased_frames, written_sources):
        programs = _argv_programs(tokens)
        executed = _argv_rules._executed_program_indices(tokens, cased_tokens)
        # A ``case`` arm's closing pattern word (``*)``, ``ssh|scp)``) is matched
        # against the case word, never run, so it is not an ssh verb; the arm body
        # after the ``)`` is still walked like any command.  The skip applies only
        # when every case in the frame is plainly written, judged on the words as
        # the user wrote them; any other shape reads every word as a possible verb.
        case_patterns = _plain_case_pattern_indices(tokens, written_source)
        # Bash runs ``s?h`` in ``cd tmp;s?h``. The glued-split reading only adds
        # run positions, and only the glob verb test reads them.
        run_globs = executed | _argv_rules._executed_program_indices(
            tokens, cased_tokens, glue_split=True
        )
        # Only a submitted line that is one simple ``git add`` gets this reading.
        file_operands = (
            _argv_rules._file_operand_indices(tokens, cased_tokens)
            if own_line and raw_text is not None and _argv_rules.is_one_plain_git_add_line(raw_text)
            else set()
        )
        # A leading ``RSYNC_RSH=<cmd>`` environment assignment selects rsync's
        # remote shell exactly like ``-e``/``--rsh``, but rides BEFORE the verb
        # so the operand walk below never sees it.  When rsync runs live, that
        # value is a local command line that recurses the floor.  Pending,
        # exported and export-first values are tracked by ``_FrameEnvironment``.
        rsync_env = _FrameEnvironment(_rsync_rsh_assignment, _is_rsync_rsh_name)
        cmd_start = True  # the next token sits in program position
        xargs_prefix_index: "int | None" = None  # a bare ``xargs`` in this simple command
        # Once per FRAME, not once per verb token: see ``_is_credential_mint``.
        disqualified: "bool | None" = None
        for i, token, verb, glob_verb in _frame_verb_choices(
            tokens, executed, run_globs, bound_program_verbs, case_patterns
        ):
            # A plain ``git add`` operand glob (``_file_operand_indices``) is a file name:
            # the words after it skip the DNS lookup, never the own-name/loopback checks.
            filename_glob = (
                verb is not None and _ssh_verb_basename(token) != verb and i in file_operands
            )
            if verb is None:
                stripped_tok = token.strip("\"'")
                if rsync_env.observe(token, stripped_tok, i in executed):
                    xargs_prefix_index = None
                # ``xargs`` turns its stdin into argv for the
                # program it launches -- remember a bare ``xargs`` in this
                # simple command (any position: wrappers keep it off program
                # position), so a later verb + here-string is judged as the
                # command xargs actually runs.
                if _program_basename(stripped_tok) == "xargs":
                    xargs_prefix_index = i
                # A program-position cp/mv/ln/install whose
                # source operand is an ssh-family binary binds its DESTINATION
                # operand as that verb for the rest of the line, so
                # ``cp /usr/bin/ssh /tmp/x && /tmp/x localhost`` cannot shed
                # the floor by shedding the basename.  Statically decidable,
                # exactly like the same-line assignment/function binders.
                if cmd_start and _program_basename(stripped_tok) in _BINARY_COPY_VERBS:
                    operands: "list[str]" = []
                    for peek in tokens[i + 1 :]:
                        peeked = peek.strip("\"'")
                        if _ends_argv(peek):
                            # A separator can ride glued on the last operand
                            # (``/tmp/y;``) -- keep the de-glued word, then
                            # stop at the boundary.
                            deglued = peeked.rstrip(";&|\n")
                            if deglued and not deglued.startswith("-"):
                                operands.append(deglued)
                            break
                        if peeked.startswith("-"):
                            continue
                        operands.append(peeked)
                    if len(operands) >= 2:
                        for source in operands[:-1]:
                            bound_verbs = _ssh_family_verbs(source)
                            if bound_verbs:
                                dest = operands[-1]
                                bound_program_verbs[dest] = bound_verbs
                                bound_program_verbs[_program_basename(dest)] = bound_verbs
                                break
                cmd_start = _ends_argv(token) or (
                    cmd_start and _ENV_ASSIGN_PREFIX_RE.match(stripped_tok) is not None
                )
                continue
            # A verb starts a fresh simple command, so the export command
            # state cannot reach later words in this invocation.
            rsync_env.prev_stripped_tok = None
            rsync_env.inside_export_command = False
            # ``echo ssh localhost`` prints two words; it connects to nothing.
            if disqualified is None:
                disqualified = _shell_normalizer._data_consumer_command_disqualified(tokens)
            if _data_consumer_exempt(i, token, programs, tokens, command_disqualified=disqualified):
                continue
            # Launched through xargs, the verb's REAL argv
            # arrives on stdin -- and a here-string puts that stdin in the
            # source text, so ``xargs ssh <<< localhost`` runs
            # ``ssh localhost``.  Rebuild that command and judge it like a
            # directly-typed one; the rebuild drops the xargs word and the
            # here-string pair, so the recursion walks strictly fewer tokens
            # and terminates.
            if xargs_prefix_index is not None and xargs_prefix_index < i:
                rebuilt = _xargs_here_string_rebuild(verb, tokens, xargs_prefix_index, i)
                if rebuilt is not None and _is_ssh_to_self(rebuilt):
                    return True
            # rsync execs a pending ``RSYNC_RSH`` / ``RSYNC_CONNECT_PROG``
            # value as its remote shell (or daemon proxy) FROM HERE, so a
            # value that opens a channel to this host is a self dial.
            # An unexported value applies only to this simple command; an
            # exported one persists, so fall back to it when nothing is pending.
            if verb == "rsync":
                for env_name in ("rsync_rsh", "rsync_connect_prog"):
                    env_val = rsync_env.value(env_name)
                    if env_val is not None and _is_ssh_to_self(env_val):
                        return True
                # With neither a pending nor an exported value in THIS
                # frame, fall back to a self-targeting value carried from an
                # EARLIER frame (inherited into this nested payload).
                if not rsync_env.pending and not rsync_env.exported and rsync_rsh_carried_self:
                    return True
            positional_pending = verb in ("ssh", "sftp")
            option_shadow = False  # previous token was an option that may take a value
            value_shadow = False  # previous token was an option that CONSUMES a value
            value_shadow_ambiguous = False  # ...but its folded letter is case-ambiguous
            forward_value_pending = False  # previous token was a forward/bind option
            forward_value_letter = ""  # which forward letter armed it (``r`` is checked)
            redirect_target_pending = False  # previous token was a detached redirect op
            rsh_value_pending = False  # previous token was rsync -e/--rsh (value is a local cmd)
            proxyjump_value_pending = False  # previous token was a detached -J (value = hop chain)
            opts_terminated = False  # an exact ``--`` ended option parsing (POSIX)
            depth = 0
            for arg in tokens[i + 1 :]:
                stripped = arg.strip("\"'")
                # Classify BEFORE testing whether the token ends the argv
                # (same order as the self-kill floor): a quoted remote payload
                # may contain separator characters, and for scp/rsync a
                # target can legally follow it.
                if redirect_target_pending:
                    # The filename after a detached ``>``/``2>``/``<`` — bash
                    # removes both words from argv before exec.
                    redirect_target_pending = False
                elif rsh_value_pending:
                    # The detached value of rsync ``-e``/``--rsh``: a
                    # remote-shell command line rsync execs FROM HERE, so
                    # ``-e 'ssh localhost'`` opens a local ssh into this host.
                    # Recurse the floor on the value (strictly shorter than the
                    # whole command, so this terminates).  Checked first so the
                    # value is consumed whatever it looks like.
                    rsh_value_pending = False
                    option_shadow = False
                    value_shadow = False
                    if _is_ssh_to_self(stripped):
                        return True
                elif proxyjump_value_pending:
                    # The detached value of ``-J``: a ProxyJump hop
                    # chain whose FIRST hop is dialed from here -- comma-split
                    # it exactly like the attached ``-Jvalue`` spelling, which
                    # ``_routing_option_value_targets_self`` already covers.
                    proxyjump_value_pending = False
                    option_shadow = False
                    value_shadow = False
                    if _proxyjump_value_targets_self(_unmask_separators(stripped)):
                        return True
                elif ">" in stripped or "<" in stripped:
                    # A quoted ``>``/``<`` can sit inside an option's value
                    # (``-o proxycommand='ssh h >x'``): check that value as the
                    # option and operand branches below do.
                    option_word = not opts_terminated and stripped.startswith("-")
                    if _routing_option_value_targets_self(
                        _unmask_separators(stripped), value_slot=option_shadow or option_word
                    ):
                        return True
                    # A redirection construct.  The part before the operator is
                    # an ordinary word when non-numeric
                    # (``localhost>/dev/null``); a bare or fd-prefixed operator
                    # (``>``, ``2>``) also consumes the NEXT token as its
                    # target, unless the target is attached (``>/dev/null``,
                    # ``2>&1``).
                    remainder = _strip_redirect(stripped)
                    if remainder and not remainder.isdigit():
                        checkable = positional_pending or verb in ("scp", "rsync")
                        # Host position = the unshadowed ssh/sftp positional
                        # slot; an option value or an scp/rsync file operand
                        # is not one (its ``host:path`` colon form re-enables
                        # the DNS layer inside the check).
                        if checkable and _operand_targets_self(
                            _unmask_separators(remainder),
                            host_position=positional_pending and not value_shadow,
                            dns=not filename_glob,
                            match_globs=not glob_verb,
                            file_operand=verb in ("scp", "rsync"),
                        ):
                            return True
                        if not value_shadow:
                            # After a VALUELESS flag the token IS
                            # the positional destination -- consuming the slot
                            # keeps a later dotted remote-command argument
                            # out of host position.
                            positional_pending = False
                    elif stripped.endswith((">", "<")):
                        redirect_target_pending = True
                    option_shadow = False
                    value_shadow = False
                elif stripped == "--" and not opts_terminated:
                    # Exact ``--`` is the POSIX option
                    # TERMINATOR -- everything after it is an operand.
                    # Classified as a long option, ``value_shadow`` swallowed
                    # the NEXT token out of host position, so a DNS-classified
                    # self alias after ``--`` was never checked.
                    opts_terminated = True
                    option_shadow = False
                    value_shadow = False
                elif not opts_terminated and stripped.startswith("-") and len(stripped) > 1:
                    # An option.  Its attached ``=value`` is checked only for
                    # the ROUTING options ssh resolves a destination from
                    # (``-ohostname=localhost``, ``-oproxyjump=localhost``) —
                    # a generic ``--opt=value`` (rsync ``--exclude=localhost``)
                    # names data, not a destination.
                    if _routing_option_value_targets_self(
                        _unmask_separators(stripped), value_slot=True
                    ):
                        return True
                    # rsync runs its ``-e``/``--rsh`` value as the remote-shell
                    # command FROM HERE, so ``-e 'ssh localhost'`` execs a local
                    # ssh into this host: the value is a command line, not a host,
                    # and recurses this floor. It rides in-token for ``--rsh=…`` and
                    # a single-dash bundle reaching ``e`` with letters after it
                    # (``-e'ssh …'`` -> ``-essh …``); a bare ``--rsh`` or a bundle
                    # ENDING in ``e`` (``-ave``) takes the NEXT token. Only ``rsh``
                    # among double-dash options consumes a value (else data).
                    if verb == "rsync":
                        bare_opt = stripped.lstrip("-")
                        if stripped == "--rsh":
                            rsh_value_pending = True
                        elif stripped.startswith("--rsh="):
                            if _is_ssh_to_self(stripped.partition("=")[2]):
                                return True
                        elif not stripped.startswith("--") and "e" in bare_opt:
                            attached = bare_opt.partition("e")[2]
                            if attached and _is_ssh_to_self(attached):
                                return True
                            if not attached:
                                rsh_value_pending = True
                    option_shadow = True
                    bare = stripped.lstrip("-")
                    # Only an option whose (bundle-final) letter
                    # takes a value for THIS verb swallows the next token out
                    # of host position; ``ssh -v self.example`` keeps its
                    # destination DNS-checked, ``sftp -R 64 localhost`` keeps
                    # its positional slot pending past the consumed ``64``.
                    # Double-dash options keep the conservative value
                    # assumption.
                    value_shadow = stripped.startswith("--") or (
                        bool(bare)
                        and bare[-1] in _VERB_VALUE_TAKING_OPT_LETTERS.get(verb, frozenset())
                    )
                    # A folded letter whose two cases disagree on
                    # valueness keeps the swallowed token host-checkable.
                    value_shadow_ambiguous = (
                        not stripped.startswith("--")
                        and bool(bare)
                        and bare[-1] in _VERB_FOLD_AMBIGUOUS_OPT_LETTERS.get(verb, frozenset())
                    )
                    # Forward/bind exemption is ssh-ONLY: scp/rsync have no
                    # forward options, and their `-r`/`-l` are valueless
                    # flags -- mis-classifying them as value-taking would hide
                    # the target of `scp -r localhost:…`.  Bundle-final
                    # spellings arm like the ``-4J`` precedent below, and the
                    # LETTER is recorded because ``-R`` is not exempt like its
                    # siblings (see ``_remote_forward_value_targets_self``).
                    forward_value_pending = (
                        verb == "ssh"
                        and not stripped.startswith("--")
                        and bool(bare)
                        and bare[-1] in _SSH_FORWARD_OPT_LETTERS
                    )
                    forward_value_letter = bare[-1] if forward_value_pending else ""
                    # The GLUED remote-forward spelling carries its spec in the
                    # same token (``-R2222:localhost:22``, ``-R2222``); ssh has
                    # no valueless ``-r``, so within the ssh verb a leading
                    # ``r`` with a spec-shaped remainder is the forward.  A
                    # valueless bundle prefix (``-vR2222:…``) is stripped
                    # first, the same treatment ``-o``/``-J`` get.
                    fwd_bare = bare.lstrip(_SSH_VALUELESS_SHORT_FLAGS)
                    if (
                        verb == "ssh"
                        and not stripped.startswith("--")
                        and len(fwd_bare) > 1
                        and fwd_bare[0] == "r"
                        and (":" in fwd_bare[1:] or fwd_bare[1:].isdigit())
                        and _remote_forward_value_targets_self(fwd_bare[1:])
                    ):
                        return True
                    # A DETACHED ``-J`` -- or a flag bundle ending in
                    # the jump letter (``-4J``) -- takes the NEXT token as its
                    # ProxyJump hop chain.  The attached spelling (``-Jhost``)
                    # is handled by ``_routing_option_value_targets_self``.
                    if not stripped.startswith("--") and bare.endswith("j"):
                        proxyjump_value_pending = True
                        forward_value_pending = False
                        forward_value_letter = ""
                elif forward_value_pending:
                    # The value of a forward/bind option (see
                    # ``_SSH_FORWARD_OPT_LETTERS``) names a listen address or
                    # a far-side hop for every letter EXCEPT ``r``: a
                    # remote-forward destination is dialed FROM HERE, so its
                    # spec is checked instead of exempted (the branch table
                    # lives on ``_remote_forward_value_targets_self``).
                    if forward_value_letter == "r" and _remote_forward_value_targets_self(
                        _unmask_separators(stripped)
                    ):
                        return True
                    forward_value_pending = False
                    forward_value_letter = ""
                    option_shadow = False
                    value_shadow = False
                else:
                    # An operand, or the value of the preceding option.  Check
                    # it either way (fail-closed — see the docstring); only an
                    # UNSHADOWED operand consumes the ssh/sftp positional slot.
                    checkable = positional_pending or verb in ("scp", "rsync")
                    if checkable and _operand_targets_self(
                        _unmask_separators(stripped),
                        host_position=positional_pending
                        and (not value_shadow or value_shadow_ambiguous),
                        dns=not filename_glob,
                        match_globs=not glob_verb,
                        file_operand=verb in ("scp", "rsync"),
                    ):
                        return True
                    if _routing_option_value_targets_self(
                        _unmask_separators(stripped), value_slot=option_shadow
                    ):
                        return True
                    if not value_shadow:
                        # Same consumption rule as the redirect
                        # branch above.
                        positional_pending = False
                    option_shadow = False
                    value_shadow = False
                    value_shadow_ambiguous = False
                depth += _substitution_depth_delta(arg)
                if depth <= 0 and _ends_argv(arg):
                    break
                depth = max(depth, 0)
        # End of frame: a leading RSYNC_RSH selector that SURVIVED to here was
        # consumed by the frame's command (which may spawn a nested payload),
        # and an exported one persists for the whole line -- either way, if it
        # is self-targeting, later frames inherit it.  Latch it now (never
        # cleared) so a nested ``sh -c 'rsync ...'`` frame denies.  Same
        # precedence as the in-walk rsync check: pending, else exported.
        for env_name in ("rsync_rsh", "rsync_connect_prog"):
            carried_now = rsync_env.value(env_name)
            if carried_now is not None and _is_ssh_to_self(carried_now):
                rsync_rsh_carried_self = True
    return False


def _open_frame_could_run_git_tar(source: str) -> bool:
    """True if a frame that ends inside a quote could still run git or tar.

    The quotes of such a frame cannot be read, so every separator in it is
    taken as real.  Only a word in COMMAND POSITION is read as the program the
    frame runs: the start of a command -- the frame start, or right after a
    separator (``;`` ``&&`` ``||`` ``|`` newline ``(`` ``$(`` backtick) -- with
    any leading ``VAR=value`` assignments and command wrappers (``env``,
    ``sudo``, ``exec`` ...) stepped over, plus the program a carried
    ``sh -c <script>`` runs.  A ``git``/``tar`` word anywhere else (mid-sentence
    or as an argument) names no command, so prose that merely mentions git or
    tar (``I can't run git here``) is left to the other floors.  A command word
    runs git or tar when it reads as ``git``/``tar`` once its quotes,
    backslashes, path and ``.exe`` are removed (``gi''t``, ``/usr/bin/git``,
    ``git.exe``), when it holds a ``$`` the shell expands (``$x``), or when it
    is a glob with at least one LITERAL character that can name ``git``,
    ``tar`` or ``ssh`` (``g?t``, ``/usr/bin/t*r``).  A word built only of
    wildcards (``*``, ``?``) matches every file in the directory, not a fixed
    program, so it does not count.
    """
    from .argv_rules import _RUNS_C_VALUE, _program_args, _split_commands

    def _glob_has_literal(base: str) -> bool:
        # A glob counts only if some character must appear literally in every
        # expansion.  ``*`` and ``?`` match freely; a ``[...]`` class matches
        # one unfixed character, so it is read as a wildcard unit.
        i = 0
        while i < len(base):
            if base[i] == "[":
                close = base.find("]", i + 1)
                if close < 0:
                    return True
                i = close + 1
                continue
            if base[i] not in "*?":
                return True
            i += 1
        return False

    def _program_runs_git_tar(program: str) -> bool:
        base = program.rsplit("/", 1)[-1].removesuffix(".exe")
        if base in ("git", "tar") or "$" in program:
            return True
        return _glob_has_literal(base) and _glob_could_expand_to(base, ("git", "tar", "ssh"))

    def _command_position_runs_git_tar(words: "list[str]") -> bool:
        for argv in _split_commands(words):
            parsed = _program_args(argv)
            if parsed is None:
                continue
            args = parsed[1]
            program = argv[len(argv) - len(args) - 1]
            if _program_runs_git_tar(program):
                return True
            # A carried ``sh -c <script>`` puts its own program in command
            # position inside the script; read that script the same way.
            if program.rsplit("/", 1)[-1] in _RUNS_C_VALUE and "-c" in args:
                script = args[args.index("-c") + 1 :]
                if script and _command_position_runs_git_tar(script):
                    return True
        return False

    text = _shell_join_continuations(_unmask_separators(source))
    # A backslash-escaped ``\$`` is a literal dollar in every quoting context
    # (inside single quotes the ``$`` is literal too), so it expands nothing.
    # Replace it with a plain character before the quote junk is stripped,
    # or ``\$`` in quoted data (a regex in a ``grep`` argument) reads as a
    # ``$`` program word.
    kept: "list[str]" = []
    index = 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text):
            pair = text[index : index + 2]
            kept.append("_" if pair == "\\$" else pair)
            index += 2
            continue
        kept.append(text[index])
        index += 1
    text = "".join(kept)
    for separator in ";|&()`\n":
        text = text.replace(separator, " ; ")
    words = [_SELF_FLOOR_QUOTE_JUNK_RE.sub("", word) for word in text.split()]
    return _command_position_runs_git_tar(words)


def _executed_value_forms(value: str) -> "tuple[str, ...]":
    """The forms a command *value* git or tar runs reaches the command check as.

    git strips a leading ``!`` from some executed values (a ``credential.helper``
    / ``credential.<url>.helper`` and an ``alias`` body) and runs the remainder
    through the shell, while it runs others (``core.sshCommand``, ``core.pager``
    and the rest) as a shell command verbatim -- where a leading ``! word`` still
    runs ``word``.  Reading BOTH the value and, when it begins with ``!``, the
    value without that one character covers every key fail closed, without a key
    table: the bare form catches a verbatim shell value, the stripped form the
    ``!``-stripped keys.  A value without a leading ``!`` yields itself only, so
    nothing else is read twice.  (Used by ``argv_floor_git_tar``.)
    """
    if value.startswith("!"):
        return (value, value[1:])
    return (value,)
