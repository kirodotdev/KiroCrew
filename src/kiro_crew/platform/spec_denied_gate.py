"""The gate's half of a KAS spec grant that holds only while Crew checks its denies.

``ToolCall.spec_denied_grant`` (:mod:`kiro_crew.platform.spec_denied_grant`)
carries grants a spec's ``deniedCommands`` / write ``deniedPaths`` held back, with
those denies. :func:`spec_denies_refusal` backs the ``spec-denies`` deny row: it refuses
a call a deny names, on every approval policy. :func:`denied_grant_applies` is
asked by the ``spec-builtin-grant`` row: it grants only a call a deny check
cleared, and treats every unknown (a command it cannot split, a target it cannot
read or resolve) as no grant, so the call asks. A ``web_fetch`` is refused only
when a plain-URL ``web_fetch.blocked`` entry definitely matches it, and granted by
a plain ``web_fetch.trusted`` URL, or by name when no blocked entry can reach it
(:func:`url_literal`, :func:`web_fetch_blocked_match`).
"""

from __future__ import annotations

import ipaddress
import ntpath
import os
import re
import string
from collections.abc import Sequence
from typing import TYPE_CHECKING
from urllib.parse import unquote, unquote_plus

from kiro_crew import platform_compat
from kiro_crew.platform import allowed_commands, allowed_paths
from kiro_crew.platform.tool_paths import edit_target_candidates, is_edit_call

if TYPE_CHECKING:
    from kiro_crew.hooks import ToolCall
    from kiro_crew.platform.spec_denied_grant import SpecDeniedGrant

#: kiro-cli's shell and write names, as :func:`gate_spec_tiers._spec_builtin_names` gives them.
_SHELL_NAMES = frozenset({"execute_bash", "execute_pwsh"})

#: How many ``deniedCommands`` entries the refusal row matches on one match budget
#: (:func:`refusal_groups`), so a longer list never leaves an entry less budget
#: than a list of this length gives it.
REFUSAL_GROUP = 64
_WRITE_NAMES = frozenset({"fs_write", "fs_append", "str_replace"})
_WEB_FETCH = "web_fetch"


def drive_relative(path: str) -> bool:
    r"""Whether *path* names a drive letter but no root (``C:x``, ``C:``); False off Windows.

    Win32 resolves such a path against that drive's own current directory, which
    need not be the session directory, so it cannot be judged by joining it to *cwd*.
    A UNC share and a device or verbatim prefix are not this shape."""
    drive, rest = os.path.splitdrive(path)
    return len(drive) == 2 and drive[1] == ":" and not rest.startswith(("\\", "/"))


def _path_denied(
    target: str, patterns: Sequence[str], cwd: str, judged: set[str] | None = None
) -> bool | None:
    r"""Whether a deny in *patterns* covers the write *target*, or ``None`` (unknown).

    Read wider than :func:`gate_spec_tiers._write_target_uncovered` reads an allowlist:
    the target is denied when ANY of its spellings (as written, normalized, or
    symlink-resolved) is covered, or covered by an entry whose directory part is
    resolved through a link. A relative target with no session directory, a target lookup
    that stalls or gives no form, and a deny's prefix lookup that stalls are each unknown
    while no spelling in hand is covered. On Windows a local-drive alias
    (``\\?\C:\...``) is also judged as its plain spelling where Win32 opens one file
    for both (:func:`paths_resolver._fold_same_file_alias`), and a spelling outside a
    verbatim ``\\?\`` or ``\??`` prefix also with its ``..`` applied and share folded
    (``\\localhost\C$\x\..\y`` as ``C:\y``) or with its names' trailing dots and spaces
    dropped, as Win32 opens it (:func:`paths_resolver._trim_windows_name_ends`). On
    Windows a name that differs from a deny only in the case of a non-ASCII letter
    is covered too, as NTFS opens one file for both (:func:`allowed_paths.deny_covered`).

    *judged* holds the spellings this judgment has already reached, so each is judged
    once: one met again is skipped, as it was not denied (a denied one ends the whole
    judgment) or is still being judged further up.
    """
    from kiro_crew.security.paths_resolver import (
        PathResolutionStalled,
        _fold_loopback_admin_share,
        _fold_same_file_alias,
        _resolved_forms_bounded,
        _trim_windows_name_ends,
    )

    seen = {target} if judged is None else judged

    def denied(alias: str) -> bool:
        if alias in seen:
            return False
        seen.add(alias)
        return _path_denied(alias, patterns, cwd, seen) is True

    expanded = os.path.expanduser(target)
    plain = _fold_same_file_alias(expanded)
    if plain != expanded and denied(plain):
        return True
    normal = os.path.normpath(expanded)  # Win32 resolves ``..`` before it trims
    device = expanded[:4].replace("/", "\\") in ("\\\\.\\", "\\\\?\\")
    if device and _fold_loopback_admin_share(normal) != normal:
        normal = expanded  # the share fold applies a device form's ``..`` as Win32 does
    trimmed = _trim_windows_name_ends(normal)
    if trimmed != normal and not expanded.startswith(("\\\\?\\", "\\??")) and denied(trimmed):
        return True
    # Joined before the fold below, so a loopback-share cwd is folded too. Not before
    # the fold and trim above: Python 3.13 reads ``\??\C:\x`` as relative, and joining
    # breaks it; the cwd's names are judged as written; ``C:..\x`` is absolute only once
    # trimmed. A device form (``\\.\``, ``//?/``) is folded as written: the fold applies its
    # ``..`` as Win32 does, where ``normpath`` pins its prefix (``\\.\C:\..\UNC\h``).
    if drive_relative(expanded):  # its drive's own current directory need not be *cwd*
        return True if os.path.isabs(cwd) and denied(os.path.join(cwd, expanded)) else None
    if not os.path.isabs(expanded):
        if not os.path.isabs(cwd):
            return None
        expanded = os.path.join(cwd, expanded)
    normal = os.path.normpath(expanded)  # Win32 resolves ``..`` before it folds
    verbatim = expanded.startswith(("\\\\?\\", "\\??"))
    device = expanded[:4].replace("/", "\\") in ("\\\\.\\", "\\\\?\\")
    spelled = expanded if device else normal
    looped = _fold_loopback_admin_share(spelled)
    if looped != spelled and not verbatim and denied(looped):
        return True
    forms = [os.path.normpath(expanded)]
    every: list[str] = list(patterns)

    def covered() -> bool:
        return any(allowed_paths.deny_covered(every, form) for form in forms)

    try:
        resolved = _resolved_forms_bounded(expanded, long_names=True)
    except PathResolutionStalled:
        return covered() or None
    if not resolved:
        return covered() or None
    forms.extend(sorted(resolved))
    for pattern in patterns:
        prefix = allowed_paths.literal_prefix_dir(pattern)
        try:
            reals = _resolved_forms_bounded(prefix, long_names=True)
        except PathResolutionStalled:
            return covered() or None
        rest = pattern[len(prefix) :].lstrip("/")
        for real in reals:
            real = allowed_paths.to_glob_path(real)
            if real == prefix or not allowed_paths.is_absolute(real):
                continue
            twin = allowed_paths.anchor(allowed_paths.join(real, rest) if rest else real, "", "")
            if twin is not None:
                every.append(twin)
            # ``anchor`` folds a share's leading ``//`` (``//srv/share`` -> ``/srv/share``),
            # which no resolved Windows path starts with, so the share spelling is kept too.
            if twin and platform_compat.IS_WINDOWS and real.startswith("//") and twin[1:2] != "/":
                every.append("/" + twin)
    return covered()


def _write_denied(call: ToolCall, grant: SpecDeniedGrant) -> bool | None:
    """Whether a write deny covers any target of *call*, or ``None`` (unknown)."""
    candidates = edit_target_candidates(call.raw_params, call.diff_path, tool_kind=call.kind)
    if candidates.truncated or candidates.unanchored or not candidates:
        return None
    answers = [_path_denied(t, grant.denied_write_paths, grant.cwd) for t in candidates]
    if any(a is True for a in answers):
        return True
    return None if any(a is None for a in answers) else False


def _is_write(call: ToolCall, names: tuple[str, ...]) -> bool:
    return is_edit_call(call.kind, call.diff_path) or bool(_WRITE_NAMES.intersection(names))


def shell_denies_match(patterns: tuple[str, ...], command: str | None) -> bool | None:
    r"""The refusal row's shell judgement: match, definite no-match, or unknown.

    Two readings, and a match in either refuses. Each command of a plain chain
    (``allowed_commands.chain_commands``) is read on its own, whole or by a leading
    piece that ends at a word, once the plain redirects the grant check takes off
    are off (``allowed_commands.split_redirects``, as ``chain_matches_all`` applies
    it), so ``yes > out.log 2>&1`` is judged as ``yes``; what a redirect opens is
    not judged here (``platform.redirect_floor`` does that). And the whole line is
    read as kiro-cli reads it, each entry anchored at both ends, so
    ``.*touch\s+x.*`` names ``(touch x)``, ``echo $(touch x)`` and
    ``mkdir a > touch x``, and ``ls\s.*touch`` names ``ls x; touch y``, while
    ``yes`` names neither ``yes $(x)`` nor ``(yes)``.

    A definite no-match needs both readings to be one. The pieces are unknown for
    a command a redirect came off, any other redirect, a command that does not
    split into plain commands, and a chain holding ``#`` or ``[[`` (either can
    change which pieces execute); the whole line is unknown once the match budget
    is spent, past ``allowed_commands.MAX_COMMAND_LENGTH``, or for a non-ASCII
    command against an entry read in ASCII. One plain command with nothing taken
    off is read once: its one piece is its whole line.
    """
    split = allowed_commands.split_redirects(command)
    rest = None if split is None else split[0]
    pieces = allowed_commands.chain_commands(rest)
    if pieces == (command,):
        return spec_denied_match(patterns, command, word_bounded=True)
    by_piece = _pieces_denied(patterns, command, rest, pieces)
    if by_piece is True:
        return True
    whole = spec_denied_match(patterns, command, whole_line=True)
    if whole is True:
        return True
    return False if by_piece is False and whole is False else None


def _pieces_denied(
    patterns: tuple[str, ...],
    command: str | None,
    rest: str | None,
    pieces: tuple[str, ...] | None,
) -> bool | None:
    """:func:`shell_denies_match`'s per-command reading of *pieces*, the plain
    commands *rest* (*command* with its plain redirects off) chains. A match wins
    over an unknown piece."""
    if not pieces or (len(pieces) > 1 and ("#" in str(command) or "[[" in str(command))):
        return None
    unknown = rest != command
    for piece in pieces:
        answer = spec_denied_match(patterns, piece, word_bounded=True)
        if answer is True:
            return True
        unknown = unknown or answer is None
    return None if unknown else False


def spec_denied_match(
    patterns: Sequence[str],
    command: object,
    *,
    word_bounded: bool = False,
    whole_line: bool = False,
) -> bool | None:
    """``allowed_commands.denied_match`` over every :func:`deny_readings` of
    *command*, all on one match budget and, on Windows, each reading's first word
    matched without ASCII case: True when a reading that is not doubtful matches,
    else unknown when one is unknown (the shared budget spent included) or a
    doubtful one matches. With *whole_line*, each reading is read whole instead,
    a chain or substitution included (``allowed_commands.denied_text_match`` with
    ``whole_only``)."""
    budget, unknown = allowed_commands.match_budget(), False
    readings, doubtful = _readings(command)
    for reading in readings:
        if whole_line:
            answer = allowed_commands.denied_text_match(
                patterns,
                reading,
                whole_only=True,
                budget=budget,
                fold_first_word=platform_compat.IS_WINDOWS,
            )
        else:
            answer = allowed_commands.denied_match(
                patterns,
                reading,
                word_bounded=word_bounded,
                budget=budget,
                fold_first_word=platform_compat.IS_WINDOWS,
            )
        if answer and reading not in doubtful:
            return True
        unknown = unknown or answer is not False
    return None if unknown else False


#: ``cmd /c`` lines :func:`deny_readings` reads one inside another; each costs the
#: deny check further readings of the command (two for a quoted line, each read on).
_MAX_CMD_LINES = 3

#: The quotes :func:`deny_readings` takes off a ``cmd`` line or a program word:
#: PowerShell hands a single-quoted argument to ``cmd`` in double quotes.
_QUOTES = ('"', "'")

_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def deny_readings(command: object) -> tuple[object, ...]:
    """*command* as written, and on Windows the spellings of it a ``deniedCommands``
    entry is also read against: its first word (:func:`_first_word`) cut to its
    file name and ASCII lower-cased, read without an ``.exe``, ``.cmd`` or ``.bat``
    suffix and with it (``C:\\Git\\cmd\\Git.EXE push`` reads ``git push`` and
    ``git.exe push``; an empty file name, as in ``cd\\``, adds none), and for a ``cmd``
    with ``/c`` or ``/k`` the line it runs as written, read the same way. A line
    that opens with a double or single quote is also read with that quote and its
    last one taken off and the spaces after it skipped, as ``cmd`` does
    (``cmd /c "Git.EXE push"`` and ``cmd /c ' Git.EXE push'`` read ``git push``).
    Arguments stay as written, and the reading as written always comes first. A
    ``cmd`` line deeper than :data:`_MAX_CMD_LINES` adds ``None``, a reading no
    check can judge, so the answer is unknown and the command is never granted.
    A text quoted whole with a space in it is also read as one program path with
    nothing after it (``"C:\\Program Files\\Git\\cmd\\git.exe"`` reads ``git`` and
    ``git.exe``) when its file name holds no space; ``cmd`` may run it as a line
    instead, so that reading is doubtful: its match leaves the answer unknown."""
    return _readings(command)[0]


def _readings(command: object) -> tuple[tuple[object, ...], frozenset[object]]:
    """:func:`deny_readings` of *command*, and those of them only a doubtful
    program-path reading gave."""
    if not platform_compat.IS_WINDOWS or not isinstance(command, str):
        return (command,), frozenset()
    from kiro_crew.security.argv_rules import _cmd_line_args

    readings: list[object] = [command]
    doubtful: list[str] = []
    todo = [(command, 0)]
    while todo:
        text, depth = todo.pop()
        word, rest = _first_word(text)
        names = _program_names(word)
        readings.extend(each + rest for each in names)
        path = _quoted_whole(text)
        if path is not None and " " not in ntpath.basename(path):
            doubtful.extend(_program_names(path))
        words = rest.split()
        line = _cmd_line_args(words) if names[:1] == ("cmd",) else None
        if not line:
            continue
        if depth == _MAX_CMD_LINES:
            readings.append(None)
            continue
        end = 0
        for each in words[: len(words) - len(line) + 1]:
            end = rest.index(each, end) + len(each)
        runs = [rest[end - len(line[0]) :]]
        quote = runs[0][:1]
        if quote in _QUOTES:
            last = runs[0].rfind(quote)
            unquoted = (runs[0][1:last] + runs[0][last + 1 :]).lstrip(" ")
            runs += [unquoted] if unquoted else []
        readings.extend(runs)
        todo.extend((run, depth + 1) for run in runs)
    return tuple(dict.fromkeys(readings + doubtful)), frozenset(doubtful).difference(readings)


def _program_names(word: str) -> tuple[str, ...]:
    """*word*'s file name, ASCII lower-cased, without an ``.exe``, ``.cmd`` or
    ``.bat`` suffix and with it; none for an empty file name."""
    from kiro_crew.security.shell_normalizer import _strip_win_program_suffix

    file_name = ntpath.basename(word).translate(_ASCII_LOWER)
    name = _strip_win_program_suffix(file_name)
    return tuple(each for each in dict.fromkeys((name, file_name)) if each)


def _quoted_whole(text: str) -> str | None:
    """The inside of *text* when it is quoted whole (its first closing quote is its
    last character) with a space in it, else ``None``."""
    quote = text[:1]
    if quote in _QUOTES and text.find(quote, 1) == len(text) - 1 and " " in text:
        return text[1:-1]
    return None


def _first_word(text: str) -> tuple[str, str]:
    """*text*'s first word and the rest after it: a first word in double or single
    quotes (a quoted program path) without its quotes when a space follows them, or
    when they close the text and hold no space. A text quoted whole with a space in
    it is never one program path here; :func:`deny_readings` also reads it with its
    quotes off as a ``cmd`` line, and as a doubtful program path."""
    quote = text[:1]
    if quote in _QUOTES:
        end = text.find(quote, 1)
        after = text[end + 1 : end + 2]
        if end > 0 and (after == " " or not after and " " not in text[1:end]):
            return text[1:end], text[end + 1 :]
    word, space, rest = text.partition(" ")
    return word, space + rest


def refusable_deny(raw: object) -> bool:
    """Whether the refusal row can refuse what the ``deniedCommands`` entry *raw*
    names (``kas_spec_denies._refusable_deny`` says why): Crew reads it as wide as
    kiro-cli and it writes no ``allowed_commands.UNGRANTABLE_COMMAND_CHARS``."""
    pattern = allowed_commands.parse_deny(raw)
    return pattern is not None and not pattern.writes_ungrantable


def refusal_groups(denied: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """The groups of *denied* the refusal row matches, each on a budget of its own.

    A list of :data:`REFUSAL_GROUP` entries or fewer is one group, in written
    order. A longer one is three: its first entries as written, its first
    :func:`refusable_deny` entries (the ones refused on their own when KAS misses
    an entry, ``kas_spec_denies.uncarried_denied_commands``), and the rest. Each
    entry a shorter list refused is then matched among at most as many entries,
    in the same order, so the extra entries never spend its budget."""
    if len(denied) <= REFUSAL_GROUP:
        return (denied,)
    refusable = tuple(raw for raw in denied if refusable_deny(raw))[:REFUSAL_GROUP]
    groups = (denied[:REFUSAL_GROUP], refusable, denied[REFUSAL_GROUP:])
    return tuple(group for group in groups if group)


def spec_denies_refusal(call: ToolCall, names: tuple[str, ...]) -> str | None:
    """Why the ``spec-denies`` row refuses *call*, or ``None``: its spec's checked
    ``deniedCommands`` or write ``deniedPaths`` names it. A ``deny_policy``: the
    refusal is the spec's state, as for ``spec-shell-allowlist``.

    A command is refused when a deny matches its whole line, as kiro-cli reads
    it, or one command of the plain chain it splits into
    (:func:`shell_denies_match`). A command that does not split
    (``allowed_commands.chain_commands``: a quote, a backslash, a non-ASCII
    character, PowerShell's ``--%``, ``#`` or ``[[`` in a chain, any other
    redirect, ``$(...)``, a backtick) is refused only when a deny matches it whole,
    and one the judge cannot finish is not refused here."""
    grant = call.spec_denied_grant
    if grant is None or call.mcp_server:
        return None
    prefix = "Blocked by this agent's spec: "
    if grant.denied_commands and call.is_shell and _SHELL_NAMES.intersection(names):
        groups = refusal_groups(grant.denied_commands)
        if any(shell_denies_match(group, call.command) is True for group in groups):
            return prefix + "the command matches its deniedCommands"
    if grant.denied_write_paths and _is_write(call, names):
        if _write_denied(call, grant) is True:
            return prefix + "the write target is in its deniedPaths"
    if grant.web_fetch_blocked and _WEB_FETCH in names:
        if web_fetch_blocked_match(call, grant) is True:
            return prefix + "the URL matches its web_fetch.blocked"
    return None


#: Characters that make a kiro-cli regex more than a literal.
_URL_REGEX_SYNTAX = frozenset(".^$*+?()[]{}|\\")


def url_literal(raw: object) -> tuple[str, bool] | None:
    """A ``web_fetch.blocked`` / ``trusted`` entry as ``(literal, is_prefix)``, or
    ``None`` when it is not a plain URL or a plain URL followed by ``.*``.

    kiro-cli anchors an entry with ``^`` and ``$`` unless it already starts or ends
    with one, then matches the whole URL. Read here with string work only, never
    as a regex: an optional leading ``^`` or ``\\A``, an optional trailing ``$`` or
    ``\\z``, then literal characters (a backslash before ASCII punctuation is that
    character), and at most a final ``.*``. ``\\<`` / ``\\>`` (word boundaries in
    Rust) and a trailing ``\\$`` (which kiro-cli leaves unanchored) are refused.
    """
    if not isinstance(raw, str) or not raw:
        return None
    body = raw.removeprefix("\\A") if raw.startswith("\\A") else raw.removeprefix("^")
    if body.endswith("\\$"):
        return None
    if body.endswith("\\z") and not body.endswith("\\\\z"):
        body = body[:-2]
    elif body.endswith("$"):
        body = body[:-1]
    prefix = body.endswith(".*") and not body.endswith("\\.*")
    if prefix:
        body = body[:-2]
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            nxt = body[i + 1] if i + 1 < len(body) else ""
            if not (nxt.isascii() and not nxt.isalnum() and nxt.isprintable()) or nxt in "<> ":
                return None
            out.append(nxt)
            i += 2
        elif ch in _URL_REGEX_SYNTAX:
            return None
        else:
            out.append(ch)
            i += 1
    return "".join(out), prefix


def _url_matches(entry: tuple[str, bool], url: str) -> bool:
    literal, prefix = entry
    return url.startswith(literal) if prefix else url == literal


_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")
_HEX = frozenset(string.hexdigits)
_HOST_NAME = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*")
_DEFAULT_PORTS = {"http": "80", "https": "443"}
_URL_SEP = "/"  # a URL path separator, never a file path one


#: How a server may read a run of ``/`` in the path: kept, collapsed before dot
#: segments are removed, or collapsed after (the fetch client removes them first).
_COLLAPSE_MODES = ("", "before", "after")


def canonical_url(text: str, *, prefix: bool = False, collapse: str = "") -> str | None:
    """*text* as an ``http(s)`` fetch resolves it, or ``None`` when that is unsure.

    Lower-case scheme and host, no trailing host dot, no default port, ``%XX`` of an
    unreserved character decoded (other escapes upper-cased), dot segments removed,
    an empty path read as ``/``, no fragment. With *collapse* ``"before"`` or
    ``"after"``, runs of ``/`` in the path are read as one before or after dot
    segments are removed, as a server that collapses them may read it. Refused:
    userinfo, non-ASCII, whitespace, a backslash, a bad escape or port, a numeric
    host that is not a plain dotted quad, and (outside *prefix*) a ``[...]`` address
    literal. With *prefix*, *text* is the start of a URL (a ``blocked`` entry before
    its ``.*``); its form may only be wider, so a cut escape or a final ``.``/``..``
    segment is refused rather than guessed, and a cut decimal host (``http://10.``)
    is kept as written.
    """
    if not text.isascii() or any(ch <= " " or ch in "\\\x7f" for ch in text):
        return None
    scheme, sep, rest = text.partition("://")
    scheme = scheme.lower()
    if not sep or scheme not in _DEFAULT_PORTS:
        return None
    cut = min((i for i in map(rest.find, "/?#") if i >= 0), default=len(rest))
    authority, tail = rest[:cut], rest[cut:]
    if "@" in authority or "%" in authority:
        return None
    if authority.startswith("["):
        # An address literal is never granted; a blocked one is compared in its
        # compressed form.
        inner, close, port = authority[1:].partition("]")
        if not prefix or not close or (port and not port.startswith(":")):
            return None
        try:
            host = f"[{ipaddress.IPv6Address(inner).compressed}]"
        except ValueError:
            return None
        port = port[1:]
    else:
        host, _, port = authority.partition(":")
        host = host.lower().removesuffix(".")
        if not _HOST_NAME.fullmatch(host) and not (prefix and host == ""):
            return None
        last = host.rsplit(".", 1)[-1]
        if last.isdigit() or last.startswith("0x"):
            # A cut prefix host with fewer than four parts (`http://127.1`) can be
            # a short address spelling as well as the start of a longer one.
            whole = not prefix or cut < len(rest)
            if not whole and host.count(".") != 3:
                # The written start of a decimal dotted quad that ends on a dot
                # (`http://10.`) still names every granted URL under it: a granted
                # numeric host is a plain quad. Without the dot (`http://127.1`) it
                # may be a whole short spelling; an octal or hex label names
                # another address.
                labels = authority.removesuffix(".").split(".")
                if (
                    port
                    or not authority.endswith(".")
                    or not all(lab.isdigit() and str(int(lab)) == lab for lab in labels)
                ):
                    return None
                return f"{scheme}://{authority}"
            try:
                if str(ipaddress.IPv4Address(host)) != host:
                    return None
            except ValueError:
                return None
    if port and not (port.isdigit() and int(port) <= 65535):
        return None
    port = str(int(port)) if port else ""
    netloc = host if port in ("", _DEFAULT_PORTS[scheme]) else f"{host}:{port}"
    tail = tail.partition("#")[0]  # a fetch never sends the fragment
    out: list[str] = []
    i = 0
    while i < len(tail):
        if tail[i] != "%":
            out.append(tail[i])
            i += 1
            continue
        code = tail[i + 1 : i + 3]
        if len(code) != 2 or not _HEX.issuperset(code):
            return None
        ch = chr(int(code, 16))
        out.append(ch if ch in _UNRESERVED else "%" + code.upper())
        i += 3
    tail = "".join(out)
    end = tail.find("?") if "?" in tail else len(tail)
    path, after = tail[:end], tail[end:]
    if collapse == "before":
        path = re.sub("/{2,}", "/", path)
    segments = path.split(_URL_SEP)[1:]
    if prefix and not after and segments and segments[-1] in (".", ".."):
        return None
    kept: list[str] = []
    for seg in segments:
        if seg == "..":
            if kept:
                kept.pop()
        elif seg != ".":
            kept.append(seg)
    if segments and segments[-1] in (".", ".."):
        kept.append("")
    if path or not prefix or after:
        path = "/" + "/".join(kept)
    if collapse == "after":
        path = re.sub("/{2,}", "/", path)
    return f"{scheme}://{netloc}{path}{after}"


def _blocked_hits(entry: tuple[str, bool] | None, urls: Sequence[str]) -> bool:
    """Whether a ``blocked`` entry withholds the grant: unread, or matching any of
    the URL's *urls* forms, read as written or canonical (with or without empty
    path segments collapsed)."""
    if entry is None:
        return True
    literal, prefix = entry
    scheme, sep, _ = literal.partition("://")
    if sep and scheme.lower() not in _DEFAULT_PORTS:
        return False  # another scheme's entry never names an http(s) URL
    forms = [canonical_url(literal, prefix=prefix, collapse=c) for c in _COLLAPSE_MODES]
    read = [form for form in forms if form is not None]
    if len(read) != len(_COLLAPSE_MODES):
        return True
    literals = [literal, *read, *(text for form in read for text in _query_decoded(form))]
    return any(_url_matches((lit, prefix), u) for lit in literals for u in urls)


def _escape_unsafe(canonical: str) -> bool:
    """Whether a canonical URL keeps an escape a server may read as another URL:
    any escape in the path (``%2F``), one of a non-ASCII byte anywhere, or an
    escaped ``%`` (``%2573``, which a second decode reads as ``s``)."""
    path = canonical.partition("?")[0]
    codes = [int(code[:2], 16) for code in canonical.split("%")[1:]]
    return "%" in path or any(code >= 0x80 or code == 0x25 for code in codes)


def _query_decoded(canonical: str) -> tuple[str, ...]:
    """*canonical* with its query fully unescaped, as a server's query parser reads
    it (``+`` kept, and ``+`` read as a space); a URL and a ``blocked`` entry are both
    compared in these forms too, so they can only withhold a grant."""
    head, sep, query = canonical.partition("?")
    if not sep:
        return ()
    return tuple(f"{head}{sep}{decode(query)}" for decode in (unquote, unquote_plus))


def _fetch_url(call: ToolCall) -> str | None:
    """The ``web_fetch`` call's ``url`` as written, or ``None`` when it is not a
    non-empty string."""
    url = call.raw_params.get("url") if isinstance(call.raw_params, dict) else None
    return url if isinstance(url, str) and url else None


def _clear_forms(url: str) -> tuple[list[str], list[str]] | None:
    """``(canonical forms, every form)`` of *url* a ``blocked`` entry is compared
    with, or ``None`` when the URL is unsure: a control character (Rust's ``.`` does
    not match a newline), no canonical form in some collapse mode, or an escape
    :func:`_escape_unsafe` names. *every form* is the URL as written, its canonical
    forms and their query-decoded forms."""
    if any(ch < " " or ch == "\x7f" for ch in url):
        return None
    canonicals = [canonical_url(url, collapse=c) for c in _COLLAPSE_MODES]
    if any(form is None or _escape_unsafe(form) for form in canonicals):
        return None
    forms = [form for form in canonicals if form is not None]
    return forms, [url, *forms, *(text for form in forms for text in _query_decoded(form))]


def _kiro_cli_matches(entry: tuple[str, bool], url: str) -> bool:
    """kiro-cli's own anchored, case-sensitive whole-URL test of one entry: a
    prefix entry's ``.*`` does not cross a newline."""
    literal, prefix = entry
    if prefix:
        return url.startswith(literal) and "\n" not in url[len(literal) :]
    return url == literal


def _definitely_blocked(entry: tuple[str, bool], url: str) -> bool:
    """Whether the read ``blocked`` *entry* matches *url* as kiro-cli reads it, or in
    the single canonical form of both with no ``/`` collapse. An entry with a ``#``,
    or a prefix cut before its path (``https://evil\\..*``), is compared as written
    only: its canonical form drops the fragment, a trailing host dot or a default
    port, so it would name more URLs than the entry does."""
    if _kiro_cli_matches(entry, url):
        return True
    literal, prefix = entry
    if "#" in literal or (prefix and _URL_SEP not in literal.partition("://")[2]):
        return False
    form = canonical_url(literal, prefix=prefix, collapse="")
    target = canonical_url(url, collapse="")
    return form is not None and target is not None and _url_matches((form, prefix), target)


def web_fetch_blocked_match(call: ToolCall, grant: SpecDeniedGrant) -> bool | None:
    """The one judge of a ``web_fetch`` against the record's ``blocked`` entries.

    ``True`` (the ``spec-denies`` row refuses): an entry :func:`url_literal` reads
    matches the URL by :func:`_definitely_blocked`. ``False`` (clear, so the by-name
    grant may answer): the URL has every :func:`_clear_forms` form and no entry hits
    it in any of them (:func:`_blocked_hits`, which counts an unsure entry as a hit).
    ``None`` otherwise: the call keeps asking. The collapse modes, the
    query-decoded forms and an entry with no canonical form only ever withhold."""
    url = _fetch_url(call)
    if url is None:
        return None
    blocked = [url_literal(raw) for raw in grant.web_fetch_blocked]
    if any(entry is not None and _definitely_blocked(entry, url) for entry in blocked):
        return True
    read = _clear_forms(url)
    named = [entry for entry in blocked if entry is None or _may_start_http_url(entry)]
    if read is None or any(_blocked_hits(entry, read[1]) for entry in named):
        return None
    return False


def _may_start_http_url(entry: tuple[str, bool]) -> bool:
    """Whether a read ``blocked`` entry can match an ``http(s)`` URL at all: one with
    no ``://`` (a host entry KAS already denies) only when it is a prefix of one."""
    literal, prefix = entry
    if "://" in literal:
        return True
    low = literal.lower()
    return prefix and ("http://".startswith(low) or "https://".startswith(low))


def _web_fetch_granted(call: ToolCall, grant: SpecDeniedGrant) -> bool:
    """Whether a ``web_fetch`` call is granted: only by a ``trusted`` entry that is a
    plain URL (equal) or a plain URL plus ``.*`` (prefix), with every ``blocked``
    entry of that shape and not matching. Anything else keeps the prompt KAS asked
    for. A URL with a control character is never granted: Rust's ``.`` does not
    match a newline, so a prefix test would read the entry wider than kiro-cli.

    The URL is also compared in its :func:`canonical_url` form, so a spelling the
    fetch resolves elsewhere (an escape, a case, a default port, a dot segment,
    userinfo) neither slips past ``blocked`` nor reaches out of ``trusted``. An empty
    path segment is read each way a server may read it (kept, or collapsed before
    or after dot segments), and the
    query also fully unescaped for ``blocked``. A URL with no canonical form, or one
    that keeps an escape :func:`_escape_unsafe` names, is never granted."""
    if not grant.web_fetch_blocked_complete or not grant.web_fetch_trusted:
        return False
    url = _fetch_url(call)
    read = _clear_forms(url) if url is not None else None
    if url is None or read is None:
        return False
    forms, seen = read
    blocked = [url_literal(raw) for raw in grant.web_fetch_blocked]
    trusted = [url_literal(raw) for raw in grant.web_fetch_trusted]
    if any(_blocked_hits(entry, seen) for entry in blocked):
        return False
    return any(
        entry is not None
        and _url_matches(entry, url)
        and (
            not entry[1]
            or all(
                _canonical_prefix_holds(entry[0], form, collapse)
                for form, collapse in zip(forms, _COLLAPSE_MODES, strict=True)
            )
        )
        for entry in trusted
    )


def _canonical_prefix_holds(literal: str, canonical: str, collapse: str = "") -> bool:
    """Whether a ``trusted`` prefix still holds for the canonical URL (read with the
    same *collapse*); a prefix cut before ``://`` (``.*``, ``http``) is compared as
    written."""
    form = canonical_url(literal, prefix=True, collapse=collapse) if "://" in literal else literal
    if form is not None and form.endswith(".") and "/" not in form.partition("://")[2]:
        return False  # a cut host (`http://10.`) also starts a DNS name
    return form is not None and canonical.startswith(form)


def _asked_may_cover(grant: SpecDeniedGrant, command: object) -> bool:
    """Whether a scoped shell rule *grant* lifted may cover *command*: one of its
    ``match`` patterns may match it (``denied_match``; unknown counts) and, for a
    rule with an ``exclude``, none of those patterns matches the plain command whole.
    A command that is not plain may be covered by any of them."""
    rules = grant.asked_rules
    if grant.asked_commands:
        rules = ((grant.asked_commands, ()), *rules)
    for match, exclude in rules:
        if allowed_commands.denied_match(match, command) is False:
            continue
        if not (
            isinstance(command, str)
            and allowed_commands.plain_command(command)
            and allowed_commands.matches_any(exclude, command)
        ):
            return True
    return False


def denied_grant_applies(call: ToolCall, names: tuple[str, ...]) -> bool:
    """Whether *call*'s ``spec_denied_grant`` grants it: a name it lifted (or a
    command one of its ``allowedCommands`` matches), and every deny that applies to
    the call checked and clear. Anything unknown answers False."""
    grant = call.spec_denied_grant
    if grant is None or call.mcp_server:
        return False
    shell = call.is_shell and bool(_SHELL_NAMES.intersection(names))
    by_name = bool(grant.builtins.intersection(names))
    if _WEB_FETCH in names:
        # By name only when the URL is clear of every blocked entry, so only when
        # the record carries them all; the projection lifts it only where its asks
        # alone held the fetch back.
        return _web_fetch_granted(call, grant) or (
            _WEB_FETCH in grant.builtins
            and grant.web_fetch_blocked_complete
            and web_fetch_blocked_match(call, grant) is False
        )
    by_command = (
        shell
        and allowed_commands.plain_command(call.command)
        and allowed_commands.matches_any(grant.commands, str(call.command))
    )
    if not (by_name or by_command):
        return False
    if _SHELL_NAMES.intersection(names) and not shell:
        return False
    if shell and grant.denied_commands:
        if spec_denied_match(grant.denied_commands, call.command) is not False:
            return False
    if shell and (grant.asked_commands or grant.asked_rules):
        # A scoped shell ask: only a command KAS matched to no rule on this request,
        # and none of the asked rules may cover, is answered; the rest keep the prompt.
        if call.command != grant.kas_unmatched or _asked_may_cover(grant, call.command):
            return False
    if _is_write(call, names) and grant.denied_write_paths:
        if _write_denied(call, grant) is not False:
            return False
    return True
