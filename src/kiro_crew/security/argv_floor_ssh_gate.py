"""The cheap gate in front of the ssh self-target floor: can this line run an ssh verb?

``_is_ssh_to_self`` reads a line only when it names an ssh-family verb, either as text
or as a glob word that bash could expand to one (``s?h``, ``/usr/bin/sc?``). This module
cuts a line into the words that gate reads and decides whether one of those glob words
can name an ssh-family program. It also holds the verb set and the sentinel bytes that
``argv_floor_ssh`` uses to mask quoted separators, because the gate must cut at those
sentinels too: a quoted ``"$(s?h ..."`` reaches the gate with its ``(`` masked. The
early check that skips the quoted-body readers when no mask can pass the gate lives
here for the same reason.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the glob
characters and their matcher from ``argv_floor_hosts``, below it, and nothing else from the
argv floor; it reads the ANSI-C quote decoder from ``shell_normalizer``.
"""

from __future__ import annotations

from .argv_floor_hosts import _GLOB_CHARS, _glob_matches
from .shell_normalizer import (
    _decode_shell_quoted_literals,
    _is_shell_command_flag,
    _pipes_into_evaluator,
    _shell_payload_walk,
)

_SSH_FAMILY_VERBS: frozenset[str] = frozenset({"ssh", "scp", "sftp", "rsync"})

#: Command separators that end an as-typed word at paren depth 0.  A ``|`` or ``&``
#: nested inside an extglob group (``@(ss|s\\))h``) rides with the word, so the scan
#: must track ``(`` depth rather than split on these characters blindly.
_EXTGLOB_SEPARATORS = frozenset(" \t\n;&|`")


def _extglob_scan_words(line: str) -> "list[str]":
    """Cut *line* into as-typed words at blanks and command separators, keeping an
    extglob group whole: a ``(`` raises depth, a ``)`` lowers it, and a separator is
    a boundary only at depth 0, so the ``|`` in ``@(ss|s\\))h`` stays inside the word.
    A backslash escapes the next character (``\\)`` does not close a group), and a
    quoted stretch is passed through so its separators are not boundaries."""
    words: list[str] = []
    word: list[str] = []
    depth = 0
    quote = ""
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            word.append(c)
            if c == quote:
                quote = ""
            i += 1
        elif c == "\\":
            word.append(c)
            if i + 1 < len(line):
                word.append(line[i + 1])
                i += 2
            else:
                i += 1
        elif c in "'\"":
            quote = c
            word.append(c)
            i += 1
        elif c == "(" and i > 0 and line[i - 1] in "@?*+!":
            # Only an EXTGLOB opener ``@?*+!(`` raises depth (its ``|`` is alternation,
            # kept in the word). A bare subshell ``(`` is not an opener: it stays in the
            # word like any char, so ``(/usr/bin/@(ss|x)h`` scans as one word the walk's
            # own subshell token matches, instead of swallowing the whole ``( … )``.
            depth += 1
            word.append(c)
            i += 1
        elif c == ")":
            if depth:
                depth -= 1
            word.append(c)
            i += 1
        elif depth == 0 and c in _EXTGLOB_SEPARATORS:
            if word:
                words.append("".join(word))
                word = []
            i += 1
        else:
            word.append(c)
            i += 1
    if word:
        words.append("".join(word))
    return words


def _word_has_live_extglob(word: str) -> "tuple[bool, bool]":
    """``(has_live_opener, holds_a_quote)`` for *word*, scanned AS TYPED: ``\\X`` is
    a literal X (a backslash-escaped char is skipped), a quoted stretch is skipped
    for the opener scan.  A live opener is an unquoted ``@?*+!`` before a ``(``."""
    quote = ""
    i = 0
    live = False
    while i < len(word):
        c = word[i]
        if quote:
            if c == quote:
                quote = ""
            i += 1
        elif c == "\\":
            i += 2
        elif c in "'\"":
            quote = c
            i += 1
        else:
            if c in "@?*+!" and i + 1 < len(word) and word[i + 1] == "(":
                live = True
            i += 1
    return live, ("'" in word or '"' in word)


#: A live-extglob word with more ``@(..)`` / ``?(..)`` groups than this, or longer than
#: :data:`_EXTGLOB_WORD_CAP`, is not resolved per verb -- it fails closed to the whole ssh
#: family instead, so a crafted chain of groups can never cost unbounded work in the
#: synchronous deny gate.
_EXTGLOB_GROUP_CAP = 6
_EXTGLOB_WORD_CAP = 64


def _extglob_word_too_complex(word: str) -> str:
    """Why the matcher will not resolve an UNQUOTED live-extglob *word* and the caller must
    fail closed, or ``""`` when it can: ``"length"`` over :data:`_EXTGLOB_WORD_CAP` chars,
    ``"groups"`` over :data:`_EXTGLOB_GROUP_CAP` groups, ``"quantifier"`` for ``*(`` / ``+(``
    / ``!(``, ``"nested"`` for a group opening inside a group, ``"paren"`` for a bare ``(``,
    ``"glob"`` for a bare ``*`` ``?`` ``[``.  A quoted word never reaches here -- it fails
    closed earlier in :func:`_extglob_word_verbs` -- so a quote is read defensively as a
    skipped stretch only."""
    if len(word) > _EXTGLOB_WORD_CAP:
        return "length"
    groups = 0
    depth = 0  # inside how many open ``@(``/``?(`` groups
    quote = ""
    i = 0
    n = len(word)
    while i < n:
        c = word[i]
        if quote:
            if c == quote:
                quote = ""
            i += 1
        elif c == "\\":
            i += 2
        elif c in "@?*+!" and i + 1 < n and word[i + 1] == "(":
            if c in "*+!":
                return "quantifier"
            if depth > 0:
                return "nested"
            groups += 1
            if groups > _EXTGLOB_GROUP_CAP:
                return "groups"
            depth += 1
            i += 2
        elif c in "'\"":
            quote = c
            i += 1
        elif c == "(":  # a bare or further-nested ``(`` the matcher does not model
            return "paren"
        elif c == ")":
            if depth:
                depth -= 1
            i += 1
        elif c in "*?[":
            return "glob"
        else:
            i += 1
    return ""


def _extglob_pattern_matches(pattern: str, target: str) -> bool:
    """Whether the as-typed extglob *pattern* -- literals, ``\\X`` escapes, and
    ``@(..|..)`` / ``?(..|..)`` groups -- can match the literal *target*.  The pattern never
    holds a quote: a quote in a live-extglob word fails closed to the whole family in
    :func:`_extglob_word_verbs` before the matcher is reached.  Bounded: the walk is memoised
    on (pattern index, target index) and *target* is a fixed ssh verb (<=5 chars), so a long
    chain of groups costs at most pattern x target states, never the group cross-product that
    an enumeration would build."""
    memo: "dict[tuple[int, int], bool]" = {}

    def at(pi: int, ti: int) -> bool:
        key = (pi, ti)
        if key not in memo:
            memo[key] = _step(pi, ti)
        return memo[key]

    def _step(pi: int, ti: int) -> bool:
        if pi == len(pattern):
            return ti == len(target)
        c = pattern[pi]
        if c == "\\" and pi + 1 < len(pattern):
            return ti < len(target) and target[ti] == pattern[pi + 1] and at(pi + 2, ti + 1)
        if c in "@?" and pi + 1 < len(pattern) and pattern[pi + 1] == "(":
            end = _extglob_group_end(pattern, pi + 1)
            if end == -1:
                return False
            rest = end + 1
            for alt in _extglob_split_alternatives(pattern[pi + 2 : end]):
                for k in range(len(target) - ti + 1):
                    if _extglob_pattern_matches(alt, target[ti : ti + k]) and at(rest, ti + k):
                        return True
            return c == "?" and at(rest, ti)  # ``?(..)`` may contribute nothing
        return ti < len(target) and target[ti] == c and at(pi + 1, ti + 1)

    return at(0, 0)


def _extglob_group_end(word: str, open_paren: int) -> int:
    """Index of the ``)`` that closes the group whose ``(`` is at *open_paren*, or -1
    when a nested group opens (unsupported) or no close is found.  A ``\\X`` escape
    does not open or close."""
    i = open_paren + 1
    while i < len(word):
        c = word[i]
        if c == "\\":
            i += 2
            continue
        if c == "(":
            return -1
        if c == ")":
            return i
        i += 1
    return -1


def _extglob_split_alternatives(group: str) -> "list[str]":
    """*group* (the text between ``@(`` and ``)``) split on its top-level ``|``; a
    ``\\|`` is a literal, not a separator."""
    alts: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(group):
        c = group[i]
        if c == "\\" and i + 1 < len(group):
            current.append(c)
            current.append(group[i + 1])
            i += 2
        elif c == "|":
            alts.append("".join(current))
            current = []
            i += 1
        else:
            current.append(c)
            i += 1
    alts.append("".join(current))
    return alts


def _extglob_word_verbs(word: str) -> "tuple[str, ...]":
    """The ssh-family verbs a live-extglob *word* can name, sorted; empty when it has no
    live opener outside quotes or names none.  A word holding ANY quote fails closed to the
    whole family (the gate refuses what it cannot read rather than lex bash quoting); so does
    a word past the matcher's bound (:func:`_extglob_word_too_complex`).  An unquoted word is
    judged AS TYPED, ``\\X`` a literal X (``@(ss|s\\))h`` reads ``ss`` | ``s)`` then ``h`` and
    matches ``ssh``), each verb matched against the pattern directly, never the cross-product."""
    live, quoted = _word_has_live_extglob(word)
    if not live:
        return ()
    family = tuple(sorted(_SSH_FAMILY_VERBS))
    # A quote anywhere in a live-extglob word is a spelling the gate does not read (bash's
    # ``$'..'``, a quoted ``)`` or ``|`` inside a group, a quoted letter): fail closed to the
    # whole family rather than be a bash lexer. A FULLY quoted word has no unquoted opener, so
    # it is not live and never reaches here. A backslash escape is not a quote.
    if quoted:
        return family
    # A doubled backslash is collapsed to one by bash before the extglob is read wherever the
    # word sits in an unquoted heredoc body, ``printf %b`` or ``echo -e`` output piped to a
    # shell, so ``@(ss|s\\\\))h`` can become a group matching ``ssh``. The gate does not track
    # which reading applies, so it fails closed to the whole family, as for a quote.
    if "\\\\" in word:
        return family
    if _extglob_word_too_complex(word):
        return family
    base = word.lower().rsplit("/", 1)[-1]
    # Match the bare verb and its ``.exe`` spelling, as the glob path does. The as-typed extglob
    # reader runs on the UNRESOLVED line, so a program name bound by a same-line assignment
    # (``x=/usr/bin/@(ss|x)h; $x``) or produced by a substitution (``$(echo ...)``) is not looked
    # up here. The glob reader does resolve a plain assignment (its ``s?h`` twin is refused), so
    # the assignment case is a gap in this reader, not a shared residual: follow-up issue (filed
    # with this round). The substitution case is shared by both readers (parity-pinned).
    return tuple(
        verb
        for verb in family
        if _extglob_pattern_matches(base, verb) or _extglob_pattern_matches(base, verb + ".exe")
    )


def _extglob_word_names_ssh_verb(word: str) -> bool:
    """Whether a LIVE-extglob *word* could name an ssh verb, for the prefilter: true when
    :func:`_extglob_word_verbs` finds one (or fails closed to the whole family)."""
    return bool(_extglob_word_verbs(word))


def _as_typed_extglob_names_verb(as_typed: "str | None") -> bool:
    """True when a word of the AS-TYPED line is a live extglob that could name an ssh verb.
    Read on *as_typed* (the ``raw_text`` the floor carries), since the dequoted/probe text has
    lost the backslash that keeps ``@(ss|s\\))h`` a group matching ``ssh``."""
    if not as_typed:
        return False
    # The CHEAP word scan runs first. Read the words as typed, and -- only when the line holds
    # a quote -- a second time with the quote characters stripped (so a live extglob inside a
    # ``-c "..."`` payload whose own quotes would otherwise hide it is seen). A quote-free line
    # scans once. The prefilter only decides whether to keep reading; the walk, which refuses,
    # judges the word as written. When this decides, the carrier test below is never run.
    words = set(_extglob_scan_words(as_typed))
    if '"' in as_typed or "'" in as_typed:
        words |= set(_extglob_scan_words(as_typed.replace('"', "").replace("'", "")))
    if any(_extglob_word_names_ssh_verb(w) for w in words):
        return True
    # Only when the cheap scan did not decide: an extglob opener anywhere on a line that also
    # carries an executable payload may expand to an ssh verb only AFTER bash's double-quote
    # backslash collapse inside the carrier, which the prefilter does not model: admit and let
    # the payload recursion judge the collapsed script. The carrier test derives from the
    # descent's own extractor (:func:`_line_has_exec_carrier`) and reuses the floor's memoised
    # lowered walk, so every carrier the recursion reads admits here, a payload it cannot
    # isolate fails closed, and no second walk runs on the raw line. The opener is matched
    # anywhere, quoted or not.
    return _has_extglob_opener(as_typed) and _line_has_exec_carrier(as_typed)


#: The extglob group openers (``@(`` ``?(`` ``*(`` ``+(`` ``!(``).
_EXTGLOB_OPENERS = ("@(", "?(", "*(", "+(", "!(")


def _has_extglob_opener(line: str) -> bool:
    """True when *line* holds an extglob opener anywhere, quoted or not."""
    return any(op in line for op in _EXTGLOB_OPENERS)


def _line_has_exec_carrier(line: str) -> bool:
    """True when *line* carries an executable shell payload the floor's recursion judges.

    Derived from the descent's OWN recognition, so the prefilter and the descent cannot
    disagree again and no second carrier list lives here: :func:`_shell_payload_walk` (driven
    by :func:`_nested_shell_payloads`) isolates every ``-c`` / combined short ``-c`` flag
    (``-cx`` / ``-xc``) / here-string / ``eval`` payload and recognises the runner by its
    contract -- a ``_RUNS_C_VALUE`` word, ``$SHELL`` / ``${SHELL}`` or another variable-carried
    runner, a split-quoted runner name (``b\\ash``, ``b""ash``) -- while
    :func:`_pipes_into_evaluator` covers a pipe into a shell. A false positive only makes the
    prefilter admit, which the walk then decides.

    Fail closed: a carrier whose payload the walk cannot isolate (a bare ``-c`` / ``eval`` /
    here-string token with nothing to extract) still returns True, so an opener-bearing line
    is judged, never allowed.

    Walks the LOWERED line, which is the key the floor's own walk already filled in
    ``_CALL_VIEWS`` (``_judge_ssh_to_self`` walks ``text_lower``), so this reuses that memoised
    result instead of a second full walk on the raw line. Carrier recognition is
    case-independent, and the collapsed-verb judgment is the recursion's, not this test's."""
    frames = _shell_payload_walk(line.lower())
    if len(frames) > 1:
        return True
    tokens = frames[0][1] if frames else line.split()
    if _pipes_into_evaluator(tokens):
        return True
    return any(
        tok == "eval" or tok.startswith("<<<") or _is_shell_command_flag(tok) for tok in tokens
    )


def _dequote_unquoted(word: str) -> str:
    """The token the frame tokenizer yields for *word*, so the walk keys its verb map on the
    same string: ANSI-C / locale ``$'..'`` / ``$".."`` are decoded first (``@(ss|x)$'h'`` ->
    ``@(ss|x)h``), then an unquoted ``\\X`` becomes ``X`` and a plain quote delimiter is dropped
    while its contents stay literal (``@(ss|s\\))'h'`` -> ``@(ss|s))h``, ``@(ss|')')h`` ->
    ``@(ss|))h``)."""
    word = _decode_shell_quoted_literals(word)
    out: list[str] = []
    quote = ""
    i = 0
    while i < len(word):
        c = word[i]
        if quote:
            if c == quote:
                quote = ""
            else:
                out.append(c)
            i += 1
        elif c == "\\" and i + 1 < len(word):
            out.append(word[i + 1])
            i += 2
        elif c in "'\"":
            quote = c
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _as_typed_extglob_verb_tokens(as_typed: "str | None") -> "dict[str, tuple[str, ...]]":
    """Map each as-typed word that is a live extglob naming an ssh verb to the verbs it
    can name, keyed by the token shlex yields for it (``\\X`` collapsed, quote delimiters
    dropped).  The argv walk -- whose tokens are already dequoted -- looks its verb-less
    program token up here to recover the group that matches ``ssh``.  A word holding a
    quoted stretch IS read (the stretch is literal, as ``\\X`` is); only a word with no
    live opener OUTSIDE quotes (a fully quoted ``'@(ss|s))h'``) names nothing and is a
    literal operand the walk leaves allowed."""
    if not as_typed:
        return {}
    out: "dict[str, tuple[str, ...]]" = {}
    for word in _extglob_scan_words(as_typed):
        verbs = _extglob_word_verbs(word)
        if verbs:
            out[_dequote_unquoted(word)] = verbs
    return out


# Sentinel bytes standing in for an ``_ends_argv`` boundary character that was
# QUOTED or backslash-escaped in the raw source, so it is literal DATA rather
# than a command separator.  ``_self_tokens`` runs shlex, which resolves quotes
# BEFORE the operand walk in ``_is_ssh_to_self`` runs, so by token time a quoted
# ``a;b`` is indistinguishable from a glued unquoted operator ``a;b`` -- yet the
# first is one operand and the second is a command boundary.  The distinguishing
# information exists only in the SOURCE, before tokenization, so the raw text is
# scanned there and every data separator is rewritten to a sentinel that
# ``_ends_argv`` does not treat as a boundary.  A real, unquoted separator keeps
# its character and still ends the walk.  The table covers EVERY character that
# can make ``_ends_argv`` end the walk (``;`` ``|`` ``&`` newline ``#`` ``(``
# ``{``) -- covering only a subset would let a quoted spelling of the missing
# one hide a self-host operand behind a fake boundary (``scp '&' localhost:/x``
# stops the walk at ``&`` with the target unexamined).  Control bytes are used
# because a real shell command never contains them.
_QUOTED_SEP_SENTINELS = {
    ";": "\x00",
    "|": "\x01",
    "&": "\x02",
    "\n": "\x03",
    "#": "\x04",
    "(": "\x05",
    "{": "\x06",
}


#: Characters that end a gate word: a blank, a command separator, a parenthesis,
#: a backtick, or a sentinel that stands for a quoted separator.  The gate reads
#: masked text, where a ``$(`` inside double quotes has its ``(`` masked, and bash
#: still runs that body as a command line.  A ``[`` opens a bracket class and a
#: ``]`` closes it; between them a separator is part of the word (``s[s)]h`` is
#: one word).
_GATE_WORD_SEPARATORS = frozenset(";&|()`").union(_QUOTED_SEP_SENTINELS.values())


def _gate_words(probe: str, *, group_brackets: bool) -> "list[str]":
    """Cut *probe* into words at blanks and the separators in ``_GATE_WORD_SEPARATORS``.

    With *group_brackets*, a ``[`` opens a bracket class that ``;&|()`` and a
    backtick cannot end (``s[s)]h`` stays one word) and a ``]`` closes it; a
    blank still ends the word.  A second ``[`` while one is open just reopens
    it, so a long run of ``[`` with no ``]`` is one linear pass, not a quadratic
    rescan.  A single plain character walk, no regex.
    """
    words: list[str] = []
    word: list[str] = []
    depth = 0
    for ch in probe:
        if group_brackets and ch == "[":
            depth = 1
            word.append(ch)
        elif group_brackets and ch == "]":
            depth = 0
            word.append(ch)
        elif ch.isspace() or (depth == 0 and ch in _GATE_WORD_SEPARATORS):
            if word:
                words.append("".join(word))
                word = []
        else:
            word.append(ch)
    if word:
        words.append("".join(word))
    return words


def _glob_can_name_ssh_verb(probe: str, as_typed: "str | None" = None) -> bool:
    """True when a glob word in *probe* can expand to an ssh-family program.

    Words end at blanks and at the characters that start a command (``;`` ``&``
    ``|`` a parenthesis or a backtick), so a verb glued to a substitution opener
    (``$(s?h``, ``x=$(s?h``) or a separator (``true;s?h``) is still a word.  Three
    readings are joined, so each finer one only adds words: the blank-separated
    words, the words cut at those characters, and the same cut with a bracket
    class kept whole (``s[s\\)]h``, alone or glued to an opener).

    ``_GLOB_CHARS`` and ``_glob_matches`` do not model an extglob opener (``@(``),
    and the probe is dequoted, so a backslash-escaped ``)`` inside the group is
    gone by here. ``as_typed`` is the raw source line; a live extglob is judged on
    it, where ``\\)`` is still a literal (see :func:`_extglob_word_names_ssh_verb`).
    """
    words = {
        *probe.split(),
        *_gate_words(probe, group_brackets=False),
        *_gate_words(probe, group_brackets=True),
    }
    for word in words:
        if not _GLOB_CHARS.intersection(word):
            continue
        base = word.rsplit("/", 1)[-1]
        for verb in _SSH_FAMILY_VERBS:
            if _glob_matches(verb, base) or _glob_matches(verb + ".exe", base):
                return True
    return _as_typed_extglob_names_verb(as_typed)


def _cannot_name_ssh_verb(text: str, as_typed: "str | None" = None) -> bool:
    """Whether the verb gate in :func:`_is_ssh_to_self` must fail on *text* however
    :func:`_mask_quoted_separators` masks it, so the quoted-body readers that the
    mask needs can be skipped. Each body re-reads the rest of the line, so their
    cost grows with the square of the body count.

    A mask turns some of the :data:`_QUOTED_SEP_SENTINELS` keys into control bytes.
    None of those keys is a letter, so a verb substring is the same either way. A
    mask can change two readings, and each makes this return False:
    a ``${`` default (a masked ``{`` changes what ``_resolve_param_defaults``
    deletes), and a ``[`` class in a word that holds a key (``[{-~]`` widens when
    its ``{`` becomes a control byte, and a masked newline joins two words).
    ``*`` and ``?`` match the same either way. The gate also ends a word at a
    sentinel, so a masked ``#`` or ``{`` splits a word the bare text keeps whole;
    the probe is read a second time with every key as a blank, the finest cut any
    mask can give.
    """
    probe = _decode_shell_quoted_literals(text)
    probe = probe.replace('"', "").replace("'", "").replace("\\", "")
    if "${" in probe or any(verb in probe for verb in _SSH_FAMILY_VERBS):
        return False
    # The extglob read needs the backslash the probe strips.  ``as_typed`` carries
    # it for a submitted line; a line reached by recursion has none, but *text*
    # itself is still the as-typed word at that level, so it is the fallback.
    live = as_typed if as_typed is not None else text
    # A masked newline can join words, so a word here runs up to any other space.
    spaced = "".join(" " if ch.isspace() and ch != "\n" else ch for ch in probe)
    for word in spaced.split(" "):
        if "[" in word and any(key in word for key in _QUOTED_SEP_SENTINELS):
            return False
    split = "".join(" " if ch in _QUOTED_SEP_SENTINELS else ch for ch in probe)
    return not _glob_can_name_ssh_verb(probe, live) and not _glob_can_name_ssh_verb(split, live)
