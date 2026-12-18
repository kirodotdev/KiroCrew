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

import re

from .call_views import once_per_call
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


#: The characters after a separator that count as "already spaced", so no twin adds a space:
#: bash's own blanks. Both twin builders and :data:`_TWIN_SPACED_SEPARATOR` read this one set,
#: so the expansion-order test fires on exactly the separators a twin rewrites.
_TWIN_BLANKS = " \t"


def _spaced(text: str) -> str:
    """*text* with each ACTIVE ``;``, ``&`` or ``|`` followed by a space: the spaced twin
    of a glued line (``a;T=x`` -> ``a; T=x``)."""
    out: "list[str]" = []
    steps = list(_iter_shell_chars(text))
    n = len(steps)
    for idx, step in enumerate(steps):
        out.append(step.text)
        if not (step.active and step.char in ";&|"):
            continue
        nxt = steps[idx + 1] if idx + 1 < n else None
        # Keep a pipe fused to the operator character that follows it, so ``||`` and ``|&`` are
        # not split into a spurious standalone ``|`` pipe: spacing ``curl … || sh`` into
        # ``curl … | sh`` matched the ``curl … | sh`` pipe-to-shell rule and refused a command
        # the shell never pipes (CI Opus 5.5 finding). The other operators keep their position,
        # so no unrelated verdict moves.
        if step.char == "|" and nxt is not None and nxt.active and nxt.char in "|&":
            continue
        # Same for ``&&``: spacing it into ``& &`` reads a background ``&`` and an empty
        # command, so ``a&&GIT_TRACE=1 git push`` lost the publish-target reading main gives
        # ``a&& GIT_TRACE=1 git push`` (Security Scope Review).
        if step.char == "&" and nxt is not None and nxt.active and nxt.char == "&":
            continue
        # Same for ``&>`` and ``&>>``: one redirection operator, not a background ``&`` and a
        # ``>``. Spaced, a feature-branch push with ``&>push.log`` was read as a bare push.
        if step.char == "&" and nxt is not None and nxt.active and nxt.char == ">":
            continue
        # ``;;``, ``;&`` and ``;;&`` end a ``case`` arm and what follows it is the next PATTERN, never an
        # assignment: outside a ``case`` it is a syntax error and nothing after it runs. So
        # it stays whole and glued to that pattern. Spaced, ``;;ACTION=token)`` read as an
        # assignment the shell never makes, and a later ``$ACTION`` use was refused as a mint.
        if step.char == ";" and nxt is not None and nxt.active and (nxt.char in ";&|"):
            continue
        if step.char == "&" and nxt is not None and nxt.active and nxt.char == "|":
            continue  # zsh ``&|`` (disowned background) stays whole
        prev = steps[idx - 1] if idx else None
        if step.char in ";&|" and prev is not None and prev.active and prev.char == ";":
            continue
        # ``>&`` and ``<&`` duplicate a descriptor (``2>&1``): one redirection with its operand,
        # never a background ``&``, so it stays whole.
        if step.char == "&" and prev is not None and prev.active and prev.char in "<>":
            continue
        # A space only when the separator is glued to what follows. A literal space or tab is
        # already there, so none is added -- this replaces the old trailing ``.replace`` calls,
        # which collapsed ``;  ``/``&  ``/``|  `` ANYWHERE and so rewrote the same run inside a
        # quoted argument. A line continuation (``\`` + newline) or a newline is NOT "already
        # spaced": the shell removes a continuation while reading, so ``;`` + ``\`` + newline +
        # ``T=token`` is still a glued separator that needs the space.
        if nxt is not None and nxt.char in _TWIN_BLANKS:
            continue
        out.append(" ")
    return "".join(out)


def _and_spaced(text: str) -> str:
    """*text* with a space before each ACTIVE ``&&`` glued to the word before it
    (``"${D}"&& A=1`` -> ``"${D}" && A=1``). :func:`_spaced` spaces only after a separator,
    and after a ``${...}`` main's reader keeps a left-glued ``&&`` in the word before it, so
    this spelling of the spaced twin is read too."""
    out: "list[str]" = []
    steps = list(_iter_shell_chars(text))
    for idx, step in enumerate(steps):
        if (
            idx
            and step.active
            and step.char == "&"
            and idx + 1 < len(steps)
            and steps[idx + 1].active
            and steps[idx + 1].char == "&"
            and steps[idx - 1].char not in _TWIN_BLANKS + ";&|\n"
        ):
            out.append(" ")
        out.append(step.text)
    return "".join(out)


#: Longest command whose spaced twins are read again by the whole gate. The second read
#: runs the whole gate, and the worst shape (a glued computed-assignment chain with a
#: trailing here-document) measured 4.9 s CPU at this length; a longer one is judged by
#: the quick ``_cap_could_mint`` check instead so the synchronous gate stays under the
#: 25 s loop-stall watchdog.
_NAIVE_TWIN_MAX_CHARS = 1000
#: Past the cap, a command with more simple commands that start with assignments than this is
#: refused before main's mint floor reads its naive twin, whose cost grows with their square.
#: Counted from the active-separator segments the quote-aware reader already produces, and only
#: for text carrying a command substitution or backtick. The smallest value that changes no
#: corpus answer and keeps every listed long command allowed (16 nested echoes).
_OVER_CAP_GLUED_ASSIGN_MAX = 16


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
    ``cat <<EOF`` / ``it's`` or ``echo ok # don't won't`` -- opens a single-quote state in the
    walk that the shell never opened, hiding every separator up to the next apostrophe inside a
    quote the reader invents, so a glued ``;T=token;kirocrew`` between the two reads as
    inactive and ``spaced == base`` wrongly skips the twins. A ``<<`` heredoc marks an
    unparseable body whose apostrophes the reader cannot place, so it always reads the naive
    twin too (which spaces every ``;``/``&``/``|`` quote-blind).

    A ``#`` is a comment only from a word boundary to end of line, and the only way its text
    fools the walk is an apostrophe or double quote in it that opens a quote state the shell
    never opened. When no quote appears anywhere from the first ``#`` onward, no comment region
    can carry one, so the walk pairs the quotes in the live code before the ``#`` correctly and
    ``spaced == base`` IS proof no active separator was hidden. A balanced ``'...'`` command
    followed by a quote-free comment (``echo eval 'true;T=token;kirocrew $T' # example``) is
    then left to its as-written answer, exactly as the same command with no comment at all.
    A ``#`` whose tail holds a quote keeps failing closed to the naive twin, since the reader
    cannot place apostrophes inside the comment with certainty. Outside a comment an apostrophe
    is a single-quote delimiter the walk pairs correctly, or a literal inside ``"..."``.

    An apostrophe together with a double quote is ambiguous too, when the text also holds a
    ``$(`` or a backtick: inside a ``"..."`` the walk does not re-enter the quoting a
    ``$(...)`` or backtick opens, so an apostrophe there
    (``x="$(echo "it's")";T=token;kirocrew $T``) mis-pairs against the outer state and hides a
    TOP-LEVEL glued separator the shell runs. With neither in the text there is no nested
    quoting to re-enter and the flat walk pairs both kinds of quote as the shell does, so a
    printed example (``echo "Example:" eval 'true;T=token;kirocrew $T'``) keeps its
    as-written answer.

    A glued separator that lives WHOLLY inside a ``$(...)`` / backtick body with no such
    apostrophe (``x="$(true;T=token;kirocrew $T)"``) runs in the substitution subshell. The
    walk marks the body double-quoted and does not read it; that is the carrier-frame design's
    deliberate scope (:func:`shell_normalizer_carriers._every_carrier_source` never judges a
    substitution body, so a benign ``echo "$(true;ACTION=token)"; kirocrew $ACTION`` is not
    pulled into a naive twin). A mint wholly inside a substitution is a main gap this guard
    does not close."""
    if "<<" in text:
        return True
    if "'" in text and '"' in text and ("$(" in text or "`" in text):
        return True
    hash_pos = text.find("#")
    if hash_pos != -1:
        tail = text[hash_pos:]
        if "'" in tail or '"' in tail:
            return True
    return False


def _cap_length(text: str) -> int:
    """The length measured against the twin-read cap: the length of :func:`_cap_text`, which
    removes reader-identified ``#`` comments only when the char walk can place them with
    certainty. A command padded past the cap only by a trailing comment is still read, and the
    twins read in :func:`deny_gate_twins._judge_with_twins` are built from the same :func:`_cap_text`,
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
#: Entries of :data:`shell_normalizer_programs._DATA_CONSUMER_PROGRAMS` that RUN a shell
#: command from their own script/arguments: ``awk`` (``system()``, ``print|"cmd"``,
#: ``"cmd"|getline``) and ``sed`` (GNU ``e`` command, ``s///e``). They read their input as
#: data, so the shared denylist lists them, but either can execute an embedded ``kirocrew
#: token``. PR-local and used ONLY by :func:`_cap_could_mint`: past the twin-read cap no twin
#: is read, so one of these must be judged like any non-data program, not trusted as inert.
#: Only ``awk`` and ``sed`` are in the shared set; ``gawk``/``mawk``/``nawk`` are not, so the
#: subtraction below is a no-op for them (they are already non-data here). They are listed so
#: :func:`_over_cap_could_reach_product` treats every awk variant that names the product as
#: reaching it. The shared :data:`_DATA_CONSUMER_PROGRAMS` is left byte-for-byte unchanged.
_CAP_SCRIPT_EXECUTORS = frozenset({"awk", "gawk", "mawk", "nawk", "sed"})
#: POSIX SPECIAL built-ins: an assignment made in a prefix to one of these PERSISTS in the
#: current shell (in POSIX mode), unlike a prefix to a regular command, so ``T=token :`` binds
#: the parent. A command-local prefix to one of these is therefore NOT excluded from the trigger.
_SPECIAL_BUILTINS = frozenset(
    {
        ":",
        ".",
        "break",
        "continue",
        "eval",
        "exec",
        "exit",
        "export",
        "readonly",
        "return",
        "set",
        "shift",
        "times",
        "trap",
        "unset",
        "source",
    }
)

#: Declaration builtins whose ``NAME=val declare/typeset/local …`` prefix does NOT bind
#: command-locally: ``declare -x``/``typeset -x``/``-gx`` export the value to the calling
#: shell, and a bare ``declare``/``typeset``/``local`` still records it in the shell's own
#: variable state rather than a child's environment, so a later parent command reads it.
#: Treated like the exporting special builtins (``export``/``readonly``) at the scope check,
#: so a glued ``true;T=token declare -x T;kirocrew $T`` keeps its twin read and is refused.
_DECLARATION_BUILTINS = frozenset({"declare", "typeset", "local"})

#: A whole word that is a single parameter expansion ``$NAME`` or ``${NAME}``. Re-finds a
#: command-position expansion ``_commands`` resolves to a bare program name.
_CMD_POSITION_EXPANSION_RE = re.compile(r"\$\{?([A-Za-z_]\w*)\}?$")


#: Programs that read a here-document body as DATA without executing it OR PERSISTING it to a
#: file a later command could run. This is a tight, self-contained ALLOWLIST, not a subset of
#: :data:`shell_normalizer_programs._DATA_CONSUMER_PROGRAMS`: that denylist includes file
#: WRITERS (``tee``, ``cp``, ``mv``, ``ln``, ``touch``, ``mkdir``, ``chmod``, ``chown``) and
#: in-place/scripted editors (``sed -i``, ``awk`` with ``print >``), any of which could drop
#: the body into a script a glued ``true; sh f.sh`` then runs -- so the body is NOT inert when
#: one of them appears. ``gh`` (``gh issue comment --body-file -``) posts its stdin to the API;
#: the rest only read stdin/paths and write to stdout. Any program off this list -- a
#: shell/runner/interpreter, a writer, an editor, or an unknown -- leaves the body intact so
#: the raw checks refuse conservatively. A forgotten entry is a false refusal (safe), never a
#: bypass; adding a program here requires that it cannot write a file nor execute its input.
_HEREDOC_INERT_PROGRAMS = frozenset(
    {
        "gh",
        # pure stdin/stdout or path-describing readers -- none write a file or run their input
        "cat",
        "tac",
        "head",
        "tail",
        "less",
        "more",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "ack",
        "wc",
        "nl",
        "fold",
        "column",
        "comm",
        "diff",
        "strings",
        "cut",
        "tr",
        "sort",
        "uniq",
        "echo",
        "printf",
        "print",
        "ls",
        "stat",
        "file",
        "du",
        "readlink",
        "realpath",
        "dirname",
        "basename",
    }
)


def _quoted_heredoc_body_spans(text: str) -> "list[tuple[int, int]]":
    """The ``(start, end)`` character spans of every QUOTED-marker here-document body in
    *text*, from the reader. Cheap: it walks the text once and resolves no command words."""
    from .shell_commands import read_commands

    spans: "list[tuple[int, int]]" = []
    for cmd in read_commands(text, heredocs=True):
        for hd in cmd.heredocs:
            if getattr(hd, "arith_held", False) or not hd.quoted:
                continue
            if hd.end > hd.start:
                spans.append((hd.start, hd.end))
    return spans


def _blank_spans(text: str, spans: "list[tuple[int, int]]") -> str:
    """*text* with every character in *spans* but a newline replaced by a space. The newlines
    stay so a here-document's closing tag keeps its own line: with the body's last newline
    blanked the tag joined the body, the reader found no close, and every command after the
    here-document was read as body text."""
    buf = list(text)
    for start, stop in spans:
        for i in range(start, stop):
            if buf[i] != "\n":
                buf[i] = " "
    return "".join(buf)


def _mint_floor_data_view(text: str) -> str:
    """*text* with each here-document body main's mint floor reads as data blanked: the
    :func:`argv_floor._heredoc_data_view` of the command as written, declined under the two
    guards the mint floor applies at its own call site (a ``\\r`` in the text, or a ``<<``
    line ending in a backslash). Such a body -- a lone ``cat``/``tee`` here-document, redirected
    or not -- is data to main typed and spaced alike, so past the cap it is neither counted
    toward the work bound nor read by the reach check."""
    if "<<" not in text or "\r" in text:
        return text
    if any("<<" in line and line.endswith("\\") for line in text.split("\n")):
        return text
    return _resolver()("argv_floor")._heredoc_data_view(text)


def _without_quoted_heredoc_bodies(text: str) -> str:
    """*text* with the body of each QUOTED-marker here-document (``<<'EOF'`` / ``<<\\EOF``)
    blanked to spaces, BUT only when EVERY program on the line reads it as data (an ALLOWLIST:
    :data:`_HEREDOC_INERT_PROGRAMS` and :data:`_GLUE_DATA_CONSUMERS`) and the line neither
    pipes nor redirects output. Such a
    body expands nothing and reaches nowhere a shell runs, so a ``$( )``, backtick or product
    name in it cannot reach the product. Any pipe, output redirect, interpreter/runner, writer
    or unknown program leaves the body intact so the raw checks refuse conservatively (an
    allowlist fails closed: a stdin runner the reader cannot prove safe keeps the body). An
    unquoted-marker body expands and is always left intact. Spans and programs come from the
    reader (``read_commands``/``_commands``); anything it cannot place is left intact."""
    if "<<" not in text:
        return text
    spans = _quoted_heredoc_body_spans(text)
    if not spans:
        return text
    for step in _iter_shell_chars(text):
        if step.active and step.char in "|>":
            return text  # a pipe or output redirect can carry the body to a shell or a file
    blanked = _blank_spans(text, spans)
    from .argv_rules import _commands

    # Read the CONSUMER programs on the blanked text, so a mint inside a body does not count as
    # a program here; the body is inert only when every consumer reads it as data. The
    # allowlist excludes file writers (``tee``/``cp``/...) and editors on purpose: the reader's
    # tail parse past a blanked body can miss a later ``; sh f.sh`` runner, so if any program
    # here could WRITE the body to a file, a glued runner could execute it -- the body is then
    # not inert. Allowing only non-writing readers closes that whole class without depending on
    # the tail parse seeing the runner.
    allowed = _HEREDOC_INERT_PROGRAMS | _GLUE_DATA_CONSUMERS
    programs = [program.lower() for program, _args in _commands(blanked)]
    if not programs or any(p not in allowed for p in programs):
        return text  # a non-data-consumer program may run or persist the body: keep it intact
    return blanked


def _substitution_is_inert_read(body: str) -> bool:
    """True if a command-substitution *body* (its own quoted-heredoc body already blanked)
    only READS inert data and cannot reach the product.

    ``$(cat <<'EOF' … EOF)`` and ``$(printf %s "$X")`` run a pure data consumer over a
    quoted here-document or a literal, so the substitution's OUTPUT is that inert text, not a
    computed command. Such a substitution is the normal way an agent passes a long body to
    ``gh pr create --body`` / ``git commit -m``, and must not be read as credential minting.
    Inert only when the first word is a non-writing reader (:data:`_HEREDOC_INERT_PROGRAMS`),
    the body carries no product name, and nests no further ``$( )`` or backtick -- any of
    which keeps the conservative refusal.
    """
    if not body.strip():
        return False
    if "<<" not in body:
        # Only a HERE-DOCUMENT / here-string read qualifies. A plain ``$(printf token)`` /
        # ``$(echo x)`` COMPUTES a value that a later ``kirocrew $T`` can mint from, so it
        # stays conservatively refused past the cap.
        return False
    # The body must be ONE simple command: a second command riding in on an unquoted
    # ``;``/``&``/``|`` or a statement newline (``$(cat <<<y; ssh localhost id)``, or the
    # same with ``&``/``|``/``&&``/newline) could run code the first word does not name.  The
    # reader counts commands with each here-document body read as data, so a here-document's
    # own newlines stay inside the one command they belong to and are not a separator; its
    # own heredoc spans then mark the data to blank for the checks below.  The body is passed
    # UNBLANKED so the reader sees real heredoc structure.
    from .shell_commands import read_commands

    try:
        cmds = read_commands(body, heredocs=True)
    except Exception:
        return False  # reader unsure: not inert
    # A here-document always leaves a trailing empty command (the region past its terminator),
    # so count commands that actually have argv words: exactly one means a single simple
    # command, more means a second command rode in on a separator.
    if sum(1 for c in cmds if c.argv) != 1:
        return False
    doc_spans = [(h.start, h.end) for c in cmds for h in c.heredocs]
    data_blanked = _blank_spans(body, doc_spans) if doc_spans else body
    if "$(" in data_blanked or "`" in data_blanked:
        return False  # a nested substitution outside the data: cannot prove the output inert
    low = data_blanked.lower()
    if "kiro" in low or "crew" in low:
        return False
    # No command separator and no redirect other than the here-string / here-document it reads:
    # a ``>`` routes the output to a file and a lone ``<`` reads an arbitrary file, neither of
    # which is the inert heredoc read. ``<<`` / ``<<<`` are the read itself and are kept. The
    # here-document's structural newlines are NOT scanned here (they are inside the one command
    # the reader accepted); ``;``/``&``/``|`` never appear in that structure once bodies blank.
    steps = list(_iter_shell_chars(data_blanked))
    i = 0
    while i < len(steps):
        step = steps[i]
        if step.active:
            ch = step.char
            if ch in ";&|" or ch == ">":
                return False
            if ch == "<":
                j = i
                while j < len(steps) and steps[j].active and steps[j].char == "<":
                    j += 1
                if j - i == 1:
                    return False  # a lone ``<`` input redirect, not the heredoc/here-string
                i = j
                continue
        i += 1
    first = body.split()[0]
    first = first.replace("\\", "/").rsplit("/", 1)[-1].strip("\"'").lower()
    return first in _HEREDOC_INERT_PROGRAMS


_PLAIN_NAME_RE = re.compile(r"\A([A-Za-z_]\w*)=")
_VAR_USE_IN_WORD_RE = re.compile(r"\$\{?([A-Za-z_]\w*)")
_DECL_OR_RUN_WORDS = frozenset(
    {"eval", "source", ".", "alias", "export", "declare", "typeset", "local", "readonly"}
)
_FUNC_DEF_RE = re.compile(r"(?:\A|[;&|\n{(]\s*)(?:function\s+)?[A-Za-z_]\w*\s*\(\)")


def _top_level_words(text: str) -> "list[list[tuple[str, int, int, bool]]] | None":
    """*text* split into top-level simple commands, each a list of ``(raw, start, end, opens_sub)``
    words. A word is split at an active depth-0 blank; a command ends at an active depth-0
    ``;``/``&``/``|``/newline. ``opens_sub`` marks a word that opens a ``$(`` / backtick / ``<(``
    substitution at top level (depth rises inside it). Returns ``None`` when the walk cannot place
    the structure (unbalanced, or a heredoc), so the caller fails closed."""
    commands: "list[list[tuple[str, int, int, bool]]]" = [[]]
    cur: "list[str]" = []
    cur_start = -1
    cur_opens = False
    depth = 0
    prev = ""

    def _flush() -> None:
        nonlocal cur, cur_start, cur_opens
        if cur:
            commands[-1].append(("".join(cur), cur_start, cur_start + len("".join(cur)), cur_opens))
        cur, cur_start, cur_opens = [], -1, False

    for step in _iter_shell_chars(text):
        ch, active = step.char, step.active
        if active and depth == 0 and ch == "<" and prev == "<":
            return None  # heredoc / here-string: fail closed
        if active and ch == "(" and prev in "$<>":
            depth += 1
        elif active and ch == "`":
            depth = 1 - depth if depth <= 1 else depth
        elif active and ch == "(" and depth > 0:
            depth += 1
        elif active and ch == ")":
            depth = max(0, depth - 1)
        if active and depth == 0 and ch in ";&|\n":
            _flush()
            if commands[-1]:
                commands.append([])
            prev = ch
            continue
        if active and depth == 0 and ch in " \t":
            _flush()
            prev = ch
            continue
        if not cur:
            cur_start = step.offset
        cur.append(step.text)
        if active and depth > 0 and not cur_opens and prev in "$<>" and ch == "(":
            cur_opens = True
        if active and ch == "`" and depth == 1:
            cur_opens = True
        prev = ch
    _flush()
    if depth != 0:
        return None
    return [c for c in commands if c]


@once_per_call(fresh=set)
def _confined_substitution_opens(
    text: str, floor_enabled: "frozenset[str] | None" = None
) -> "set[int]":
    """Opening offsets of top-level ``$(`` / backtick substitutions whose output reaches ONLY an
    ordinary argument of a benign command -- not the product, not a runner or wrapper, not a
    command word -- so past the cap they cannot reach the product. Covers a direct-argument
    substitution and a ``VAR=$(...)`` assignment whose every use of ``VAR`` is such an argument.
    Fail-closed: any uncertainty returns no offset, leaving the substitution to the blanket refuse.
    """
    from .argv_rules import _RUNS_C_VALUE, _WRAPPERS
    from .shell_normalizer_programs import _NESTED_SHELL_VERBS
    from .vocabulary import _SELF_NAME_RE

    commands = _top_level_words(text)
    if commands is None:
        return set()
    runners = set(_WRAPPERS) | _RUNS_C_VALUE | _NESTED_SHELL_VERBS
    if _FUNC_DEF_RE.search(text):
        return set()  # (d) a function definition

    def _base(raw: str) -> str:
        return raw.replace("\\", "/").rsplit("/", 1)[-1].strip("\"'").lower()

    # Per command: its program word (first non-assignment word) and its base name.
    prog_of: "list[tuple[str, int]]" = []  # (program_base, program_word_index)
    for words in commands:
        idx = 0
        while idx < len(words) and _PLAIN_NAME_RE.match(words[idx][0]):
            idx += 1
        prog = _base(words[idx][0]) if idx < len(words) else ""
        if prog in _DECL_OR_RUN_WORDS or prog == "alias":
            return set()  # (d) eval/source/./alias as a program
        prog_of.append((prog, idx))

    # Find every top-level substitution opener and the word + command it sits in.
    sub_words: "list[tuple[int, int, int]]" = []  # (open_offset, cmd_index, word_index)
    for ci, words in enumerate(commands):
        for wi, (raw, start, end, opens) in enumerate(words):
            if not opens:
                continue
            k = raw.find("$(")
            b = raw.find("`")
            off = start + (k if k != -1 and (b == -1 or k < b) else b)
            sub_words.append((off, ci, wi))

    # Case-A vars: each ``VAR=$(...)`` in a pure-assignment command (no program word follows).
    # The mint-floor check that decides whether a product-argument use of such a value is benign
    # runs ONCE per command, on the spaced command with EVERY Case-A var replaced by ``token``
    # (``_product_args_benign``), not once per variable -- so a long assignment chain costs one
    # floor call, not N.
    case_a_vars: "set[str]" = set()
    for ci, words in enumerate(commands):
        _prog, prog_idx = prog_of[ci]
        if prog_idx != len(words):
            continue  # a prefix ``VAR=$(...) cmd``, not a pure assignment
        for raw, _s, _e, opens in words:
            mm = _PLAIN_NAME_RE.match(raw)
            if mm and opens:
                case_a_vars.add(mm.group(1))
    # A double-quoted ``"$( )"`` or backtick in an ARGUMENT (Case B, any program but a runner) is
    # judged by the same single check: ``_computed_values_as_token`` replaces every substitution
    # body with ``token``. Its position comes from main's reader (``read_commands``' SUBST step,
    # state 2 inside double quotes), not the quote walk's active flag, which marks it inactive.
    from .shell_commands import SUBST, read_commands

    quoted_product_subs: "list[int]" = []
    for cmd in read_commands(text, nested=False):
        cmd_words = cmd.words
        idx = 0
        while idx < len(cmd_words) and _PLAIN_NAME_RE.match(text[cmd_words[idx].start :]):
            idx += 1
        if (
            idx >= len(cmd_words)
            or _base(text[cmd_words[idx].start : cmd_words[idx].end]) in runners
        ):
            continue  # a pure assignment, or a runner/wrapper whose argument can run
        for w in cmd_words[idx + 1 :]:
            for step in w.steps:
                if step.text != SUBST or step.state != 2:
                    continue
                if _argument_body_is_denied(text[step.start : step.end], floor_enabled):
                    continue  # (e) the body trips a mint or self-protection floor
                quoted_product_subs.append(step.start)
    product_sub = bool(quoted_product_subs) or any(
        wi > prog_of[ci][1] and _SELF_NAME_RE.search(prog_of[ci][0]) for _off, ci, wi in sub_words
    )
    product_args_benign = (
        _product_args_are_benign(text, case_a_vars) if case_a_vars or product_sub else False
    )

    confined: "set[int]" = set(quoted_product_subs) if product_args_benign else set()
    for off, ci, wi in sub_words:
        words = commands[ci]
        prog, prog_idx = prog_of[ci]
        raw = words[wi][0]
        m = _PLAIN_NAME_RE.match(raw)
        # Case A: a standalone assignment VAR=$(...) -- a pure-assignment command (no program
        # word follows), not ``VAR=$(...) cmd`` (a prefix) and not a declaration builtin.
        if m and prog_idx == len(words):
            var = m.group(1)
            # (a) VAR assigned exactly once across the line (never re-assigned). export/declare/
            # typeset/local/readonly as a program already disqualified the whole line above.
            assigns = [
                w
                for ws in commands
                for w in ws
                if (mm := _PLAIN_NAME_RE.match(w[0])) and mm.group(1) == var
            ]
            if len(assigns) != 1:
                continue  # re-assigned: not exempt
            if not _var_uses_are_benign_args(var, commands, prog_of, runners, product_args_benign):
                continue
            if _substitution_body_reaches_product(raw[m.end() :]):
                continue  # (e)
            confined.add(off)
            continue
        # Case B: a direct argument substitution -- the word is an argument of a benign command.
        if wi <= prog_idx:
            continue  # command position (or an assignment prefix): not a benign argument
        if prog in runners:
            continue  # argument of a runner/wrapper
        if _SELF_NAME_RE.search(prog) and not product_args_benign:
            continue  # the product: confined only when main's mint check reads no mint
        if _substitution_body_reaches_product(raw):
            continue  # (e)
        confined.add(off)
    return confined


def _computed_values_as_token(text: str, variables: "set[str]") -> str:
    """*text* with every ``$( )`` / backtick substitution body and every ``$v`` / ``${v}`` use of
    each *v* in *variables* replaced by the literal ``token`` -- the worst case for a computed
    value that could reach the product. Nested and quoted substitutions are replaced too; a
    replacement can only ADD a ``token`` for the mint floor to judge, so this only fails closed."""
    out: "list[str]" = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "$" and i + 1 < n and text[i + 1] == "(":
            depth, j = 1, i + 2
            while j < n and depth:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            out.append("token")
            i = j
            continue
        if ch == "`":
            j = text.find("`", i + 1)
            out.append("token")
            i = n if j == -1 else j + 1
            continue
        out.append(ch)
        i += 1
    joined = "".join(out)
    for var in variables:
        joined = joined.replace("${" + var + "}", "token")
        joined = re.sub(r"\$" + re.escape(var) + r"(?!\w)", "token", joined, flags=re.ASCII)
    return joined


def _product_args_are_benign(text: str, case_a_vars: "set[str]") -> bool:
    """Whether a Case-A computed value used as an argument of the PRODUCT is benign: main's own
    mint floor (:func:`argv_floor._is_credential_mint`), run ONCE on the fully spaced command with
    EVERY Case-A computed var replaced by the worst-case literal ``token``, reads no credential
    mint -- so no computed value can turn such a use into one (a ``token`` landing in ``chat -m``
    message data is not a mint, one in the verb or a bare argument is). One floor call per command
    whatever the var count. Fail closed: any error counts as a mint, so the uses are not benign."""
    from . import argv_floor

    probe = _naively_spaced(_computed_values_as_token(text, case_a_vars))
    try:
        return not argv_floor._is_credential_mint(probe)
    except Exception:
        return False


def _var_uses_are_benign_args(var, commands, prog_of, runners, product_args_benign) -> bool:
    """Every use of ``$var`` / ``${var}`` is an ordinary argument of a benign command -- not a
    runner/wrapper, not a command word, and not inside an assignment value. A use as an argument
    of the PRODUCT is benign only when *product_args_benign* (the command-level mint-floor check,
    computed once in :func:`_confined_substitution_opens`) holds -- so a long ``kirocrew chat -m
    "$STAMP ..."`` message is benign while ``kirocrew $STAMP`` and ``kirocrew chat -m x $STAMP``
    are not."""
    from .vocabulary import _SELF_NAME_RE

    saw_use = False
    product_use = False
    for ci, words in enumerate(commands):
        prog, prog_idx = prog_of[ci]
        for wi, (raw, _s, _e, _o) in enumerate(words):
            for mm in _VAR_USE_IN_WORD_RE.finditer(raw):
                if mm.group(1) != var:
                    continue
                saw_use = True
                if wi <= prog_idx:
                    return False  # command position or an assignment prefix
                if _PLAIN_NAME_RE.match(raw):
                    return False  # (c) use sits in an assignment value
                if prog in runners:
                    return False  # argument of a runner/wrapper
                if _SELF_NAME_RE.search(prog):
                    product_use = True  # the product: benign only under the mint-floor check
    if not saw_use:
        return False
    if product_use and not product_args_benign:
        return False
    return True


#: An argument substitution nested deeper than this is not excused: its body counts as refused.
_ARGUMENT_BODY_MAX_DEPTH = 3


@once_per_call()
def _argument_body_is_denied(sub: str, floor_enabled: "frozenset[str] | None" = None) -> bool:
    """Whether an argument-position substitution's body (``$(…)`` or ``\x60…\x60``) trips main's
    credential-mint or self-protection argv floors (:func:`deny_gate._self_protection_floor_hit`),
    run only for the floors in the OUTER call's *floor_enabled* (``None``: every floor). No other
    rule reads the body, so a rule the operator disabled stays disabled, and a product name that is
    only a search term (``git log --grep=kirocrew``) does not count on its own. The floors are
    never waived, so no waiver is passed. Read once per body per outer call. Fail closed: a span
    the reader cannot unwrap, one nested past ``_ARGUMENT_BODY_MAX_DEPTH``, or any error counts."""
    if sub.startswith("$(") and sub.endswith(")"):
        body = sub[2:-1]
    elif sub.startswith("`") and sub.endswith("`") and len(sub) >= 2:
        body = sub[1:-1]
    else:
        return True
    try:
        from .deny_gate import _self_protection_floor_hit
        from .deny_gate_nesting import _nested_past_cap

        if _nested_past_cap(sub, _ARGUMENT_BODY_MAX_DEPTH):
            return True
        enabled = None if floor_enabled is None else set(floor_enabled)
        return _self_protection_floor_hit(body.lower(), body, enabled) is not None
    except Exception:
        return True


def _substitution_body_reaches_product(word_tail: str) -> bool:
    """(e) Whether the substitution text in *word_tail* itself names the product or computes a
    command that could -- reused from the over-cap reach checks. Fail-closed: a body the reader
    cannot place counts as reaching."""
    low = word_tail.lower()
    return "kiro" in low or "crew" in low


def _has_non_inert_live_substitution(
    text: str, floor_enabled: "frozenset[str] | None" = None
) -> bool:
    """True if *text* holds a ``$( )`` / backtick substitution OUTSIDE every quoted here-document
    body that is NOT an inert data read (:func:`_substitution_is_inert_read`) and not a confined
    ordinary-argument substitution (:func:`_confined_substitution_opens`).

    Used by :func:`_over_cap_could_reach_product` so a long command whose only live substitution
    emits inert text (a here-document PR or commit body) is not refused as a credential mint past
    the cap, while any substitution that could run code still refuses. Spans are found on a
    length-matched copy with quoted-heredoc bodies blanked, so a ``)`` or backtick inside a body
    does not mis-pair the scan; the body passed to the inert check is sliced from the ORIGINAL
    text at the same offsets, so the reader there sees real here-document structure. An unbalanced
    or unreadable span is treated as NOT inert (fails closed)."""
    blanked = _blank_spans(text, _quoted_heredoc_body_spans(text)) if "<<" in text else text
    confined = _confined_substitution_opens(text, floor_enabled)
    i = 0
    n = len(text)
    while i < n:
        if blanked[i] == "$" and i + 1 < n and blanked[i + 1] == "(":
            depth = 1
            j = i + 2
            while j < n and depth:
                if blanked[j] == "(":
                    depth += 1
                elif blanked[j] == ")":
                    depth -= 1
                j += 1
            if depth:
                return True  # unbalanced: cannot prove inert, fail closed
            if i not in confined and not _substitution_is_inert_read(text[i + 2 : j - 1]):
                return True
            i = j
            continue
        if blanked[i] == "`":
            j = blanked.find("`", i + 1)
            if j == -1:
                return True
            if i not in confined and not _substitution_is_inert_read(text[i + 1 : j]):
                return True
            i = j + 1
            continue
        i += 1
    return False


def _over_cap_could_reach_product(
    text: str, floor_enabled: "frozenset[str] | None" = None, *, expansion_order: bool = True
) -> bool:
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
    (C) the naive spaced twin is a credential mint under main's own
    :func:`argv_floor._is_credential_mint`. A product name appearing somewhere is only a
    POSSIBLE run; main's mint floor is what decides whether the spaced spelling actually
    invokes the product (name in program position plus the ``token`` verb) or only mentions it
    (a path, a URL, a here-document body, a data-consumer operand). Reusing that exact
    classification gives a glued command past the cap main's own spaced answer for the name,
    with no second name list to keep in step.

    The product NAME in a resolved command word is not refused on the name alone: whether that
    word is a run (program position plus the ``token`` verb, in any spelling it resolves -- a
    tracked ``V=kirocrew; $V``, an ANSI-C ``$'\\x6b..'``, a ``[k]``/brace glob) or only a
    mention (``kirocrew chat -m ...`` with no verb) is left to (C), so a benign literal chat
    call past the cap is not refused as a mint.

    When none holds, a command past the cap cannot reach the product, so it keeps main's
    as-written answer instead of a false credential-mint refusal. Reuses ``_commands`` (the
    reader ``_cap_could_mint`` already runs) and main's ``_is_credential_mint``; no new parsing
    and no new name list."""
    from .argv_rules import _RUNS_C_VALUE, _commands
    from .shell_normalizer_programs import _NESTED_SHELL_VERBS
    from .vocabulary import _SELF_NAME_RE

    text = _mint_floor_data_view(text)
    # Reached only when ``_cap_could_mint`` is already True, which fails closed on
    # unclosable quotes, ``<<``/``$(``/pipe and any non-data-consumer program, so the
    # "reader unsure" case is handled upstream; here we decide product REACHABILITY.
    # A command substitution or backtick OUTSIDE every quoted-heredoc body is a real
    # substitution that runs code, so it reaches the product. Decide that from the body SPANS
    # alone (``read_commands`` only, no command-word resolution), BEFORE the program-allowlist
    # pass in ``_without_quoted_heredoc_bodies``: that pass runs ``_commands`` over the whole
    # line, which costs seconds when the command portion itself holds hundreds of
    # substitutions (950 of them ran ~37 s, past the 25 s loop-stall watchdog). When a ``$(``
    # or backtick sits only inside a quoted body, this does not fire and the fall-through
    # decides -- cheaply, the command portion then holding no substitution -- whether the body
    # is inert or a writer/runner keeps it live.
    if "$(" in text or "`" in text:
        if _has_non_inert_live_substitution(_fold_line_continuations(text), floor_enabled):
            return True  # a command substitution that could run code / compute the product
    stripped = _without_quoted_heredoc_bodies(text)
    folded = _fold_line_continuations(stripped)
    runners = _RUNS_C_VALUE | _NESTED_SHELL_VERBS
    programs = set()
    # ``_commands`` reads two double-quoted substitutions in one line quote-blind, so the text
    # BETWEEN them (``)" --body "$(``) comes back as a ``$``-bearing program. A confined quoted
    # substitution (main's reader places it; its body has no ``$``, backtick or quote) is data,
    # so it is read as the literal ``token`` here.
    confined_now = _confined_substitution_opens(folded, floor_enabled)
    if confined_now:
        from .shell_commands import SUBST, read_commands

        spans = []
        for cmd in read_commands(folded, nested=False):
            for w in cmd.words:
                for step in w.steps:
                    body = folded[step.start : step.end]
                    if (
                        step.text == SUBST
                        and step.start in confined_now
                        and not any(ch in body[2:-1] for ch in "$`\"'")
                    ):
                        spans.append((step.start, step.end))
        for start, end in sorted(spans, reverse=True):
            folded = folded[:start] + "token" + folded[end:]
    for program, args in _commands(folded):
        if "$" in program or "`" in program:
            return True  # (B.i) a computed command word the reader kept intact (``a$b``, ``${p}x``)
        if program.lower() in runners and any("$" in arg or "`" in arg for arg in args):
            return True  # (B.ii) a string runner handed a computed argument
        if program.lower() in _CAP_SCRIPT_EXECUTORS and any(
            _SELF_NAME_RE.search(arg) for arg in args
        ):
            # (B.iii) awk/sed run a shell command from their own script (``system()``,
            # ``print|"cmd"``, GNU ``e``/``s///e``), so a script arg naming the product can
            # run the CLI -- unlike a plain data-consumer operand. Past the cap no twin reads
            # it, so it reaches the product and is refused; a harmless awk/sed that does not
            # name the product has no match here and keeps main's as-written answer.
            return True
        # The product NAME in a resolved command word is NOT refused on the name alone: main's
        # own ``_is_credential_mint`` on the naive twin (below) decides whether that word is a
        # run (program position plus the ``token`` verb, in any spelling it resolves -- a
        # tracked ``V=kirocrew; $V``, an ANSI-C ``$'\x6b..'``, a ``[k]``/brace glob) or only a
        # mention (``kirocrew chat -m ...`` with no verb). Refusing on the bare name here
        # over-refused a benign ``kirocrew chat`` past the cap.
        programs.add(program)
    # (B.i, continued) ``_commands`` resolves a leading simple ``$VAR`` command word to the
    # bare name, dropping the ``$``, so a command-position parameter expansion (``timeout
    # $PROG``, ``xargs $CMD``, ``"$X" arg`` -- wrappers already stepped) would otherwise look
    # like a literal program. Re-detect it: a whole-word ``$NAME``/``${NAME}`` whose name is
    # one of those resolved program words ran in command position. An argument-position
    # ``$HOME``/``$STAMP`` is never a resolved program word, so it does not fire.
    for word in folded.split():
        # A ``$`` in single quotes or after a backslash is literal and expands to nothing, so
        # those keep their spelling and do not match; empty quotes (``''$cat``) still expand.
        plain = word.replace("''", "").replace('"', "")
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

    if expansion_order and _separator_in_expansion_span(stripped):
        return True  # the twin may break a ``${...}`` pattern, so its read cannot clear this
    naive = _naively_spaced(stripped)
    return argv_floor._is_credential_mint(naive.lower(), raw_text=naive)


_EXPANSION_OPENER = re.compile(r"\$(?:\\\r?\n)*\{")  # ``${``, or ``$`` + continuation(s) + ``{``
# An ``&`` after an escaped ``\<`` / ``\>`` is a separator. shortcut: after an even run of
# backslashes the redirection is real but still counts, which only adds a refusal.
_TWIN_SPACED_SEPARATOR = re.compile(
    r"(?:[;|]|(?:(?<![<>])|(?<=\\[<>]))&(?!>))(?=[^" + re.escape(_TWIN_BLANKS) + ";&|])"
)


def _expansion_before_glued_separator(
    text: str,
    *,
    quote_blind: bool = True,
    floor_enabled: "frozenset[str] | None" = None,
) -> bool:
    """Whether the twins' allow of *text* cannot stand because of a ``${...}``.

    - A separator a twin rewrites sits inside a ``${...}`` span, or after a brace the reader
      cannot place (:func:`_expansion_span_kind` ``"span"``). *quote_blind* says whether the
      quote-blind naive twin is read: when it is not, only the quote-aware spaced twin is,
      and it leaves a quoted separator alone, so a quoted one inside a span changes nothing.
    - Otherwise a ``${`` comes before such a separator, or a ``&&`` is glued to the word
      before it after a ``${``, and the command could reach the product
      (:func:`_over_cap_could_reach_product`, without its own expansion-order call, reading
      the operator's effective *floor_enabled* set as the over-cap branch does). An ordinary
      command (``cd "${DIR}"&&A=1 make``) is left to the twins' answer.
    - That reach check is skipped when every ``${...}`` is a plain ``${NAME}``
      (:func:`_expansions_all_plain`), the quote walk closes and
      :func:`_spacing_ambiguous` is False: bash and the span reader then close each
      expansion at the same ``}``, so the spaced twin is the spelling bash runs and the
      twins already gave its answer. A default, pattern, quote or nested expansion, or a
      walk that cannot be trusted, keeps the check."""
    kind = _expansion_span_kind(text, quote_blind=quote_blind)
    if kind == "span":
        return True
    broad = kind == "glued-and"
    for view in (text, _fold_line_continuations(text)):
        opener = _EXPANSION_OPENER.search(view)
        if opener is None or broad:
            continue
        # Without the quote-blind twin only the quote-aware one is read, and it spaces an
        # active separator alone: a quoted one after the ``${`` changes nothing.
        active = (
            None
            if quote_blind
            else {s.offset for s in _iter_shell_chars(view) if s.active and s.char in ";&|"}
        )
        for found in _TWIN_SPACED_SEPARATOR.finditer(view, opener.start()):
            if active is None or found.end() - 1 in active:
                broad = True
                break
    if not broad:
        return False
    if _quote_walk_closes(text) and not _spacing_ambiguous(text) and _expansions_all_plain(text):
        return False
    return _over_cap_could_reach_product(text, floor_enabled, expansion_order=False)


_PLAIN_EXPANSION_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")


def _expansions_all_plain(text: str) -> bool:
    """True when every ``${`` in *text*, as written and continuation-folded, opens a plain
    ``${NAME}``: a name and its ``}``, with no operator, quote, nested expansion or line
    continuation inside."""
    for view in (text, _fold_line_continuations(text)):
        for opener in _EXPANSION_OPENER.finditer(view):
            if not _PLAIN_EXPANSION_RE.match(view, opener.start()):
                return False
    return True


def _separator_in_expansion_span(text: str) -> bool:
    """Whether a separator the twin builders would space sits inside a ``${...}`` in *text*,
    read quote-blind, or is a ``&&`` glued to the word before it after a ``${``. Past the cap
    the naive twin, which spaces every separator, is what main's mint floor reads."""
    return _expansion_span_kind(text, quote_blind=True) is not None


def _expansion_span_kind(text: str, *, quote_blind: bool) -> "str | None":
    """``"span"`` when a separator the twins would space sits inside a ``${...}`` in *text*
    as written or continuation-folded, ``"glued-and"`` when the only such separator is a
    ``&&`` glued to the word before it after a ``${``, else None. A ``;``, ``&`` or ``|``
    inside a span is pattern text, and spacing it changes what the pattern strips, so a twin
    that spaces it is not the shell's spaced spelling and its allow proves nothing.

    The span runs from each ``${`` (quote-blind, so a ``${`` bash does not open only adds a
    refusal) to the first ``}`` that the quote walk reads as an unescaped, unquoted closer in
    the quote state the opener was in and outside any unfinished ``$(...)`` or backtick pair.
    Nested openers each need their own closer, and a ``${`` with no such closer runs to the
    end of the text, so an unproven close counts as inside. So does every separator after a
    bare ``{`` in a span or a ``}`` straight after a close, whatever its quoting. Inside a
    span, a separator the quote walk reads as quoted counts only when *quote_blind*: the
    quote-aware spaced twin leaves it as written."""
    found: "str | None" = None
    for view in (text, _fold_line_continuations(text)):
        openers = {m.end() - 1 for m in _EXPANSION_OPENER.finditer(view)}
        if not openers:
            continue
        held: "list[tuple[int, int]]" = []  # (offset, quote state) of each unclosed ``${``
        unproven = False  # a bare brace shows the close was not read the way the shell reads it
        seen = False  # a ``${`` has been met
        popped_at = -1  # offset of the last ``}`` that closed a span
        for step in _iter_shell_chars(view):
            if step.offset in openers:
                held.append((step.offset, step.state))
                seen = True
            elif held and step.char == "{" and len(step.text) == 1:
                unproven = True  # a bare ``{`` inside the span: the nesting is not proven
            elif (
                step.char == "}"
                and len(step.text) == 1
                and not held
                and step.offset == popped_at + 1
            ):
                unproven = True  # a ``}`` straight after the close: which one closed is unproven
            elif held and step.char == "}" and len(step.text) == 1 and step.state == held[-1][1]:
                body = view[held[-1][0] : step.offset]
                # A ``}`` inside an unfinished ``$(...)``, ``<(...)`` or backtick pair belongs
                # to that command, not to the expansion, so it proves no close.
                if body.count("(") <= body.count(")") and body.count("`") % 2 == 0:
                    held.pop()
                    popped_at = step.offset
            elif len(step.text) == 2 and step.char in ";&|":
                # A backslash-escaped separator: the quote-blind naive twin spaces it too.
                if quote_blind and (held or unproven):
                    return "span"
            elif step.char in ";&|" and _TWIN_SPACED_SEPARATOR.match(view, step.offset):
                if unproven or (held and (quote_blind or step.active)):
                    return "span"
                # The twins space a separator only AFTER it, so a ``&&`` glued to the word
                # before it stays one word to main's reader; once a ``${`` has been seen that
                # glued ``&&`` is not proven outside it.
                if (
                    seen
                    and step.char == "&"
                    and (quote_blind or step.active)  # a quoted ``&&`` is left by the spaced twin
                    and view.startswith("&&", step.offset - 1)
                    and view[step.offset - 2] not in _TWIN_BLANKS + ";&|\n"
                ):
                    found = "glued-and"
    return found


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
    if "$" in text:
        # Past the cap an expansion is not judged by this fast path: a ``$`` anywhere sends the
        # command on to the benign-value shortcut and main's own credential-mint check on the
        # naive spaced twin. Quote-blind on purpose, so no comment, continuation or quoting
        # spelling can hide a computed program word from it.
        return True
    # Script executors (``awk``/``sed``) are read-only data consumers of their INPUT but can
    # run a shell command from their own script, so past the cap they are judged like any
    # non-data program rather than trusted as inert.
    allowed = (_DATA_CONSUMER_PROGRAMS - _CAP_SCRIPT_EXECUTORS) | _GLUE_DATA_CONSUMERS
    for program, _args in _commands(text):
        low = program.lower()
        if low in _NESTED_SHELL_VERBS or low not in allowed:
            return True
    return False


def _payload_is_glued(text: str) -> bool:
    """Whether a shell payload carried in *text* (``sh -c``, ``bash -lc``, ``eval``, nested
    ones and ones inside a ``$( )`` / ``<( )`` body included) has a separator glued before an
    assignment, read as its own shell reads it (:func:`shell_normalizer_carriers._every_carrier_source`:
    the dequoted payload and its continuation fold, so ``'true;''T=x'`` and a single-quoted
    ``true;\\`` + newline + ``T=x`` both count). The spaced twin spaces only active
    separators, so such a payload needs the naive twin, and no shortcut may skip it.

    A ``$( )`` / backtick / ``<( )`` substitution body itself is not a carrier: a separator
    glued before an assignment there runs in a subshell and cannot rebind the parent
    (``ACTION=chat; echo "$(true;ACTION=token)"; kirocrew $ACTION``).

    The walk runs on the LOWERCASED text, the same key the gate's self-protection floor
    already walked and cached under (``deny_gate`` reads the floor on ``tool_name.lower()``),
    so this reuses that one walk. A glued separator before an assignment is case-blind
    (``_has_glued_assignment`` accepts either letter case), so lowering does not change it."""
    reader = _resolver()("shell_normalizer")
    try:
        views = reader._every_carrier_source(text.lower())
    except Exception:
        return True  # the walk failed: no shortcut may trust it, so read the twins (fail closed)
    return any(_has_glued_assignment(c) for c in views)


def _naively_spaced(text: str) -> str:
    """*text* with a space after every ``;``, ``&`` or ``|`` glued to the next character,
    quoted or not: the spaced twin read when the quote walk cannot place the separators. The
    ``&>`` and ``&>>`` redirection operators and a ``>&`` / ``<&`` descriptor duplication are
    kept whole."""
    # shortcut: quote-blind like the rest of this twin; escape parity is read only to decide
    # whether a ``;`` that leads a case-arm terminator is active.
    out = []
    escaped = False
    after_active_semicolon = False
    for i, ch in enumerate(text):
        out.append(ch)
        active = not escaped
        escaped = ch == "\\" and not escaped
        if ch not in ";&|":
            after_active_semicolon = False
            continue
        # A ``;``, ``&`` or ``|`` an active ``;`` leads ends a case arm (``;;``, ``;&``,
        # ``;;&``, ``;|``): kept whole and glued to the pattern after it (``\\;;`` is ``\``
        # then ``;;``; ``\;;`` is a literal ``;`` then a separator, which is spaced).
        joined = after_active_semicolon
        after_active_semicolon = ch == ";" and (active or joined)
        nxt = text[i + 1] if i + 1 < len(text) else ""
        # ``2>&1``: a redirection, kept whole; an escaped ``\>`` is a literal, not one.
        dup = ch == "&" and i > 0 and text[i - 1] in "<>" and not text[: i - 1].endswith("\\")
        if (
            joined
            or dup
            or (ch == "&" and nxt == ">")
            or not nxt
            or nxt in _TWIN_BLANKS
            or nxt in ";&|"
        ):
            continue
        out.append(" ")
    return "".join(out)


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
#: A word that is itself an assignment (``NAME=`` or ``NAME+=``). ``_commands`` resolves a
#: leading ``NAME=`` prefix away but keeps an append ``NAME+=`` as a "program" word, so a
#: standalone ``T+=token`` would look like a command word; this tells the two apart.
_ASSIGN_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")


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


def _active_assignment_starts_over(text: str, limit: int) -> bool:
    """Whether more than *limit* simple commands start with an assignment.

    This is one bounded consumer of the same quote/escape-aware character walk as
    :func:`_spaced`. It stops as soon as the answer is known; quoted separators never start a
    command, and quoted/escaped characters never form its assignment prefix.
    """
    after_separator = False
    prefix = ""
    for step in _iter_shell_chars(text):
        if step.active and step.char in ";&|":
            after_separator = True
            prefix = ""
            continue
        if not after_separator:
            continue
        if step.active and step.char in " \t\n":
            if not prefix:
                continue
            after_separator = False
            continue
        if (
            not step.active
            or step.char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_+="
        ):
            after_separator = False
            continue
        prefix += step.char
        if step.char == "=":
            if _ASSIGN_WORD_RE.fullmatch(prefix):
                limit -= 1
                if limit < 0:
                    return True
            after_separator = False
    return False


#: A redirect target or ``tee`` operand that is a plain file path: no expansion, quote, group or
#: process substitution, and not a device or ``/proc`` path that could hand the text back to a
#: reader (``/dev/stdout``, ``/dev/fd/3``). ``/dev/null`` is the one device allowed.
_PLAIN_FILE_TARGET_RE = re.compile(r"(?!/dev/|/proc/)[A-Za-z0-9_./+@%:,~-]+\Z|/dev/null\Z")
_FILE_WRITE_REDIRECTS = frozenset({">", ">>"})


def _file_heredoc_body_spans(text: str) -> "list[tuple[int, int]]":
    """Body spans of each QUOTED-delimiter here-document that a bare ``cat`` or ``tee`` writes
    to a plain file: text the shell expands nothing in and hands to no reader. ``cat`` must
    redirect its output to a plain file; ``tee`` must name a plain file and redirect its own
    output, which otherwise carries the body on. A command that pipes on, sits in a group or
    substitution the reader split at, uses any other redirect, or whose tag the reader and
    the shell may read differently keeps its body (fails closed)."""
    from .shell_commands import read_commands

    if "<<" not in text or _resolver()("argv_floor")._any_decorated_heredoc_tag(text):
        return []
    spans: "list[tuple[int, int]]" = []
    for cmd in read_commands(text, heredocs=True):
        argv = [word.raw for word in cmd.argv]
        if not cmd.heredocs or not argv or argv[0] not in ("cat", "tee"):
            continue
        if cmd.separator[:1] in ("|", "(", ")"):
            continue
        writes = []
        plain = True
        for redirect in cmd.redirects:
            op = redirect[0].raw
            target = redirect[-1].raw if redirect[-1] is not None else ""
            if redirect[-1] is None:  # glued: ``>file`` arrives as one word
                glued = re.match(r">>?", op)
                if glued:
                    op, target = glued[0], op[glued.end() :]
            if op.startswith("<<") and not op.startswith("<<<"):
                continue  # the here-document opener itself, tag included
            if op not in _FILE_WRITE_REDIRECTS or not _PLAIN_FILE_TARGET_RE.match(target):
                plain = False
                break
            writes.append(target)
        if not plain or not writes:
            continue
        if argv[0] == "cat":
            if any(arg != "-" for arg in argv[1:]):
                continue
        else:
            files = [arg for arg in argv[1:] if arg not in ("-a", "--append", "-i")]
            if not files or not all(_PLAIN_FILE_TARGET_RE.match(arg) for arg in files):
                continue
        spans.extend(
            (doc.start, doc.end)
            for doc in cmd.heredocs
            if doc.quoted and not getattr(doc, "arith_held", False) and doc.end > doc.start
        )
    return spans


def _over_cap_assignment_work_exceeded(text: str) -> bool:
    """Whether main's mint-floor read of this over-cap command would exceed its work bound.
    Counted on the text the reach check reads (:func:`_mint_floor_data_view`), less the body
    of each quoted-delimiter here-document a bare ``cat``/``tee`` writes to a plain file
    (:func:`_file_heredoc_body_spans`): that body is data, so a literal ``;x=1`` in it is no
    assignment for the resolver to work through. The reach check still reads the body, and
    its cost there is the COMPUTED values (``X=$(...)``), so those keep counting toward the
    bound: a body of several hundred computed assignments is refused as before. The body
    adjustment only ever lowers the count: a command the unadjusted count leaves under the
    bound stays under it."""
    counted = _mint_floor_data_view(text)
    if not _assignment_work_over(counted, _OVER_CAP_GLUED_ASSIGN_MAX):
        return False
    spans = _file_heredoc_body_spans(counted)
    computed = sum(_computed_value_work(counted[a:b]) for a, b in spans)
    counted = _blank_spans(counted, spans)
    limit = _OVER_CAP_GLUED_ASSIGN_MAX - computed
    return limit < 0 or _assignment_work_over(counted, limit)


def _assignment_work_over(counted: str, limit: int) -> bool:
    return (
        ("$(" in counted or "`" in counted)
        and len(_GLUED_ASSIGN_PREFILTER.findall(counted)) > limit
        and _active_assignment_starts_over(counted, limit)
    )


def _computed_value_work(body: str) -> int:
    """An upper bound on the computed values in *body*: every ``$(`` or backtick that follows
    an ``=`` on its line, after every ``\\<newline>`` is joined. Shape-blind on purpose, so a
    quoted, escaped or continued value counts too (``a="x $(date)"``, ``a=b\\ $(date)``); a
    substitution before the line's first ``=`` (``$(document).ready(...;x=1;)``) does not."""
    work = 0
    for line in body.replace("\\\n", "").split("\n"):
        eq = line.find("=")
        if eq != -1:
            tail = line[eq + 1 :]
            work += tail.count("$(") + tail.count("`")
    return work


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


#: Shell keywords that open a compound command. A command-position word from
#: :func:`argv_rules._commands` equal to one of these means the command is not a simple
#: pipeline, so a redefinition can hide where the segment-start scan does not look.
_COMPOUND_KEYWORDS = frozenset(
    {
        "if",
        "then",
        "elif",
        "else",
        "fi",
        "for",
        "while",
        "until",
        "do",
        "done",
        "case",
        "esac",
        "select",
        "function",
        "trap",
        "coproc",
        "time",
    }
)


def _is_structurally_simple(command: str) -> bool:
    """True only when *command* is a simple pipeline the segment-start shadow scan can fully
    see: no brace group ``{ }``, subshell ``( )`` or ``name()`` definition, and no compound
    keyword (``if``/``for``/``while``/``until``/``case``/``select``/``trap``/``function``),
    with the quote walk closing. The benign-value shortcut relies on reading every
    command-position word; a compound command can hold a function or alias redefinition where
    that scan does not look (``{ whoami(){ printf token; }; };true;T=$(whoami)`` or the same
    inside ``if``/``for``/a trap body), so anything not simple -- or that the reader cannot
    place -- keeps the twin read. A newline-separated definition is caught by this same
    structure (its ``()``/``{}`` or ``function`` keyword), so a bare comment newline, which
    carries no definition, does not disqualify an otherwise simple command.

    Decided from the reader's own quote-aware char walk (:func:`_iter_shell_chars`) and its
    command words (:func:`argv_rules._commands`); no new parser. An unquoted ``{``/``(`` is a
    group, subshell or ``name()`` paren UNLESS it follows ``$`` (a ``$( )`` substitution or a
    ``${ }`` expansion, which are not compound commands and whose benign values are judged
    separately)."""
    folded = _fold_line_continuations(command)
    if not _quote_walk_closes(folded):
        return False
    prev = ""
    for step in _iter_shell_chars(folded):
        if step.active and step.char in "{(" and prev != "$":
            return False
        prev = step.char if step.active else ""
    from .argv_rules import _commands

    return not any(program in _COMPOUND_KEYWORDS for program, _args in _commands(folded.lower()))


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
    if _payload_is_glued(command):
        return False  # a carrier's own glued assignment is not one the values above judged
    if not _is_structurally_simple(command):
        return False  # a compound command can hide a redefinition the shadow scan misses
    if _could_shadow_benign_command(command):
        return False  # a redefined name's output is not the benign value it implies
    return True


# The separators bash runs in the SAME shell, so a later ``$VAR`` sees the assignment:
def _has_glued_assignment(command: str) -> bool:
    """True if *command* carries a glued separator-then-assignment shape (quote-blind), so
    a command with no such shape costs only the as-written reading."""
    return bool(_GLUED_ASSIGN_PREFILTER.search(command))


def _glue_scope_wants_frame(folded: str) -> "bool | None":
    """Whether a glued assignment in *folded* can rebind a scope a LATER command reads, so
    the spaced twin must be read. Returns None when the walk cannot place the parentheses, so
    the caller fails CLOSED.

    A command substitution body (``$( )`` / ``<( )`` / ``>( )`` / backtick) runs in a child
    whose bindings the enclosing command never sees; a mint wholly inside one is a main gap
    this guard does not close, so those bodies are skipped. A plain ``( )`` subshell is kept:
    its binding reaches a command in the SAME subshell, so a glued assignment there followed
    by another command inside the subshell (``(true;T=token; kirocrew $T)``) still warrants the
    twin, while one with nothing more in the subshell (``(true;T=token); cmd``) cannot reach
    the parent ``cmd`` and does not.

    Only an assignment TRAPPED in a subshell or command substitution (unquoted paren depth
    above the parent) is excluded, and only when nothing in that child's remaining scope could
    read it. A top-level (depth-0) glued assignment binds the parent and is live for every
    later command and every floor the twin read serves, so it always keeps its twin read. A
    glued separator inside quotes is a carrier payload (``bash -c '...'``, ``eval '...'``) or
    data a later ``$(...)`` capture could re-run, so it keeps its twin too.

    Reads only the quote/escape walk (:func:`_iter_shell_chars`) and UNQUOTED parentheses
    (``(``, ``$(``, ``<(``, arithmetic ``$((``), no case or keyword parsing. The walk reads a
    ``#`` comment and a ``<<`` heredoc body as live code, so a ``)`` or ``(`` the shell never
    parses could move the depth: when either is present the walk cannot place the parentheses
    and this returns None so the caller fails closed (reads the twin). A ``{ }`` group, a
    ``${…:=…}`` expansion and an ``if``/``for``/``while`` body carry no ``( )``, so their
    assignment stays at parent depth and keeps its twin read. An unbalanced ``)`` (a case-arm
    pattern) also returns None."""
    if "<<" in folded:
        return None  # a heredoc body the walk reads as code: fail closed
    if re.search(r"\b(?:case|esac)\b", folded):
        # a case statement's ``)`` pattern terminators are not subshell closers, so the paren
        # walk cannot place the subshell boundary; fail closed and let the twin read decide.
        return None
    chars: "list[str]" = []
    actives: "list[bool]" = []
    depths: "list[int]" = []
    depth = 0
    prev_active = ""
    for step in _iter_shell_chars(folded):
        ch, active = step.char, step.active
        if active and ch == "#" and (prev_active == "" or prev_active in " \t\n;&|()<>"):
            return None  # a word-start comment: the walk reads its body as code, fail closed
        if active and ch == "(":
            depth += 1
        elif active and ch == ")":
            if depth == 0:
                return None  # unbalanced: a case-arm ``)`` or a stray close
            depth -= 1
        if active:
            prev_active = ch
        chars.append(ch)
        actives.append(active)
        depths.append(depth)
    if depth != 0:
        return None  # unbalanced parentheses: fail closed
    s = "".join(chars)
    for m in _GLUED_ASSIGN_PREFILTER.finditer(s):
        if not actives[m.start()]:
            return True  # a quoted glued separator: a carrier or data the twin must judge
        d = depths[m.end() - 1]
        if d == 0:
            # A ``NAME=val cmd …`` prefix binds only cmd's environment, not the parent, so a
            # later parent command reads the parent value and the glued assignment is not a
            # parent binding. Exclude it ONLY when main's reader resolves a command word after
            # the assignment(s) and the simple command names no product; a standalone parent
            # assignment (no command word) or a prefix to the product itself still fires.
            start = m.start()
            while start < len(s) and s[start] in ";&|\n":
                start += 1
            end = len(s)
            for j in range(m.end(), len(s)):
                if actives[j] and depths[j] == 0 and chars[j] in ";&|\n":
                    end = j
                    break
            simple = s[start:end]
            low = simple.lower()
            if "kiro" in low or "crew" in low or any(c in simple for c in "$`[*?{"):
                return True  # the simple command could itself reach the product
            from .argv_rules import _commands

            progs = [p for p, _ in _commands(simple) if p and not _ASSIGN_WORD_RE.match(p)]
            if (
                progs
                and not any(
                    p.lower() in _SPECIAL_BUILTINS or p.lower() in _DECLARATION_BUILTINS
                    for p in progs
                )
                and not _could_shadow_benign_command(folded)
                # A group, subshell, ``name()`` or compound keyword can hold a function body the
                # shadow scan does not read (``{ n(){ declare -g T=$T; }; }``): not proven local.
                and _is_structurally_simple(folded)
                # An alias (``alias``, ``BASH_ALIASES[...]``, any spelling) takes effect only on
                # a LATER input line, so a prefix with no unquoted newline before it cannot have
                # its command word re-aliased. Any earlier active newline: not proven local.
                and not any(actives[j] and chars[j] == "\n" for j in range(m.start()))
                # An earlier computed command word (``$A n=:``) could be ``alias``, ``eval``
                # or any builtin the reader cannot name: not proven local (fail closed).
                and not any(
                    chars[j] in "$`"
                    and actives[j]
                    and s[:j].rstrip(" \t")[-1:] in ("", ";", "&", "|", "\n", "(")
                    for j in range(start)
                )
            ):
                continue  # NAME=val cmd: command-local, binds that command not the parent
            # A redefinition the reader sees (``alias``/``hash``/``enable``/``command``, a
            # ``name()`` function, or a PATH/ENV steer) can make that command word resolve to a
            # special or declaration builtin that persists the prefix, so the prefix is not
            # proven command-local: keep the spaced twin's verdict (fail closed), reusing
            # :func:`_could_shadow_benign_command`.
            return True  # standalone, a persisting/exporting builtin, or a shadowed program
        end = len(s)
        for j in range(m.end(), len(s)):
            if depths[j] < d:
                end = j  # the assignment's subshell closes here
                break
        scope = s[m.end() : end].lower()
        # The binding is trapped in a child subshell. Fire when its remaining scope could hold
        # a command that reads it: the product name, or a character that could compute or encode
        # one ($, backtick, glob, brace). None of these means no verb can mint from the binding.
        # Failing closed on any hint keeps an obfuscated verb from slipping.
        if "kiro" in scope or "crew" in scope or any(c in scope for c in "$`[*?{"):
            return True
    return False


def _wants_glue_frame(text: str) -> bool:
    """True if *text* carries a glued separator-then-assignment shape, so the deny gate takes
    it past the as-written read. Quote-blind over the folded view
    (:func:`_fold_line_continuations`), so a glued separator a shell exposes only after it
    removes a ``\\`` + newline (``true;`` + continuation + ``T=token``) is seen too, and a mint
    in a quoted ``bash -c`` / ``eval`` carrier payload still enters. This only gates ENTRY; the
    over-cap path fails closed from here, and the under-cap path then drops a glued assignment
    that cannot reach a mint (:func:`_glue_scope_allows_as_written`)."""
    # A carrier payload, read as its own shell reads it, can hold a glued ``;T=`` the outer
    # text does not show (a continuation the outer quotes keep, a quote boundary).
    return _has_glued_assignment(_fold_line_continuations(text)) or _payload_is_glued(text)


def _glue_scope_allows_as_written(text: str) -> bool:
    """True when every glued assignment in *text* is trapped in a scope no later command reads,
    so the UNDER-cap twin read would only reproduce main's own scope-blind false refusal and the
    as-written answer is kept. False when a glued assignment can feed a mint, or when the walk
    cannot place the parentheses (fail closed: read the twin)."""
    if _payload_is_glued(text):
        return False  # a glued carrier payload holds its binding and use: read the twin
    decision = _glue_scope_wants_frame(_fold_line_continuations(text))
    return decision is False
