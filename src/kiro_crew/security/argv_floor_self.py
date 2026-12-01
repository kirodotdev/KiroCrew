"""The product's own command floors: the subcommands it must never be driven to run.

The termination floor (a kill whose target is the product, by pid or by name, through
``pkill``-style programs and computed words), the restart, update,
gateway-restart and destructive-cloud subcommand floors, the dev-mode out-of-root
confirmation, and the credential-mint predicates, which follow a payload through the
carriers that can hand it to an interpreter -- an inline program, a here-document, a
standard-input redirection, a nested shell -- and ask whether the product's package is
imported in it. Each one recognises the product as the argv's own program and the action
as its own subcommand, so the name appearing in a path or a message is not a verdict. A
new floor for one of the product's own subcommands goes here.

The frame walk (``_self_token_frames``, ``_shell_payload_sources``) and the static
readers of a flat command substitution (``_static_substitution_output``,
``_echo_output_words``, ``_echo_placements``) are reused by the ssh self-target floor
above this module.
``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the shell reader,
the inline-payload checks, the Windows by-name kill reader (``self_kill_windows``) and the
shared name vocabulary below it, and imports no other part of the argv floor.
"""

from __future__ import annotations

import ast
import re
import shlex
from typing import TYPE_CHECKING

# The reader names a test instruments on the facade are reached as attributes of
# the reader module rather than bound here at import: the facade mirrors a patch
# onto the owning module's namespace, so a name bound into THIS namespace would
# keep resolving the unpatched object and the instrument would count nothing.
from . import shell_normalizer as _shell_normalizer
from . import shell_normalizer_programs as _programs
from . import shell_normalizer_self as _self_mod
from .inline_payload import (
    _INLINE_DYNAMIC_EXEC_RE,
    _decoded_b64_literal_sources,
    _has_self_importing_inline_program,
)
from .self_kill_windows import _windows_self_kill
from .shell_normalizer import (
    _PYTHON_INLINE_PROGRAM_FLAGS,
    _PYTHON_OPERAND_FLAGS,
    _PYTHON_PROGRAM_RE,
    _SHELL_WRAPPER_CHARS,
    _argv_programs,
    _backtick_closer,
    _data_consumer_exempt,
    _debracket,
    _decode_printf_escapes,
    _ends_argv,
    _is_mint_verb,
    _iter_shell_chars,
    _matching_close_paren,
    _redirect_consumes_next,
    _resolve_param_defaults,
    _shell_join_continuations,
    _shell_payload_walk,
    _substitution_bodies,
    _substitution_depth_delta,
)
from .vocabulary import _KILL_BY_NAME_PROGRAMS, _SELF_NAME_RE

if TYPE_CHECKING:
    from .shell_commands import ShellCommand


#: An UPPERCASE short option (``-H``) at a token boundary: the only token that can lower
#: into a DIFFERENT option, so the cased second walk is spent only when one is present (not
#: for an ordinary uppercase variable name such as ``A=...``).
_CASED_SHORT_OPT_RE = re.compile(r"(?<![\w-])-[A-Z]")


# ── Self-protection floor (argv-structural, not a regex) ──
# The two self-protection rules below are enforced by TOKENIZING the command
# rather than by matching its raw text.  A raw-string regex cannot decide these:
# the gap between the product name and the verb has to step over ordinary shell
# noise (a quoted verb, global flags, a redirect), but every character class wide
# enough to do that also steps over a filesystem path -- and "a path that
# contains the product name" is exactly the false positive these rules exist to
# stop.  Tokenizing resolves quoting and redirection BEFORE matching, so both
# sides can be exact.  See ``_is_credential_mint`` / ``_is_self_kill``.


def _is_self_module_invocation(tokens: list[str], i: int) -> bool:
    """True if ``tokens[i]`` is a ``python`` that runs the product IN-PROCESS.

    ``python -m kiro_crew token`` mints exactly the same signed dashboard token as
    ``kirocrew token``, but its argv PROGRAM is the interpreter, so neither the
    command-position regex (which matches ``kiro[-.]?crew``, not the underscored import
    name) nor ``_self_mod._is_self_program`` sees it. The escalation is the point: that token
    authenticates every gateway route, including the ops autonomy-ceiling PUT, so the
    bypass let a prompt-injected agent raise its own security ceiling.

    Matched structurally, like the rest of the floor: an interpreter, then ``-m``
    (possibly after other interpreter flags), then the module. ``-m`` must be a separate
    token — ``python -mkiro_crew`` is also valid, so that spelling is checked too.

    ``-c`` is the SAME escape one flag over, and is matched here for that reason:
    ``python -c "from kiro_crew.cli import main; main()" token`` reaches the identical mint
    with the import name buried in an inline-program payload. The two forms differ only in
    how the interpreter is told to import the package, so they cannot be gated separately —
    an "anything that is not a flag means this is not the module shape" bail reads the
    payload as a script name and returns False.

    Interpreter flags that take a SEPARATE OPERAND (``-X dev``, ``-W ignore``, ``-Q new``)
    have their operand skipped. Stopping at the first token that does
    not begin with ``-`` bails on ``dev`` in ``python -X dev -m kiro_crew token`` and lets
    the mint through — the bypass this whole function exists to close, one flag
    deeper. Modelling which flags consume an operand is the fix; "stop at the
    first non-flag" is not expressible as a heuristic here, because an operand and a script
    path look identical.
    """
    if not _PYTHON_PROGRAM_RE.match(_programs._program_basename(tokens[i])):
        return False
    skip_next = False
    inline_program_next = False
    for later in tokens[i + 1 :]:
        stripped = _self_mod._normalize_operand(later).strip("\"'")
        if inline_program_next:
            # The payload of a `-c`: an inline program naming the package IS an import of it.
            # Checked before the flag logic because the payload is arbitrary text that may
            # begin with anything, including a `-`.
            #
            # Matched on the RAW token, not `stripped`: `_normalize_operand` truncates at the
            # first control operator, which is right for an operand the shell will split but
            # wrong for a quoted Python program whose `;` is a statement separator. Normalising
            # `"import sys; ...; from kiro_crew.cli import main"` down to `import sys` hid the
            # import and made this return False for a payload that plainly runs our code.
            if _self_mod._SELF_IMPORT_RE.search(later.strip(_SHELL_WRAPPER_CHARS)):
                return True
            inline_program_next = False
            continue
        if skip_next:
            skip_next = False
            # `-m` is never a flag's operand: `python -x -m mod` passes `-m mod` to the
            # interpreter, so a token that IS the marker must be honoured rather than eaten.
            # This is what keeps the deliberate `-x` over-match above from opening a hole.
            if stripped != "-m" and not stripped.startswith("-m"):
                continue
        if stripped == "-m":
            continue
        if stripped.startswith("-m") and stripped[2:] in _self_mod._SELF_MODULE_SPELLINGS:
            return True
        if stripped in _self_mod._SELF_MODULE_SPELLINGS:
            return True
        if stripped in _PYTHON_INLINE_PROGRAM_FLAGS:
            inline_program_next = True
            continue
        # `-c<payload>` attached, the one-token spelling of the same thing. Raw for the same
        # truncation reason as the separate operand above.
        _raw = later.strip(_SHELL_WRAPPER_CHARS)
        if len(_raw) > 2 and _raw[:2] in _PYTHON_INLINE_PROGRAM_FLAGS:
            if _self_mod._SELF_IMPORT_RE.search(_raw):
                return True
            continue
        if stripped in _PYTHON_OPERAND_FLAGS:
            skip_next = True
            continue
        # An attached operand (`-Xdev`, `-Wignore`) needs no skip: it is one token.
        if len(stripped) > 2 and stripped[:2] in _PYTHON_OPERAND_FLAGS:
            continue
        # Only interpreter FLAGS may sit between; anything else means this is neither the
        # `-m <product>` nor the `-c <payload>` shape (`python script.py`).
        if not stripped.startswith("-"):
            return False
    return False


def _is_kill_by_name_program(token: str) -> bool:
    """True if *token* invokes ``pkill``/``killall``, including a globbed spelling."""
    base = _programs._program_basename(token)
    if base in _KILL_BY_NAME_PROGRAMS:
        return True
    return _self_mod._glob_could_expand_to(base, _KILL_BY_NAME_PROGRAMS)


#: An operator expansion (``${w%/}``, ``${!x}``) or a substitution can rewrite a value.
_VALUE_REWRITE_RE = re.compile(r"\$\{(?![a-z_][a-z0-9_]*\})|\$\(|`", re.IGNORECASE)
#: What a directory loop's body may run: each moves, links or prints a path, and none
#: executes, evaluates or stores an argument (``printf -v``, ``eval`` and ``sh`` are out).
_DIR_LOOP_BODY_PROGRAMS = frozenset(
    {"ln", "cp", "mv", "mkdir", "rm", "rmdir", "touch", "chmod", "chown", "echo"}
)


def _for_list_directory_globs(tokens: "list[str]", text: str, root: bool) -> "frozenset[int]":
    """Indexes of list words ending in ``/`` when the frame is ONE plain ``for`` loop.

    Such a glob expands only to directories, so ``for w in /a/*/`` never runs ``*``.
    Its value could still become a program, so the shape is fixed: the root frame
    (*root*, the command as typed) is exactly ``for NAME in WORDS; do CMD; ...; done``, each CMD is in
    ``_DIR_LOOP_BODY_PROGRAMS``, no word holds an operator before its end, and the
    *text* has no pipe, output redirect, substitution or operator expansion.
    """
    if "|" in text or ">" in text or any(_VALUE_REWRITE_RE.search(t) for t in tokens):
        return frozenset()
    # Only the ROOT frame: an outer frame of a nested loop could define a function ``ln``.
    if not root:
        return frozenset()
    if len(tokens) < 6 or tokens[0] != "for" or tokens[2] != "in" or tokens[-1] != "done":
        return frozenset()
    if not tokens[1].isidentifier() or any(c in t.rstrip(";") for t in tokens for c in ";&\n"):
        return frozenset()
    # The list ends at its first ``;``-ended word and ``do`` comes next (no ``{ …; }`` body).
    do = next((j for j in range(3, len(tokens)) if tokens[j].endswith(";")), len(tokens)) + 1
    if do >= len(tokens) or tokens[do] != "do":
        return frozenset()
    starts = [do + 1] + [j + 1 for j in range(do + 1, len(tokens) - 1) if tokens[j].endswith(";")]
    for j in starts:
        if tokens[j] != ";" and _programs._program_basename(tokens[j]) not in (
            _DIR_LOOP_BODY_PROGRAMS | {"done"}
        ):
            return frozenset()
    return frozenset(j for j in range(3, do) if tokens[j].rstrip(";").endswith("/"))


# ``env -S`` splits its argument into a command and execs it.
# Programs that treat their arguments as DATA rather than executing them, so the
# Control operators that end one command and begin another.  Serves to find the
# An EMPTY substitution expands to nothing, so ``p$()kill`` runs ``pkill`` -- the
# An OUTPUT redirect. Two small sets, enumerated from the shells' own grammars rather
# The same descriptor vocabulary, widened to INPUT redirects and process
# ``X=kirocrew; $X token`` assigns the program name to a variable and invokes it


def _quoted_assignment_scripts(text_lower: str) -> "list[str]":
    """Each distinct quoted script, at any depth of *text_lower*, that opens with an assignment.

    The assignment resolver splits such a carrier payload at its inner operator (the
    test ``_split_glued_operators`` applies, reused here), so the shared walk only sees
    the script's first statement.  Read from the unresolved tokens, each script is a
    command line of its own, where its assignments resolve.
    Once per text inside one ``sharing_views`` call; each caller gets its own list.
    """
    from .shell_commands import _CALL_VIEWS  # local: the facade serves every module name

    memo = _CALL_VIEWS.get()
    key = ("quoted_assignment_scripts", text_lower)
    if memo is not None and key in memo:
        return list(memo[key])
    n = _shell_normalizer
    found = [text_lower]
    for text in found:  # extended while it runs, so a script's own scripts count
        literal = text == text_lower
        walk = _shell_payload_walk(text, literal_single_quotes=literal) if "=" in text else []
        for source, _ in walk:
            tokens = n._self_tokens(source, resolve=False) if "=" in source else []
            for payload in n._nested_shell_payloads(tokens, allow_join=False):
                script = _decode_printf_escapes(payload)
                if (
                    n._LOCAL_ASSIGN_RE.match(payload)
                    and n._CONTROL_OPERATOR_RE.search(payload)
                    and len(script) < len(source)
                    and script not in found
                ):
                    found.append(script)
    if memo is not None:
        memo[key] = found[1:]
    return found[1:]


def _self_frames(
    text_lower: str, literal_single_quotes: bool = True
) -> "list[tuple[str, list[str]]]":
    """The shared walk plus the walk of every quoted script in it that opens with an
    assignment, read whole so the assignment resolves as it does when typed directly.
    Once per text inside one ``sharing_views`` call, like the walk itself."""
    from .shell_commands import _CALL_VIEWS  # local: the facade serves every module name
    from .shell_commands import _WITHOUT_REJOIN_BUDGET_FRAME

    memo = _CALL_VIEWS.get()
    key = (
        "self_frames",
        text_lower,
        literal_single_quotes,
        _WITHOUT_REJOIN_BUDGET_FRAME.get(False),
    )
    frames = None if memo is None else memo.get(key)
    if frames is None:
        frames = _shell_payload_walk(text_lower, literal_single_quotes=literal_single_quotes)
        seen = {source for source, _tokens in frames}
        for script in _quoted_assignment_scripts(text_lower):
            fresh = [
                frame
                for frame in _shell_payload_walk(script, literal_single_quotes=False)
                if frame[0] not in seen
            ]
            seen.update(frame[0] for frame in fresh)
            frames += fresh
        if memo is not None:
            memo[key] = frames
    return [(source, list(tokens)) for source, tokens in frames]


def _self_token_frames(text_lower: str, literal_single_quotes: bool = True) -> "list[list[str]]":
    """The command's own argv plus the argv of every nested shell payload."""
    return [tokens for _source, tokens in _self_frames(text_lower, literal_single_quotes)]


def _powershell_assignment(tokens: "list[str]", idx: int) -> "re.Match[str] | None":
    """PowerShell's ``$name = value`` at *idx*, which opens a statement, as ``name=value``.

    Words split on whitespace, so a spaced ``=`` arrives at a word's edge and the word
    beside it joins on. It binds only as a whole statement: ``[ $t = v ]`` compares in
    either shell, and ``$out = kirocrew doctor`` runs a command.
    """
    word, end = tokens[idx], idx + 1
    if not word.startswith("$"):
        return None
    for nxt in tokens[end : idx + 3]:
        if not (word.endswith("=") or ("=" not in word and nxt.startswith("="))):
            break
        word, end = word + nxt, end + 1
    after = tokens[end][:1] if end < len(tokens) else ";"
    if not word.endswith((";", "&", "|")) and after not in ";&|)}#":
        return None
    return _shell_normalizer._LOCAL_ASSIGN_RE.match(word[1:])


def _powershell_tokens(text_lower: str) -> "list[str] | None":
    """*text_lower* as PowerShell reads its variables, or ``None`` when it assigns none.

    ``$name = '<literal>'`` or ``$name = $other`` binds the name and a later word that is
    exactly ``$name`` / ``${name}`` reads it; bash's ``NAME=value`` is a command there.
    """
    if "$" not in text_lower or "=" not in text_lower:
        return None
    n = _shell_normalizer
    # Words split on whitespace only, so ``$a='x';$t='y'`` is one word and its second
    # statement opens nowhere; an unquoted ``;`` or newline is padded to its own word.
    spaced = "".join(
        " ; " if step.active and step.char in ";\n" else step.text
        for step in n._iter_shell_chars(text_lower)
    )
    tokens = n._split_shell_words(spaced)
    values: dict[str, str] = {}
    out: list[str] = []
    for idx, token in enumerate(tokens):
        word = n._dequote_token(token)
        use = n._VAR_USE_RE.fullmatch(word)
        opens = not idx or tokens[idx - 1].endswith((";", "&", "|", "{", "("))
        # An assignment's destination is written, never read, whatever its value.
        if use and not (opens and "".join(tokens[idx + 1 : idx + 2]).startswith("=")):
            word = values.get(use.group(1) or use.group(2), word)
        out.append(word)
        spoken = _powershell_assignment(tokens, idx) if opens else None
        if spoken is None:
            continue
        raw = spoken.group(2).rstrip(";&|")
        copy = n._VAR_USE_RE.fullmatch(raw)
        other = (copy.group(1) or copy.group(2)) if copy else ""
        # Only a quoted literal holds a string; a bare word after ``=`` runs a command.
        if len(raw) > 2 and raw[0] in "\"'" and raw[-1] == raw[0] and "$" not in raw:
            values[spoken.group(1)] = n._dequote_token(raw)
        elif other in values:
            values[spoken.group(1)] = values[other]
    return out if values else None


def _shell_payload_sources(text_lower: str) -> "list[str]":
    """*text_lower* plus the source text of every nested shell payload in it."""
    return [source for source, _tokens in _shell_payload_walk(text_lower)]


# ── Self-protection floor short-circuit (perf) ──
# The floor predicates below re-tokenize the command and descend every nested
# shell payload (`_self_token_frames`), which is where the cost of the deny
# scan concentrates: it scales with NESTING COMPLEXITY, and each `is_denied`
# call runs the descent three times (mint once, kill twice). The common tool
# call — a tool name plus a path — can never fire either predicate, so the
# descent is pure waste there.
#
# The gate is a NECESSARY condition, deliberately wider than a raw
# `_SELF_NAME_RE` search. That narrower gate is UNSOUND: the
# predicates fire on inputs whose raw text never matches `kiro[-.]?crew` —
# `python -m kiro_crew token` (the underscored import spelling), `[k]irocrew
# token` (one-char bracket class), `kiro$()crew` (empty substitution),
# `kiro${x:-crew}` (parameter default), `bash -c "\x6birocrew token"` (printf
# escapes), `kiro?rew` (glob the shell expands before exec), and a `-c`
# payload reaching the CLI through `exec`/`b64decode` with no name at all.
# Every one of those is denied by the floor, so a gate that skipped them would
# be a real bypass, not an optimization.
#
# Sound formulation: the floor can only fire if, after the normalizations the
# predicates themselves apply (shlex quote-stripping, `_debracket`,
# `_resolve_param_defaults`, `_EMPTY_SUBST_RE`, `_decode_printf_escapes`,
# `_self_mod._glob_could_expand_to`), the text yields a self name/module — or an inline
# dynamic-exec primitive stands in for it. Each normalization needs specific
# MACHINERY characters present in the raw text, so the union below is a
# superset of every firing path:
#   * the literal name in any spelling (`kiro[-._]?crew` — underscore included
#     for the module/import form, which `_SELF_NAME_RE` deliberately omits);
#   * any machinery character that lets a normalization synthesize the name or
#     a program spelling: glob/brace chars (`? * [ ] { }` — `_self_mod._glob_could_expand_to`
#     admits e.g. `k*w` for the program AND `*kill` for the kill verbs),
#     `$` (substitutions, parameter defaults, ANSI-C quoting), backticks, and
#     `~` (tilde expansion — the kill predicates expanduser their targets, so
#     `pkill -f ~` IS a self-kill whenever $HOME lies under the product tree,
#     with no name and no other machinery in the raw text);
#   * printf numeric escapes (`\xHH`, `\NNN`) that can spell arbitrary
#     characters once `_decode_printf_escapes` runs on a nested payload;
#   * the dynamic-exec markers `_inline_payload_reaches_cli` accepts in place
#     of a literal import — checked on the raw text AND on the quote-stripped
#     text, because empty-quote glue hides the verb exactly as it hides the
#     name (`python -c "ex""ec(...)"` carries no name and no other machinery,
#     yet the floor denies it);
#   * the literal name once quotes, backslashes and a `\`+newline continuation
#     come off (`k""iro""crew`, `ki\rocrew`, `kiro\`+nl+`_crew` — shlex folds them).
# When none of these is present, no predicate can return True, so the descent
# is skipped. False positives (e.g. any `$VAR` in a command) merely fall back
# to the full scan — the safe direction.
#
# Matched WITHOUT re.IGNORECASE on purpose: the floor's own contract is that
# callers pass already-lowercased text (`is_denied` lowercases once), and the
# predicates' regexes are lowercase-only too.
_SELF_FLOOR_NAME_HINT_RE = re.compile(r"kiro[-._]?crew")


_SELF_FLOOR_MACHINERY_RE = re.compile(r"[?*\[\]{}$`~]|\\x[0-9a-f]|\\0?[0-7]{1,3}")


_SELF_FLOOR_QUOTE_JUNK_RE = re.compile(r"[\"'\\\\]")


def _self_floor_can_fire(text_lower: str) -> bool:
    """Cheap O(n) necessary condition for the self-protection floor predicates.

    Returns False only when ``_is_credential_mint`` and ``_is_self_kill`` are
    PROVABLY unable to fire on *text_lower*, so both can skip the recursive
    payload descent. Any "maybe" answers True and runs the full scan — the
    gate can over-trigger but never under-trigger (see the block comment above
    for the case analysis).
    """
    if _SELF_FLOOR_NAME_HINT_RE.search(text_lower):
        return True
    if _SELF_FLOOR_MACHINERY_RE.search(text_lower):
        return True
    if _INLINE_DYNAMIC_EXEC_RE.search(text_lower):
        return True
    # Quote/backslash glue is removable by the tokenizer, so the name AND the
    # dynamic-exec verb may only materialize once those come off:
    # `k""iro""crew token`, `"kirocrew" token`, `python -c "ex""ec(...)"`.
    # Both must be re-checked here -- testing only the name would let a glued
    # `exec(` payload skip the descent while the floor still denies it.
    stripped = _SELF_FLOOR_QUOTE_JUNK_RE.sub("", _shell_join_continuations(text_lower))
    if _SELF_FLOOR_NAME_HINT_RE.search(stripped):
        return True
    return bool(_INLINE_DYNAMIC_EXEC_RE.search(stripped))


# The leading redirection operator of a token (optional fd or ``{name}``, then the
# operator), stripped so a glued separator behind it (``2>/dev/null;``) still ends the argv.
_REDIRECT_OP_PREFIX = re.compile(r"\A(?:\d+|\{\w+\})?(?:&>>?|[<>]&\d*-?|>\||>>?|<>?|<<<|<<-?)")


def _cased_twin_readings(
    frames: "list[tuple[str, list[str]]]", text_lower: str, submitted: str
) -> "list[list[str] | None]":
    """A cased twin per frame, read from the frames of THIS walk, not a second one.

    Each frame's lowered *source* is mapped back to the case it was written in by offset over
    *submitted* (``_cased_payload``) and tokenized once; no second descent over the command.
    A twin is used only when it is a faithful case-variant of the frame's tokens (same length,
    equal once lowered), so a frame whose cased source cannot be located verbatim, or that
    resolves to a different word count (an alternative or rejoined reading), gets ``None`` and
    keeps the lowered reading. The twin is built only for a frame whose cased source carries an
    UPPERCASE short option, the only token that can lower into a different option; every other
    frame pays nothing. ``_program_positions`` reads the twin by basename, so a wrapper written
    with a path (``/usr/bin/sudo -H``) is read in case too.
    """
    out: "list[list[str] | None]" = []
    for source, tokens in frames:
        twin: "list[str] | None" = None
        if submitted != text_lower:
            source_cased = _shell_normalizer._cased_payload(submitted, text_lower, source)
            if source_cased is not None and _CASED_SHORT_OPT_RE.search(source_cased) is not None:
                candidate = _shell_normalizer.normalize_shell_command(source_cased)
                if len(candidate) == len(tokens) and all(
                    c.lower() == t for c, t in zip(candidate, tokens)
                ):
                    twin = candidate
        out.append(twin)
    return out


def _is_credential_mint(text_lower: str, *, raw_text: "str | None" = None) -> bool:
    """True if *text_lower* invokes the ``kirocrew token`` credential mint.

    The mint prints a signed dashboard access URL, so it is the escalation path
    this rule exists to close.  Matched on argv, which is what makes the
    ordinary shell forms unbypassable: ``kirocrew "token"`` (quoted verb),
    ``kiro""crew token`` (empty-string concatenation), ``kirocrew -v --no-jail
    token`` (global flags) and ``kirocrew >/tmp/out token`` (bash accepts a
    redirection anywhere in a simple command) all tokenize to an argv whose
    program is the product CLI and one of whose words is exactly ``token``.

    Does NOT match the word appearing in a path or another program's arguments:
    ``cd /workplace/user/kirocrew-wt-x && pytest test/test_token_auth.py`` has no
    argv whose PROGRAM is the CLI, and ``kirocrew doctor | grep token`` puts the
    word in ``grep``'s argv, not the CLI's.
    """
    # Perf short-circuit: the tokenize-and-descend below is the deny
    # scan's dominant cost, and it cannot produce a hit when the gate says the
    # input carries neither a self name nor the machinery to synthesize one.
    if not _self_floor_can_fire(text_lower):
        return False
    # Base64 is case-sensitive and the floor reads a lower-cased view, so the literals are
    # decoded from the command AS SUBMITTED when the caller has it; a lower-cased-only
    # caller gets literals that decode to nothing and so fold in nothing.  Each decoding
    # arrives paired with the literal it came from, so a payload borrows a decoding only
    # of bytes IT carries -- one command's decoder call does not lend its result to the
    # next command's payload.
    submitted = raw_text if raw_text is not None else text_lower
    decoded_literals = _decoded_b64_literal_sources(submitted)
    # An inline interpreter program that NAMES the mint surface is a mint even when its
    # body is one the data view below treats as "only stores or prints": a ``python -``
    # stdin body of ``import kiro_crew.cli`` imports the dispatch surface. So this check
    # reads every frame AS WRITTEN, before any body is blanked -- the bash frames and,
    # beside them, PowerShell's reading of each source (where ``$p = '<import>'; python
    # -c $p`` binds the payload), the same pair the verb scan below walks.
    real_readings = _self_token_frames(text_lower)
    for source, _tokens in _self_frames(text_lower):
        spoken = _powershell_tokens(source)
        if spoken is not None:
            real_readings.append(spoken)
    if any(
        _has_self_importing_inline_program(frame, i, decoded_literals)
        for frame in real_readings
        for i in range(len(frame))
    ):
        return True
    # The CLI program plus the ``token`` verb in one argv. A here-document body no
    # program runs -- ``cat``/``tee``, or a bare ``python [-]`` whose every statement
    # only stores or prints -- is data, so a mention of the name and the verb in such a
    # body (commonly a comment line fed over stdin) must not read as a command. Blank
    # those bodies with the same ``_heredoc_data_view`` the ssh-to-self and
    # self-subcommand floors take, so such a body reads as data here as it does for
    # them. A body a shell runs (``bash
    # <<'EOF'``) is kept, so a real mint in a body stays refused, and because the view
    # blanks the WHOLE body rather than editing it, a ``#`` bash does not treat as a
    # comment -- an unquoted body still expands ``$(...)``, a non-shell body keeps its
    # own quoting -- cannot hide a mint behind a dropped span. The view is taken on the
    # command AS WRITTEN then lowered, as the ssh floor does, because bash matches a
    # closing tag case-sensitively; and the view is declined, under the same two
    # conditions the ssh floor applies at its own call site, when the text holds a
    # ``\r`` (the view drops one from a tag but not from the closing line, so a CRLF
    # body can look unclosed and blank a mint bash runs after it) or when a ``<<`` line
    # ends in a backslash (bash joins the next line onto it first). This guard stays at
    # the mint floor's call site, not inside ``_heredoc_data_view``, so the other
    # callers of that view keep reading a CRLF inert body as data.
    cased = raw_text if raw_text is not None and raw_text.lower() == text_lower else None
    guarded = "\r" in text_lower or any(
        "<<" in line and line.endswith("\\") for line in text_lower.split("\n")
    )
    view = text_lower if cased is None or guarded else _heredoc_data_view(cased).lower()
    readings = _self_token_frames(view)
    # Each frame needs a cased twin so a wrapper option letter is read in the case TYPED: the
    # floor lowers the text, which turns ``sudo -H`` (sets home, takes no value, so the word
    # after it is the program and the mint is seen) into ``sudo -h`` (takes a host value, which
    # eats the program). The twins are taken from THIS walk, not a second one -- each frame's
    # own lowered source is mapped back to the case it was written in and tokenized once (see
    # ``_cased_twin_readings``), no second descent over the whole command. The frames carry
    # their source, so the walk is ``_self_frames`` (the same frames ``readings`` is built
    # from); a memoized call, so it adds no descent. ``view_raw`` is the submitted-case text
    # ``view`` was lowered from, so a twin recovered from a heredoc-blanked view maps back to
    # the right source.
    view_raw = _heredoc_data_view(cased) if cased is not None and not guarded else submitted
    frames = _self_frames(view)
    cased_readings = _cased_twin_readings(frames, view, view_raw)
    # PowerShell's reading of each source is judged BESIDE the bash one, never in its
    # place: bash runs ``$T = v`` as a command and ``[ $T = v ]`` as a test.
    for source, _tokens in frames:
        spoken = _powershell_tokens(source)
        if spoken is not None:
            readings.append(spoken)
            cased_readings.append(None)
    for tokens, cased_tokens in zip(readings, cased_readings):
        programs = _argv_programs(tokens)
        cased_arg = cased_tokens if cased_tokens and len(cased_tokens) == len(tokens) else None
        program_positions = _shell_normalizer._program_positions(tokens, cased_arg)
        # The command-level half of ``_data_consumer_exempt`` reads only *tokens*, so its
        # answer is the same for every token in this frame.  Held here and computed at
        # most once per FRAME rather than once per trigger token: that half contains an
        # O(len(tokens)) sweep, so re-asking it per trigger token makes the floor
        # quadratic in the trigger count.  ``None`` until the first trigger token needs
        # it, so a frame carrying none pays nothing.
        disqualified: "bool | None" = None
        dir_globs: "frozenset[int] | None" = None
        for i, token in enumerate(tokens):
            # The inline-program mint (a payload NAMING the mint surface) is caught above,
            # before this loop, because it reads the body as written rather than the data
            # view this loop walks. Here the verb is the trigger: ``kirocrew doctor`` is
            # legitimate and only ``kirocrew token`` mints.
            # Either the console script IS the program, or an interpreter runs the product as
            # a MODULE (`python -m kiro_crew ... token`). The module form mints the identical
            # token, and its argv program is the interpreter, so `_self_mod._is_self_program` alone
            # missed it — the underscored import name is not a console-script spelling either,
            # so the regex tier could not see it.
            if not _self_mod._is_self_program(token) and not _is_self_module_invocation(tokens, i):
                continue
            # The name is an ARGUMENT of a command that treats arguments as data
            # (``echo <name> <verb>`` prints two words) -- a mention, not a mint.
            if disqualified is None:
                disqualified = _shell_normalizer._data_consumer_command_disqualified(tokens)
            if _data_consumer_exempt(i, token, programs, tokens, command_disqualified=disqualified):
                continue
            if dir_globs is None:
                root = any(s == view and t == tokens for s, t in _self_frames(view))
                dir_globs = _for_list_directory_globs(tokens, view, root)
            if i in dir_globs:
                continue
            # A program token ending with an operator (``kirocrew;``) is NOT skipped: the
            # quotes are already off these tokens, so ``'/tmp/kirocrew;' token`` (a symlink
            # literally so named) reads like a closed argv, and skipping the verb scan on
            # it is the mint.  Over-reading the next command's words is the safe direction.
            # Check each argument for the verb BEFORE testing whether it ends the
            # argv, then stop.  Order matters for the same reason it does in the kill
            # scan: ``if true; then <name> <verb>; fi`` hands the verb over as
            # ``<verb>;`` -- one token that both IS the verb and carries the boundary,
            # so testing the boundary first discards the very argument that names it.
            depth = 0
            inline_payload_next = False
            operand_seen = skip_next = False
            # Only behind a program word that spells some of the product's name (a literal,
            # or a glob such as ``k*`` or ``kirocre[w]`` that ``_self_mod._is_self_program`` reads):
            # a word of glob characters alone (a ``*`` line of a heredoc'd comment) is
            # prose, and reading its quoted text as a subcommand refuses ordinary file
            # writes.  Its literal verb is still read above.
            literal_program = _shell_normalizer._spells_self_name(token)
            for later in tokens[i + 1 :]:
                if _is_mint_verb(later):
                    return True
                # A QUOTED substitution stays one token (``<name> "$(printf <verb>)"``), so a
                # verb inside it never reaches the word test above.  Where it can be the
                # subcommand -- before the first operand, and not as a redirect's target
                # (``> "$(...)"``, ``>"$(...)"``) or an interpreter flag's operand
                # (``-W ignore``) -- a substitution that names the verb mints (fail
                # closed): what it prints is outside this floor, so the verb's presence
                # is what binds, read by the same ``_mint_verb_in_substitution`` the
                # assignment resolver asks.
                #
                # Gated on ``program_positions[i]``: this reading fires only when the
                # self name IS the program word (argv[0]) of its command, so a mint
                # hides behind ``kirocrew "$(... token ...)"`` but not behind the product
                # name sitting in another program's argument -- a repo slug
                # (``gh ... --repo kirodotdev/KiroCrew --body "$(gh auth token)"``), a
                # secret/service/container name (``kubectl ... --from-literal=X="$(...)"``,
                # ``security ... -s kirocrew ... -w "$(...)"``, ``docker run --name kirocrew
                # ... -e X="$(...)"``).  There the program is ``gh``/``kubectl``/... and
                # ``$(gh auth token)`` is that tool's own business, so main's allow stands.
                skip, skip_next = skip_next, False
                is_redirect, expects_target = _redirect_consumes_next(later)
                # ``>|`` (clobber) takes the next token as its target too, though its
                # operator char is ``|``, not stripped by the shared helper.
                if is_redirect and re.fullmatch(
                    r"(?:\d+|\{\w+\})?(?:>\||<>|[<>]&?|[<>]{2})", later
                ):
                    expects_target = True
                if is_redirect and re.match(r"(?:\d+|\{\w+\})?[<>&]", later):
                    skip, skip_next = True, expects_target
                elif not _self_mod._is_self_program(token) and (
                    _self_mod._normalize_operand(later) in _PYTHON_OPERAND_FLAGS
                ):
                    skip_next = True
                if (
                    not operand_seen
                    and not skip
                    and literal_program
                    and (program_positions[i] or _self_mod._launched_self_program(tokens, i))
                    # Resolve a ``${VAR:-DEFAULT}`` default first, so a substitution hidden in
                    # the default (``kirocrew ${U:-$(: "'"; echo token)}``) is read as the bare
                    # ``$(...)`` operand would be -- the default is what bash runs when VAR is unset.
                    and ("$(" in (_deflt := _resolve_param_defaults(later)) or "`" in _deflt)
                    and _shell_normalizer._mint_verb_in_substitution([_deflt], 0)
                ):
                    return True
                if not skip and not later.startswith("-") and not is_redirect:
                    # The verb slot is filled only by a non-empty LITERAL subcommand. An
                    # expanding or empty word (``$var``, a backtick, a glob, ``""``) does NOT
                    # fill it, so a quoted substitution after it is still the subcommand and
                    # meets the mint gate (``kirocrew $UNSET "$(:; echo token)"`` drops the empty
                    # word and runs ``kirocrew token``). A forwarder (``pod``) leaves the slot to
                    # the forwarded command's own first word; the product's own name never fills it.
                    operand = _self_mod._normalize_operand(later)
                    operand_seen = operand_seen or (
                        "`" not in later  # a backtick substitution (normalize strips it) stays open
                        and _shell_normalizer._fills_verb_slot(operand)
                        and not operand.startswith("kiro_crew")
                    )
                # The operand of `-c` is a quoted PROGRAM, so its `;` is data, not a command
                # separator. Letting `_ends_argv` see it ends the scan on the payload of
                # `python -c "from kiro_crew.cli import main; main()" token` — one token before
                # the verb — so the mint is permitted even though the interpreter check has
                # already matched.
                #
                # This skip is not what protects the `-c` form: a payload that imports
                # the CLI is denied above, before this loop runs, because it can construct the
                # verb internally. The skip covers the remaining case —
                # a payload that does NOT import us, followed by a real `token` argument.
                if inline_payload_next:
                    inline_payload_next = False
                    continue
                _operand = _self_mod._normalize_operand(later).strip("\"'")
                if _operand in _PYTHON_INLINE_PROGRAM_FLAGS:
                    inline_payload_next = True
                    continue
                # `-c<payload>` attached: the payload is already inside this token, so it is
                # data in the same way — skip it without expecting a following one.
                if len(_operand) > 2 and _operand[:2] in _PYTHON_INLINE_PROGRAM_FLAGS:
                    continue
                # A separator NESTED in a command substitution is part of that
                # substitution, not the end of this argv: ``<name> $(true; echo <verb>)``
                # is still one command.  Only a top-level separator ends the scan.
                depth = max(depth + _substitution_depth_delta(later), 0)
                # A redirect operator word never ends the argv on its own (``>|`` holds a
                # ``|`` that reads as a pipe here; stripped it is empty), but a redirect
                # GLUED to a separator (``2>/dev/null;``, ``2>&1|grep``) still does: strip
                # the leading operator and let a NON-EMPTY remainder decide.  Its depth
                # still counts (above), clamped BEFORE this skip: a ``)`` in a redirect
                # target (``2>"x)"``) must not leave a negative depth that a later
                # ``$(true;`` only lifts back to zero, ending the scan before the verb.
                tail = re.sub(_REDIRECT_OP_PREFIX, "", later, count=1)
                if skip and is_redirect and not (tail and _ends_argv(tail)):
                    continue
                # An EMPTY token (``""`` / ``''``) is a real empty argument, not an argv
                # terminator: bash drops it from argv, so the quoted substitution after
                # ``kirocrew "" "$(...)"`` is still the subcommand and must reach the gate.
                if depth <= 0 and later and _ends_argv(later):
                    break
    return False


def _static_substitution_output(body: str) -> str:
    """The word a command substitution STATICALLY expands to, else a marker.

    ``$(echo kill)`` and ``$(printf kill)`` put the verb in COMMAND position
    through their output; the undecoyed spelling is already detected by the
    token walk (``kill)`` strips to a ``kill`` basename), so only the decoyed
    combination slips -- the raw window has no anchor for it (bash-measured).
    Resolution is deliberately narrow: ``echo``/``printf`` with a literal first
    operand, flags and format words skipped.  Anything dynamic returns
    ``"\x00"``, a word no program name matches, so an unresolvable generator can
    only under-anchor (miss goes to the remainder ledger), never conjure one.
    """
    tokens = body.split()
    if tokens and _programs._program_basename(tokens[0]) in {"echo", "printf"}:
        for arg in tokens[1:]:
            operand = _self_mod._normalize_operand(arg)
            if operand.startswith("-") or "%" in operand:
                continue
            return operand
    return "\x00"


# A leading environment-assignment word (``FOO=bar cmd``) keeps the NEXT
# token in program position.  The walk reads lowercased text.
_ENV_ASSIGN_PREFIX_RE = re.compile(r"[a-z_][a-z0-9_]*=")

# A call still INVOKES the function behind the invocation keywords that run their
# operand as a command (``time f``, ``! f``, ``if f; then``).  ``command``/``exec``/
# ``nohup`` are NOT here: ``command`` bypasses function lookup and the other
# two exec real binaries, so none of them reaches the function body.
_CALL_WRAPPER_WORDS: frozenset[str] = frozenset(
    {"time", "!", "if", "elif", "while", "until", "then", "else", "do", "{", "("}
)

#: Words that open or close a compound command; one inside an arm body makes the
#: ``case`` statement not plain.
_CASE_BODY_KEYWORDS = frozenset(
    {"case", "esac", "if", "then", "elif", "else", "fi", "for", "while", "until", "select"}
    | {"do", "done", "function", "{", "}", "!", "[[", "]]", "in"}
)


def _echo_output_words(body: str) -> "str | None":
    """Every word a flat ``echo`` *body* prints, or None when this reader cannot tell.

    The body is read as the shell hands echo its argv (quotes removed, escapes
    undone). A backslash left after that is one echo itself receives and may expand,
    so such a body is not read, nor one with an unpaired quote, an operator or a ``#``.
    """
    if any(char in body for char in ";|&<>#\n"):
        return None
    try:
        words = shlex.split(body, posix=True)
    except ValueError:
        return None
    if not words or _programs._program_basename(words[0]) != "echo":
        return None
    if any("\\" in word for word in words):
        return None
    del words[0]
    while (
        words and len(words[0]) > 1 and words[0][0] == "-" and not words[0][1:].lower().strip("ne")
    ):
        del words[0]
    return " ".join(words) or None


def _echo_placements(text: str) -> "dict[int, str]":
    """Each substitution opener the shell reader places in *text*, and how the extra echo
    reading splices it: "split" in an argv word bash splits, "inside" in double quotes, "one" in an
    assignment, ``[[ ... ]]``, a ``case`` word or a redirection, "written" when single-quoted,
    where only a frame that runs it (``bash -c``, ``eval``) places it. An escaped opener, a
    command word glued to ``=`` that is not an assignment (an array element ``a[0]=`` keeps
    the next word in command position), and an argument glued to ``=`` after a declaration
    builtin, a reserved word or a ``-``/``\\``/``!`` command word get no entry (main's answer)."""
    from .shell_commands import SUBST, read_commands

    try:
        commands = read_commands(text, heredocs=True, nested=False)
    except Exception:
        return {}
    places: "dict[int, str]" = {}
    state: list = [None, 0, False]  # command word, words after it, inside an open ``[[``
    # A live ``$(``/``<(``/``>(`` or backtick saves the command it cuts and its word's kind;
    # so do a plain ``(`` and an open ``case``, whose patterns' ``)`` close nothing.
    stack: "list[tuple[str, list, str]]" = []
    glued = ""  # the kind of the word a closed substitution leaves open

    def kind(raw: str) -> str:
        assigning = _ENV_ASSIGN_PREFIX_RE.match(raw.replace("+=", "=", 1)) is not None
        if state[2] or state[0] is None and (raw in _CALL_WRAPPER_WORDS or raw == "[["):
            state[2] = raw == "[[" or state[2] and raw != "]]"
            return "one"
        if state[0] is None:
            # An array element ``NAME[...]=`` / ``+=`` assigns, so the next word keeps command
            # position; a subscript bash would skip past differently is not read as one.
            name, _, rest = raw.partition("[")
            inside, _, after = rest.partition("]")
            element = (
                _ENV_ASSIGN_PREFIX_RE.fullmatch(name + "=") is not None
                and after.startswith(("=", "+="))
                and not set(inside) & set("[\\'\"`{")
            )
            state[0] = None if assigning or element else raw
            if raw == "case":
                stack.append(("case", state, ""))
            elif raw == "esac" and stack[-1:] and stack[-1][0] == "case":
                stack.pop()
            return "one" if assigning else "main" if "=" in raw else "split"
        state[1] += 1
        declaring = state[0] in ("declare", "typeset", "local", "export", "readonly")
        held = state[0] == "case" and state[1] == 1 or declaring and assigning
        unread = "=" in raw and (
            declaring or state[0] in _CASE_BODY_KEYWORDS or state[0][:1] in ("-", "\\", "!")
        )
        return "one" if held else "main" if unread else "split"

    for index, command in enumerate(commands):
        steps, argv, sep = command.steps, command.argv, command.separator
        for step in steps:
            if step.text == SUBST:  # double-quoted; a body holding more is read on its own
                places[step.start] = "inside"
                inner = text[step.start + 1 : step.end - 1]  # ``(body``, or a backtick body
                for at, how in (_echo_placements(inner) if set("$`") & set(inner) else {}).items():
                    places[at + step.start + 1] = how
            elif step.state == 1 and step.char in "$`":
                places[step.end - 1] = "written"
        cont, glued, last = glued, "", ""
        for word in argv:
            last = cont if cont and word.start == steps[0].start else kind(word.raw.lower())
        end = steps[-1].end if steps else -1
        last = last if argv and argv[-1].end == end else ""
        top = stack[-1][0] if stack else ""
        if sep in ("`", ")") and top == ("`" if sep == "`" else "$"):
            _, state, glued = stack.pop()
        elif sep == "(" and steps and steps[-1].active and steps[-1].char in "$<>":
            places[steps[-1].start] = last = last or "one"
            stack.append(("$", state, last))
            state = [None, 0, False]
        elif sep == "`":
            words = command.words
            if not steps or not last:
                redirect = words and (words[-1].end == end or words[-1].wants_target)
                last = "one" if redirect else (not steps and cont) or kind("`")
            following = commands[index + 1].steps if index + 1 < len(commands) else ()
            places[end if steps else following[0].start - 1 if following else -1] = last
            stack.append(("`", state, last))
            state = [None, 0, False]
        else:
            if sep == ")" and top == "(":
                stack.pop()
            elif sep == "(":
                stack.append(("(", state, ""))
            state = [None, 0, state[2] and sep in ("&&", "||", "(", ")")]
    return {at: how for at, how in places.items() if how != "main"}


# An assignment word (``k=kill``): bash only honours these BEFORE the first
# non-assignment word of a command, and their value is visible to LATER
# commands only (expansion happens before the assignment takes effect).
_RAW_ASSIGNMENT_RE = re.compile(r"([a-z_][a-z0-9_]*)=(.*)\Z")


def _kill_prefix_keeps_anchor(words: "list[tuple[str, bool]]", word: "list[str]") -> bool:
    """True when a glued substitution must NOT cost the word its kill anchor.

    ``kill$(B)`` runs the program ``kill`` whenever B expands to NOTHING at
    runtime -- ``$(:)``, ``$(true)``, any silent command -- which no static
    scan can decide, so the anchor decision fails toward detection: a FIRST
    word whose pre-glue prefix is exactly ``kill`` keeps its anchor
    (bash-measured: ``kill$(:) $(pgrep -f <name>)`` kills).  Only the first
    word, because the program position is what makes
    the prefix a program: ``echo kill$(printf x) $(pgrep -f <name>)`` hands
    every ``kill...`` word to echo as data, and eating the anchor there is
    what keeps that spelling allowed.  The glued word's OWN body sits at the
    anchor's index, inside the forward bound, so ``kill$(pgrep -f <name>)``
    -- whose program is ``kill<pids>``, not ``kill`` -- still attributes
    nothing from its glue.
    """
    return not words and _programs._program_basename("".join(word)) == "kill"


def _bare_kill_raw_bodies(source: str) -> "list[str]":
    """Substitution bodies inside a bare ``kill``'s own argv, read from the RAW text.

    The token walk in :func:`_is_self_kill` bounds the same window with
    :func:`_substitution_depth_delta`, which counts parens on tokens
    ``normalize_shell_command`` has already stripped the quotes from -- so by the
    time the counter runs, a QUOTED close-paren is indistinguishable from a real
    closer and it ends the window early: ``kill $(printf ')' ; pgrep -f
    kirocrew)`` scored the quoted paren as depth -1, cut the argv at the ``;``,
    and dropped the ``pgrep`` clause that names the target -- while bash, whose
    substitution scan is quote-aware, runs that ``pgrep`` (measured).

    The raw text still HAS the quotes, so the window is re-derived here from the
    same quote-aware machinery the extractor uses (:func:`_iter_shell_chars`
    for the walk, :func:`_matching_close_paren` for each span): a separator
    splits a segment only OUTSIDE quotes and OUTSIDE any substitution span, and
    a body is attributed only when it sits AFTER a top-level word that resolves
    to ``kill`` in the SAME segment.  Both bounds carry weight: the segment
    bound keeps ``kill 123; echo $(cat /tmp/kirocrew)`` allowed (the
    substitution belongs to the ``echo``), and the forward bound keeps
    ``LOG=$(ls /tmp/kirocrew.log) kill 4242`` allowed (the substitution
    precedes the kill, so it is an environment word's value, not the kill's
    operand) -- the exact false positive the token walk's own scoping replaced.

    Three quoting rules are load-bearing, each bash-measured (pre-push review):

    * A substitution body is parsed in its OWN NEUTRAL quote context, because
      that is how bash reads ``$( )`` -- a ``$(`` inside double quotes closes at
      an interior ``)`` even though the outer quote is still open.  The walk
      then RESUMES with the outer quote state it carried into the opener, so
      ``echo "$(date)" ; kill $(...)`` keeps its ``;`` as a real separator and
      the kill segment is still scanned.
    * A backtick closer is found through an escape-skipping scan: within
      backticks a backslash escapes ``\\``` and the escaped backtick is DATA,
      so taking it as the closer would truncate the body before the clause
      that names the target.
    * ``&>`` / ``&>>`` (and the trailing ``2>&1`` form) are redirects of the
      SAME simple command, not separators -- splitting there discarded the
      ``kill`` word before its substitution was attributed.

    A word GLUED to a substitution (``kill$(x)``, ``LOG=$(x)``) is never the
    bare ``kill`` this scan attributes to: bash joins the expansion into the
    word, so the program it runs is not the literal word prefix.  Glued words
    are flagged and excluded from the kill match, which keeps
    ``echo kill$(printf kirocrew)`` -- where ``kill...`` is an argument of
    ``echo`` -- out of the deny set.

    Words collect what the shell PASSES, not what the operator typed: a quote
    character that is quote SYNTAX (an opener or closer -- the state machine's
    own transitions say which) is dropped, while a quote character that is DATA
    (inside the other quote type, or escaped) is kept.  Without that,
    ``k''ill`` reaches the comparison spelled with its splice and the kill is
    missed (bash-measured: the spliced spelling runs
    ``kill``).  A syntax quote still OPENS a word -- ``''#`` is the word ``#``,
    not a comment -- which the ``open_word`` flag carries.

    An UNPROVEN span (parens that never balance) takes the whole remainder as
    the body and ends the walk.  That cannot under-detect: bash cannot execute
    past an unterminated substitution either (the whole line is a syntax
    error), so there is no later command to lose -- while the remainder still
    reaches the name search attributed to the CURRENT segment, which is what
    keeps the decoyed-and-unbalanced spelling detected.

    A top-level ``#`` starting a word begins a comment, which ends at the next
    newline; the skip lands ON that newline so the segment boundary it carries
    is still honoured.

    This pass is a UNION with the token walk, never a replacement: the tokens
    carry resolutions the raw text does not (``p=$(pgrep -f kirocrew); kill $p``
    resolves ``$p`` at tokenization) and the raw text carries the quoting the
    tokens lost.  Keeping both is what guarantees no spelling either half
    detects is dropped.
    """
    bodies: list[str] = []
    words: list[tuple[str, bool]] = []  # (word, glued-to-a-substitution)
    tagged: list[tuple[int, str]] = []  # (index of the word the body belongs to, body)
    word: list[str] = []
    glued = False
    open_word = False  # a word has begun, even if only as quote syntax (``''``)

    def end_word() -> None:
        nonlocal glued, open_word
        if word:
            words.append(("".join(word), glued))
            word.clear()
        glued = False
        open_word = False

    aliases: dict[str, str] = {}

    def resolves_to_kill(w: str) -> bool:
        # The literal spelling, or a variable an EARLIER command assigned the
        # verb to: ``k=kill; $k $(...)`` reaches this walk spelled ``$k``,
        # while the token walk sees it resolved -- so the decoyed alias
        # spelling slips both union halves (bash-measured).  Both ``$k`` and
        # ``${k}`` count; the value check goes through the same basename read as
        # the literal.
        if _programs._program_basename(w) == "kill":
            return True
        if not w.startswith("$"):
            return False
        name = w[1:]
        if name.startswith("{") and name.endswith("}"):
            name = name[1:-1]
        return _programs._program_basename(aliases.get(name, "")) == "kill"

    def end_segment() -> None:
        end_word()
        # Anchor selection BEFORE recording this segment's assignments: bash
        # expands ``$k`` before the same command's ``k=...`` takes effect, so
        # ``k=kill $k ...`` must not see its own assignment.
        kill_at = next(
            (k for k, (w, g) in enumerate(words) if not g and resolves_to_kill(w)),
            None,
        )
        if kill_at is not None:
            bodies.extend(body for idx, body in tagged if idx > kill_at)
        # Only the assignment PREFIX is real: a ``k=kill`` in argument
        # position (``echo k=kill``) assigns nothing, and recording it would
        # let a later ``$k`` conjure a kill anchor out of printed text.
        for w, _g in words:
            assignment = _RAW_ASSIGNMENT_RE.match(w)
            if assignment is None:
                break
            aliases[assignment.group(1)] = assignment.group(2)
        words.clear()
        tagged.clear()

    def record_body(body: str) -> None:
        # A body glued onto an open word belongs to THAT word's index; a body
        # starting a word of its own sits at the next index.  Either way the
        # forward bound above compares against the kill word's index.
        tagged.append((len(words), body))

    i = 0
    n = len(source)
    state = 0
    ansi = False
    while i < n:
        jumped = False
        for step in _iter_shell_chars(source[i:], state, ansi):
            off = i + step.offset
            ch = step.char
            escaped = len(step.text) == 2
            in_single = step.state == 1 and not (ch == "'" and step.active)
            if not escaped and not in_single and ch == "$" and source.startswith("$(", off):
                # bash parses the body in a fresh context, so the span is
                # proven from the slice at NEUTRAL state -- and the walk
                # resumes with the OUTER state carried across the jump.
                rel, proven = _matching_close_paren(source[off + 2 :], 0)
                body = source[off + 2 : off + 1 + rel] if proven else source[off + 2 :]
                # An EMPTY substitution expands to NOTHING, so the word
                # CONTINUES across it -- ``kill$()`` runs ``kill`` (the same
                # glue-evasion ``_EMPTY_SUBST_RE`` undoes for the token walk;
                # bash-measured).  Marking it glued
                # instead hands the evasion a free pass: the glued word is
                # excluded from the kill match and the segment loses its anchor.
                if proven and not body.strip():
                    # The word is OPEN even when the expansion vanishes: a
                    # ``#`` right after ``$()`` is a word to bash (comments
                    # are lexed before expansion), not a comment.
                    open_word = True
                    i = off + 2 + rel
                    state, ansi = step.state, step.ansi
                    jumped = True
                    break
                fresh_word = not word and not open_word
                if not fresh_word and not _kill_prefix_keeps_anchor(words, word):
                    glued = True
                record_body(body)
                if fresh_word:
                    # A word that IS a substitution stands where its OUTPUT
                    # stands: ``$(echo kill) $(pgrep -f <name>)`` runs kill.
                    # The synthetic word keeps positions honest too -- later
                    # bodies in the segment do not share this one's index.
                    words.append((_static_substitution_output(body), False))
                end_word()
                if not proven:
                    i = n
                    jumped = True
                    break
                i = off + 2 + rel
                state, ansi = step.state, step.ansi
                jumped = True
                break
            if not escaped and not in_single and ch == "`":
                closer = _backtick_closer(source, off + 1)
                body = source[off + 1 : closer if closer != -1 else n]
                # Empty backticks: same word-continuity rule as ``$()``.
                if closer != -1 and not body.strip():
                    open_word = True
                    i = closer + 1
                    state, ansi = step.state, step.ansi
                    jumped = True
                    break
                fresh_word = not word and not open_word
                if not fresh_word and not _kill_prefix_keeps_anchor(words, word):
                    glued = True
                record_body(body)
                if fresh_word:
                    words.append((_static_substitution_output(body), False))
                end_word()
                if closer == -1:
                    i = n
                    jumped = True
                    break
                i = closer + 1
                state, ansi = step.state, step.ansi
                jumped = True
                break
            if step.active:
                if ch in "<>" and source.startswith("(", off + 1):
                    rel, proven = _matching_close_paren(source[off + 2 :], 0)
                    fresh_word = not word and not open_word
                    if not fresh_word and not _kill_prefix_keeps_anchor(words, word):
                        glued = True
                    record_body(source[off + 2 : off + 1 + rel] if proven else source[off + 2 :])
                    if fresh_word:
                        # A process substitution expands to a /dev/fd PATH,
                        # never to its own stdout -- no static output here.
                        words.append(("\x00", False))
                    end_word()
                    if not proven:
                        i = n
                        jumped = True
                        break
                    i = off + 2 + rel
                    state, ansi = step.state, step.ansi
                    jumped = True
                    break
                if ch in "&|" and (
                    (word and word[-1] in "<>")
                    or (ch == "&" and not word and source.startswith(">", off + 1))
                ):
                    # The full redirect grammar audited against the separator
                    # set (``2>&1``, ``&>``, ``>|``): a ``&`` or ``|``
                    # riding a trailing ``<``/``>`` is a descriptor duplication
                    # or the noclobber override, and a leading ``&>``/``&>>``
                    # redirects both streams -- all redirects of THIS command,
                    # never separators of it.  ``;`` and newline appear in no
                    # redirect spelling, which closes the enumeration.
                    word.append(ch)
                    continue
                if ch in ";|&\n":
                    end_segment()
                    continue
                if ch == "#" and not word and not open_word:
                    newline = source.find("\n", off)
                    i = n if newline == -1 else newline
                    state, ansi = 0, False
                    jumped = True
                    break
                if ch in "()" or ch.isspace():
                    end_word()
                    continue
            if not escaped and ch in "'\"" and (step.active or step.state == 0):
                # Quote SYNTAX: an opener (active) or a closer (back at state
                # 0).  bash does not pass these on, so the word must not carry
                # them -- ``k''ill`` is the word ``kill``.  A quote that is
                # DATA (inside the other quote type, or escaped) falls through
                # and stays in the word.
                open_word = True
                continue
            word.append(ch)
            open_word = True
        if not jumped:
            break
    end_segment()
    return bodies


def _is_self_kill(text_lower: str, *, raw_text: "str | None" = None) -> bool:
    """True if *text_lower* terminates a Kiro Crew process.

    Boolean wrapper over :func:`_self_kill_span`, so the verdict and the span the
    diagnostic reports are derived from one walk and cannot disagree.
    """
    return _self_kill_span(text_lower, raw_text=raw_text) is not None


def _self_kill_span(text_lower: str, *, raw_text: "str | None" = None) -> "tuple[int, int] | None":
    """Where the self-kill was matched in *text_lower*, or ``None`` if none is.

    ``None`` means "not a self-kill"; a match ALWAYS yields ``(start, end)`` -- the
    located kill target, or the whole-command fallback when it cannot be placed
    honestly -- so :func:`_is_self_kill` reads ``is not None`` as the verdict. The
    span is a diagnostic aid and never changes whether the kill is refused.

    Two shapes: ``pkill``/``killall`` take the name in any argument (even a quoted
    pattern); bare ``kill`` takes PIDs, reaching the product only via a
    substitution that resolves the name (``kill $(pgrep -f kirocrew)``, a pidfile,
    backticks) -- a ``kill <pid>`` that merely mentions a product path is not one.
    """
    # Perf short-circuit: both loops below re-run the payload descent.
    # A kill can only target the product if the gate's necessary condition
    # holds, so a miss skips both descents.
    if not _self_floor_can_fire(text_lower):
        return None
    # A here-document body no program runs is data, as it is to the ssh, mint and
    # subcommand floors, so a ``*`` comment leader in it is not a globbed by-name kill.
    # The view is taken on the command as written (bash matches a closing tag by case)
    # and declined under the mint floor's guard: a ``\r`` or a ``<<`` line ending in a
    # backslash can make a body look unclosed and blank a command bash runs after it.
    # A view that blanked nothing stays ``text_lower`` itself, so ``_locate`` still
    # places a span exactly as it did.
    cased = raw_text if raw_text is not None and raw_text.lower() == text_lower else None
    guarded = "\r" in text_lower or any(
        "<<" in line and line.endswith("\\") for line in text_lower.split("\n")
    )
    view = text_lower
    if cased is not None and not guarded:
        blanked = _heredoc_data_view(cased).lower()
        if blanked != text_lower:
            view = blanked

    whole = (0, len(text_lower))
    # A located span is honest only where the matched token sits in the command
    # exactly as its resolved form reads. ANY normalization the floor applies
    # (quote/escape removal, parameter and command expansion, brace, tilde, glob,
    # printf escapes) makes the token a value whose raw form is absent
    # (``'kiro''crew'``, ``${X}crew``), so a plain search skips to an unrelated
    # later copy. Rather than chase each construct, locate ONLY in a command that
    # carries none of that machinery -- reusing the floor's own detectors so this
    # cannot drift -- where resolution is the identity. Everything else takes the
    # whole-command span: a conservative fallback is always correct.
    _verbatim = not (
        _SELF_FLOOR_MACHINERY_RE.search(text_lower) or _SELF_FLOOR_QUOTE_JUNK_RE.search(text_lower)
    )

    def _locate(source: str, frame: "list[str]", verb_i: int, target: str) -> "tuple[int, int]":
        """Offsets of the product NAME inside *target*, or the whole command.

        A diagnostic aid, so it is BEST-EFFORT location, not a fence: it points at
        the ``_SELF_NAME_RE`` match within the matched token when that can be placed
        cleanly, and otherwise returns the whole command. Anchoring on the name
        itself -- rather than the whole argv token -- is what keeps a glued operator,
        redirect or paren (``pkill kirocrew>/dev/null``) out of the span without a
        per-spelling denylist, which AGENTS.md calls a review smell. Located only
        when: the frame is TOP-LEVEL (a nested ``bash -c`` payload has no outer
        offset and is quoted anyway); ``_verbatim`` holds (no normalization
        machinery, so the token is a literal substring); the target occurs exactly
        ONCE (``echo kirocrew && pkill -f kirocrew`` is ambiguous); and that one
        occurrence is at/after the verb. Offsets index ``text_lower``; ``deny_gate``
        forwards them only while ``str.lower`` kept the length, so a width-changing
        lowercase (``İ`` U+0130) cannot shift them off the subject.
        """
        if source is not text_lower or not target or not _verbatim:
            return whole
        if text_lower.count(target) != 1:
            return whole
        name = _SELF_NAME_RE.search(target)
        if name is None:
            return whole
        cursor = 0
        for tok in frame[: verb_i + 1]:
            if not tok:
                continue
            found = text_lower.find(tok, cursor)
            if found < 0:
                return whole
            cursor = found + len(tok)
        pos = text_lower.find(target, cursor)
        if pos < 0:
            return whole
        return (pos + name.start(), pos + name.end())

    for source, tokens in _self_frames(view):
        programs = _argv_programs(tokens)
        # Once per FRAME, not once per trigger token: see ``_is_credential_mint``.
        disqualified: "bool | None" = None
        dir_globs: "frozenset[int] | None" = None
        for i, token in enumerate(tokens):
            if not _is_kill_by_name_program(token):
                continue
            # ``echo pkill kirocrew`` prints two words; it does not kill anything.
            if disqualified is None:
                disqualified = _shell_normalizer._data_consumer_command_disqualified(tokens)
            if _data_consumer_exempt(i, token, programs, tokens, command_disqualified=disqualified):
                continue
            # ``for w in /a/*/`` lists directories, which never run.
            if dir_globs is None:
                dir_globs = _for_list_directory_globs(tokens, text_lower, source == text_lower)
            if i in dir_globs:
                continue
            # A program token ending with an operator (``pkill;``) is NOT skipped: the
            # quotes are already off, so ``'pkill;' -f kirocrew`` (a symlink literally so
            # named) reads like a closed argv, and the skip would be the kill.  A glob
            # ARGUMENT glued to an operator (``ls $dir/*;``) is ``_data_consumer_exempt``.
            # Check each argument for the target BEFORE testing whether it ends the
            # argv, then stop.  Order matters: the target is often a quoted pattern
            # whose own characters look like separators (``pkill -f '[;]*kirocrew'``),
            # so testing the boundary first would discard the very argument that
            # names the target.  Stopping after it keeps an unrelated later command
            # out of the match (``pkill other; echo kirocrew`` is not a self-kill).
            depth = 0
            for arg in tokens[i + 1 :]:
                # Search the raw arg, its normalized form, and its resolved-word view.
                # Normalizing alone is not enough: a pkill pattern is an ERE, so a ``>``
                # or ``|`` in it is part of the TARGET (``'>kirocrew'``, ``zz|kirocrew``)
                # and the operand view cuts there.  Raw alone misses an empty
                # substitution or a default (``kiro$()crew``, ``zz|kiro${x:-crew}``), which
                # the construct-only ``_resolved_word_view`` resolves.  Any hit counts.
                n = _shell_normalizer
                views = (
                    _debracket(arg),
                    _self_mod._normalize_operand(arg),
                    n._resolved_word_view(arg),
                )
                if any(_SELF_NAME_RE.search(view) for view in views):
                    return _locate(source, tokens, i, arg)
                depth += _substitution_depth_delta(arg)
                if depth <= 0 and _ends_argv(arg):
                    break
                depth = max(depth, 0)
    # ``taskkill``, ``Stop-Process`` and ``wmic`` name their target in one place.
    for _source, frame in _self_frames(text_lower):
        if _windows_self_kill(frame):
            return whole
    # Bare ``kill`` whose PID comes out of a substitution naming the product.
    # The VERB is matched on tokens (so ``/usr/bin/kill``, ``$(which kill)`` and a
    # quoted spelling all count -- a raw-text pattern anchored on separators sees
    # the ``/`` and misses the path-qualified form), while the substitution BODY is
    # taken from the whole string: segment splitting cuts on ``$(`` and ``)``,
    # which would separate the verb from its own substitution.
    for source, frame in _self_frames(text_lower):
        for i, token in enumerate(frame):
            if _programs._program_basename(token) != "kill":
                continue
            # Scan only the substitutions in THIS kill's own argv.  Scanning the whole
            # command associated every substitution with any ``kill`` on the line, so
            # ``kill 123; echo $(cat /tmp/kirocrew)`` was denied for a substitution
            # belonging to a different command.
            own = [token]
            depth = 0
            for later in frame[i + 1 :]:
                own.append(later)
                # A separator INSIDE a substitution belongs to the substitution, not to
                # this command line: ``kill $(echo x; pgrep <name>)`` is ONE argument, so
                # ending the scan at that ``;`` would drop the half naming the target.
                depth += _substitution_depth_delta(later)
                if depth <= 0 and _ends_argv(later):
                    break
            # An operand of THIS kill that resolves to the protected name is a self-kill.
            # `kill` takes PIDs, so a bare name is not something a person types -- it gets
            # there by expansion, and the expansion that produces it is a lookup of our own
            # processes (``P=$(pgrep <name>); kill $P``).  Scoped to the kill's own argv by
            # the same walk that keeps ``kill 8123 && cp /tmp/<name>.json ~/`` allowed:
            # there the name is an operand of ``cp``, not of the kill.
            for operand in own[1:]:
                if _SELF_NAME_RE.search(_self_mod._normalize_operand(operand)):
                    return _locate(source, frame, i, operand)
            for body in _substitution_bodies(" ".join(own)):
                # ``kill $(pgrep -f kiro${x:-crew})`` hides the name behind an
                # expansion whose literal branch the shell substitutes back in, so
                # resolve those defaults before searching.
                if _SELF_NAME_RE.search(_debracket(body)) or _SELF_NAME_RE.search(
                    _resolve_param_defaults(body)
                ):
                    return _locate(source, frame, i, body)
        # The window above is bounded by ``_substitution_depth_delta`` on
        # DE-QUOTED tokens, so a quoted close-paren reads as a real closer and
        # closes the window early, dropping the clause that names the target
        # (``kill $(printf ')' ; pgrep -f kirocrew)``).  Re-derive the same
        # window from the RAW text, where the quotes still exist.  The counter
        # also scores a ``case`` PATTERN's ``)`` as a closer, so a lookup placed
        # after ``case ... esac`` in the body's list falls outside the token
        # window too -- only this raw window reaches it.  Search each body raw,
        # with parameter defaults resolved, AND per WORD of the ``_self_tokens``
        # view (de-quoting only exists as a product of tokenization, and that
        # view folds a ``backslash-newline`` split name whole and swallows an
        # untokenizable body instead of raising out of the gate): each word
        # searched bare AND through ``_resolved_word_view``.  Both members
        # carry weight: the composed transform reaches what de-quoting leaves
        # behind (``'kiro''[c]rew'``, ``kiro$()crew``, ``'kiro'${x:-crew}`` --
        # a name needing TWO transforms sits in the seam between
        # single-transform searches), while the bare search reaches a name the
        # transform DESTROYS (``${PATH/usr/|'kiro''crew'|zz-}``; the ``pkill``
        # leg searches the same view per argument).  See the helper's docstring for
        # why the transform is not ``_normalize_operand``.
        # This quote-aware fallback window is not anchored to a kill verb's argv
        # position, so there is no honest offset to report -- the whole command is
        # the standing span.
        for body in _bare_kill_raw_bodies(source):
            if _SELF_NAME_RE.search(_debracket(body)) or _SELF_NAME_RE.search(
                _resolve_param_defaults(body)
            ):
                return whole
            for word in _shell_normalizer._self_tokens(body):
                if _SELF_NAME_RE.search(_debracket(word)) or _SELF_NAME_RE.search(
                    _shell_normalizer._resolved_word_view(word)
                ):
                    return whole
    return None


# ── Self-protection subcommand floor (argv-structural) ──────────────────────
# ``restart`` / ``update`` / ``gateway restart`` / ``cloud <destructive>`` each
# run a privileged self-action. The regex tier matches these on raw text, which
# the shell's own de-escaping defeats: ``kirocrew -\v restart`` (backslash escape
# -> ``-v``), ``kirocrew \restart`` (escaped subcommand letter) and
# ``kirocrew -\<newline>v restart`` (line continuation) all reach the shell as the
# plain command but split a token in the raw string the regex sees. Matching on
# the tokenized argv -- the same de-escaped, de-quoted view the kill/token floors
# use (``_self_token_frames``) -- resolves every such spelling before the check.
# The floor is a UNION with the regex tier, never a replacement: the regex still
# catches a payload the tokenizer cannot see into (``bash -c "kirocrew restart"``)
# and the ``python -m kiro_crew restart`` module form (``kiro.?crew`` + verb).
_SELF_CLOUD_DESTRUCTIVE_VERBS: frozenset[str] = frozenset(
    {"destroy", "stop", "start", "launch", "connect", "tunnel", "login", "logout"}
)


def _operands_lead_with(operands: "list[str]", spec: "tuple[object, ...]") -> bool:
    """True if *operands* begins with the subcommand sequence *spec*.

    Each element of *spec* is an exact word, or a ``frozenset`` of accepted words
    (used for ``cloud <one of the destructive lifecycle subcommands>``).
    """
    if len(operands) < len(spec):
        return False
    for got, want in zip(operands, spec):
        if isinstance(want, frozenset):
            if got not in want:
                return False
        elif got != want:
            return False
    return True


#: Programs that only store or print a heredoc body: no word of it runs.
_HEREDOC_DATA_PROGRAMS = frozenset({"cat", "tee"})

#: Options that leave a stdin program running as it would bare (buffering, ``.pyc``
#: writes, bytes warnings, site dirs). Lower-cased, as the self floors read lowered
#: text; ``-U`` is no Python 3 option; ``-I`` lowers to ``-i`` and is not here.
_PYTHON_INERT_OPTIONS = frozenset({"-u", "-b", "-s"})


#: The call names a ``python -`` body may invoke as a top-level statement and still
#: be inert: ``print`` writes to stdout; a ``Path(...)`` / ``open(...)`` write stores
#: text. Any other call (``os.system``, ``pickle.loads``, ``getattr``, ``exec`` …)
#: can run text built at run time, so a body that holds one keeps the floor's read.
_PYTHON_INERT_CALL_NAMES = frozenset({"print", "open"})
_PYTHON_WRITE_METHODS = frozenset({"write", "write_text", "write_bytes", "writelines"})


def _ast_arg_is_constant(node: "ast.AST") -> bool:
    """True if *node* is a literal: a constant, or a list/tuple/set/dict of literals.

    A keyword or f-string whose value is built from a call is not constant, so a
    ``write_text(f"{os.system(x)}")`` argument fails here and the body is not data.
    """
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_ast_arg_is_constant(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            k is not None and _ast_arg_is_constant(k) and _ast_arg_is_constant(v)
            for k, v in zip(node.keys, node.values)
        )
    if isinstance(node, ast.JoinedStr):  # f-string: inert only if every piece is
        for v in node.values:
            if isinstance(v, ast.Constant):
                continue
            # A replacement field: its value AND its (possibly nested) format spec must
            # both be constant -- ``f"{1:{os.system(x)}}"`` hides a call in the spec.
            if not isinstance(v, ast.FormattedValue) or not _ast_arg_is_constant(v.value):
                return False
            if v.format_spec is not None and not _ast_arg_is_constant(v.format_spec):
                return False
        return True
    return False


#: Constructors a ``python -`` body may call and still be inert: they build a path
#: or file handle, they run nothing. A write goes through :data:`_PYTHON_WRITE_METHODS`.
_PYTHON_INERT_CTORS = frozenset({"path", "open", "pathlib"})


def _ast_call_is_inert(call: "ast.Call") -> bool:
    """True if *call* only prints or writes, with inert arguments.

    ``print(...)`` / ``open(...)`` by bare name, and a ``<obj>.write*(...)`` where
    *obj* is an inert expression (``Path("x").write_text("y")``,
    ``open("x").write("y")``). Every argument is checked by :func:`_ast_expr_is_inert`,
    so no argument can carry a value a run-time call produced.
    """
    func = call.func
    if isinstance(func, ast.Name):
        ok_target = func.id in _PYTHON_INERT_CALL_NAMES
    elif isinstance(func, ast.Attribute) and func.attr in _PYTHON_WRITE_METHODS:
        ok_target = _ast_expr_is_inert(func.value)
    else:
        return False
    if not ok_target:
        return False
    args = [*call.args, *(kw.value for kw in call.keywords)]
    return all(_ast_expr_is_inert(a.value if isinstance(a, ast.Starred) else a) for a in args)


def _ast_expr_is_inert(node: "ast.AST") -> bool:
    """True if evaluating *node* reaches no run-time program.

    A literal, a name, an attribute READ of an inert expression, or a call that is
    ONLY a ``Path(...)`` / ``open(...)`` constructor or an inert ``print`` / write.
    Any other call -- a bare name call, a method call that is not a write
    (``os.system(...)``, ``x.decode()``) -- is NOT inert, so it can never ride on an
    assignment's right-hand side or a write's argument.
    """

    if _ast_arg_is_constant(node) or isinstance(node, ast.Name):
        return True
    if isinstance(node, ast.Attribute):
        return _ast_expr_is_inert(node.value)
    if isinstance(node, ast.BinOp):  # "a" + str(path) style joins of inert parts
        return _ast_expr_is_inert(node.left) and _ast_expr_is_inert(node.right)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_ast_expr_is_inert(elt) for elt in node.elts)
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id in _PYTHON_INERT_CTORS:
            # Path(...) / open(...) build a path or handle and run nothing; its own
            # arguments are checked here and nowhere else.
            args = [*node.args, *(kw.value for kw in node.keywords)]
            return all(
                _ast_expr_is_inert(a.value if isinstance(a, ast.Starred) else a) for a in args
            )
        # ``print(...)`` / ``<inert>.write*(...)``: _ast_call_is_inert already checked
        # every argument, so it is NOT re-walked here (that double walk is exponential
        # in nesting depth -- GPT 6.1 F3).
        return _ast_call_is_inert(node)
    return False


def _python_body_is_data(body: str) -> bool:
    """True if every statement of a Python program on stdin only stores or prints.

    Parsed with :mod:`ast`, an ALLOWLIST of provably inert statements: an import that
    rebinds no accepted name, an assignment whose value evaluates no run-time program
    and whose target is not an accepted name, and a bare ``print`` / ``open`` /
    ``Path(...).write*`` call on inert arguments. A body with any other call
    (``os.system``, ``pickle.loads``, ``getattr``, ``exec``), a name that shadows
    ``print`` / ``open`` / ``path`` (``from os import system as print`` -- GPT 6.1
    F1), a decorator, a function or class body, or a syntax error keeps the floor's
    old read. Python has no backtick of its own, but an opaque call can reach a shell
    at run time, so the name is matched identical and lower-cased (the floor
    lower-cases its input). A parse or a classification that exhausts the recursion
    limit (a deeply nested expression -- GPT 6.1 F2) is treated as not data, never as
    a crash, and the tree is capped first so the walk is bounded.
    """
    try:
        tree = ast.parse(body)
        if sum(1 for _ in ast.walk(tree)) > _PYTHON_BODY_NODE_CAP:
            return False  # too large to classify cheaply: keep the old read
        for stmt in tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                if _import_rebinds_accepted_name(stmt):
                    return False
                continue
            if isinstance(stmt, ast.Pass):
                continue
            if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                if _assign_target_rebinds(stmt):
                    return False  # a later print(...) could call the rebound target
                # An annotation is evaluated at run time (``x: os.system('…') = 1``).
                annotation = getattr(stmt, "annotation", None)
                if annotation is not None and not _ast_expr_is_inert(annotation):
                    return False
                value = stmt.value
                if value is None or _ast_expr_is_inert(value):
                    continue
                return False
            if isinstance(stmt, ast.Expr):
                node = stmt.value
                if _ast_arg_is_constant(node):  # a bare literal or docstring
                    continue
                if isinstance(node, ast.Call) and _ast_call_is_inert(node):
                    continue
                return False
            return False  # if/for/while/def/class/with/try/import-star etc.
    except (SyntaxError, ValueError, RecursionError):
        return False
    return True


#: An ``ast.walk`` node count above which a ``python -`` body is not classified but
#: kept under the old read: a deep tree is unusual for a data script and bounds the
#: recursive inert walk well under the recursion limit.
_PYTHON_BODY_NODE_CAP = 2000


#: Names that, once rebound, let a later ``print(...)`` / ``open(...)`` / ``Path(...)``
#: call reach something other than the inert builtin the allowlist assumes.
_PYTHON_ACCEPTED_NAMES = _PYTHON_INERT_CALL_NAMES | _PYTHON_INERT_CTORS


def _import_rebinds_accepted_name(stmt: "ast.AST") -> bool:
    """True if an import binds an accepted name to something other than its builtin.

    ``from os import system as print`` makes a later ``print(...)`` run ``os.system``;
    ``import os as open`` shadows ``open``. An ``as`` alias onto an accepted name is
    always a rebind. A plain import whose bound leaf is accepted (``import print``) is
    one too, with the single exception of ``from pathlib import Path`` -- the real
    inert path type the allowlist expects. Names are matched lower-cased, as the floor
    lower-cases its whole input before this runs."""
    module = getattr(stmt, "module", None)  # ImportFrom source, else None
    for alias in getattr(stmt, "names", []):
        if alias.asname and alias.asname in _PYTHON_ACCEPTED_NAMES:
            return True
        if alias.asname:
            continue  # aliased to a non-accepted name: shadows nothing here
        leaf = alias.name.split(".")[0]
        if leaf in _PYTHON_ACCEPTED_NAMES and not (module == "pathlib" and alias.name == "path"):
            return True
    return False


def _assign_target_rebinds(stmt: "ast.AST") -> bool:
    """True unless every assignment target is a bare local ``ast.Name`` that is not an
    accepted name.

    A tuple/list/starred target (``print, _ = os.system, 0``) can rebind an accepted
    name, and an attribute or subscript target (``builtins.print = os.system``,
    ``d['x'] = ...``) mutates an object the allowlist cannot track, so any target that
    is not a plain non-accepted ``Name`` keeps the body under the old read."""
    targets = getattr(stmt, "targets", None) or [getattr(stmt, "target", None)]

    def _bad(target: "ast.AST | None") -> bool:
        if isinstance(target, (ast.Tuple, ast.List)):
            return any(_bad(elt) for elt in target.elts)
        if isinstance(target, ast.Starred):
            return _bad(target.value)
        if isinstance(target, ast.Name):
            return target.id in _PYTHON_ACCEPTED_NAMES
        return True  # Attribute, Subscript, or anything unexpected: not provably safe

    return any(_bad(t) for t in targets)


def _heredoc_data_view(text_lower: str) -> str:
    """*text_lower* with each heredoc body that no shell or program runs blanked out.

    A body is data when bash expands nothing in it (a quoted tag, or no ``$``,
    backtick or backslash in it) and its command is ``cat`` / ``tee`` or a
    ``python [-]`` (options only from :data:`_PYTHON_INERT_OPTIONS`) whose every
    statement only stores or prints
    (:func:`_python_body_is_data`), spelled as a bare word and the only command in
    the text, or the one command after a plain ``cd <path> &&`` (:func:`_is_plain_cd`).
    A ``cat > F`` body that the next and last command runs as ``python F``
    (:func:`_is_stored_script`) is read as that ``python`` body, and kept when a
    ``#`` comment line holding ``coding`` is among its first two lines.
    Every other body is kept, so ``bash <<'EOF'``, ``perl <<'EOF'`` and
    ``python3 script.py <<'EOF'`` are read as before. Nothing is blanked when the
    text outside the bodies has a pipe, a group, a substitution or a lone ``&``,
    because each can carry the body to a shell (``cat <<'EOF' | sh``,
    ``bash -c "$(cat <<'EOF' ...)"``, ``cat > >(bash) <<'EOF'``, ``>&3``), nor when
    any heredoc tag carries ``$`` / quote / backslash machinery the reader and bash
    read differently (:func:`_any_decorated_heredoc_tag`).
    Read on the text as typed, before continuations are joined, as bash reads it.
    """
    if "<<" not in text_lower:
        return text_lower
    from .shell_commands import read_commands

    commands = read_commands(text_lower, heredocs=True)
    docs = sorted((doc.start, doc.end) for cmd in commands for doc in cmd.heredocs)
    if not docs:
        return text_lower
    outside, pos = [], 0
    for start, end in docs:
        outside.append(text_lower[pos:start])
        pos = max(pos, end)
    outside.append(text_lower[pos:])
    rest = "".join(outside)
    if any(ch in rest for ch in "|(){}`") or "&" in rest.replace("&&", ""):
        return text_lower
    argvs = [[word.raw for word in cmd.argv] for cmd in commands]
    live = [cmd for cmd, argv in zip(commands, argvs) if argv]
    stored = None
    if len(live) == 2 and _is_plain_cd(live[0], text_lower):
        live = live[1:]
    elif len(live) == 2 and _is_stored_script(live[0], live[1], text_lower):
        stored, live = live[0], live[:1]
    if len(live) != 1:
        return text_lower  # another command can rebind the name (alias, hash -p, PATH)
    # The reader matches a heredoc's closing tag literally, but bash decodes a tag
    # spelled with ``$'…'`` / quotes / a backslash before matching it. So such a tag
    # can close the body earlier than the reader saw, leaving a command the reader
    # folded into the body to run on its own (GPT 6.1 F1). Blank a body only when
    # every ``<<`` tag in the text is a plain word the reader and bash read alike.
    if _any_decorated_heredoc_tag(text_lower):
        return text_lower
    view = text_lower
    for cmd, argv in zip(commands, argvs):
        if not argv or cmd.separator.startswith("|"):
            continue
        # The raw word, never a normalised one: ``$cat`` or ``/tmp/x/cat`` may run a shell.
        options = argv[1:-1] if argv[-1] == "-" else argv[1:]
        python = cmd is stored or (
            _PYTHON_PROGRAM_RE.match(argv[0]) is not None
            and all(word.lower() in _PYTHON_INERT_OPTIONS for word in options)
        )
        if argv[0] not in _HEREDOC_DATA_PROGRAMS and not python:
            continue
        for doc in cmd.heredocs:
            if not doc.quoted and any(ch in doc.body for ch in "$`\\"):
                continue
            if python and not _python_body_is_data(doc.body):
                continue
            if cmd is stored and any(
                ln.lstrip(" \t\f").startswith("#") and "coding" in ln
                for ln in doc.body.split("\n")[:2]
            ):
                continue  # a stored file's comment line here may declare its encoding
            blank = "".join(ch if ch == "\n" else " " for ch in doc.body)
            view = view[: doc.start] + blank + view[doc.end :]
    return view


def _is_plain_cd(cmd: "ShellCommand", text_lower: str) -> bool:
    """True if *cmd* is ``cd <path> &&`` whose path is one plain word.

    Such a ``cd`` only moves the directory the next command runs in and rebinds no
    name, so that command is read as if it stood alone. The words are read as the
    view gets them (lowered on the self floors): the path holds only ASCII letters,
    digits and ``/ . _ -`` and does not start with ``-``; the ``cd`` has no
    redirection or heredoc of its own. No ``cd`` is read past on a text holding a
    ``\\r`` or a ``<<`` line that ends in a backslash.
    """
    argv = [word.raw for word in cmd.argv]
    return (
        len(argv) == 2
        and argv[0] == "cd"
        and _is_plain_path(argv[1])
        and cmd.separator == "&&"
        and not cmd.heredocs
        and not cmd.redirects
        and _lines_read_as_typed(text_lower)
    )


def _is_stored_script(store: "ShellCommand", run: "ShellCommand", text_lower: str) -> bool:
    """True if *store* is ``cat > F <<TAG`` and *run* is ``python F`` on the same word F.

    The body ``cat`` stores is then the program ``python`` runs, so the view reads it
    as a ``python -`` body. The words are read as the view gets them (lowered on the
    self floors). ``cat`` has no other word, one heredoc and one other redirection,
    ``>`` to F, and ends at a newline or ``&&``; F is a plain path (as for
    :func:`_is_plain_cd`); ``python`` takes only :data:`_PYTHON_INERT_OPTIONS` before F,
    nothing after it, no redirection or heredoc, and ends the text or its line. Never
    on a text holding a ``\\r`` or a ``<<`` line that ends in a backslash.
    """
    out = [(op.raw, target) for op, target in store.redirects if not op.raw.startswith("<<")]
    if len(store.redirects) != 2 or len(out) != 1 or len(store.heredocs) != 1:
        return False
    op, target = out[0]
    if target is None:
        path = op[1:]  # a glued ``>F``
    else:
        path = target.raw if op == ">" else ""
    argv = [word.raw for word in run.argv]
    return (
        [word.raw for word in store.argv] == ["cat"]
        and op.startswith(">")
        and _is_plain_path(path)
        and store.separator in ("\n", "&&")
        and len(argv) >= 2
        and argv[-1] == path
        and _PYTHON_PROGRAM_RE.match(argv[0]) is not None
        and all(word.lower() in _PYTHON_INERT_OPTIONS for word in argv[1:-1])
        and not run.heredocs
        and not run.redirects
        and run.separator in ("", "\n")
        and _lines_read_as_typed(text_lower)
    )


def _is_plain_path(word: str) -> bool:
    """True if *word* is ASCII letters, digits and ``/ . _ -`` and does not start with ``-``."""
    return (
        bool(word)
        and not word.startswith("-")
        and all((c.isascii() and c.isalnum()) or c in "/._-" for c in word)
    )


def _lines_read_as_typed(text_lower: str) -> bool:
    """True if *text_lower* holds no ``\\r`` and no ``<<`` line that ends in a backslash."""
    return "\r" not in text_lower and not any(
        "<<" in ln and ln.endswith("\\") for ln in text_lower.split("\n")
    )


#: A ``<<`` / ``<<-`` opener and the tag word after it, with optional blanks.
_HEREDOC_OPENER_RE = re.compile(r"<<-?[ \t]*(\S+)")


def _any_decorated_heredoc_tag(text_lower: str) -> bool:
    """True if any ``<<`` heredoc tag carries quote or ``$`` / backslash machinery.

    bash resolves such a tag (``<<$'E\\x4fF'``, ``<<"E"OF``, ``<<E\\OF``) before it
    matches the closing line, while the command reader matches the tag literally, so
    the two can disagree on where a body ends. When they might, the data view is not
    taken at all. A plain ``<<EOF`` or a single-/double-quoted ``<<'EOF'`` with no
    ``$`` or backslash in the quotes reads the same both ways and is allowed.
    """
    for match in _HEREDOC_OPENER_RE.finditer(text_lower):
        tag = match.group(1)
        if "$" in tag or "\\" in tag:
            return True
        unquoted = tag.replace("'", "").replace('"', "")
        if ("'" in tag or '"' in tag) and (unquoted != tag.strip("'\"") or not unquoted):
            return True
    return False


def _self_subcommand_frames(text_lower: str) -> "list[list[str]]":
    """The argvs a self subcommand floor reads: the here-document data view, folded and not.

    The blunt continuation fold keeps the self views fail-closed, but it strips the last
    ``\\`` before a newline even in an even run, so a proved message value such as
    ``"\\\\<newline>`kirocrew restart`"`` loses its LIVE backtick to a ``\\```. The
    quote/escape walk in ``_substitution_bodies`` reads that backtick as the substitution
    bash runs, so the un-folded frames are enumerated as well; more frames only add denials.
    """
    unfolded = _heredoc_data_view(text_lower)
    view = _shell_join_continuations(unfolded)
    frames = _self_token_frames(view)
    if unfolded != view:
        seen = {tuple(tokens) for tokens in frames}
        frames = frames + [t for t in _self_token_frames(unfolded) if tuple(t) not in seen]
    return frames


def _matches_self_subcommand(text_lower: str, spec: "tuple[object, ...]") -> bool:
    """True if the product CLI is invoked with leading operand words *spec*.

    Covers the direct form (``kirocrew`` as the argv program) and the module form
    (``python -m kiro_crew``), collecting operands after the CLI/module so the same
    shell de-escaping the regex tier cannot see is caught for both -- e.g.
    ``python -m kiro_crew -\\v restart``, which the interpreter-position regex misses.
    """
    if not _self_floor_can_fire(text_lower):
        return False
    for tokens in _self_subcommand_frames(text_lower):
        programs = _argv_programs(tokens)
        # Once per FRAME, not once per token, to keep the floor linear in token count.
        scan = _self_mod._self_module_flag_scan(tokens)
        # Same reason, for the command-level half of ``_data_consumer_exempt``: see
        # ``_is_credential_mint``.
        disqualified: "bool | None" = None
        for i in range(len(tokens)):
            prog_idx = _self_mod._self_program_index(tokens, i, scan)
            if prog_idx is None:
                continue
            # ``echo kirocrew restart`` / ``echo python -m kiro_crew restart`` print words.
            if disqualified is None:
                disqualified = _shell_normalizer._data_consumer_command_disqualified(tokens)
            if _data_consumer_exempt(
                prog_idx,
                tokens[prog_idx],
                programs,
                tokens,
                command_disqualified=disqualified,
            ):
                continue
            if any(
                _operands_lead_with(
                    _self_mod._self_cli_operands(tokens, prog_idx, glued_words=g), spec
                )
                for g in (False, True)
            ):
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


_DEV_MODE_CONFIRM_FLAG = "--confirm-out-of-install-root"


def _is_dev_mode_out_of_root_confirm(text_lower: str) -> bool:
    """True if the operator's out-of-install confirm flag materializes after de-escaping.

    The regex tier matches the flag in RAW text, so quote-splitting inside the
    token (``--confirm-out-of-install-'root'``) reaches argparse as the accepted
    flag while the raw command never contains the literal.  This floor closes
    that class two ways: the whole string with quote/backslash glue removed
    (covers every quoting spelling in one O(n) pass), and every tokenized argv
    frame — the same descent the other floors use — whose payload walk also
    decodes printf/``$'…'`` escapes the glue-strip cannot see.

    Unlike the subcommand floors this predicate keys on the FLAG token, not on
    the product CLI being the argv program: the rule is deliberately broad (see
    its catalog comment), so a mention inside any command is a deny.  It matches
    the flag only as a token PREFIX boundary — ``--confirm-out-of-install-root``
    itself or with an attached ``=…``/wrapper — never as a substring of prose,
    because the leading ``--`` and full spelling make accidental prose hits
    implausible and the regex tier already denies them anyway.
    """
    # Cheap necessary condition: the flag cannot materialize from text that,
    # after glue removal, carries neither of its distinctive words unless an
    # escape encoding (backslash / ANSI-C quoting) could synthesize them.
    stripped = _SELF_FLOOR_QUOTE_JUNK_RE.sub("", text_lower)
    if _DEV_MODE_CONFIRM_FLAG in stripped:
        return True
    if "confirm" not in stripped and "install" not in stripped and "\\" not in text_lower:
        return False
    for tokens in _self_token_frames(text_lower):
        for token in tokens:
            if _DEV_MODE_CONFIRM_FLAG in _SELF_FLOOR_QUOTE_JUNK_RE.sub(
                "", _self_mod._normalize_operand(token)
            ):
                return True
    return False
