"""Shell text reader: argv attribution, the payload walk and the normalized token view.

Every tier that judges a command line reads it through this module. Nothing here
decides anything: it reconstructs what a shell would see -- splitting a line into
statements and words, tracking quote and escape state, peeling redirections and
substitutions off a word, attributing a token to the program that receives it,
decoding the escape forms a printer would emit, and reading the expansion shapes
whose value is unknowable without running the line.

That division is deliberate and load-bearing. A reader that under-approximates
blinds every tier at once, and no OS sandbox sees shell text, so this layer
over-approximates on purpose and the tiers above it are where precision belongs.
Narrowing a matcher means narrowing the site that DECIDES, never this one.

The reader is seven modules below this one, and this one keeps attribution -- which
program a token reaches, nested shell payloads, local assignments and function
aliases, the data-consumer exemption and the normalized token view.
``shell_normalizer_walk`` reads characters, quotes, words and structure;
``shell_normalizer_redirects`` reads the carriers that bring program text outside
argv; ``shell_normalizer_escapes`` decodes escapes; ``shell_normalizer_programs``
holds the program vocabulary; ``shell_normalizer_values`` reads the computed and
transformed variable values the local-assignment resolver meets;
``shell_normalizer_globs`` reads a glob or a brace group in a program name;
``shell_normalizer_options`` reads the option run of a nested shell's argv. Every
name a caller imports from this module still resolves here, and a name a test
patches lives in the same module as every reader of it.

Imports only ``vocabulary``, the layer below, for the product's own name, and its own
seven owners, which never import it: the tiers depend on the reader, never the reverse.
"""

from __future__ import annotations

import bisect
import contextvars
import math
import os
import re
import shlex
from typing import TYPE_CHECKING

from kiro_crew.trust_patterns import ENV_ASSIGNMENT_RE

from .call_views import once_per_call, substitution_budget
from .shell_normalizer_escapes import (  # noqa: F401  (also re-exported for importers)
    _ANSI_C_QUOTE_RE,
    _decode_ansi_c_body,
    _decode_printf_escapes,
)
from .shell_normalizer_globs import (  # noqa: F401  (also re-exported for importers)
    _BRACE_GROUP_BUDGET,
    _BRACE_NESTING_CAP,
    _glob_could_expand_to,
    _glob_to_regex,
)
from .shell_normalizer_options import _shell_option_run
from .shell_normalizer_programs import (  # noqa: F401  (also re-exported for importers)
    _DATA_CONSUMER_PROGRAMS,
    _ENV_SPLIT_PROGRAMS,
    _NESTED_SHELL_PROGRAMS,
    _NESTED_SHELL_VERBS,
    _PYTHON_INLINE_PROGRAM_FLAGS,
    _PYTHON_OPERAND_FLAGS,
    _PYTHON_PROGRAM_RE,
)
from .shell_normalizer_redirects import (  # noqa: F401  (also re-exported for importers)
    _ARRAY_EXPAND_RE,
    _OUTPUT_REDIRECT_RE,
    _REDIRECT_START_RE,
    _SHELL_COMMAND_FLAG_RE,
    _array_assignments,
    _glued_shell_command_payload,
    _here_string_payload,
    _heredoc_marker,
    _is_env_split_flag,
    _operand_span_end,
    _redirect_glue_point,
    _sed_exec_replacement,
    _shell_c_carrier_glued,
    _shell_c_carrier_payloads,
    _stdin_program_text,
    _xargs_here_string_rebuild,
)
from .shell_normalizer_values import (  # noqa: F401  (also re-exported for importers)
    _INDIRECT_VAR_USE_RE,
    _PARAM_TRANSFORM_RE,
    _QUOTING_OFF,
    _first_opener,
    _past_its_close,
    _protected_name_in_substitution,
    _protected_name_scan,
    _reader_separated_lines,
    _value_word_end,
    _written_assignments,
)
from .shell_normalizer_walk import (  # noqa: F401  (also re-exported for importers)
    _AMBIGUOUS_EXPANSION_RE,
    _CMD_SPLIT_RE,
    _CONTROL_OPERATOR_RE,
    _EMPTY_QUOTE_RE,
    _EMPTY_SUBST_RE,
    _HOME_VAR_RE,
    _KEEPS_COMMAND_POSITION,
    _LEADING_SUBSTITUTION_RE,
    _LOCAL_ASSIGN_RE,
    _PROCESS_SUBSTITUTION_OPENERS,
    _SHELL_ACTIVE_CHARS,
    _SHELL_ASSIGN_RE,
    _SHELL_WORD_BREAK,
    _SHELL_WRAPPER_CHARS,
    _VAR_USE_RE,
    _arms_case_context,
    _backtick_closer,
    _cut_at_operator,
    _debracket,
    _dequote_token,
    _ends_argv,
    _fold_line_continuations,
    _is_computed_value,
    _is_shell_variable_reference,
    _iter_shell_chars,
    _matching_close_backtick,
    _matching_close_paren,
    _only_single_quoted_openers,
    _opens_comment,
    _prev_word,
    _push_option_matches,
    _push_token_redirection,
    _push_token_shell_read,
    _redirect_consumes_next,
    _resolve_param_defaults,
    _resolved_word_view,
    _shell_join_continuations,
    _shell_quote_walk,
    _split_brace_alternatives,
    _split_glued_operators,
    _split_push_command_segments,
    _split_shell_words,
    _strip_redirect,
    _substitution_bodies,
    _substitution_depth_delta,
    _substitution_program,
)
from .vocabulary import (
    _KILL_BY_NAME_PROGRAMS,
    _SELF_PROGRAM_RE,
    _SELF_PROGRAM_SPELLINGS,
)

if TYPE_CHECKING:
    from collections.abc import Callable


@once_per_call()
def _program_basename(token: str) -> str:
    """The program name a token invokes, with shell wrappers stripped.

    Strips quoting, command-substitution wrappers and any attached redirection
    before taking the basename, so an expansion-produced program name
    (``$(which pkill)``, ``"$(command -v bash)"``) or a redirect-glued one
    (``kirocrew>/tmp/out``) is compared as the program it resolves to rather than as
    literal punctuation.  Every program check goes through this -- comparing a raw
    ``os.path.basename`` lets ``$(which pkill) -f <name>`` past the kill rule.

    The layers are peeled to a FIXED POINT rather than once in a fixed order.
    A wrapper and a redirect interleave freely, and any single ordering leaves a
    hole for the interleavings it does not match: ``$(which kirocrew)>/tmp/out`` needs
    the redirect gone before its closing paren reaches the end of the word, while
    ``kirocrew)`` needs the paren gone with no redirect in play at all.  Looping until
    nothing changes makes the peel order-independent, which closes the class
    instead of whichever spelling a fixed order happened to cover.
    """
    if not token:
        return ""
    previous = ""
    substituted = False
    while token != previous:
        previous = token
        token = _strip_redirect(token)
        token = _resolve_param_defaults(token)
        token = _EMPTY_SUBST_RE.sub("", token)
        if token.startswith("$(") or token.startswith("`"):
            substituted = True
        token = token.removeprefix("$(").strip(_SHELL_WRAPPER_CHARS)
        # ANSI-C / locale quoting: ``$'name'`` and ``$"name"`` are just quoting
        # forms, so the ``$`` left behind after the quotes come off is not part of
        # the program name.  ``$(`` and ``${`` are handled above and below.
        if token.startswith("$") and not token.startswith(("$(", "${")):
            token = token[1:]
    if substituted:
        token = _substitution_program(token)
    # A control operator GLUED to the name (``true;kirocrew``, ``x&&kirocrew``)
    # means the program that actually runs is what follows the LAST operator --
    # ``shlex`` splits on whitespace only, so it hands the whole run over as one
    # word and a comparison against it matches nothing.  Taking the trailing
    # segment is what bash does; a trailing operator leaves an empty tail, so the
    # last NON-EMPTY segment is the one that names a program.
    segments = [s for s in _CONTROL_OPERATOR_RE.split(token) if s]
    if segments:
        token = segments[-1]
    return os.path.basename(token.rstrip("/"))


#: Each is four characters long: ``_strip_win_program_suffix`` cuts ``word[:-4]``.
_WIN_PROGRAM_SUFFIXES = (".exe", ".cmd", ".bat")


def _strip_win_program_suffix(word: str) -> str:
    """*word* without a Windows ``.exe`` / ``.cmd`` / ``.bat`` suffix (``bash.exe`` is ``bash``)."""
    return next((word[:-4] for s in _WIN_PROGRAM_SUFFIXES if word.endswith(s)), word)


def _pipes_into_evaluator(tokens: "list[str]") -> bool:
    """True if this command pipes into a shell or evaluator.

    ``echo <name> <verb> | sh`` produces the dangerous command as TEXT and then
    hands it to something that runs it, so the "arguments are just data" reasoning
    does not hold: the data IS the command.
    """
    seen_pipe = False
    for token in tokens:
        if "|" in token:
            seen_pipe = True
        if not seen_pipe:
            continue
        base = _strip_win_program_suffix(_program_basename(token))
        if (
            base in _NESTED_SHELL_PROGRAMS
            or base in _NESTED_SHELL_VERBS
            or base == "xargs"
            or _is_shell_variable_reference(token)
        ):
            return True
    return False


# Constructs by which a text-processing tool RUNS a command rather than printing it:
# ``awk``'s ``system()`` and pipe-to-command, and GNU ``sed``'s ``e`` command.  The
# terminal ``e`` is a word of the script wherever a boundary precedes it (``e``, ``p;e``,
# ``--expression=e``, and a custom-delimiter address such as ``\-.-e`` or ``\- -e`` whose
# closing delimiter is ``-``).  The ``(?<!^-)`` guard excludes only the bare two-character
# option token ``-e``/``-E``, whose ``-`` is the token's first character: no consumer runs
# that option.
_SCRIPT_EXECUTES_RE = re.compile(
    r"system\s*\(|\|\s*[\"']|\|&|print\s*\||\bclose\s*\(|/e\b|(?<!^-)\be\s*$"
)


def _python_reads_stdin(later_tokens: list[str]) -> bool:
    """True if this ``python`` invocation runs its PROGRAM from stdin (a script/module does not).

    CPython reads its program from stdin for a bare interpreter (no positional) or an explicit
    ``-`` argument; ``-c CODE``, ``-m MOD``, and ``FILE`` all supply the program elsewhere.
    Walks the argument stream the way ``_is_self_module_invocation`` does so the corner cases
    line up: an operand-taking flag consumes its value (``-X dev`` — ``dev`` is not a script),
    a heredoc (the ``<<TAG`` marker, its BODY and the closing tag) is not an argument, and a
    pipe/redirect token ends this command's own arguments.

    The heredoc structure is read off the RAW token via :func:`_heredoc_marker`, because
    ``_normalize_operand`` strips a redirection to the empty string — which would leave the
    heredoc branch here unreachable and have ``python << 'PY' … PY`` (no ``-``) report FALSE,
    reading the first word of the BODY as a script path.  A redirect OPERAND is consumed
    through :func:`_operand_span_end` for the same reason the carrier scan uses it: a
    substitution operand is one shell WORD over several tokens, and skipping only the first
    leaves ``python <<< $(printf …)`` reading ``%s`` as a script path.  The two
    functions share that helper so the detector and the carrier scope agree on where
    an operand ends.
    """
    skip_next = False
    heredoc_tag: str | None = None
    expect_tag = False
    idx = 0
    while idx < len(later_tokens):
        tok = later_tokens[idx]
        idx += 1
        raw = tok.strip(_SHELL_WRAPPER_CHARS)
        if heredoc_tag is not None:
            # The body is program text on stdin, not an argument, and its CLOSING TAG
            # ends this command: the tokenizer drops the newline that follows, so
            # whatever comes after the tag belongs to the NEXT command. Reading it as
            # this interpreter's positional made `python <<PY … PY; echo ok` report
            # "runs a script named echo" and skipped the whole branch, so the heredoc's
            # payload went unscanned. The heredoc has
            # already supplied the program, so the answer here is simply True.
            if raw == heredoc_tag:
                return True
            continue
        if expect_tag:
            expect_tag = False
            heredoc_tag = raw
            continue
        here = _here_string_payload(raw)
        if here is not None:
            # A here-string supplies the program on stdin exactly as a heredoc does; its
            # operand is a redirect word, never this interpreter's positional -- and the
            # WHOLE operand, which a substitution spreads over several tokens.
            if not here:  # a bare `<<<` puts its word in the next token
                if idx >= len(later_tokens):
                    break
                here = later_tokens[idx].strip(_SHELL_WRAPPER_CHARS)
                idx += 1
            idx = _operand_span_end(later_tokens, idx, here)
            continue
        marker = _heredoc_marker(raw)
        if marker is not None:
            if marker:
                heredoc_tag = marker
            else:
                expect_tag = True  # a bare `<<` splits its tag into the next token
            continue
        # Scanned on a form that keeps the SUBSTITUTION delimiters. `raw` has had
        # `_SHELL_WRAPPER_CHARS` stripped, and those include `(` and `)` -- so the word
        # `2>$(` (the tokenizer splits on the space inside `$( (true); printf x)`) arrived
        # here as `2>$`, with the opener gone. The scan then saw an ordinary one-character
        # target, never entered a substitution, and the tail of the substitution was read
        # as a script path, putting the stdin program back out of view. Quotes still come
        # off, since a quoted redirect is still a redirect.
        redirect_word = tok.strip("\"'")
        glue = _redirect_glue_point(redirect_word)
        if glue is not None:
            # The redirect rides on the back of another word (`-u>`). Split it and let the
            # loop read both halves, so the part BEFORE the redirect is classified by the
            # same flag/positional branches as any other word -- `-u` continues the scan,
            # `script.py` ends it. Once per word, since neither half can split again.
            later_tokens = [
                *later_tokens[:idx],
                redirect_word[:glue],
                redirect_word[glue:],
                *later_tokens[idx:],
            ]
            continue
        redirect = _output_redirect_scan(redirect_word)
        if redirect is not None:
            # An OUTPUT redirect and its target are not this command's arguments and say
            # nothing about where the program comes from, so the walk steps over both and
            # keeps looking, as for a stdin redirect. Falling through read the leftover
            # digits of `2>&1` as a script path, so `python 2>&1 <<< '<program>'` went unscanned.
            redirect_target, position = redirect
            # A chain of output redirects glued into ONE word (`>a>a>a...`) is walked
            # here, in place, to stay linear in the word length on a floor that runs
            # for every command.
            while position < len(redirect_word):
                further = _output_redirect_scan(redirect_word, position)
                if further is None:
                    break
                redirect_target, position = further
            remainder = redirect_word[position:]
            if remainder:
                # What is left starts with a STDIN operator (`2>/dev/null<<EOF`), which
                # the branches above know how to read. Hand it back as its own token --
                # once per word, not once per operator -- because swallowing it loses the
                # heredoc and with it the program on stdin.
                later_tokens = [*later_tokens[:idx], remainder, *later_tokens[idx:]]
            elif not redirect_target:
                if idx >= len(later_tokens):
                    break
                redirect_target = later_tokens[idx].strip(_SHELL_WRAPPER_CHARS)
                idx += 1
            if redirect_target:
                idx = _operand_span_end(later_tokens, idx, redirect_target)
            continue
        if "<" in raw:
            # A stdin REDIRECT and its operand are not this command's arguments either,
            # and the redirect is what supplies the program: `python < prog.py` reads its
            # program from that file. The earlier walk stopped at the redirect and then
            # read the operand as a script path, so `python3 < $(printf …)` answered False.
            target = raw[raw.index("<") :].rsplit("<", 1)[1]
            if not target:
                if idx >= len(later_tokens):
                    break
                target = later_tokens[idx].strip(_SHELL_WRAPPER_CHARS)
                idx += 1
            idx = _operand_span_end(later_tokens, idx, target)
            continue
        norm = _normalize_operand(tok).strip("\"'")
        if skip_next:
            skip_next = False
            continue  # value consumed by an operand-taking flag (`-X dev`)
        if not norm:
            continue
        if norm.startswith("<") or norm.startswith("|"):
            break  # a redirect/pipe boundary ends this command's argument list
        if norm == "-":
            return True
        if norm in _PYTHON_INLINE_PROGRAM_FLAGS or norm.startswith("-m") or norm.startswith("-c"):
            return False  # `-c`/`-m` supply the program, not stdin
        if norm in _PYTHON_OPERAND_FLAGS:
            skip_next = True
            continue
        if len(norm) > 2 and norm[:2] in _PYTHON_OPERAND_FLAGS:
            continue  # attached operand, e.g. `-Xdev`
        if norm.startswith("-"):
            continue  # an ordinary interpreter flag
        return False  # a positional that is not `-` is a script path
    return True  # nothing but flags → bare interpreter reads stdin


def _data_consumer_command_disqualified(tokens: "list[str]") -> bool:
    """True where NO token in *tokens* can claim the data-consumer exemption.

    The three guards collected here read ONLY *tokens*, so their answer is a
    property of the whole command and is the same for every token in it.  They
    live in one function so a caller holding a fixed argv can charge them ONCE
    instead of once per candidate token: :func:`_data_consumer_exempt` is called
    per payload inside a loop over a fixed argv, and the ``_SCRIPT_EXECUTES_RE``
    sweep below is itself O(len(tokens)), so re-asking makes the enclosing walk
    quadratic in payload count (18k payloads, ~293s).

    Splitting them out cannot change any verdict: each is a pure function of
    *tokens* and each REFUSES the exemption, so hoisting alters only how often
    the same answer is computed, never what it is.

    The answer is also memoized for the length of ONE gate call, keyed by the exact
    argv, so the several self-protection predicates that each ask it about the same
    frame pay the ``_SCRIPT_EXECUTES_RE`` sweep once between them, not once each. The
    memo lives only inside ``sharing_views`` (the ``is_denied`` call) and keys on the
    whole token tuple, so two different argv -- two frames -- never share a result,
    and outside a call it computes afresh.
    """
    from .shell_commands import _CALL_VIEWS  # circular import: the reader imports this module

    memo = _CALL_VIEWS.get()
    if memo is None:
        return _data_consumer_command_disqualified_uncached(tokens)
    key = ("dc_disqualified", tuple(tokens))
    answer = memo.get(key)
    if answer is None:
        answer = memo[key] = _data_consumer_command_disqualified_uncached(tokens)
    return answer


def _data_consumer_command_disqualified_uncached(tokens: "list[str]") -> bool:
    """:func:`_data_consumer_command_disqualified` without the per-call memo."""
    if _pipes_into_evaluator(tokens):
        return True
    # ``$(printf <name>) <verb>`` puts the consumer INSIDE a substitution that occupies
    # program position, so its OUTPUT is what runs -- the words are not inert data.
    if (
        tokens
        and tokens[0].lstrip("\"'").startswith("$(")
        or (tokens and tokens[0].lstrip("\"'").startswith("`"))
    ):
        return True
    # A "data consumer" that can EXECUTE is not one for this command.  ``awk`` has
    # ``system()`` and pipe-to-command; GNU ``sed`` has the ``e`` flag.  The exemption is
    # withdrawn per-command when the script text carries such a construct, rather than
    # dropping ``awk`` from the list entirely -- that would also refuse ordinary
    # ``awk '{print $1}' <file>``, and the list is deliberately a denylist of consumers so
    # that a mistake here costs a false positive, never a bypass.
    if any(_SCRIPT_EXECUTES_RE.search(tok) for tok in tokens):
        return True
    return False


def _data_consumer_exempt(
    index: int,
    token: str,
    programs: "list[str]",
    tokens: "list[str]",
    *,
    command_disqualified: bool,
) -> bool:
    """True if *token* is an ARGUMENT of a command that treats arguments as data.

    ``echo <name> <verb>`` prints two words -- a mention, not an invocation.

    The exemption is refused in two cases:

    * the token carries a control operator with a NEW PROGRAM after it
      (``echo foo;kirocrew>/tmp/x``).  ``shlex`` splits on whitespace only, so such
      a token is attributed to the PRECEDING command while the part after the
      operator is a new command that really runs.  An operator at the very END of
      the token (``cp $dir/*;``) starts no program inside the token: the word before
      it is still this data consumer's argument, and the next command's words are
      the next command's -- so that token IS exempt.  (This is the one place a
      trailing operator may excuse a token: gated on the program being a data
      consumer, a quoted ``'pkill;'`` or ``'kirocrew;'`` at PROGRAM position -- a
      symlink literally named with the operator -- never reaches it.)
    * the command pipes into a shell or evaluator (``echo … | sh``), where the
      printed text is executed rather than displayed.
    * the token OPENS with a command substitution (``ls $(kirocrew update)``,
      ``cat `kirocrew token```, quotes before it notwithstanding): the token's own
      basename reading IS the body's program, so excusing the token as data would
      excuse the program that runs.  A substitution LATER in the word
      (``cp report_$(hostname)_*.log <dir>``) or inside a BRACE GROUP
      (``mv {$(date +%F),current}.log <dir>``) is a filename around a body: the
      body is judged on its own by the payload walk, which descends into every
      substitution wherever it sits, and the word itself is a filename bash never
      runs.  Refusing those made two ops routines -- archiving host-stamped or
      date-stamped logs into a product-named scratch directory -- read as a
      self-kill (each confirmed newly-refused by the scope review).

    Inheriting the exemption in any of these cases would turn a precision fix into a
    bypass.
    """
    if index <= 0:
        return False
    if any(segment for segment in _CONTROL_OPERATOR_RE.split(token)[1:]):
        return False
    if _LEADING_SUBSTITUTION_RE.match(token):
        return False
    # The command-level guards live in ``_data_consumer_command_disqualified`` and
    # their verdict arrives here already computed. Every caller iterates one fixed
    # argv, so every caller can charge them once per argv rather than once per
    # token, and the parameter is REQUIRED so that a caller cannot fall back to
    # computing them per token -- the whole-argv sweep inside them is what makes
    # that shape quadratic in the token count.
    if command_disqualified:
        return False
    return programs[index] in _DATA_CONSUMER_PROGRAMS


def _argv_programs(tokens: "list[str]") -> "list[str]":
    """For each token, the program name of the command that token belongs to.

    Walks the argv tracking command boundaries (``_ends_argv``) and skipping
    leading ``VAR=value`` assignments, which precede the program rather than being
    it.  Asks "what command is this name an argument OF?" -- the difference
    between ``echo <name> <verb>`` (data) and ``ssh host <name> <verb>`` (executed).
    """
    programs: list[str] = []
    current = ""
    expect_program = True
    for token in tokens:
        if expect_program and token and not ENV_ASSIGNMENT_RE.match(token):
            current = _program_basename(token)
            expect_program = False
        programs.append(current)
        if _ends_argv(token):
            current = ""
            expect_program = True
    return programs


def _is_shell_command_flag(token: str) -> bool:
    """True if *token* is the shell flag whose next argument is a script."""
    return token == "--command" or bool(_SHELL_COMMAND_FLAG_RE.match(token))


def _is_not_double_dash(token: str) -> bool:
    """True where the ``--`` skip in :func:`_nested_shell_payloads` stops.

    Named for the same reason the other two stop conditions are: the precomputed
    index and the token the caller then reads must not drift apart.
    """
    return token != "--"


def _next_stop_indexes(tokens: "list[str]", is_stop: "Callable[[str], bool]") -> "list[int]":
    """For each index, the first index at or after it where *is_stop* holds.

    One backward pass, so a forward scan per program token becomes a lookup and the
    caller stays linear in token count.  Position ``len(tokens)`` means "no such
    token", which reads the same as the original loops running off the end.
    """
    limit = len(tokens)
    table = [limit] * (limit + 1)
    for index in range(limit - 1, -1, -1):
        table[index] = index if is_stop(tokens[index]) else table[index + 1]
    return table


def _xargs_reconstructed_command(tokens: "list[str]") -> str:
    """The command ``xargs`` will run, rebuilt from its argv plus the piped words.

    ``xargs`` appends the words it reads on stdin to the command given as its own
    arguments, so ``echo <verb> | xargs <name>`` executes ``<name> <verb>``.  Neither
    side contains a space, so the whole-token payload scan cannot see it; rebuilding the
    effective command line makes it visible to the ordinary argv checks.
    """
    pipe = next((i for i, tk in enumerate(tokens) if "|" in tk), -1)
    if pipe <= 0:
        return ""
    xargs_at = next(
        (i for i in range(pipe + 1, len(tokens)) if _program_basename(tokens[i]) == "xargs"),
        -1,
    )
    if xargs_at == -1:
        return ""
    # Skip xargs' own options; everything after them is the command it runs.
    command = [tk for tk in tokens[xargs_at + 1 :] if not tk.startswith("-")]
    # The producer's literal words (its program name is not piped through).
    piped = [tk for tk in tokens[1:pipe] if not tk.startswith("-")]
    if not command:
        return ""
    return " ".join(command + piped)


def _output_redirect_scan(raw: str, start: int = 0) -> "tuple[str, int] | None":
    """``(target, end)`` for the OUTPUT redirect at *start* in *raw*, or None.

    ``python 2>&1 <<< '<program>'`` runs the here-string, but the detector had no branch
    for the ``>`` family at all: it handles ``<`` and heredocs off the raw token and let
    everything else fall through to "this is a script path". The unnumbered glued form
    only survived by accident, because ``_normalize_operand`` reduces ``>out.txt`` to the
    empty string and the loop skips empties -- while ``2>&1`` reduces to ``2``, a
    perfectly good file name, so the interpreter looked like it was running a script
    called ``2`` and the program on its stdin went unscanned.

    Every spelling is a redirect and none is ever a positional: an optional leading file
    DESCRIPTOR -- a number, ``&`` for both streams, or a ``{name}`` automatic descriptor
    -- then ``>`` or ``>>``, then an optional ``&`` for the duplicating form or ``|`` for
    the noclobber override.

    The target STOPS at the next redirect operator, and *end* is that position, because
    the shell starts a new redirect there: in ``python 2>/dev/null<<EOF`` the word is one
    token, and taking all of ``/dev/null<<EOF`` as the target swallows the heredoc marker
    and loses the program that arrives on stdin.

    Only at substitution depth ZERO, though. A redirect inside ``$(...)``, ``${...}`` or
    backticks belongs to that inner command and is not a boundary of this word:
    ``python 2>$(echo>/dev/null;printf /dev/null) <<< '<program>'`` really is
    ``python 2>/dev/null`` once the shell has run the substitution, and cutting the target
    at the inner ``>`` left the tail of the substitution to be read as a script path,
    which put the stdin program back out of view. The whole substitution is one shell
    WORD, and :func:`_operand_span_end` is what carries it across the tokens it spans.

    Depth counts every ``(`` and ``{`` INSIDE a substitution, but at depth zero only a
    ``$``-prefixed opener starts one. A subshell nested inside a substitution
    (``$( (true); printf /dev/null)``) closes with its own ``)`` -- counting the opener
    but not that one would drop the depth to zero early and reopen exactly the hole
    this closes. A BARE opener at depth zero is different: the tokenizer that feeds
    this scan strips quotes (``_self_token_frames`` shlex-splits, and the caller also
    edge-strips), so a quoted ``(`` -- one filename character to bash -- arrived here
    bare, opened a span that never closed, and the target ran past the ``<<<`` that
    should have ended it. The here-string was absorbed into the target and the program
    arriving on stdin went unscanned: measured in bash, ``python 2>'a)(b'<<<'<program>'``
    runs the program, and so does the unquoted-brace spelling ``python 2>a{b<<<'<program>'``
    (a bare ``{`` is an ordinary filename character). An UNQUOTED bare ``(`` cannot
    reach execution at all -- bash rejects ``2>a(b`` as a syntax error -- so at depth
    zero the only executable meaning of a bare opener is a filename character, and the
    walk now reads it as one. *raw* must reach here with its substitution delimiters
    intact; see the caller.

    Quote CHARACTERS in *raw* are data, never grammar. The tokenizer resolved quoting
    before this scan runs, so a quote character that survives is literal text from a
    spelling like ``2>"a'b"`` -- and reading it as grammar is the same defect in the
    opposite direction: a single-quote state opened on that data quote consumed the
    ``<<<`` to the end of the text and hid the operator (found in review, First
    Principles lane). The walk therefore steps over quote characters like any other
    filename character. Residuals, tracked rather than chased: a quoted ``'$('`` or
    a quoted backtick in a filename de-quotes to the same characters as real grammar
    and still holds or toggles a span -- indistinguishable without the quoting the
    tokenizer already destroyed, and closing that class needs quote-preserving
    tokenization at the frame level, not another rule here.

    An INDEX is returned rather than the remaining text so a word holding a chain of
    them (``>a>a>a...``) can be walked once. Re-slicing the word per operator was
    quadratic in its length, on a floor that runs for every command -- the same defect
    class this module pins against elsewhere, so it is not reintroduced here.
    """
    match = _OUTPUT_REDIRECT_RE.match(raw, start)
    if match is None:
        return None
    cut = match.end()
    depth = 0
    in_backtick = False
    while cut < len(raw):
        char = raw[cut]
        if char == "`":
            in_backtick = not in_backtick
        elif char in "({":
            # At depth ZERO an opener counts only when `$` precedes it: `$(`, `${` and
            # `$((` start substitutions, while a BARE `(` mid-word is never grammar in
            # a command that runs -- unquoted it is a bash syntax error, so the only
            # spelling that reaches execution is a quoted one, and the tokenizer that
            # feeds this scan strips quotes (see above). A bare `{` is an ordinary
            # filename character (measured: `python 2>a{b<<<'<program>'` runs the
            # program and writes the file `a{b`). INSIDE a substitution every opener
            # still counts, because a nested subshell closes with its own `)`.
            if depth or (cut > match.end() and raw[cut - 1] == "$"):
                depth += 1
        elif char in ")}" and depth:
            depth -= 1
        elif char in "<>" and not depth and not in_backtick:
            break
        cut += 1
    return raw[match.end() : cut], cut


@once_per_call()
def _normalize_operand(token: str) -> str:
    """A token reduced to the text the shell will actually pass along.

    Removes quoting, an attached redirection and empty substitutions, and truncates at
    the first control operator -- every wrapper that can sit on an operand without
    changing what the shell hands to the program.  Used for both the credential verb and
    the kill target, so a wrapper closed in one place cannot reopen in the other.

    The operator is a boundary, not a trailing nuisance: in ``<verb>;echo ok`` the shell
    passes ``<verb>`` and starts a new command, so stripping only from the END leaves the
    operand unrecognisable while the shell still runs it.
    """
    token = _resolve_param_defaults(token.strip(_SHELL_WRAPPER_CHARS))
    token = _EMPTY_SUBST_RE.sub("", token)
    token = _debracket(_strip_redirect(token).strip(_SHELL_WRAPPER_CHARS))
    return _CONTROL_OPERATOR_RE.split(token, 1)[0].strip(_SHELL_WRAPPER_CHARS)


# The product name as a WHOLE program name (bare or the tail of a path), which is
# what distinguishes ``bin/kirocrew token`` from ``cd kirocrew-wt-x``.


@once_per_call()
def _is_self_program(token: str) -> bool:
    """True if *token* names the Kiro Crew CLI itself, bare or via a path.

    Also true when the name carries a shell GLOB the shell would expand to the
    executable -- ``./bin/kiro[c]rew``, ``kiro?rew``, ``kiro*rew``.
    """
    base = _program_basename(token)
    if _SELF_PROGRAM_RE.match(base):
        return True
    return _glob_could_expand_to(base, _SELF_PROGRAM_SPELLINGS)


def _is_quoted_self_program(token: str) -> bool:
    """True if *token* holds quoting and names the CLI with that quoting off, as bash
    runs it: a lone quote can leave a word's quoting on (``kiro\\crew``, ``"kiro"crew``).
    A word that ends in a quote, once its operators are off, is a value's close."""
    word = token.rstrip(";&|")
    bare = word.translate(_QUOTING_OFF)
    return bare != word and word[-1:] not in "\"'" and _is_self_program(bare)


# Set for the self floor's EXTRA, additive here-document pass only (see
# :func:`_shell_payload_walk_uncached`): :func:`_self_tokens` then reads the command
# with the quote an own-line body leaves open escaped, so the text after the closing
# line reads unquoted. Off by default, so the ordinary pass reads a body's quotes
# exactly as origin/main does and this pass can only ADD a denial, never remove one.
# The ssh floor drives the same reset through its OWN flag (argv_floor_ssh).
_HEREDOC_RESET = contextvars.ContextVar("self_floor_heredoc_reset", default=False)

# Set only while ``argv_floor_self.reads_quoted_separators`` judges its second reading,
# whose text ``argv_floor_ssh._mask_quoted_separators`` masked once as a whole:
# :func:`_self_tokens` then restores each quoted separator inside its word, after the
# glued-operator split, and the payload walk masks each shell script a word carries
# (``bash -c '<script>'``) once as a whole too. Off by default, so the first reading
# is origin/main's.
_MASK_SEPARATORS = contextvars.ContextVar("self_floor_mask_separators", default=False)


def _unmasked_tokens(tokens: "list[str]") -> "list[str]":
    """*tokens* with the masked reading's separators restored; as given outside it.

    A word made only of separators stays masked: it was quoted, so it is an argument,
    and every later check reads a bare ``;`` word as the end of a command.
    """
    if not _MASK_SEPARATORS.get():
        return tokens
    from .argv_floor_ssh_words import _unmask_separators  # it imports this module

    plain = [_unmask_separators(token) for token in tokens]
    return [p if p == t or p.strip(";&|\n") else t for p, t in zip(plain, tokens)]


def _masked_script(script: str) -> str:
    """*script* masked as a whole in the masked reading; as given outside it.

    ANSI-C quoting is resolved first, so ``$'\\x3b'`` is masked like ``';'``. Bash runs
    a ``$( )`` or backtick body inside double quotes as its own command line, so each
    such body, cut from the text before the mask, is masked as a whole on its own
    (:func:`_dq_body_spans`); so is each here-document body. Arithmetic syntax,
    unrecovered here-documents and an open quote outside those bodies keep the plain
    reading. A mask that raises also leaves *script* as given.
    """
    if not _MASK_SEPARATORS.get() or "((" in script:
        return script
    from .argv_floor_ssh import _mask_quoted_separators  # it imports this module
    from .shell_commands import _CALL_VIEWS, heredoc_text_spans  # it imports this module

    views = _CALL_VIEWS.get()
    submitted = views.get(_SUBMITTED_KEY) if views is not None else None

    def mask(text: str, *, outer: bool = False) -> str:
        # Bash reads a here-document body from a fresh quote state, so each body is
        # masked as its own script and its quotes cannot pair across its closing tag.
        # The body's last newline stays, so the closing tag keeps its own line. Bash
        # closes a body on its tag with case, so the bodies are found on the text as
        # written. Here-strings have no closing tag or body span to recover.
        lowered = text.lower()
        cased = None
        if isinstance(submitted, str) and len(lowered) == len(text):
            cased = _cased_payload(submitted, submitted.lower(), lowered)
        split = bool(re.search(r"(?<!<)<<(?!<)", text)) and "\ue002" not in text
        docs = heredoc_text_spans(cased) if cased is not None and split else []
        if outer and ("((" in text or (split and not docs)):
            raise ValueError("Shell structure unavailable")
        held: "list[str]" = []
        pieces: "list[str]" = []
        at = 0
        for start, end in docs:
            stop = end - 1 if text.endswith("\n", start, end) else end
            pieces += [text[at:start], f"\ue002{len(held)}\ue003"]
            held.append(mask(text[start:stop]))
            at = stop
        text = "".join(pieces) + text[at:]
        masked = mask_lines(text, outer=outer)
        if not held:
            return masked
        return re.sub("\ue002(\\d+)\ue003", lambda m: held[int(m.group(1))], masked)

    def mask_lines(text: str, *, outer: bool) -> str:
        # A comment's quotes open nothing. Keep its newline and offsets intact for
        # the substitution spans, and repeat this walk inside each body we cut.
        parts: "list[str]" = []
        pos = 0
        while True:
            comment = next(
                (
                    step.offset
                    for step in _iter_shell_chars(text, start=pos)
                    if step.active and step.char == "#" and _opens_comment(text, step.offset)
                ),
                -1,
            )
            if comment < 0:
                break
            newline = text.find("\n", comment)
            end = len(text) if newline < 0 else newline
            parts.extend((text[pos:comment], " " * (end - comment)))
            pos = end
        text = "".join(parts) + text[pos:]
        spans = [] if "\ue000" in text else _dq_body_spans(text)
        cut: "list[str]" = []
        bodies: "list[str]" = []
        at = 0
        for start, body, close, end in spans:
            cut += [text[at:start], f"\ue000{len(bodies)}\ue001"]
            # shortcut: a backslash-newline in a body stays masked, as in the line around
            # it, so the self floors' blunt continuation fold cannot escape the body's
            # closer; a body whose command a continuation splits is read by the plain
            # reading only. Fold it quote-aware here if such a body needs this reading.
            inner = re.sub(r"(\\\r?)\n", "\\1\x03", mask(text[body:close]))
            bodies.append(text[start:body] + inner + text[close:end])
            at = end
        outside = "".join(cut) + text[at:]
        # Recovered bodies have their own boundaries; a quote inside one does not
        # leave the surrounding command open.
        if outer and ("'" in outside or '"' in outside):
            if _shell_quote_walk(outside).end_state:
                raise ValueError("Outer shell quote is unterminated")
        masked = _mask_quoted_separators(outside)
        return re.sub("\ue000(\\d+)\ue001", lambda m: bodies[int(m.group(1))], masked)

    try:
        return mask(_decode_shell_quoted_literals(script), outer=True)
    except Exception:
        return script


def _dq_body_spans(text: str) -> "list[tuple[int, int, int, int]]":
    """``(start, body, close, end)`` of each closed ``$( )`` or backtick in double quotes.

    *body* to *close* is the substitution's command line, *start* to *end* the whole
    span. A span in heredoc text is left out; so is one that does not close.
    """
    from .shell_commands import _substitution_close, heredoc_text_spans  # it imports us

    docs = heredoc_text_spans(text) if "<<" in text else []
    spans: "list[tuple[int, int, int, int]]" = []
    i, state = 0, 0
    while i < len(text):
        dollars = 0
        for step in _iter_shell_chars(text, state, start=i):
            at = step.offset
            dollars = dollars + 1 if step.state == 2 and step.text == "$" else 0
            if step.state == 2 and step.text == "`":
                close = _backtick_closer(text, at + 1)
                span = (at, at + 1, close, close + 1) if close >= 0 else None
            elif dollars % 2 and text.startswith("(", at + 1):
                end, proven = _substitution_close(text[at + 2 :])[:2]
                span = (at, at + 2, at + 1 + end, at + 2 + end) if proven else None
            else:
                continue
            if span is None:
                return spans
            if not any(a <= at < e for a, e in docs):
                spans.append(span)
            i, state = span[3], 2
            break
        else:
            break
    return spans


def _heredoc_body_quotes_literal(command: str) -> str:
    """The command with every here-document BODY (and its closing tag line) removed,
    to be read from a FRESH quote state -- the way bash consumes each body as literal
    data and reads what surrounds it with no quote open. What is kept is everything
    AROUND the bodies: each opener line, any command written BETWEEN two closing lines,
    and the final tail. The as-written reading (byte-identical to origin/main) still
    judges the body text. So a command a body's quote could otherwise pair across its
    closing line to bury -- between two bodies, or after the last one -- is read here
    as the command bash runs.

    Removing whole bodies is what closes the two-body case: a quote left open in one
    body cannot pair with a quote in a later body, because both bodies are gone, so a
    ``kirocrew restart`` sitting between ``cat <<A`` .. ``A`` and ``cat <<B`` .. ``B``
    is exposed, not swallowed. A self-restart or an ssh line that sits WITHIN a body
    (a note written with ``cat > f <<'EOF'``, a commit message fed to
    ``git commit -F -``) is part of a removed span and stays data, never a command.

    Spans come from :func:`read_commands`, which finds a body and its delimiter line
    the way bash does. An UNCLOSED body (empty closing text) runs to end-of-text, so
    there is nothing after it; a DEGENERATE delimiter holding a
    quote/backslash/substitution character (``<<'a"'``, ``<<"'"``, ``<<$(x)``) needs
    that character verbatim to match its closing line, so it is left to the as-written
    reading. A ``<<`` the reader held inside an open ``$(( ))`` / ``(( ))`` is a left
    SHIFT, not a here-document (``hd.arith_held``): its "body" is a fiction bash never
    reads, so it opens no text to expose and is skipped.

    Each comment of the kept text (a ``#`` at a word start outside any quote) is
    removed too, so a quote or a self command in it reads as nothing, as in bash. *command* is the text AS WRITTEN
    (case and continuations intact): bash matches a closing tag case-sensitively, so
    an ``eof`` line in an ``EOF`` body is body text, not its end.
    """
    from .shell_commands import read_commands  # the reader imports this module

    spans: "list[tuple[int, int]]" = []
    for cmd in read_commands(command, heredocs=True):
        for hd in cmd.heredocs:
            if hd.arith_held:
                continue
            end = hd.tail if hd.tail >= 0 else hd.end
            closing_tag = command[hd.end : end].lstrip("\t ")
            if end <= hd.start or not closing_tag:
                continue
            if any(ch in closing_tag for ch in "'\"`\\$()"):
                continue
            spans.append((hd.start, end))
    if not spans:
        return command
    # Remove every confirmed body-plus-closing-line span, keeping what sits AROUND
    # the bodies: each opener line, any command BETWEEN two closing lines, and the
    # final tail. bash reads all of those with no quote open, so a quote inside one
    # body can never pair with a quote in another body or after a closing line to
    # bury a command written between or after them (`cat <<A` .. `A` .. kirocrew
    # restart .. `cat <<B` .. `B`). A self-restart or self-ssh written INSIDE a body
    # is part of a removed span and stays data, as bash leaves it. Only the as-written
    # reading judges the body text, so this reading can add a denial, never drop one.
    spans.sort()
    kept_parts: "list[str]" = []
    pos = 0
    for start, end in spans:
        if start < pos:  # a nested/overlapping span is already inside a removed one
            pos = max(pos, end)
            continue
        kept_parts.append(command[pos:start])
        pos = end
    kept_parts.append(command[pos:])
    text = "".join(kept_parts)
    # Remove each comment of the kept text, found the way bash finds one: a ``#`` at
    # a word start outside any quote (the shared quote walk and ``_opens_comment``).
    # A ``#`` inside quotes or mid-word is data and stays, so a quoted ``# end'``
    # still closes its quote. A comment's quote opens nothing; it runs to its newline.
    comment_free: "list[str]" = []
    pos = 0
    while True:
        cut = next(
            (
                step.offset
                for step in _iter_shell_chars(text, start=pos)
                if step.active and step.char == "#" and _opens_comment(text, step.offset)
            ),
            -1,
        )
        if cut < 0:
            comment_free.append(text[pos:])
            return "".join(comment_free)
        comment_free.append(text[pos:cut])
        newline = text.find("\n", cut)
        pos = len(text) if newline < 0 else newline


# Where one gate call keeps the command as submitted, case and continuations intact,
# for the reset reading of the walk: bash matches a closing tag case-sensitively, so
# the bodies are found on the words as written. A tuple, since redirect views key on str.
_SUBMITTED_KEY = ("submitted_command",)


def _keep_submitted_command(command: str) -> None:
    """Keep *command* as submitted for the rest of this gate call (``is_denied``)."""
    from .shell_commands import _CALL_VIEWS  # circular import: the reader imports this module

    views = _CALL_VIEWS.get()
    if views is not None:
        views[_SUBMITTED_KEY] = command


def _cased_payload(cased: "str | None", source: str, payload: str) -> "str | None":
    """*payload* in the case it was written in *cased*, when it sits there verbatim."""
    at = source.find(payload) if cased is not None else -1
    found = cased[at : at + len(payload)] if cased is not None and at >= 0 else None
    return found if found is not None and found.lower() == payload else None


def _self_tokens(
    text_lower: str, *, resolve: bool = True, cased: "str | None" = None
) -> "list[str]":
    """Tokenize the WHOLE command, resolving quoting before any splitting.

    *resolve* False stops before assignment and alias resolution, so a quoted
    script stays the one token its carrier receives.

    Splitting the raw text into segments first (as the pattern passes do) is
    unsafe for these rules: it cuts on a ``;`` or ``|`` that is INSIDE a quoted
    argument, so ``pkill -f '[;]*kirocrew'`` loses its own target. ``shlex``
    resolves the quotes first, so a quoted separator stays part of one token.

    Line continuations are folded away FIRST, because the shell removes
    ``\\`` + newline while READING, before it tokenizes anything, so the two
    characters vanish rather than reaching the operator split as a ``[;&|\\n]+``
    SEPARATOR. Folding keeps an assignment and the invocation it feeds in one
    command: ``T=$(ca\\`` + newline + ``se …); kirocrew $T`` resolves ``$T`` and
    forms the ``kirocrew token`` argv pair the self-protection check needs, the
    same command bash assembles and runs.

    The fold is the quote- and escape-aware :func:`_fold_line_continuations`,
    NOT the bare :func:`_shell_join_continuations` regex. Only a LONE
    ``\\`` + newline is a continuation; an EVEN backslash run before the newline
    is an escaped literal backslash that ENDS the line, so bash starts a new
    command. ``true\\\\`` + newline + ``python -m kirocrew token`` runs the mint
    on the second line, and a bare regex that folds any ``\\`` before a newline
    would join the two, mangle the ``python`` token, and hide the mint from the
    argv check while bash still runs it. ``_fold_line_continuations`` folds only
    the lone case and leaves the escaped run intact, matching bash.
    """
    try:
        tokens = normalize_shell_command(_self_command(text_lower, cased))
        if not resolve:
            return _unmasked_tokens(tokens)
        return _resolve_function_aliases(_resolve_local_assignments(tokens))
    except Exception:
        return []


def _self_command(
    text_lower: str, cased: "str | None" = None, *, separate_lines: bool = True
) -> str:
    """The text :func:`_self_tokens` tokenizes: continuations folded, here-document
    bodies read under ``_HEREDOC_RESET``, live newlines as `` ; ``."""
    # shlex treats bare newlines as whitespace, which joins separate
    # commands into one argv. Preserve those boundaries after folding
    # continuations; quoted newlines remain part of their operand.
    command = _fold_line_continuations(text_lower)
    source = cased if cased is not None and cased.lower() == text_lower else text_lower
    # ONE reading per call, so the tokens (and every denial they carry) are
    # exactly what origin/main produces -- no token stream is ever concatenated
    # with another. The here-document SECOND reading is an independent FULL pass
    # of the floor, driven by ``_HEREDOC_RESET`` (set by the payload walk) the
    # same additive way the ssh floor runs its own: when the flag is set and a
    # here-document is present, the open body quote is escaped so quote-blind
    # shlex reads the text after the closing line as unquoted, the way bash does.
    # The default (flag off) reading is byte-identical to origin/main's single
    # path, so that pass never loses a denial and the reset pass can only ADD one.
    # The reset reads the bodies on the text as written (*cased* when given), then
    # lowers and folds what is left; a ``<<`` only the fold forms keeps the folded read.
    if _HEREDOC_RESET.get() and "<<" in source:
        # Strip each here-document body and re-read what surrounds it, keeping
        # the result in the CASE of this walk's own text: lower it only when the
        # walk is already reading a lowered line. The git/tar floor runs this
        # reader over both an original-case and a lowered copy of the command and
        # pairs the two passes frame for frame. If the reset reading lowered the
        # original-case pass too, a frame the lowered pass dedups would survive in
        # the original-case pass, the two frame counts would diverge, and the
        # floor would drop the option words it reads in the written case and lose
        # a denial it should make. This holds whether the ``<<`` opens a real body
        # or none at all (a here-string ``<<<``, an arithmetic ``<<`` shift).
        stripped = _heredoc_body_quotes_literal(source)
        command = _fold_line_continuations(
            stripped.lower() if text_lower == text_lower.lower() else stripped
        )
    elif _HEREDOC_RESET.get() and "<<" in command:
        command = _heredoc_body_quotes_literal(command)
    if separate_lines and "\n" in command:
        command = "".join(
            " ; " if step.active and step.char == "\n" else step.text
            for step in _iter_shell_chars(command)
        )
    return command


_FUNC_DEF_RE = re.compile(r"\A(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\)")


def _resolve_function_aliases(tokens: "list[str]") -> "list[str]":
    """Substitute a shell FUNCTION name with the protected program it forwards to.

    ``x(){ <name> "$@";}; x <verb>`` never puts the program and the verb in one argv --
    the function body holds the program and the call site holds the verb.  A function
    whose body invokes a protected program is therefore treated as an alias for it, so
    the ordinary argv checks see ``<name> <verb>`` at the call site.

    Only a LITERAL body is inspected, and only the program it invokes is carried over;
    no attempt is made to model parameter positions.  Over-approximating is the safe
    direction -- the alias only matters where the function is called as a program.
    """
    aliases: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        # ``alias x=<name>`` then ``x <verb>`` is the same evasion as a function
        # wrapper: the definition holds the program and the call site holds the verb.
        if tokens[i] == "alias" and i + 1 < len(tokens):
            spec = _LOCAL_ASSIGN_RE.match(tokens[i + 1])
            if spec and spec.group(2):
                target = _normalize_operand(spec.group(2))
                if _is_self_program(target):
                    aliases[spec.group(1)] = "kirocrew"
                elif _program_basename(target) in _KILL_BY_NAME_PROGRAMS:
                    aliases[spec.group(1)] = _program_basename(target)
        m = _FUNC_DEF_RE.match(tokens[i])
        if m:
            # Walk the body until the closing brace, taking the first protected program.
            for body_token in tokens[i + 1 :]:
                base = _program_basename(body_token)
                if _is_self_program(body_token):
                    aliases[m.group(1)] = "kirocrew"
                    break
                if base in _KILL_BY_NAME_PROGRAMS:
                    aliases[m.group(1)] = base
                    break
                if "}" in body_token:
                    break
        i += 1
    if not aliases:
        return tokens
    return [aliases.get(tk, tk) for tk in tokens]


def _mint_verb_in_substitution(tokens: "list[str]", idx: int) -> bool:
    """True if the substitution starting at *idx* prints the credential-minting verb.

    The program-name twin of this check answers "does this compute a protected
    PROGRAM?".  This one answers "does it compute the VERB?", for the spelling that
    hides that half instead (``T=$(printf <verb>); <name> $T``).
    """
    return _mint_verb_in_text(" ".join(tokens[idx:]))


@once_per_call()
def _mint_verb_in_text(joined: str) -> bool:
    """:func:`_mint_verb_in_substitution`'s answer for one suffix text, kept per gate call.

    Pure in its text, so a repeat read is the same answer. Frames of a command whose
    substitutions never close are suffixes of one another and share their assignment
    suffixes; without the memo each frame reads each suffix again (cubic in length).
    """
    for body in _substitution_bodies(joined):
        if any(_is_mint_verb(word) for word in body.split()):
            return True
    return False


# The name in any reference to a variable: ``$V``, ``${V}``, ``${V%x}``, ``${#V}``.
_VAR_REFERENCE_RE = re.compile(r"\$\{?#?([A-Za-z_][A-Za-z0-9_]*)")


def _resolve_local_assignments(tokens: "list[str]") -> "list[str]":
    """Substitute ``$VAR`` uses with a literal assigned earlier in the same command.

    Only LITERAL right-hand sides are tracked, and only assignments that appear in
    this same command text -- there is no attempt to model the ambient environment.
    That is enough for the evasion it closes, where the attacker must supply both
    halves themselves.

    A value that REFERENCES an already-tracked variable is expanded before it is
    classified, so a name assembled across several assignments still resolves to the
    literal the shell will run.

    Every substitution is charged to the gate call's budget before it is built
    (:func:`~kiro_crew.security.call_views.substitution_budget`); past it a use stays
    as written and the gate refuses the command.
    """
    return _read_local_assignments(tokens)[0]


def _read_local_assignments(
    tokens: "list[str]", raw_source: "str | None" = None
) -> "tuple[list[str], bool]":
    """:func:`_resolve_local_assignments`, and whether a variable whose binding the
    text as written (*raw_source*) does not confirm is referenced later. Without
    *raw_source* nothing is checked; the tokens are the same either way."""
    values: dict[str, str] = {}
    out: list[str] = []
    charge = substitution_budget(("tokens", tuple(tokens)))

    def _value(match: "re.Match[str]", value: "str | None") -> str:
        if value is None or not charge(len(value) - len(match.group(0))):
            return match.group(0)
        return value

    # ``X=<name>;$X <verb>`` glues the assignment and the next command into ONE token,
    # because ``shlex`` splits on whitespace only.  Split on top-level control operators
    # first so the assignment is seen as an assignment and the use as a use.
    tokens = _unmasked_tokens(_split_glued_operators(tokens))
    # The tokens are DEQUOTED, so a lone ``'`` that sat inside double quotes
    # (``T=$(: "'"; echo <verb>)``) reads as an OPEN quote on them and the substitution
    # never closes: the scan of the tokens runs on into the next command and binds the
    # variable to the program named there, though bash sets it to the verb. The binding
    # itself is left as the tokens give it. The text as written (*raw_source*) is
    # then read for positive evidence against it: each ``NAME=`` of that name is found
    # on the text with the shared quote machine, and its first substitution's body is
    # read with the shared span reader (:func:`_past_its_close`). When any of them shows
    # the binding came from past the close, and a verb word follows, the variable is
    # *unread* and a later reference to it is refused. A text read that finds no such
    # assignment, or no substitution in it, adds nothing: main's verdict stands. The
    # resolved tokens are never changed by this, so it can add a refusal and cannot
    # remove one.
    written: "dict[str, tuple[int, ...]] | None" = None  # the text's assignments, read once
    evidence: dict[tuple[str, str], bool] = {}
    unproven_from = [-1]  # the first opener whose body ran to the end unproven

    def _confirmed(start: int, name: str) -> bool:
        nonlocal written
        assign = _LOCAL_ASSIGN_RE.match(tokens[start])
        if not assign:
            return True
        if written is None:
            written = _written_assignments(raw_source or "")
        key = (assign.group(1), name)
        if key not in evidence:
            read_to = [0]
            evidence[key] = any(
                _past_its_close(
                    raw_source or "", at, len(key[0]), name, unproven_from, read_to, _is_mint_verb
                )
                for at in written.get(key[0], ())
            )
        return not evidence[key]

    last_verb: "int | None" = None  # index of the last token holding a verb word

    def _verb_follows(start: int) -> bool:
        # One pass over the tokens for the whole command, so a run of assignments
        # stays linear. A word counts as written (``${U:-<verb>})``) and with the
        # closers of the value it sat in taken off (``<verb>)}";``), or cut at its first
        # ``)`` or backtick (``<verb>)$E;``).
        nonlocal last_verb
        if last_verb is None:
            last_verb = max(
                (
                    i
                    for i, tok in enumerate(tokens)
                    if any(
                        _is_mint_verb(w)
                        or _is_mint_verb(w.rstrip(')}";'))
                        or _is_mint_verb(re.split("[)`]", w)[0])
                        for w in tok.split()
                    )
                ),
                default=-1,
            )
        return start <= last_verb

    unread: set[str] = set()
    unread_used = False
    for idx, token in enumerate(tokens):
        assign = _LOCAL_ASSIGN_RE.match(token)
        # Any reference to an unread name counts: ``${V%x}`` and ``${!R}`` expand to it too.
        if (
            unread
            and "$" in token
            and (
                "${!" in token
                or any(m.group(1) in unread for m in _VAR_REFERENCE_RE.finditer(token))
            )
        ):
            target = assign or _SHELL_ASSIGN_RE.match(token)
            if target:
                unread.add(target.group(1))  # ``X=$V`` carries the unread value on
            else:
                unread_used = True
        # A later ``X=<literal>`` does NOT end the binding: this resolver cannot prove
        # that an assignment runs at top level.
        # ``NAME+=tail`` APPENDS, and the pattern above cannot match it at all (``+`` is
        # not a name character), so an appended PROGRAM word would be invisible here:
        # `F=fi; F+=nd; $F <fenced> -exec cat {} +` runs a `find` this resolver would never
        # see, while its single-assignment twin `F=fin; ${F}d` is denied. The spellings
        # include an empty initial value, repeated appends, a quoted tail and an append
        # feeding a braced use.
        #
        # Append is in the same closed class as those: the tail is a LITERAL, so what the
        # shell will run is decided by the text alone. That is what separates it from
        # `$(printf find)`, whose value needs a program run and is out of scope here.
        #
        # `_SHELL_ASSIGN_RE` is REUSED rather than a second append pattern being added:
        # it already carries the optional ``+`` group for this exact problem on the
        # path-tracking side, so there is one spelling of the rule in the module. It is
        # matched only in the branch the assignment pattern rejects, which keeps this
        # additive -- renumbering the shared pattern's groups instead would have rewritten
        # every existing reader of them for no behavioural gain.
        append = None if assign else _SHELL_ASSIGN_RE.match(token)
        if append and append.group(2):
            name, tail = append.group(1), append.group(3)
            if values and "$" in tail:
                # Same reason the assignment path expands first: a tail built from an
                # already-tracked variable is a literal once expanded, and left
                # unexpanded it reads as computed and the append is dropped.
                tail = _VAR_USE_RE.sub(
                    lambda m: _value(m, values.get(m.group(1) or m.group(2))), tail
                )
            if _is_computed_value(tail):
                # No literal to concatenate. Over-approximate exactly as the assignment
                # path does: the value only matters where it is later used as a program,
                # so a wrong guess there is a refusal rather than a bypass.
                produced = _protected_name_in_substitution(tokens, idx)
                if produced:
                    values[name] = produced
                out.append(token)
                continue
            piece = tail.strip("\"'").rstrip(";&|")
            # `F=` records nothing, so an append to an unset name starts from empty
            # rather than being discarded -- that was one of the seven spellings, and
            # bash builds the value the same way.
            values[name] = values.get(name, "") + piece
            out.append(token)
            continue
        if assign and values and "$" in (assign.group(2) or ""):
            # A new value may be built FROM a variable already tracked
            # (``x=p; x=${x}kill``).  Expanding before classifying is what makes the
            # result a literal at all: left unexpanded it looks computed, the earlier
            # binding stays in place, and the reassignment is silently ignored.
            expanded = _VAR_USE_RE.sub(
                lambda m: _value(m, values.get(m.group(1) or m.group(2))),
                assign.group(2),
            )
            if expanded != assign.group(2):
                token = f"{assign.group(1)}={expanded}"
                assign = _LOCAL_ASSIGN_RE.match(token)
        if assign and _is_computed_value(assign.group(2)):
            # ``X=$(printf <name>); $X <verb>`` COMPUTES the value, so there is no
            # literal to carry forward.  Resolve it conservatively instead: if the
            # substitution that produces it names a protected program anywhere, treat
            # the variable as holding that name.  Over-approximating here is the safe
            # direction -- the value only matters when ``$X`` is later used as a
            # program, and a wrong guess there is a refusal, not a bypass.
            produced, opened = _protected_name_scan(tokens, idx)
            if produced:
                values[assign.group(1)] = produced
                # Evidence the name came from past the body: the scan reached it only
                # through a quote a token left open, or the text as written shows it.
                # A ``NAME=$(...)`` that opens and closes in its own token with no quote
                # left open is read whole by main (``STAMP=$(date) <product> ...``): a
                # name past it is the next word, which main reads as it is.
                value = assign.group(2).rstrip(";&|")
                walk = _shell_quote_walk(value)
                whole = (
                    value.startswith("$(")
                    and value.endswith(")")
                    and walk.paren_delta == 0
                    and walk.end_state == 0
                )
                if (
                    raw_source is not None
                    and _verb_follows(idx)
                    and (opened or (not whole and not _confirmed(idx, produced)))
                ):
                    unread.add(assign.group(1))
            elif _mint_verb_in_substitution(tokens, idx):
                # ``T=$(printf <verb>); <name> $T`` computes the VERB rather than the
                # program.  Same reasoning as the program case: the value only matters
                # where it is later used, so binding it to the verb is the safe
                # over-approximation.
                values[assign.group(1)] = "token"
            elif raw_source is not None and opened and _verb_follows(idx):
                # The scan names nothing, but a token left a quote open, so it cannot
                # say what the value holds: a verb word may sit inside it.
                unread.add(assign.group(1))
            out.append(token)
            continue
        if assign and assign.group(2):
            # A trailing ``;``/``&&`` belongs to the command structure, not the
            # value: ``shlex`` splits on whitespace only, so ``X=name;`` arrives
            # with the operator attached.
            value = assign.group(2).strip("\"'").rstrip(";&|")
            if value:
                values[assign.group(1)] = value
            out.append(token)
            continue
        if values and "$" in token:
            # ``${!V}`` is INDIRECT: it expands to the value of the variable NAMED by
            # ``V``, so resolving it takes two hops through the same table.  Done before
            # the ordinary substitution so what remains afterwards is a plain literal.
            # A TRANSFORMATION on a tracked variable (``${K:0}``, ``${K^^}``, ``${K/x/y}``)
            # still expands to something derived from the tracked value, but none of those
            # spellings are a plain ``${K}``.  Resolved to the value itself: the
            # transformation is not modelled, and over-approximating here is the safe
            # direction for the same reason it is for a computed value -- the result only
            # matters where it is used as a program or verb, and a wrong guess there is a
            # refusal, not a bypass.  The ``:-``/``:+``/``:=``/``:?`` DEFAULT forms are
            # excluded: they carry their own literal and are resolved separately.
            token = _PARAM_TRANSFORM_RE.sub(lambda m: _value(m, values.get(m.group(1))), token)
            token = _INDIRECT_VAR_USE_RE.sub(
                lambda m: _value(m, values.get(values.get(m.group(1), ""))), token
            )
            token = _VAR_USE_RE.sub(
                lambda m: _value(m, values.get(m.group(1) or m.group(2))), token
            )
        out.append(token)
    return out, unread_used


def _reader_readings(view: str) -> "list[list[str]]":
    """One more reading of *view* for the credential-mint floor, when it differs.

    The flat quote machine does not nest a quote inside ``"$(...)"``, so a lone quote
    there can hide a live newline from it and join two commands into one argv. The
    shared command reader nests them as bash does: its newlines, written as `` ; ``,
    give this reading, which the floor judges beside its others."""
    if "\n" not in view:
        return []
    joined = _self_command(view, separate_lines=False)
    by_reader = _reader_separated_lines(joined)
    if by_reader in (joined, _self_command(view)):
        return []
    return [_self_tokens(by_reader)]


# shortcut: bodies nested deeper than this are left to main's reading, which keeps the
# read linear; raise it if a deeper shell-in-heredoc chain is ever seen in practice.
_HEREDOC_BODY_DEPTH = 3


def _self_unread_mint(text_lower: str, opener: str = "", _depth: int = 0) -> bool:
    """Whether *text_lower* uses a variable whose binding to a protected name the
    tokens read from past its substitution's body, with a verb word after it. A separate read on its own copy of the tokens, so the tokens every other
    check reads are exactly :func:`_self_tokens`'s.

    *opener* is the substitution opener the payload walk cut this text after, if any.
    The walk hands on the whole remainder when it cannot prove a body's close (a
    ``$(`` inside a double-quoted value), so the text is read only up to the close the
    span reader proves in the fresh quoting context bash gives a body. What follows
    that close belongs to the enclosing frame, which is read as well.

    A text holding ``<<`` is read under ``_HEREDOC_RESET``, where a quote in a
    here-document body does not stay open, and then each body is read on its own.
    """
    try:
        if opener:
            end, proven = (
                _matching_close_backtick(text_lower, 0)
                if opener == "`"
                else _matching_close_paren(text_lower, 0, (0, False))
            )
            if proven:
                text_lower = text_lower[: end - 1]
        # A text holding ``<<`` is read with its here-document bodies quote-literal
        # only: read as written, an apostrophe in a body holds a quote open over the
        # rest. The first reading reads both ways, and this read only adds to it.
        marker = _HEREDOC_RESET.set(True) if "<<" in text_lower else None
        try:
            command = _self_command(text_lower)
            written = _self_command(text_lower, separate_lines=False)
        finally:
            if marker is not None:
                _HEREDOC_RESET.reset(marker)
        if _read_local_assignments(normalize_shell_command(command), written)[1]:
            return True
        if marker is None or _depth >= _HEREDOC_BODY_DEPTH:
            return False
        # The reset reading takes each body out; a body fed to a shell (``bash <<EOF``)
        # is a command too, so each body the shared reader finds is read on its own.
        from .shell_commands import _heredocs  # the reader imports this module

        return any(
            _self_unread_mint(doc.body, _depth=_depth + 1)
            for doc in _heredocs(text_lower)
            if not doc.arith_held
        )
    except Exception:
        return False


def _unread_mint_in(view: str, sources: "list[str]") -> bool:
    """:func:`_self_unread_mint` over each distinct frame text of *view*, naming the
    substitution opener a frame's text follows in *view*, if it follows one."""
    for source in dict.fromkeys(sources):
        opener = ""
        if source != view:
            opener = next((o for o in ("$(", "`", "<(", ">(") if o + source in view), "")
        if _self_unread_mint(source, opener):
            return True
    return False


def _nested_shell_payloads(
    tokens: "list[str]",
    *,
    allow_join: bool = True,
    joined_out: "set[str] | None" = None,
) -> "list[str]":
    """Literal shell-script payloads carried as an argument inside *tokens*.

    Covers ``sh -c '<script>'`` / ``bash -c '<script>'`` (the payload is the
    first non-flag token after ``-c``) and ``eval '<script>'``.  Only LITERAL
    payloads are returned -- ``eval "$CMD"`` carries no visible script, and that
    case is covered by the regex tier running alongside this floor rather than by
    this function.

    *allow_join* suppresses the ``eval`` argument join, and *joined_out* collects
    the joined payloads this call produced. Both exist for
    :func:`_shell_payload_walk`, which must not let a JOINED frame join again: the
    joined text is strictly shorter than its parent, so it becomes a frame of its
    own, and if that frame joins too the walk builds a chain of shrinking suffixes
    -- N frames each costing an O(N) tokenize and an O(N) join. Measured on
    ``"eval " * 1280``: 65 s and growing ~5x per doubling, against 0.13 s before
    the join existed, which stalls the synchronous permission gate long enough for
    the watchdog to fire. Declining the second join costs no detection, because
    the join FUSES already-dequoted words in one step -- ``eval eval 'git' 'push
    origin main'`` is fused to ``git push origin main`` by the first join, so the
    publish is visible at the first joined frame and the chain would only
    re-derive suffixes of an answer already in hand.
    """
    payloads: list[str] = []
    # Both scans below look for the FIRST token after a program that satisfies a stop
    # predicate, handle it, and stop.  Walking forward per program made the function
    # QUADRATIC in token count: in a run of interpreter tokens with no flag among them
    # every one of them re-walks the whole tail, so a command padded with them stalls
    # the synchronous permission gate (measured: 13.2 s for 16 000 tokens, ~4x per
    # doubling).  The first-stop index is precomputed once per predicate in a single
    # backward pass instead, which makes the whole function O(N) while returning the
    # identical payload list -- the loops' only exits were that first stop token or the
    # end of the list, so nothing else can change.
    env_stop = _next_stop_indexes(tokens, _is_env_split_flag)
    # The herestring and the GLUED ``-c`` spelling each get their OWN stop table
    # rather than sharing the flag's: with a shared table, whichever spelling
    # comes first EATS the stop through which a later spelling's payload was
    # found -- ``bash <<<'x' -c '<script>'`` yielded only ``x``.  Splitting the
    # tables fixes the CROSS-spelling case; WITHIN one class each table still
    # reads only its first stop per shell token, which for short-cluster ``-c``
    # carriers is closed by the every-carrier sweep at the bottom of this
    # function.  Two stated residuals: ``--command`` carriers stay
    # first-stop-only (the sweep is scoped to short clusters), and herestrings
    # keep a first-occurrence residual (``bash <<<'a' <<<'b'`` yields ``a``; a
    # real shell applies the LAST redirect).
    #
    # The flag, herestring and glued stops are SPARSE (sorted index lists read
    # through bisect, payloads cached in dicts keyed by stop position), built in
    # one forward pass gated on a cheap prefix check.  Dense per-token tables
    # (and a regex call per token to fill them) made this function's constant
    # measurably heavier than the merge-base on interpreter-run shapes, and the
    # pre-existing linearity tests bound ABSOLUTE seconds on CI runners, not
    # growth rate.  A carrier-free command now allocates three empty lists and
    # runs one `startswith` per token -- less than the merge-base's own
    # per-token predicate regex.  Payloads are cached at their stop position
    # because many shell tokens can share one stop -- re-extracting there copies
    # the same length-M substring once per shell token, O(N*M) on
    # ``["bash"]*N + ["-c<payload>"]``; the cached string is one
    # object, so downstream dedup-set hashing stays linear too.
    limit = len(tokens)
    flag_stops: "list[int]" = []
    herestring_stops: "list[int]" = []
    glued_stops: "list[int]" = []
    glued_at: "dict[int, str]" = {}
    herestring_tail_at: "dict[int, str]" = {}
    for index, token in enumerate(tokens):
        if token.startswith("-"):
            if _is_shell_command_flag(token):
                flag_stops.append(index)
            if not token.startswith("--"):
                glued = _glued_shell_command_payload(token)
                if glued is not None:
                    glued_stops.append(index)
                    glued_at[index] = glued
        elif token.startswith("<<<"):
            herestring_stops.append(index)
            if token != "<<<":
                herestring_tail_at[index] = token[3:]

    def _first_stop_at_or_after(stops: "list[int]", start: int) -> int:
        position = bisect.bisect_left(stops, start)
        return stops[position] if position < len(stops) else limit

    # ``--`` runs are precomputed for the same reason: a long run of them after the
    # command flag is walked once per program token otherwise, which is quadratic even
    # though the two scans above are not.
    past_dashes = _next_stop_indexes(tokens, _is_not_double_dash)
    # Only a ``-c`` inside the shell word's own leading run of options and redirections
    # gets the extra reading -- a later ``grep -c -e '<text>'``, the arguments after a
    # script file (``bash file -c ...``) or a data consumer's argument (``echo bash
    # -c -x ...``) do not.
    inert_cache: "list[tuple[list[str], bool]]" = []
    # Per-mode position memos, so every shell word in one command shares the scan: a
    # ``-c`` option run that reaches the command's end is walked once, not once per
    # carrier (``bash -c -o bash -c -o ... x`` was O(n^2)). The scope walk emits
    # nothing, so it keeps its own memos apart from the emitting one.
    end_memos: "tuple[dict[int, int], dict[int, int]]" = ({}, {})
    emit_memos: "tuple[dict[int, int], dict[int, int]]" = ({}, {})
    emitted: "set[int]" = set()

    def _emit(position: int) -> None:
        if position not in emitted:
            emitted.add(position)
            payloads.append(tokens[position])

    def _run_end(i: int) -> int:
        # a shell word that is only a printer's argument opens no run: its words are
        # data, so the plain first-word spelling keeps main's reading
        if not inert_cache:
            disqualified = _data_consumer_command_disqualified(tokens)
            inert_cache.append((_argv_programs(tokens), disqualified))
        programs, disqualified = inert_cache[0]
        if _data_consumer_exempt(i, tokens[i], programs, tokens, command_disqualified=disqualified):
            return i
        return max(
            _shell_option_run(tokens, i + 1, limit, memo=m, bash_mode=b, emit=None)
            for b, m in ((True, end_memos[0]), (False, end_memos[1]))
        )

    def _c_script(start: int, avoid: "int | None") -> None:
        # The words a shell runs after the options and redirections that follow ``-c``,
        # as EXTRA payloads: the first-word reading above stays, so this only adds.
        for b, m in ((True, emit_memos[0]), (False, emit_memos[1])):
            _shell_option_run(
                tokens,
                start,
                limit,
                memo=m,
                bash_mode=b,
                emit=lambda position: None if position == avoid else _emit(position),
            )

    # ``eval``'s argument join is bounded to one per walk; see the verb branch.
    joined_eval = False
    first_shell: "int | None" = None
    for i, token in enumerate(tokens):
        base = _program_basename(token)
        # A shell reached through a VARIABLE (``$SHELL -c '<payload>'``) runs the payload
        # exactly as a named shell does; the ``| $SHELL`` sink's recognizer applies here too.
        # Only ``.exe`` is dropped: cmd.exe re-parses a ``.cmd`` / ``.bat`` shell's line.
        is_shell = base.removesuffix(".exe") in _NESTED_SHELL_PROGRAMS
        if is_shell or _is_shell_variable_reference(token):
            if first_shell is None:
                # Recorded here, where the shell test has already been paid,
                # so the every-carrier sweep below needs no second scan that
                # re-derives program basenames token by token.
                first_shell = i
            j = _first_stop_at_or_after(flag_stops, i + 1)
            if j < limit:
                # ``bash -c -- '<script>'`` is legal: ``--`` ends option parsing
                # and the script is the token AFTER it.  Skip any run of them.
                k = past_dashes[j + 1]
                if k < limit:
                    payloads.append(tokens[k])
                if j < _run_end(i):
                    _c_script(j, k)  # from the carrier: ``-co pipefail`` takes a name
            # A HERESTRING feeds the script on stdin instead of as an argument
            # (``bash <<< '<script>'``), so its text is a command just the same.
            # Both the spaced and glued spellings arrive here.
            h = _first_stop_at_or_after(herestring_stops, i + 1)
            if h < limit:
                tail = herestring_tail_at.get(h)
                if tail is not None:
                    payloads.append(tail)
                elif h + 1 < limit:
                    payloads.append(tokens[h + 1])
            # The glued ``-c`` spelling (``-c'<script>'``, one token once shlex
            # strips the quotes) is looked up independently as well.  An
            # all-alpha cluster like ``-ecfoo`` satisfies BOTH ``-c`` readings --
            # it matches the bare-flag pattern (yielding the next token, as
            # before) AND carries a glued remainder a real shell would run -- so
            # both payloads are yielded rather than picking one interpretation.
            g = _first_stop_at_or_after(glued_stops, i + 1)
            if g < limit:
                payloads.append(glued_at[g])
        elif base in _ENV_SPLIT_PROGRAMS:
            # ``env -S '<script>'`` / ``env --split-string '<script>'`` splits the
            # payload into a command and runs it, so its text is a command line.
            j = env_stop[i + 1]
            if j < limit:
                # ``is_denied`` lowercases its input, so compare case-insensitively:
                # the real flag is ``-S`` but it arrives here as ``-s``.
                flag = tokens[j].lower()
                if flag in {"-s", "--split-string"}:
                    if j + 1 < limit:
                        payloads.append(tokens[j + 1])
                elif flag.startswith("-s") and len(tokens[j]) > 2:
                    payloads.append(tokens[j][2:])
                elif flag.startswith("--split-string="):
                    payloads.append(tokens[j].split("=", 1)[1])
        elif base in _NESTED_SHELL_VERBS or token in _NESTED_SHELL_VERBS:
            # ``--`` ends option parsing, so ``eval -- '<script>'`` runs the token
            # AFTER it. Taking ``tokens[i + 1]`` blindly yielded the literal ``--``
            # as the payload and the real script was never walked. Reuse the same
            # precomputed run-skip the ``-c`` branch above uses, so this stays O(1)
            # rather than becoming the third forward walk this function was made
            # linear to remove.
            j = past_dashes[i + 1]
            if j < limit:
                payloads.append(tokens[j])
                # ``eval`` CONCATENATES all of its arguments with a space and
                # evaluates the RESULT, so a command split across several words is
                # one command line at run time while no single word looks like one.
                # Taking only the first argument let
                # ``eval '<program>' '<verb and args>'`` through: the hooks saw the
                # bare program name and the publish never appeared. The joined form
                # is added ALONGSIDE the first argument, so the single-argument
                # reading is unchanged.
                #
                # ``eval`` only. ``source``/``.`` take a FILE as their first
                # argument and pass the rest as positional parameters, so joining
                # them would invent a command line bash never runs.
                #
                # Joined at most ONCE per walk: a join is O(N), so one per verb
                # token would be quadratic. One is enough, because it runs to the
                # END of the token list and therefore already spans every later
                # verb's own suffix.
                verb = base if base in _NESTED_SHELL_VERBS else token
                if verb == "eval" and j + 1 < limit and not joined_eval and allow_join:
                    joined_eval = True
                    joined = " ".join(tokens[j:])
                    payloads.append(joined)
                    if joined_out is not None:
                        joined_out.add(joined)
    # ``bash<<<'<payload>'`` glues the program, the operator and the payload into ONE
    # token, so the program never appears as a token of its own for the walk above to
    # recognise.  Split on the operator and check the left half.
    for token in tokens:
        if "<<<" not in token:
            continue
        head, _, tail = token.partition("<<<")
        if tail and _program_basename(head).removesuffix(".exe") in _NESTED_SHELL_PROGRAMS:
            payloads.append(tail)
    # EVERY ``-c`` carrier past the first shell token is swept, not only the
    # first-stop one.  The stop tables above read one token per spelling class,
    # so a decoy that satisfies the same predicate EATS the stop through which a
    # later carrier's payload was found (``ksh -onoclobber -c'<script>'`` stops
    # the glued table at ``-onoclobber``; ``bash -c 'a' -c '<script>'`` stops the
    # flag table at the first ``-c``).  The loose recognition here is the one the
    # alt-traversal pass's deleted local extractor used -- any prefix before the
    # first lowercase ``c`` (``-1c…``), payload glued or in the next token -- and
    # the sweep is a single forward pass from the first shell token (recorded
    # for free inside the main loop above), so the function stays O(N).
    # Additive only: a payload already collected above is not re-appended, so
    # consumers pinning exact payload lists are unchanged.
    if first_shell is not None:
        collected = set(payloads)
        for index in range(first_shell + 1, limit):
            token = tokens[index]
            if not token.startswith("-") or token.startswith("--"):
                continue
            glued = _shell_c_carrier_glued(token)
            if glued is None:
                continue
            if glued:
                # Glued payload: yield EVERY plausible split, not just the
                # first-``c`` one -- after the deny tiers' case fold, which
                # ``c`` took the argument is unrecoverable, and the wrong
                # split hid a protected payload behind one junk letter
                # (``-Cc'<script>'`` folded to ``-cc<script>``).
                for candidate in _shell_c_carrier_payloads(tokens[index]):
                    if candidate not in collected:
                        collected.add(candidate)
                        payloads.append(candidate)
            else:
                k = past_dashes[index + 1]
                bare_next = tokens[k] if k < limit else None
                if bare_next and bare_next not in collected:
                    collected.add(bare_next)
                    payloads.append(bare_next)
    # ``a=(<name> <verb>); "${a[@]}"`` runs the array's elements AS a command line.  The
    # expansion is one token, so the argv checks have no adjacent operands to compare --
    # the joined elements are handed to the payload walk instead, which re-tokenizes them.
    arrays = _array_assignments(tokens)
    if arrays:
        programs = _argv_programs(tokens)
        for index, token in enumerate(tokens):
            # Only an expansion in COMMAND position runs the elements.  As an ARGUMENT
            # they are just words -- ``echo ${a[@]}`` prints them -- so requiring the
            # expansion to be its own command's program keeps the data cases inert.
            if index >= len(programs) or programs[index] != token:
                continue
            for match in _ARRAY_EXPAND_RE.finditer(token):
                value = arrays.get(match.group(1))
                if value:
                    payloads.append(value)
    # GNU ``sed`` runs the REPLACEMENT of an ``s///e`` command as a shell command, so
    # that text is a payload.  It lives INSIDE one token, which is why withdrawing the
    # data-consumer exemption is not enough on its own: there are no two adjacent
    # operands for the argv checks to compare.
    for token in tokens:
        replacement = _sed_exec_replacement(token)
        if replacement:
            payloads.append(replacement)
    # A MULTIWORD alias replacement is a whole command line, not just a program name
    # (``alias x='kirocrew token'`` then ``x``), so hand it to the payload walk.
    for i, token in enumerate(tokens):
        if token == "alias" and i + 1 < len(tokens):
            spec = _LOCAL_ASSIGN_RE.match(tokens[i + 1])
            if spec and spec.group(2) and " " in spec.group(2).strip():
                payloads.append(spec.group(2))
    # A payload only matters if it looks like a command line rather than a bare
    # operand; a single word is already covered by the direct token scan.
    if _pipes_into_evaluator(tokens):
        # ``echo '<script>' | sh`` produces the command as TEXT and then hands it to
        # something that runs it, so the printed text is a payload exactly as a
        # ``-c`` argument is.
        # An escape can stand in for the separator (``printf '<name>\\040<verb>'``),
        # so the "is this a command line?" test is applied to the DECODED text -- otherwise
        # the token still looks like a single word and is never recognised as a payload at
        # all.  Splitting on any whitespace (not just a space) also admits a tab escape.
        for token in tokens:
            decoded = _decode_printf_escapes(token)
            if len(decoded.split()) > 1:
                payloads.append(decoded)
        # ``xargs`` is different in shape: it does not read a whole script, it APPENDS
        # the piped words to its own command.  ``echo <verb> | xargs <name>`` therefore
        # runs ``<name> <verb>`` even though neither half contains a space.  Reconstruct
        # what it will run: the xargs command line plus the producer's literal words.
        reconstructed = _xargs_reconstructed_command(tokens)
        if reconstructed:
            payloads.append(reconstructed)
    return [p for p in payloads if p.strip()]


# ``${a[@]}`` / ``${a[*]}`` / ``$a[@]`` -- the whole array as separate words.


def _shell_payload_walk(
    text_lower: str, *, literal_single_quotes: bool = True, kept: "frozenset[str]" = frozenset()
) -> "list[tuple[str, list[str]]]":
    """:func:`_shell_payload_walk_uncached`, once per text inside one ``sharing_views``
    call; each caller gets fresh lists, so one that edits its argv cannot reach the next."""
    from .shell_commands import _CALL_VIEWS  # circular import: the reader imports this module

    memo = _CALL_VIEWS.get()
    if memo is None:
        return _shell_payload_walk_uncached(text_lower, literal_single_quotes, None, kept)
    # A tuple, since redirect views' keys are str; the masked reading of a text walks it
    # otherwise (``_MASK_SEPARATORS``), and so does a walk given *kept*.
    mask = _MASK_SEPARATORS.get()
    key = ("payload_walk", text_lower, literal_single_quotes, mask, *((kept,) if kept else ()))
    frames = memo.get(key)
    if frames is None:
        # The text as the gate call submitted it, when this is that text: only the
        # reset reading of a ``<<`` line reads it (``_keep_submitted_command``).
        submitted = memo.get(_SUBMITTED_KEY) if "<<" in text_lower else None
        cased = submitted if submitted is not None and submitted.lower() == text_lower else None
        frames = memo[key] = _shell_payload_walk_uncached(
            text_lower, literal_single_quotes, cased, kept
        )
    return [(source, list(tokens)) for source, tokens in frames]


def _shell_payload_walk_uncached(
    text_lower: str,
    literal_single_quotes: bool = True,
    cased: "str | None" = None,
    kept: "frozenset[str]" = frozenset(),
) -> "list[tuple[str, list[str]]]":
    """``(source, argv)`` for *text_lower* and every nested shell payload in it.

    ``bash -c "kirocrew token"`` tokenizes to ``['bash', '-c', 'kirocrew token']``
    -- the dangerous command is a single opaque token, so a direct scan cannot
    see it.  Re-tokenizing the payload and checking that view too closes the
    class rather than one spelling of it.

    Both the SOURCE text and its argv are returned because the two floors that
    consume this need different views of the same frame: the self-protection
    predicates match argv structurally, while the git-publish gate is a
    verb-anchored scan over command text.  Walking once and handing out both is
    what keeps the two floors from drifting -- a publish gate doing
    its own top-level-only text match would let every wrapper form
    (``bash -c '<push>'``, ``eval '<push>'``) bypass the ONLY enforcement
    pushes have.

    Descends to ANY depth.  A numeric depth cap is itself a bypass -- whatever the
    number, one more wrapper defeats it -- so the walk is bounded structurally: a
    payload lives inside one token of its parent and is therefore strictly shorter
    than the parent's source text, and a chain of strictly shorter strings is
    finite. A token holds a same-line variable's VALUE where the text holds
    ``$NAME``, so a payload built from tokens can outgrow a text that was not given
    the values first. *kept* is the frame sources a walk of this line's lowered,
    value-filled text kept: the length test is waived for a payload that lowers to
    one of them, so the walk of the line as written does not lose it. Only such a
    payload passes the length test unmet, and that set is finite, so the walk ends.
    """
    out: list[tuple[str, list[str]]] = []
    seen: dict[tuple[str, bool], tuple[bool, bool, float]] = {}
    appended: set[tuple[str, tuple[str, ...]]] = set()
    cut_rebuilds: dict[tuple[str, str], str] = {}  # each cut pipeline's rebuild, made once
    # The third field is whether this frame may perform the ``eval`` argument join.
    # A frame PRODUCED by a join may not, which is what bounds the walk: see
    # ``_nested_shell_payloads``. The fourth is the here-document SECOND reading --
    # an independent, ADDITIVE full pass, seeded ALONGSIDE the as-written reading
    # when a ``<<`` is present and read under ``_HEREDOC_RESET`` so ``_self_tokens``
    # escapes each body's open quote and the quote-blind tokenizer reads the text
    # after a closing line as unquoted, the way bash does. Every frame carries its
    # own tokens, alias/assignment resolution and nested descent, so a self/push
    # command a pairing quote would otherwise bury (``eval '<push>'`` above a
    # ``cat <<EOF`` body ending in an open quote) is seen as its own frame and
    # denied. The as-written reading is byte-identical to origin/main, so this
    # only ADDS frames; a frame it produces identical to one the first reading has
    # is deduped. The single-reading cost of a command with no ``<<`` is unchanged.
    # The reset reading also carries each frame's text AS WRITTEN (``cased``), so its
    # bodies close on their tags with case, as bash closes them; None reads it lowered.
    # The sixth: does the frame cut out its xargs pipelines (a rebuild does not, its tail
    # is the rest of a cut line). The seventh: how often it may be rebuilt again (a cut's
    # rebuild, the pipes left in its pipeline). A join inherits both; ``seen`` keeps each
    # text's most work asked (join, cut, rebuilds), and a text asked more is walked again.
    pending: "list[tuple[str, int, bool, bool, str | None, bool, float]]" = [
        (text_lower, len(text_lower) + 1, True, False, None, True, math.inf)
    ]
    if "<<" in text_lower:
        pending.append((text_lower, len(text_lower) + 1, True, True, cased, True, math.inf))
    while pending:
        source, parent_len, allow_join, reset, source_cased, cuts, rebuilds = pending.pop()
        if reset:
            marker = _HEREDOC_RESET.set(True)
            try:
                tokens = _self_tokens(source, cased=source_cased)
            finally:
                _HEREDOC_RESET.reset(marker)
        else:
            tokens = _self_tokens(source)
        if not tokens:
            continue
        signature = (source, tuple(tokens))
        if signature not in appended:
            appended.add(signature)
            out.append((source, tokens))
        # Every substitution body is itself a command line -- command substitution
        # (``$( )``, backticks) and PROCESS substitution (``<( )``, ``>( )``) alike, since
        # bash runs the inner command in all of them.  Walking them here means the
        # ordinary argv checks see ``cat <(kirocrew token)`` as the inner invocation.
        #
        # The bodies are read from the FOLDED source -- the same quote-aware fold
        # ``_self_tokens`` applied to build ``tokens`` -- not from the raw text.
        # ``_substitution_bodies`` recognises its openers byte-literally, and the
        # shell removes a ``\`` + newline while READING, before it lexes an opener,
        # so ``cat <\`` + newline + ``(bash -c '<name> <verb>')`` is a process
        # substitution to bash while the raw scan sees no ``<(`` at all and the body
        # was never walked: measured ALLOWED for all three parenthesised openers
        # while bash ran the mint. Folding the raw text here (rather than at the
        # walk's seed) reshapes nothing outside a substitution the tokenizer already
        # reads folded, and the fold preserves single-quoted and ANSI-C spans, so a
        # continuation that bash keeps literal stays literal in the body too.
        joined_here: set[str] = set()
        nested = _nested_shell_payloads(tokens, allow_join=allow_join, joined_out=joined_here)
        scripts = set(nested)  # each one a whole script a word carries
        # A redirect before the ``-c`` operand hides the script from ``nested``, a chained
        # command an xargs pipeline's words from its rebuild; the reader imports this module.
        from .shell_commands import redirect_hidden_payloads, xargs_cut_rebuilds

        nested = list(nested) + redirect_hidden_payloads(source)
        # Single-quoted text is literal only in the caller's own command line: a
        # nested or decoded payload is read quote-blind.
        literal = literal_single_quotes and source == text_lower  # payloads are shorter
        feeds_xargs = any(_program_basename(token) == "xargs" for token in tokens)
        rebuilt = _xargs_reconstructed_command(tokens) if feeds_xargs else ""
        cut = xargs_cut_rebuilds(source, cut_rebuilds) if feeds_xargs and cuts else []
        bodies = nested + _substitution_bodies(_fold_line_continuations(source), raw_source=literal)
        payloads = [(p, p != rebuilt, rebuilds - 1 if p == rebuilt else math.inf) for p in bodies]
        for payload, payload_cuts, left in payloads + [(p, False, n) for p, n in cut if p]:
            # Descend through EVERY literal payload, to any depth.  Termination is
            # structural, not a cap: a payload is carried inside one token of its
            # parent, so it is strictly shorter than the parent's source text.
            # The dedup is per reading, so each reading walks every nested payload.
            script = payload in scripts
            payload = _decode_printf_escapes(payload)
            joined = payload in joined_here
            payload = _masked_script(payload) if script else payload
            work = (payload_cuts and cuts, min(left, rebuilds)) if joined else (payload_cuts, left)
            had = seen.get((payload, reset), (False, False, -1.0))
            most = (had[0] or not joined, had[1] or work[0], max(had[2], work[1]))
            too_long = len(payload) >= parent_len and payload.lower() not in kept
            if left < 0 or too_long or most == had:
                continue  # left < 0: a cut pipeline's rebuild with no pipe left
            seen[payload, reset] = most
            payload_cased = _cased_payload(source_cased, source, payload) if reset else None
            pending.append((payload, len(source), most[0], reset, payload_cased, *most[1:]))
    return out


def _is_mint_verb(token: str) -> bool:
    """True if *token* is the credential-minting verb, however it is dressed."""
    return _normalize_operand(token) == "token"


def _decode_shell_quoted_literals(cmd: str) -> str:
    """Resolve each ``$'…'`` span, and reduce each ``$"…"`` to plain double quotes.

    ``rm -rf $'/'`` runs exactly what ``rm -rf /`` runs, and ``$'\\x2d\\x76'`` is
    ``-v``, so a matcher that has not resolved these is reading a spelling the
    shell never hands over.  An ANSI-C value is re-quoted with ``shlex.quote`` so a
    value containing whitespace or a quote stays ONE token through ``shlex.split``.

    ``$"…"`` is LOCALE TRANSLATION, and it is NOT ANSI-C -- measured, because
    treating the two alike is a bypass.  Bash
    gives ``$"\\r\\mAA"`` the word ``\\r\\mAA``, byte-identical to plain
    ``"\\r\\mAA"``: inside double quotes a backslash escapes only ``$``, `````,
    ``"``, ``\\`` and a newline, so ``\\r`` is a literal backslash-r and NOT a
    carriage return.  Decoding it as ANSI-C turned that ``\\r`` into whitespace and
    the command vanished from the view, while the inner shell of
    ``bash -c $"\\r\\m -rf /"`` resolves the backslashes in its OWN lexing pass and
    runs the destructive command (measured: it executes ``rmAA`` for
    ``bash -c $"\\r\\mAA"``).  So the ``$`` is dropped and the double-quoted text is
    left for ``shlex`` to resolve by double-quote rules -- which also keeps
    ``rm -rf $"/"`` reaching the rule, since bash's operand there is ``/``.
    """

    def _replace(match: re.Match[str]) -> str:
        ansi_c_body = match.group(1)
        if ansi_c_body is not None:
            return shlex.quote(_decode_ansi_c_body(ansi_c_body))
        return '"' + (match.group(2) or "") + '"'

    return _ANSI_C_QUOTE_RE.sub(_replace, cmd)


@once_per_call(fresh=list)
def _shell_tokens(cmd: str) -> list[str]:
    """Tokenize *cmd* the way a POSIX shell hands argv to a program.

    Quote removal, backslash de-escaping (``shlex`` POSIX mode), ANSI-C / locale
    quoting (``$'…'``, ``$"…"`` -- see :func:`_decode_shell_quoted_literals`),
    empty-string concatenation (``g""it`` -> ``git``) and whitespace-run collapsing
    -- and NOTHING else: no tilde, no ``$HOME``, no path resolution.  This is the
    shared core of two callers that need the same token identity but must stop at
    different points:

    * :func:`normalize_shell_command` continues on to expand ``~``/``$HOME``,
      because it feeds path matchers that decide FILE identity.
    * :func:`_deny_segment_views` stops here, because expansion is
      platform-dependent and would land the operator's real home path in the
      audit trail -- see that function.

    On parse failure (unbalanced quotes) falls back to whitespace splitting with
    quote/backslash stripping, so a hostile unterminated quote yields a degraded
    view rather than no view.
    """
    if not cmd or not cmd.strip():
        return []
    cmd = _decode_shell_quoted_literals(cmd)
    try:
        tokens = shlex.split(cmd, posix=True)
    except ValueError:
        # Unbalanced quotes or other parse errors — fall back to basic split.
        tokens = [t.strip("\"'\\") for t in cmd.split()]
    # Strip empty-string concatenation artifacts: ca""t -> cat, g''it -> git
    return [_EMPTY_QUOTE_RE.sub("", token) for token in tokens]


def normalize_shell_command(cmd: str) -> list[str]:
    """Normalize a shell command string into a resolved token list.

    Handles:
    - Shell quoting via shlex.split(posix=True)
    - Empty-string concatenation (g""it -> git, ca''t -> cat)
    - Tilde expansion (~/... -> /home/user/...)
    - $HOME / ${HOME} expansion to actual home directory
    - Backslash stripping (handled by shlex POSIX mode)

    Returns a list of resolved tokens.  On parse failure (unmatched quotes)
    falls back to basic whitespace splitting with quote/backslash stripping.

    Tokenization — everything up to and including the empty-quote collapse — is
    :func:`_shell_tokens`; the EXPANSION below is what makes this the path
    normalizer rather than the plain argv view the deny tiers use.
    """
    # NOTE: $HOME expansion happens AFTER tokenization (in the per-token loop
    # below), NOT here.  The previous pre-shlex expansion inserted the raw home
    # path (e.g. ``C:\Users\name`` on Windows) into the command string before
    # shlex.split(posix=True), which then consumed the backslashes as escape
    # characters — mangling the path so is_sensitive_path() could not match it.
    # Moving expansion to per-token mirrors how tilde (``~``) is already
    # handled: shlex strips quotes and produces a literal ``$HOME/...`` token,
    # which the loop then expands safely without backslash reinterpretation.

    home = os.path.expanduser("~")
    resolved: list[str] = []
    for token in _shell_tokens(cmd):
        # Expand $HOME/${HOME} per-token (after shlex, so Windows backslashes
        # in the expanded path are never reinterpreted as escape characters).
        # Uses a callable replacement to avoid re.error on Windows where the
        # home path contains ``\U`` which re.sub parses as a template escape.
        token = _HOME_VAR_RE.sub(lambda _m: home, token)

        # Expand tilde (shlex doesn't do tilde expansion)
        if token.startswith("~"):
            token = os.path.expanduser(token)

        resolved.append(token)

    return resolved
