"""Give a command whose control operator is glued to a following assignment the verdict
of its spaced spelling.

``shlex`` splits on whitespace only, so ``true;T=token`` arrives as the one token
``true;t=token`` and ``T=`` is never bound, while the spaced ``true; T=token`` exposes
the assignment the credential-mint resolver reads. ``deny_gate.is_denied`` therefore
also reads :func:`_spaced` (and, when the quoting or a carried payload cannot place the
separators, :func:`_naively_spaced`) through the whole gate, unless every computed
value is strictly benign; past :data:`_NAIVE_TWIN_MAX_CHARS` it reads none and decides
with :func:`_cap_could_mint`.
"""

from __future__ import annotations

import fnmatch
import re

from .shell_normalizer_walk import (
    _fold_line_continuations,
    _iter_shell_chars,
    _matching_close_backtick,
    _matching_close_paren,
)


def _resolver():
    """The package's lazy submodule seam, imported after the package is initialized."""
    from . import _submodule

    return _submodule


#: One literal word of a benign substitution body: no ``$``, backtick, backslash, quote,
#: A value's substitution body is benign only when it is EXACTLY one of these whole
#: commands. Each prints a fixed system value that the command text cannot steer to the
#: mint verb ``token``: ``date``/``pwd``/``whoami``/``hostname``/``uname``/``nproc``/``id -u``
#: report the clock, directory, user, host and CPU count; ``git rev-parse HEAD`` prints the
#: commit id and ``--show-toplevel`` the repo root path. A mutable ref whose text an operator
#: controls is excluded: ``--abbrev-ref HEAD`` prints the current branch name, which can be a
#: literal ``token``. None takes an operand that becomes its output (unlike ``echo``/``date +FMT``/
#: ``basename``), and a verb alone is not enough: the WHOLE command must match. Any wrapper
#: (``command``/``timeout``/``env``/``sudo``/``nice``) or any other value is UNKNOWN, and the
#: caller then reads the twin rather than skipping it.
_BENIGN_VALUE_COMMANDS = frozenset(
    {
        "date",
        "pwd",
        "whoami",
        "hostname",
        "uname",
        "nproc",
        "id -u",
        "git rev-parse HEAD",
        "git rev-parse --show-toplevel",
    }
)


def _value_is_benign(value: str) -> bool:
    """True only for a value that is EXACTLY one ``$(...)`` or backtick substitution whose
    body, with runs of whitespace collapsed, is a whole command in
    :data:`_BENIGN_VALUE_COMMANDS`.

    Strict on purpose: anything else is UNKNOWN to the caller, which then reads the twin."""
    if value.startswith("$(") and value.endswith(")"):
        body = value[2:-1]
    elif len(value) > 1 and value.startswith("`") and value.endswith("`"):
        body = value[1:-1]
    else:
        return False
    return " ".join(body.split()) in _BENIGN_VALUE_COMMANDS


def _dequoted_value_end(text: str, first: int) -> "int | None":
    """Where the value at the start of *text* ends: the first whitespace outside a
    substitution, each ``$(``/``<(``/``>(`` and backtick skipped whole with the shared
    grammar-aware matchers. None when a substitution's close is not proven in *text*.

    Whitespace in the first *first* characters (the assignment token's own value) was
    quoted -- ``shlex`` split the unquoted kind away -- so it is data, never the end."""
    pos, n = 0, len(text)
    while pos < n:
        if text.startswith(("$(", "<(", ">("), pos):
            close, proven = _matching_close_paren(text, pos + 2, (0, False))
        elif text[pos] == "`":
            close, proven = _matching_close_backtick(text, pos + 1)
        elif text[pos].isspace() and pos >= first:
            return pos
        else:
            pos += 1
            continue
        if not proven:
            return None
        pos = close
    return n


def _spaced(text: str) -> str:
    """*text* with each ACTIVE ``;``, ``&`` or ``|`` followed by a space: the spaced twin
    of a glued line (``a;T=x`` -> ``a; T=x``)."""
    out: "list[str]" = []
    for step in _iter_shell_chars(text):
        out.append(step.text)
        if step.active and step.char in ";&|":
            out.append(" ")
    return "".join(out).replace(";  ", "; ").replace("&  ", "& ").replace("|  ", "| ")


#: Longest command whose spaced twins are read again by the whole gate. The second read
#: runs the whole gate, and the worst shape (a glued computed-assignment chain with a
#: trailing here-document) measured 4.9 s CPU at this length; a longer one is judged by
#: the quick ``_cap_could_mint`` check instead so the synchronous gate stays under the
#: 25 s loop-stall watchdog.
_NAIVE_TWIN_MAX_CHARS = 1000


def _quote_walk_closes(text: str) -> bool:
    """True when the quote-aware walk over *text* ends outside every quote."""
    state = 0
    for step in _iter_shell_chars(text):
        state = step.state
    return state == 0


def _spacing_ambiguous(text: str) -> bool:
    """True when the quote-aware walk cannot be trusted to tell an ACTIVE separator from a
    quoted one, so ``spaced == base`` is not proof that no separator was hidden and the naive
    twin must be read as well.

    A heredoc body (``<<``) and a ``#`` comment are text the shell does NOT parse for quotes,
    yet :func:`_iter_shell_chars` walks them as live code. An apostrophe in either region --
    ``cat <<EOF`` / ``it's`` or ``echo ok # don't`` -- opens a single-quote state in the walk
    that the shell never opened, hiding every separator up to the next apostrophe inside a
    quote the reader invents, so a glued ``;T=token;kirocrew`` between the two reads as
    inactive and ``spaced == base`` wrongly skips the twins. When the text holds ``<<`` or
    ``#`` the reader cannot place apostrophes with certainty, so it reads the naive twin too
    (which spaces every ``;``/``&``/``|`` quote-blind). Outside those regions an apostrophe is
    a single-quote delimiter the walk pairs correctly, or a literal inside ``"..."``; neither
    is ambiguous, so a balanced ``'...'`` command with no other quote context
    (``echo eval 'true;T=token;kirocrew $T'``) is left to its as-written answer.

    An apostrophe together with a double quote is ambiguous too: inside a ``"..."`` the walk
    does not re-enter the quoting a ``$(...)`` or backtick opens, so an apostrophe there
    (``x="$(echo "it's")";T=token;kirocrew $T``) mis-pairs against the outer state and hides a
    TOP-LEVEL glued separator the shell runs. So an apostrophe anywhere in a text that also
    holds a double quote is ambiguous, and the naive twin is read.

    A glued separator that lives WHOLLY inside a ``$(...)`` / backtick body with no such
    apostrophe (``x="$(true;T=token;kirocrew $T)"``) runs in the substitution subshell. The
    walk marks the body double-quoted and does not read it; that is the carrier-frame design's
    deliberate scope (:func:`shell_normalizer._glued_carrier_sources` never judges a
    substitution body, so a benign ``echo "$(true;ACTION=token)"; kirocrew $ACTION`` is not
    pulled into a naive twin). A mint wholly inside a substitution is a main gap this guard
    does not close."""
    return "<<" in text or "#" in text or ("'" in text and '"' in text)


def _cap_length(text: str) -> int:
    """The length measured against the twin-read cap: the length of :func:`_cap_text`, which
    removes reader-identified ``#`` comments only when the char walk can place them with
    certainty. A command padded past the cap only by a trailing comment is still read, and the
    twins read in :func:`deny_gate._judge_with_twins` are built from the same :func:`_cap_text`,
    so the second read cannot exceed this bound."""
    return len(_cap_text(text))


#: Characters a ``#`` may be stripped as a comment opener only if EVERY character before it,
#: from the start of the text, is one of these: letters, digits, whitespace and
#: ``_ - . / : = , + @ % ; &``. Any other character before the ``#`` -- a quote, ``$``,
#: backslash, backtick, ``( ) [ ] { } < > | * ? ! ~ ^`` and the like -- means the ``#`` may
#: sit inside live code the shell runs (a ``$(...)``/``${...}`` body, a ``[[ =~ ( ) ]]`` or
#: extglob group, a quoted string, a backslash-newline fold), so :func:`_cap_text` returns the
#: raw text and strips nothing. This is an ALLOWLIST of plain lead-in, not a denylist of
#: dangerous contexts: four rounds of denylisting contexts (``$(`` nesting, the fold, ``[[`` /
#: extglob) each missed one more, so the rule is flipped to fail closed on anything it cannot
#: prove plain, the same move the past-cap allow-list makes for long commands.
_CAP_PLAIN_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" " \t\n" "_-./:=,+@%;&"
)
#: A ``#`` opens a comment only at a word boundary: the start of the text, or right after a
#: bash blank (space, tab, newline) or ``;`` / ``&``. (All of these are also in
#: :data:`_CAP_PLAIN_CHARS`.) ``\r``, ``\x0b`` and ``\x0c`` are NOT bash blanks, so a ``#``
#: after one of them is part of the word, not a comment, and must not be stripped.
_CAP_COMMENT_PRECEDERS = frozenset(" \t\n;&")


def _cap_text(text: str) -> str:
    """*text* with ``#`` comments removed, so a command padded past the cap only by a trailing
    comment is still read and its twin reads the same bounded text. A ``#`` is stripped as a
    comment only when (i) it opens a word -- at the start of the text or after a
    :data:`_CAP_COMMENT_PRECEDERS` character -- AND (ii) every character before it, from the
    start of the text, is in :data:`_CAP_PLAIN_CHARS`. Any non-plain character (a quote, ``$``,
    backslash, backtick, bracket, ``|``, ``*`` ...) before a ``#`` means the ``#`` may be live
    code -- inside a ``$(...)`` body, a ``[[ =~ ( ) ]]`` or extglob group, a quoted string, or
    a backslash-newline fold -- so stripping stops and the raw tail is kept, failing toward the
    cap (refusing). The comment's own characters stay part of the text before any LATER ``#``,
    so a ``$`` or quote inside a stripped comment also stops all stripping after it."""
    if not _quote_walk_closes(text):
        return text
    out: "list[str]" = []
    prefix_plain = True
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "#" and prefix_plain and (i == 0 or text[i - 1] in _CAP_COMMENT_PRECEDERS):
            while i < n and text[i] != "\n":
                if text[i] not in _CAP_PLAIN_CHARS:
                    prefix_plain = False
                i += 1
            continue
        out.append(ch)
        if ch not in _CAP_PLAIN_CHARS:
            prefix_plain = False
        i += 1
    return "".join(out)


#: The programs the past-cap allow-list accepts: the shared read-only data consumers the
#: r16o26 rebuild used (:data:`shell_normalizer_programs._DATA_CONSUMER_PROGRAMS`) plus the
#: local directory-change builtins, which take a path they never execute. A program off this
#: list could run something, so past the cap a command that invokes it is refused.
_GLUE_DATA_CONSUMERS = frozenset({"cd", "pushd"})

#: A whole word that is a single parameter expansion ``$NAME`` or ``${NAME}``. Re-finds a
#: command-position expansion ``_commands`` resolves to a bare program name.
_CMD_POSITION_EXPANSION_RE = re.compile(r"\$\{?([A-Za-z_]\w*)\}?$")


def _over_cap_could_reach_product(text: str) -> bool:
    """Whether a glued command past the twin-read cap could actually invoke the product, so
    the fail-closed refusal (which cannot read a twin there) is warranted. True on EITHER:

    (B) a ``$`` or backtick where it could become a command the reader cannot resolve, so it
    could compute the product CLI. Three forms: a command substitution ``$(...)`` or backtick
    anywhere (it RUNS code, which could be or produce the product); or, read from the command
    words :func:`argv_rules._commands` finds (dequoted, wrappers unwrapped, nested ``bash -c``
    payloads descended) on the continuation-folded text, (i) a command word itself carrying
    ``$`` or a backtick (``$a$b token``, ``"$X" token``, ``${p}crew``), or (ii) a string
    runner (``eval``, ``source``/``.``, ``sh``/``bash -c``) handed an argument carrying ``$``
    or a backtick (``eval "$x"``). A plain parameter expansion ``$VAR``/``${VAR}`` only inside
    an ordinary argument (``curl -H "Bearer $TOKEN"``, ``tee "$HOME/x"``, ``echo "${BASE}"``)
    is NOT a command the shell computes, so it does not fire (B). Or:
    (A) a resolved command word (:func:`argv_rules._commands` dequotes it, resolves an ANSI-C
    ``$'\\x6b..'`` or a ``[k]`` glob to the real program, and descends ``bash -c`` payloads)
    that, with quote characters and backslashes removed and lowercased, holds ``kiro`` or
    ``crew``, whose ``/``-basename glob-matches ``kirocrew`` (:func:`fnmatch.fnmatchcase`), or
    that still carries an unexpanded brace sequence (``k{i..i}rocrew``). This catches the name
    in command position however it is spelled or encoded. Or:
    (C) the naive spaced twin is a credential mint under main's own
    :func:`argv_floor._is_credential_mint`. A product name appearing somewhere is only a
    POSSIBLE run; main's mint floor is what decides whether the spaced spelling actually
    invokes the product (name in program position plus the ``token`` verb) or only mentions it
    (a path, a URL, a here-document body, a data-consumer operand). Reusing that exact
    classification gives a glued command past the cap main's own spaced answer for the name,
    with no second name list to keep in step.

    When none holds, a command past the cap cannot reach the product, so it keeps main's
    as-written answer instead of a false credential-mint refusal. Reuses ``_commands`` (the
    reader ``_cap_could_mint`` already runs), ``fnmatch`` and main's ``_is_credential_mint``;
    no new parsing and no new name list."""
    from .argv_rules import _RUNS_C_VALUE, _commands
    from .shell_normalizer_programs import _NESTED_SHELL_VERBS

    # Reached only when ``_cap_could_mint`` is already True, which fails closed on
    # unclosable quotes, ``<<``/``$(``/pipe and any non-data-consumer program, so the
    # "reader unsure" case is handled upstream; here we decide product REACHABILITY.
    folded = _fold_line_continuations(text)
    if "$(" in folded or "`" in folded:
        return True  # a command substitution runs code that could compute the product
    runners = _RUNS_C_VALUE | _NESTED_SHELL_VERBS
    programs = set()
    for program, args in _commands(folded):
        if "$" in program or "`" in program:
            return True  # (B.i) a computed command word the reader kept intact (``a$b``, ``${p}x``)
        if program.lower() in runners and any("$" in arg or "`" in arg for arg in args):
            return True  # (B.ii) a string runner handed a computed argument
        # (A, on the DECODED command word) ``_commands`` resolves a tracked assignment
        # (``V=kirocrew; $V``), an ANSI-C ``$'\x6b..'`` or a ``[k]`` glob to the real program,
        # which a mint check on the naive spaced twin cannot see (it does not resolve the
        # assignment or unwrap the runner). Match the product name on each resolved program's
        # basename, and fail closed on a brace sequence the reader leaves unexpanded
        # (``k{i..i}rocrew``). An operand (a path, a URL, a here-document body) is never a
        # resolved program word, so a product name only mentioned there does not fire here.
        plain = program.replace('"', "").replace("'", "").replace("\\", "").lower()
        if "kiro" in plain or "crew" in plain:
            return True
        if fnmatch.fnmatchcase("kirocrew", plain.rsplit("/", 1)[-1]):
            return True
        if "{" in program:
            return True
        programs.add(program)
    # (B.i, continued) ``_commands`` resolves a leading simple ``$VAR`` command word to the
    # bare name, dropping the ``$``, so a command-position parameter expansion (``timeout
    # $PROG``, ``xargs $CMD``, ``"$X" arg`` -- wrappers already stepped) would otherwise look
    # like a literal program. Re-detect it: a whole-word ``$NAME``/``${NAME}`` whose name is
    # one of those resolved program words ran in command position. An argument-position
    # ``$HOME``/``$STAMP`` is never a resolved program word, so it does not fire.
    for word in folded.split():
        plain = word.replace('"', "").replace("'", "").replace("\\", "")
        match = _CMD_POSITION_EXPANSION_RE.match(plain)
        if match and match.group(1) in programs:
            return True
    # A product name reached none of the run positions above. It may still be a mint main's
    # own floor would catch -- the name in program position plus the ``token`` verb, in a
    # shape ``_commands`` did not resolve (a ``watch``/``parallel`` operand, a deeper wrapper).
    # Reuse that exact classification -- main's own ``_is_credential_mint`` -- on the naive
    # spaced twin, so a glued command past the cap gets main's own spaced answer with no
    # second name list to keep in step. It carries a cheap ``_self_floor_can_fire``
    # short-circuit, so a command with no name or name-machinery pays nothing past it; at
    # 20 KB a name-bearing command costs about main's own read of it.
    from . import argv_floor

    naive = _naively_spaced(text)
    return argv_floor._is_credential_mint(naive.lower(), raw_text=naive)


def _cap_could_mint(text: str) -> bool:
    """Whether a glued command past the twin-read cap must be refused. No twin is read past
    the cap, so the gate cannot judge the spaced spelling; it therefore ALLOWS only a command
    the existing reader proves trivially simple -- unable to run anything that could mint --
    and refuses everything else, failing closed on anything it cannot be sure of.

    Trivially simple means: the quoting closes; the text has no here-document, pipe,
    ``$(...)``, backtick or ``<(``/``>(`` process substitution; and every command's program,
    resolved past the wrappers by :func:`argv_rules._commands`, is a read-only data consumer
    (:data:`shell_normalizer_programs._DATA_CONSUMER_PROGRAMS` or the local
    :data:`_GLUE_DATA_CONSUMERS`), never ``eval``/``source``/``.`` or any other program. A
    richer command may well be safe, but past the cap it is refused as a known over-refusal
    rather than read: that keeps the check a single linear pass and leaves no way for a mint
    to slip through a shape the reader does not model."""
    from .argv_rules import _commands
    from .readonly_bash import _HIDDEN_COMMAND_RE
    from .shell_normalizer_programs import _DATA_CONSUMER_PROGRAMS, _NESTED_SHELL_VERBS

    reader = _resolver()("shell_normalizer")
    if not _quote_walk_closes(reader._heredoc_body_quotes_literal(text)):
        return True
    if "<<" in text or _HIDDEN_COMMAND_RE.search(text) is not None:
        return True  # a here-document, $(...), backtick, or <( ) / >( ) substitution
    if any(step.active and step.char == "|" for step in _iter_shell_chars(text)):
        return True  # a pipe can carry one command's output to an executor
    allowed = _DATA_CONSUMER_PROGRAMS | _GLUE_DATA_CONSUMERS
    for program, _args in _commands(text):
        low = program.lower()
        if low in _NESTED_SHELL_VERBS or low not in allowed:
            return True
    return False


def _payload_is_glued(text: str) -> bool:
    """Whether a literal shell payload carried in *text* (``sh -c``, ``bash -lc``,
    ``eval``, nested ones included) has a separator glued before an assignment. The spaced
    twin spaces only active separators, so such a payload needs the naive twin.

    Only the SHELL-CARRIER frames are judged -- ``sh``/``bash -c``, ``-lc``, ``eval`` and the
    carriers nested inside them -- from :func:`shell_normalizer._glued_carrier_sources`, the
    carrier-closure the single :func:`shell_normalizer._shell_payload_walk` pass tags. A
    ``$( )`` / backtick / ``<( )`` substitution body is excluded: a separator glued before an
    assignment there runs in a subshell and cannot rebind the parent, so padding it into a
    naive twin would over-refuse a benign parent (``ACTION=chat; echo "$(true;ACTION=token)";
    kirocrew $ACTION``). That matches the earlier ``_nested_shell_payloads`` traversal, which
    also only crossed carriers. The single pass avoids re-tokenizing each shrinking ``eval``
    suffix, which was quadratic: a ~20 KB nested ``eval`` chain cost ~33 s, past the loop-stall
    watchdog, when its only glued separator was quoted so the spaced twin matched.

    The walk runs on the LOWERCASED text, the same key the gate's self-protection floor
    already walked and cached under (``deny_gate`` reads the floor on ``tool_name.lower()``),
    so this reuses that result instead of forcing a second full walk under a mixed-case key.
    A glued separator before an assignment is case-blind (``_has_glued_assignment`` accepts
    either letter case), so lowering the text does not change the answer."""
    reader = _resolver()("shell_normalizer")
    for source in reader._glued_carrier_sources(text.lower()):
        if _has_glued_assignment(source):
            return True
    return False


def _naively_spaced(text: str) -> str:
    """*text* with a space after every ``;``, ``&`` or ``|`` glued to the next character,
    quoted or not: the spaced twin read when the quote walk cannot place the separators."""
    return re.sub(r"([;&|])(?=[^\s;&|])", r"\1 ", text)


# Cheap, quote-blind prefilter: a run of ``;``/``&``/``|`` IMMEDIATELY followed by a
# ``NAME=`` or ``NAME+=`` prefix. When it does not match there is no glued-assignment
# shape and the parse below is skipped, so an ordinary command pays only one regex
# search. It may match a QUOTED, commented or nested separator (it cannot see those);
# the parse then runs and the scope checks leave such a separator alone, so a false
# positive costs a parse, never a wrong pad.
#
# The ``(?<![;&|])`` anchor binds the run to its FIRST separator: without it the greedy
# ``[;&|]+`` restarts at every offset of a long separator run and backtracks through the
# rest at each, which is quadratic (a 20 KB ``;`` run cost ~1.5 s inside the synchronous
# deny gate, and the per-frame pass multiplied it per nesting level). The anchor matches
# the SAME strings -- a run is still a run, only read once from its start -- asserted
# byte-for-byte against the pre-anchor pattern in ``test_security_shell_grammar.py``.
_GLUED_ASSIGN_PREFILTER = re.compile(r"(?<![;&|])[;&|]+[A-Za-z_][A-Za-z0-9_]*\+?=")


# Programs that redefine what a later name runs, which makes a listed name's output unsafe
# to assume benign. Read from the reader's own command-position words (dequoted, with
# ``builtin``/``command`` wrappers unwrapped), so a quoted ``echo "alias"`` argument is an
# argument, not one of these. ``function`` is the keyword form of a function definition.
_NAME_RES_BUILTINS = frozenset(
    # name-resolution builtins and the ``function`` keyword, plus the same-shell code loaders
    # (``eval``/``source``/``.``), which run code in this shell that can define a function or
    # alias redefining a listed name (``eval 'date() { printf token; }'``).
    {"alias", "unalias", "enable", "hash", "builtin", "function", "eval", "source", "."}
)
#: Declaration builtins whose operand may steer name resolution (``export PATH=...``).
_DECL_BUILTINS = frozenset({"export", "declare", "typeset", "readonly", "local"})
_NAME_STEERING_VAR_RE = re.compile(r"\A(?:PATH|BASH_ENV|ENV|IFS)\+?=")
#: A function definition (``name()`` / ``function name()``) or a bare name-steering
#: assignment (``PATH=...``) at the START of a command segment. Checked only at a segment
#: start (the reader splits segments on ACTIVE separators), so a quoted ``"foo()"`` or
#: ``"PATH=x"`` sitting in an argument is not at a start and does not match.
_FUNC_DEF_AT_START_RE = re.compile(r"\s*(?:function\s+)?[A-Za-z_][A-Za-z0-9_]*\s*\(\s*\)")
_FUNC_KW_AT_START_RE = re.compile(r"\s*function\s+[A-Za-z_]")
_NAME_STEERING_AT_START_RE = re.compile(r"\s*(?:PATH|BASH_ENV|ENV|IFS)\+?=")


def _active_separator_segments(text: str) -> "list[str]":
    """*text* split into command segments at each ACTIVE ``;``/``&``/``|``, using the
    reader's own quote/escape-aware char walk (:func:`_iter_shell_chars`), so a separator
    inside quotes stays within its segment. No new parser: the same walk ``_spaced`` uses."""
    segments: "list[str]" = []
    current: "list[str]" = []
    for step in _iter_shell_chars(text):
        if step.active and step.char in ";&|":
            segments.append("".join(current))
            current = []
        else:
            current.append(step.text)
    segments.append("".join(current))
    return segments


def _could_shadow_benign_command(command: str) -> bool:
    """True if *command* could change what a listed benign-value name runs, so the
    benign-value shortcut must not trust that name's output and the twin read is kept.

    Decided from the reader's WORDS: a name-resolution builtin or a ``function`` keyword in
    command position, or a declaration builtin whose operand steers name resolution, come
    from :func:`argv_rules._commands` (dequoted, wrappers unwrapped). A ``name()`` function
    definition and a bare ``PATH=``/``BASH_ENV=``/``ENV=``/``IFS=`` assignment are matched
    only at the START of a command segment (segments split on active separators by the
    reader's char walk), so a quoted or argument ``"alias"`` / ``"foo()"`` / ``"PATH=x"`` is
    not matched. The raw-text start match is the fallback the words do not settle; when the
    quote walk cannot close, the reader is unsure and it fails CLOSED (keeps the twin)."""
    from .argv_rules import _commands

    folded = _fold_line_continuations(command)
    # Read the WORDS from the LOWERED text so this walk reuses the gate's own cached
    # ``_commands`` walk (the gate judges the lowered command), rather than paying a second
    # full tokenize on a distinct cased memo key. Program names are compared lowered already;
    # a name-steering operand is matched case-insensitively (``arg.upper()``), which only ever
    # fails CLOSED -- a harmless lowercase ``export path=x`` is kept too, never skipped.
    for program, args in _commands(folded.lower()):
        if program in _NAME_RES_BUILTINS:
            return True
        if program in _DECL_BUILTINS and any(
            _NAME_STEERING_VAR_RE.match(arg.upper()) for arg in args
        ):
            return True
    if not _quote_walk_closes(folded):
        return True  # the reader cannot place the quotes: fail closed
    for segment in _active_separator_segments(folded):
        if (
            _FUNC_DEF_AT_START_RE.match(segment)
            or _FUNC_KW_AT_START_RE.match(segment)
            or _NAME_STEERING_AT_START_RE.match(segment)
        ):
            return True
    return False


def _glued_values_all_benign(command: str) -> bool:
    """True when *command* has at least one assignment glued to a separator (no space) and
    every such assignment's value is strictly benign (:func:`_value_is_benign`).

    Returns False (keep the twin read) when the command could redefine what a listed name
    runs (:func:`_could_shadow_benign_command`): a ``whoami() { printf token; }`` override
    makes ``T=$(whoami)`` mint, so its output is not the benign value the name implies.

    Only these assignments are judged, because only they are the ones the twin read newly
    exposes: an assignment after a SPACED separator is already main's own spelling, and
    main's as-written reading (the first pass) covers it. So a benign glued value lets the
    twin read be skipped without re-judging the spaced parts.

    The cheap per-value test runs FIRST: a single non-benign glued value (``;A=1``) rules the
    shortcut out at once, so the costlier :func:`_could_shadow_benign_command` walk runs only
    when every glued value is already benign. That keeps a long glued command off a second
    full tokenize it would otherwise pay before the first value even fails."""
    folded = _fold_line_continuations(command)
    seen = False
    for match in _GLUED_ASSIGN_PREFILTER.finditer(folded):
        seen = True
        rest = folded[match.end() :]
        end = _dequoted_value_end(rest, 0)
        if end is None:
            return False  # the value's end is unproven: read the twin
        bounded = rest[:end].rstrip(";&|")
        if not _value_is_benign(bounded):
            return False
    if not seen:
        return False
    if _could_shadow_benign_command(command):
        return False  # a redefined name's output is not the benign value it implies
    return True


# The separators bash runs in the SAME shell, so a later ``$VAR`` sees the assignment:
def _has_glued_assignment(command: str) -> bool:
    """True if *command* carries a glued separator-then-assignment shape (quote-blind), so
    a command with no such shape costs only the as-written reading."""
    return bool(_GLUED_ASSIGN_PREFILTER.search(command))


def _wants_glue_frame(text: str) -> bool:
    """True if *text* should also be judged as its spaced twin. Reads the folded view
    (:func:`_fold_line_continuations`), so a glued separator a shell exposes only after it
    removes a ``\\`` + newline (``true;`` + continuation + ``T=token``) is seen too."""
    return _has_glued_assignment(_fold_line_continuations(text))
