"""The word-level half of the shell-command classifier: tokenizer, operands, read-only grammars.

A port of the first half of Codex's ``parse_command.rs``, and with
:mod:`kiro_crew.tool_call_title_shell_classify` the Python mirror of
``website/src/utils/shellCommandParse.ts``. It reads a script the way the
classifier needs it: the word-only tokenizer and the connectors that split it into
segments, the path and operand helpers, and the positive read-only grammars that
decide when an interpreter or an exec-capable tool may still be templated
(``parse_sed_pure``, ``awk_program_is_pure``, the grep/fd/find query readers, the
``xargs``/``sort``/``rg`` exec-option checks and the formatting-tail test). It also
holds the ``ToolAction`` / ``Tok`` shapes every layer passes.

:mod:`kiro_crew.tool_call_title` stays the import path for every name here; that
module's docstring states the rule set and its change policy. This module imports no
other part of the tool-call title family.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

ToolAction = dict[str, Any]
Tok = dict[str, str]


# ---------------------------------------------------------------------------
# Tokenizer -- Codex's "word-only commands sequence" grammar
# ---------------------------------------------------------------------------

# Characters that make an unquoted word non-literal (expansion, glob, escape,
# brace, tilde, comment, history) -- Codex ``is_literal_word_or_number``.
BARE_REJECT = frozenset(["{", "}", "*", "?", "[", "]", "\\", "~", "^", "#", "$", "`"])
# stderr-silencing redirects that change nothing about what a command DOES;
# stripped before parsing (display-only extension past Codex).
NOISE_REDIRECT_RE = re.compile(r"(?:^|\s)(?:2>&1|[12]?>>?\s*/dev/null|&>\s*/dev/null)(?=\s|\Z)")
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_]\w*=", re.ASCII)


def tokenize_shell(script: str) -> list[Tok] | None:
    """Tokenize a shell script into words and connectors, or None when the
    script uses anything outside the plain-words grammar (redirects, ``$VAR``,
    ``$(...)``, globs, subshells, heredocs, backgrounding, comments)."""
    src = NOISE_REDIRECT_RE.sub(" ", script)
    out: list[Tok] = []
    word = ""
    has_word = False
    i = 0
    n = len(src)

    def flush() -> None:
        nonlocal word, has_word
        if has_word:
            out.append({"word": word})
        word = ""
        has_word = False

    while i < n:
        ch = src[i]
        if ch in (" ", "\t", "\r"):
            flush()
            i += 1
            continue
        if ch == "\n":
            flush()
            out.append({"op": ";"})
            i += 1
            continue
        if ch in ("&", "|", ";"):
            flush()
            two = src[i : i + 2]
            if two in ("&&", "||"):
                out.append({"op": two})
                i += 2
                continue
            if ch == "&":
                return None  # backgrounding / redirect fragment
            out.append({"op": ch})
            i += 1
            continue
        if ch in ("<", ">", "(", ")"):
            return None
        if ch == "'":
            end = src.find("'", i + 1)
            if end < 0:
                return None
            word += src[i + 1 : end]
            has_word = True
            i = end + 1
            continue
        if ch == '"':
            j = i + 1
            buf = ""
            closed = False
            while j < n:
                c = src[j]
                if c == '"':
                    closed = True
                    break
                if c in ("$", "`"):
                    return None  # expansion inside quotes
                if c == "\\" and j + 1 < n and src[j + 1] in '"\\':
                    buf += src[j + 1]
                    j += 2
                    continue
                if c == "\\":
                    return None
                buf += c
                j += 1
            if not closed:
                return None
            word += buf
            has_word = True
            i = j + 1
            continue
        if ch in BARE_REJECT:
            return None
        word += ch
        has_word = True
        i += 1
    flush()
    return out


def split_segments(tokens: list[Tok]) -> list[list[str]]:
    segs: list[list[str]] = []
    cur: list[str] = []
    for t in tokens:
        if "op" in t:
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(t["word"])
    if cur:
        segs.append(cur)
    return segs


# ---------------------------------------------------------------------------
# Shell helpers -- ports of the Codex helper set
# ---------------------------------------------------------------------------

SHORT_PATH_SKIP = frozenset(["build", "dist", "node_modules", "src"])
# Separator of the paths being DISPLAYED. They come out of a shell command
# string or a tool argument and are normalised to forward slashes for the
# title, on every host OS -- this is text about a path, not a filesystem
# call, so ``os.path`` (which would emit backslashes on Windows and change the
# title) is deliberately not used.
DISPLAY_SEP = "/"


def short_display_path(path: str) -> str:
    """Last path component, skipping ``build``/``dist``/``node_modules``/``src``
    (Codex ``short_display_path``): ``webview/src`` -> ``webview``,
    ``packages/app/node_modules/`` -> ``app``."""
    trimmed = path.replace("\\", "/").rstrip("/")
    parts = [p for p in trimmed.split(DISPLAY_SEP) if p and p not in SHORT_PATH_SKIP]
    return parts[-1] if parts else trimmed


def _at(items: list[str], i: int) -> str | None:
    """``items[i]`` or None, like a JS out-of-range index."""
    return items[i] if 0 <= i < len(items) else None


def is_digits(s: str | None) -> bool:
    return bool(s) and re.fullmatch(r"[0-9]+", s or "") is not None


def is_pathish(s: str) -> bool:
    return (
        s == "." or s == ".." or s.startswith("./") or s.startswith("../") or "/" in s or "\\" in s
    )


def is_abs_like(p: str) -> bool:
    return p.startswith("/") or re.match(r"^[A-Za-z]:\\", p) is not None or p.startswith("\\\\")


def join_paths(base: str, rel: str) -> str:
    if is_abs_like(rel) or not base:
        return rel
    return base.rstrip(DISPLAY_SEP) + DISPLAY_SEP + rel


def skip_flag_values(args: list[str], flags_with_vals: list[str]) -> list[str]:
    """Skip values consumed by ``flags_with_vals`` and ``--flag=value`` forms;
    ``--`` passes everything after it through (Codex ``skip_flag_values``)."""
    out: list[str] = []
    skip_next = False
    for i, a in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if a == "--":
            out.extend(args[i + 1 :])
            break
        if a.startswith("--") and "=" in a:
            continue
        if a in flags_with_vals:
            if i + 1 < len(args):
                skip_next = True
            continue
        out.append(a)
    return out


def positional_operands(args: list[str], flags_with_vals: list[str]) -> list[str]:
    """Non-flag operands after flag-value skipping (Codex ``positional_operands``)."""
    out: list[str] = []
    after_dd = False
    skip_next = False
    for i, a in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if after_dd:
            out.append(a)
            continue
        if a == "--":
            after_dd = True
            continue
        if a.startswith("--") and "=" in a:
            continue
        if a in flags_with_vals:
            if i + 1 < len(args):
                skip_next = True
            continue
        if a.startswith("-"):
            continue
        out.append(a)
    return out


def _bundle_value_flag(arg: str, flags_with_vals: Collection[str]) -> str | None:
    """The value option a bundle of short options ends in, else ``None``.

    ``-hd`` is ``-h -d`` in one word, so with ``-d`` among *flags_with_vals* its
    value is the next word, as it is after ``-d`` alone. Only the last letter can
    take the next word: a listed letter earlier in the word owns the rest of it as
    an attached value (``-d1``, ``-tpy``), and such a word takes nothing.
    """
    before, last = arg[1:-1], "-" + arg[-1:]
    if arg[:1] != "-" or not (before.isascii() and before.isalnum()):
        return None
    if any("-" + letter in flags_with_vals for letter in before):
        return None
    return last if last in flags_with_vals else None


def _attached_pattern_words(arg: str, flags_with_vals: Collection[str]) -> list[str] | None:
    """The words a pattern option written as one word stands for, else ``None``.

    ``-eTODO`` is ``-e TODO`` and ``--regexp=TODO`` is ``--regexp TODO``. Only a
    reader whose table lists ``-e`` takes them, and only a word that starts with the
    option: what the letters in front of an ``e`` are is for the tool to say
    (``rg -fqueries.txt`` names a file), so any other word is left alone. So is the
    option with nothing after it.
    """
    if "-e" not in flags_with_vals:
        return None
    if arg.startswith("--regexp="):
        return ["--regexp", arg[len("--regexp=") :]] if len(arg) > len("--regexp=") else None
    if arg.startswith("-e") and len(arg) > len("-e"):
        return ["-e", arg[len("-e") :]]
    return None


def _split_value_bundles(args: list[str], flags_with_vals: Collection[str]) -> list[str]:
    """*args* with each bundle that ends in a value option written apart.

    ``-hd 1`` becomes ``-h -d 1``, so a reader that matches a value option as a
    word of its own skips the value instead of taking it for an operand. A pattern
    option written as one word (``-eTODO``, ``--regexp=TODO``) is written apart too.
    The word after a value option is that option's value and passes through whole,
    even when it looks like a bundle (``-e -rnA``); so do the words after ``--``.
    """
    out: list[str] = []
    is_value = False
    for i, a in enumerate(args):
        if is_value:
            out.append(a)
            is_value = False
            continue
        if a == "--":
            out.extend(args[i:])
            break
        attached = _attached_pattern_words(a, flags_with_vals)
        if attached is not None:
            out.extend(attached)
            continue
        flag = _bundle_value_flag(a, flags_with_vals)
        out.extend([a] if flag is None else [a[:-1], flag])
        is_value = flag is not None or a in flags_with_vals
    return out


def _drop_number_values(
    args: list[str], number_flags: Collection[str], value_flags: Collection[str]
) -> list[str]:
    """*args* without each number that follows one of *number_flags*.

    Such an option takes the next word as its value only when that word is a
    number: ``-C 3 TODO`` shows three lines of context and ``-C TODO`` searches
    ``TODO``. The option counts alone and as the last letter of a bundle
    (``-iC 3``). *value_flags* are the options that always take the next word:
    that word is their value and passes through whole, even when it reads like
    one of *number_flags* (``-G -C 3`` filters file names by ``-C`` and searches
    ``3``). The words after ``--`` pass through whole.
    """
    every = (*value_flags, *number_flags)
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out.extend(args[i:])
            break
        out.append(a)
        option = a if a in every else _bundle_value_flag(a, every)
        if option in number_flags:
            if i + 1 < len(args) and is_digits(args[i + 1]):
                i += 1
        elif option is not None and i + 1 < len(args):
            out.append(args[i + 1])
            i += 1
        i += 1
    return out


def _split_at_double_dash(
    args: list[str], flags_with_vals: Collection[str]
) -> tuple[list[str], list[str]]:
    """*args* cut at the first ``--`` that is not an option's value.

    The first list holds the words before it, the second the words after it: from
    ``--`` on, every word is an operand, whatever it looks like (``rg -- --files``
    searches for ``--files``). A ``--`` that follows a value option is that option's
    value, as in ``-e --``, and cuts nothing.
    """
    is_value = False
    for i, a in enumerate(args):
        if is_value:
            is_value = False
        elif a == "--":
            return args[:i], args[i + 1 :]
        else:
            is_value = _bundle_value_flag(a, flags_with_vals) is not None or a in flags_with_vals
    return args, []


def first_non_flag_operand(args: list[str], flags_with_vals: list[str]) -> str | None:
    args = _split_value_bundles(args, flags_with_vals)
    return _at(positional_operands(args, flags_with_vals), 0)


def single_non_flag_operand(args: list[str], flags_with_vals: list[str]) -> str | None:
    ops = positional_operands(args, flags_with_vals)
    return ops[0] if len(ops) == 1 else None


# sed flags a read-only invocation may carry. Anything else (``-i``, ``-f``, ``-s``,
# ``--debug``, an unknown flag) leaves the command raw: the allowlist is the rule.
SED_PURE_FLAGS = frozenset(
    [
        "-n",
        "--quiet",
        "--silent",
        "-E",
        "-r",
        "--regexp-extended",
        "-z",
        "--null-data",
        "-u",
        "--unbuffered",
    ]
)
# A sed script that only selects or prints lines: ``12p``, ``10,20p``, ``$p``, ``3d``.
SED_RANGE_SCRIPT_RE = re.compile(r"^(\d+|\$)(,(\d+|\$))?[pd]$")
_SED_DELIM_FORBIDDEN = re.compile(r"[A-Za-z0-9\\\s]")
_SED_SUBST_FLAGS = re.compile(r"^[gIip0-9]*$")


def is_sed_substitute_script(script: str) -> bool:
    """True for a substitute ``s<d>pattern<d>replacement<d>flags`` with a
    non-alphanumeric delimiter and only g/i/I/p/number flags -- never ``w file``
    or ``e``, the two flags through which ``s`` leaves the stream. A linear walk
    (a backslash escapes the next character) rather than a regex: an alternation
    of ``\\.`` and ``[^d]`` backtracks exponentially on runs of ``\a``."""
    if len(script) < 4 or script[0] != "s":
        return False
    d = script[1]
    if _SED_DELIM_FORBIDDEN.match(d):
        return False
    i = 2
    delims = 0
    while i < len(script) and delims < 2:
        c = script[i]
        if c == "\\":
            i += 2
            continue
        if c == d:
            delims += 1
        i += 1
    if delims != 2:
        return False
    return _SED_SUBST_FLAGS.match(script[i:]) is not None


_SED_SHORT_CLUSTER = re.compile(r"^-[nErzu]+$")
_SED_SHORT_CLUSTER_E = re.compile(r"^-[nErzu]*e$")


def parse_sed_pure(args: list[str]) -> tuple[list[str], list[str], bool] | None:
    """(scripts, files, quiet) for a sed invocation, or None when a flag outside the
    allowlist, a script file, or a non-pure script is present."""
    scripts: list[str] = []
    operands: list[str] = []
    quiet = False
    after_dd = False
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if after_dd:
            operands.append(a)
            continue
        if a == "--":
            after_dd = True
            continue
        if a in ("-e", "--expression"):
            if i >= len(args):
                return None
            scripts.append(args[i])
            i += 1
            continue
        if a.startswith("--expression="):
            scripts.append(a[len("--expression=") :])
            continue
        if a.startswith("-"):
            if a in ("-n", "--quiet", "--silent"):
                quiet = True
            if a in SED_PURE_FLAGS:
                continue
            if _SED_SHORT_CLUSTER.match(a):
                if "n" in a:
                    quiet = True
                continue
            if _SED_SHORT_CLUSTER_E.match(a):
                if "n" in a:
                    quiet = True
                if i >= len(args):
                    return None
                scripts.append(args[i])
                i += 1
                continue
            return None
        operands.append(a)
    if not scripts:
        if not operands:
            return None
        scripts.append(operands.pop(0))
    for sc in scripts:
        if not SED_RANGE_SCRIPT_RE.match(sc) and not is_sed_substitute_script(sc):
            return None
    return scripts, operands, quiet


def sed_read_path(args: list[str]) -> str | None:
    """``sed -n <range>p file``: a read of ``file``. Requires ``-n`` and exactly one
    range-print script."""
    parsed = parse_sed_pure(args)
    if parsed is None:
        return None
    scripts, files, quiet = parsed
    if not quiet or len(files) != 1 or len(scripts) != 1:
        return None
    if not scripts[0].endswith("p") or not SED_RANGE_SCRIPT_RE.match(scripts[0]):
        return None
    return files[0]


def sed_is_pure_filter(args: list[str]) -> bool:
    """sed as a pipeline filter: pure scripts and no file operand."""
    parsed = parse_sed_pure(args)
    return parsed is not None and not parsed[1]


# awk's whole surface beyond its input: ``system()``, ``getline`` (from a file or a
# command), output redirection and pipes (``>``, ``>>``, ``|``), ``close``/``fflush``.
# A program using any of them is code, not a filter, and the command stays raw.
AWK_SIDE_EFFECT_RE = re.compile(r"system\s*\(|getline|[>|@]|close\s*\(|fflush\s*\(")
# Every function an awk filter program may CALL. A call to anything else -- a user
# function, a gawk extension -- makes the program code, not a filter.
AWK_PURE_BUILTINS = frozenset(
    [
        "print",
        "printf",
        "length",
        "substr",
        "split",
        "index",
        "match",
        "sub",
        "gsub",
        "sprintf",
        "toupper",
        "tolower",
        "int",
        "sqrt",
        "exp",
        "log",
        "sin",
        "cos",
        "atan2",
        "rand",
        "strtonum",
        "if",
        "while",
        "for",
    ]
)
_AWK_CALL_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(")


def awk_program_is_pure(program: str) -> bool:
    if AWK_SIDE_EFFECT_RE.search(program):
        return False
    return all(m.group(1) in AWK_PURE_BUILTINS for m in _AWK_CALL_RE.finditer(program))


def _awk_has_script_file(args: list[str]) -> bool:
    return any(a in ("-f", "--file") or a.startswith("--file=") for a in args)


def _awk_non_flags(args: list[str]) -> list[str]:
    return [
        a
        for a in skip_flag_values(args, ["-F", "-v", "--field-separator", "--assign"])
        if not a.startswith("-")
    ]


def awk_data_file_operand(args: list[str]) -> str | None:
    if not args:
        return None
    # A program read from a file cannot be inspected; it is not a read of the data file.
    if _awk_has_script_file(args):
        return None
    non_flags = _awk_non_flags(args)
    if len(non_flags) < 2:
        return None
    if not awk_program_is_pure(non_flags[0]):
        return None
    return non_flags[1]


def awk_is_pure_filter(args: list[str]) -> bool:
    """True when awk is a pure filter: an inline program with no side-effect construct."""
    if _awk_has_script_file(args):
        return False
    non_flags = _awk_non_flags(args)
    return len(non_flags) == 1 and awk_program_is_pure(non_flags[0])


def is_python_command(cmd: str) -> bool:
    return (
        cmd in ("python", "python2", "python3")
        or cmd.startswith("python2.")
        or cmd.startswith("python3.")
    )


def cd_target(args: list[str]) -> str | None:
    target: str | None = None
    for i, a in enumerate(args):
        if a == "--":
            return _at(args, i + 1)
        if a in ("-L", "-P") or a.startswith("-"):
            continue
        target = a
    return target


# grep options whose value is the next word; a value is neither the pattern nor a path.
_GREP_VALUE_FLAGS = (
    "-m",
    "--max-count",
    "-C",
    "--context",
    "-A",
    "--after-context",
    "-B",
    "--before-context",
    "-d",
    "--directories",
    "-D",
    "--devices",
    "--include",
    "--exclude",
    "--exclude-dir",
    "--exclude-from",
    "--binary-files",
    "--label",
    "--group-separator",
    # git grep (it shares this parser)
    "--max-depth",
    "--threads",
)


def parse_grep_like(args: list[str]) -> ToolAction:
    args = _split_value_bundles(args, ("-e", "--regexp", "-f", "--file", *_GREP_VALUE_FLAGS))
    operands: list[str] = []
    pattern: str | None = None
    after_dd = False
    i = 0
    while i < len(args):
        a = args[i]
        if after_dd:
            operands.append(a)
            i += 1
            continue
        if a == "--":
            after_dd = True
            i += 1
            continue
        if a in ("-e", "--regexp", "-f", "--file"):
            if i + 1 < len(args) and pattern is None:
                pattern = args[i + 1]
            i += 2
            continue
        if a in _GREP_VALUE_FLAGS:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        operands.append(a)
        i += 1
    has_pattern = pattern is not None
    query = pattern if has_pattern else _at(operands, 0)
    path_idx = 0 if has_pattern else 1
    path = _at(operands, path_idx)
    if query is None:
        return {"type": "unknown", "cmd": ""}
    action: ToolAction = {"type": "search", "query": query}
    if path:
        action["path"] = short_display_path(path)
    return action


# fd options that take the next word as their value. A value is not the pattern
# or a folder. ``--hyperlink`` and ``--strip-cwd-prefix`` are left out: they take
# a value only when attached with ``=``, so the word after them is the pattern or
# a path.
_FD_VALUE_FLAGS = (
    "-t",
    "--type",
    "-e",
    "--extension",
    "-E",
    "--exclude",
    "--search-path",
    "-d",
    "--max-depth",
    "--maxdepth",
    "--min-depth",
    "--mindepth",
    "--exact-depth",
    "-S",
    "--size",
    "--changed-within",
    "--change-newer-than",
    "--newer",
    "--changed-after",
    "--changed-before",
    "--change-older-than",
    "--older",
    "-o",
    "--owner",
    "--format",
    "--batch-size",
    "--ignore-file",
    "-c",
    "--color",
    "--ignore-contain",
    "-j",
    "--threads",
    "--max-results",
    "-C",
    "--base-directory",
    "--path-separator",
    "--and",
    "--max-buffer-time",
)


def parse_fd_query_and_path(tail: list[str]) -> tuple[str | None, str | None]:
    words = _split_value_bundles(tail, _FD_VALUE_FLAGS)
    non_flags = [a for a in skip_flag_values(words, list(_FD_VALUE_FLAGS)) if not a.startswith("-")]
    if len(non_flags) == 1:
        if is_pathish(non_flags[0]):
            return None, short_display_path(non_flags[0])
        return non_flags[0], None
    if len(non_flags) >= 2:
        return non_flags[0], short_display_path(non_flags[1])
    return None, None


# ``find`` actions that mutate or run arbitrary commands; such a ``find`` is
# never a search.
FIND_MUTATING_ACTIONS = frozenset(
    ["-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"]
)


def find_mutates(tail: list[str]) -> bool:
    return any(a in FIND_MUTATING_ACTIONS for a in tail)


_FIND_NAME_TESTS = ("-name", "-iname", "-path", "-regex")
_FIND_NEGATIONS = ("!", "-not")
_FIND_OR = ("-o", "-or")


@dataclass
class _FindGroup:
    """One open ``( ... )`` level (or the whole expression) of a ``find``."""

    negated: bool
    # Name tests in the current AND-term, and whether that term holds -prune.
    term: list[int] = field(default_factory=list)
    prunes: bool = False
    # Every name test in the group, nested groups included.
    tests: list[int] = field(default_factory=list)


def _find_excluded_tests(tail: list[str]) -> set[int]:
    """Indexes in *tail* of the name tests that pick what ``find`` SKIPS.

    A test is an exclusion when it is negated (``! -path x``, ``-not -name x``, or
    inside a negated ``( ... )`` group; a second negation cancels the first), or
    when it sits in an AND-term that holds ``-prune`` and is followed by ``-o``:
    the skip idiom ``-path x -prune -o ...``, ``-name x -type d -prune -o ...`` and
    ``( ... ) -prune -o ...``. Its value names what the command leaves out, so a
    title must never show it as the thing searched for. A bare ``-name x -prune``
    with no ``-o`` after it still prints its matches and stays the query.
    Mirror of ``findExcludedTests``.
    """
    excluded: set[int] = set()
    groups = [_FindGroup(negated=False)]
    pending = False
    i = 0
    while i < len(tail):
        a = tail[i]
        group = groups[-1]
        if a in _FIND_NEGATIONS:
            pending = not pending
            i += 1
            continue
        if a == "(":
            groups.append(_FindGroup(negated=group.negated != pending))
        elif a == ")" and len(groups) > 1:
            inner = groups.pop()
            groups[-1].term.extend(inner.tests)
            groups[-1].tests.extend(inner.tests)
            # A group whose last term prunes prunes the outer term it sits in.
            groups[-1].prunes = groups[-1].prunes or inner.prunes
        elif a in _FIND_OR:
            if group.prunes:
                excluded.update(group.term)
            group.term, group.prunes = [], False
        elif a == "-prune":
            group.prunes = True
        elif a in _FIND_NAME_TESTS:
            if group.negated != pending:
                excluded.add(i)
            group.term.append(i)
            group.tests.append(i)
            # The value is a pattern, never an operator.
            i += 1
        pending = False
        i += 1
    return excluded


def _find_start_path(tail: list[str]) -> str | None:
    """The first start path of a ``find`` command, or ``None`` when it gives none.

    Start paths stand before the expression. The walk skips what may precede
    them: ``-D`` and the debug option after it, ``-O`` with its level (``-O3``)
    and any word made only of the letters ``H L P E X d s x`` (the symbolic-link
    options, and the BSD and macOS options ``-E``, ``-X``, ``-d``, ``-s`` and
    ``-x``, alone or bundled as ``-Ex``). ``-f``, alone or last in such a bundle
    (``-Ef``), names a start path with the word after it. A ``--`` that follows
    the options is stepped over. The word reached is the start path when it does
    not begin with ``-`` and is not ``!``, ``(`` or ``)``; otherwise the command
    has no start path and searches the current folder, so the word after a test
    such as ``-type`` is never a folder.
    """
    i = 0
    while i < len(tail):
        a = tail[i]
        if a == "-D":
            i += 2
        elif a.startswith("-O") and is_digits(a[2:]):
            i += 1
        elif len(a) > 1 and a.startswith("-") and all(c in "HLPEXdsx" for c in a[1:]):
            i += 1
        elif a.startswith("-") and a.endswith("f") and all(c in "HLPEXdsx" for c in a[1:-1]):
            return tail[i + 1] if i + 1 < len(tail) else None
        else:
            break
    if i < len(tail) and tail[i] == "--":
        i += 1
    if i < len(tail) and not tail[i].startswith("-") and tail[i] not in ("!", "(", ")"):
        return tail[i]
    return None


def parse_find_query_and_path(tail: list[str]) -> tuple[str | None, str | None]:
    start = _find_start_path(tail)
    path = short_display_path(start) if start is not None else None
    query: str | None = None
    excluded = _find_excluded_tests(tail)
    for i, a in enumerate(tail):
        if a in _FIND_NAME_TESTS and i not in excluded:
            if i + 1 < len(tail):
                query = tail[i + 1]
            break
    return query, path


# ---------------------------------------------------------------------------
# Shell helpers -- formatting-helper detection (Codex ``is_small_formatting_command``)
# ---------------------------------------------------------------------------

# ``tee`` is deliberately absent: it writes its operands, so a pipeline ending
# in ``tee out.txt`` is not a formatting tail and must fall back to the raw
# command.
ALWAYS_FORMATTING = frozenset(["wc", "tr", "cut", "uniq", "column", "yes", "printf"])

# Commands ``xargs`` may fan out to and still count as a formatting tail. Every
# entry only reads its operands. Anything else (``rm``, ``mv``, ``chmod``,
# ``git``, an unknown binary) keeps the ``xargs`` segment in the pipeline, where
# it classifies as Unknown and drops the whole command to the raw fallback.
XARGS_READ_ONLY_TARGETS = frozenset(
    [
        "cat",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "wc",
        "head",
        "tail",
        "ls",
        "stat",
        "file",
        "echo",
        "sort",
        "uniq",
        "cut",
        "tr",
        "column",
        "md5sum",
        "sha256sum",
        "du",
    ]
)


def sort_writes_file(args: list[str]) -> bool:
    return any(
        a == "-o"
        or a.startswith("--output")
        or (a.startswith("-") and not a.startswith("--") and len(a) > 1 and "o" in a[1:])
        for a in args
    )


def is_plus_digits(s: str) -> bool:
    return is_digits(s[1:]) if s.startswith("+") else is_digits(s)


def rg_has_preprocessor(args: list[str]) -> bool:
    """ripgrep's exec-capable options: a preprocessor command run per file."""
    return any(
        a in ("--pre", "--pre-glob") or a.startswith("--pre=") or a.startswith("--pre-glob=")
        for a in args
    )


def xargs_subcommand(tokens: list[str]) -> list[str] | None:
    if _at(tokens, 0) != "xargs":
        return None
    i = 1
    while i < len(tokens):
        t = tokens[i]
        if t == "--":
            return tokens[i + 1 :] if len(tokens) > i + 1 else None
        if not t.startswith("-"):
            return tokens[i:]
        takes_value = t in ("-E", "-e", "-I", "-L", "-n", "-P", "-s")
        i += 2 if takes_value and len(t) == 2 else 1
    return None


def is_mutating_xargs(tokens: list[str]) -> bool:
    """True unless the ``xargs`` target is a read-only command used read-only.

    A bare ``xargs`` (implicit ``echo``) is not mutating; a target outside
    ``XARGS_READ_ONLY_TARGETS`` is, whatever its flags -- the allowlist is the
    rule, not a denylist of known-destructive names.
    """
    sub = xargs_subcommand(tokens)
    if not sub:
        return False
    head, tail = sub[0], sub[1:]
    if head not in XARGS_READ_ONLY_TARGETS:
        # No interpreter (sed, awk, perl, ruby, python, node) is ever an xargs
        # target: the program it runs is code, and this is where a title would hide it.
        return True
    if head == "rg":
        return "--replace" in tail or "-r" in tail or rg_has_preprocessor(tail)
    if head == "sort":
        return sort_writes_file(tail)
    return False


def is_small_formatting_command(tokens: list[str]) -> bool:
    if not tokens:
        return False
    cmd = tokens[0]
    if cmd in ALWAYS_FORMATTING:
        return True
    if cmd == "sort":
        return not sort_writes_file(tokens[1:])
    if cmd == "xargs":
        return not is_mutating_xargs(tokens)
    if cmd == "awk":
        return awk_is_pure_filter(tokens[1:])
    if cmd == "head":
        if len(tokens) == 1:
            return True
        if len(tokens) == 2:
            return tokens[1].startswith("-")
        if len(tokens) == 3 and tokens[1] in ("-n", "-c") and is_digits(tokens[2]):
            return True
        return False
    if cmd == "tail":
        if len(tokens) == 1:
            return True
        if len(tokens) == 2:
            return tokens[1].startswith("-")
        if len(tokens) == 3 and tokens[1] in ("-n", "-c") and is_plus_digits(tokens[2]):
            return True
        return False
    if cmd == "sed":
        return sed_is_pure_filter(tokens[1:])
    return False
