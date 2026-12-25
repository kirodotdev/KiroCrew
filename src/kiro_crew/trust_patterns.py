"""Shared command-scoped trust parsing and matching.

This module is deliberately outside ``dashboard``.  A trust grant is an
authorization decision, so chat, channels, and any future approval surface must
derive and enforce its scope with the same command-shaped helpers rather than
reaching into a UI runner or synthesizing display titles.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from typing import NamedTuple

logger = logging.getLogger(__name__)

#: Built-in file-write tools whose one target path is the whole scope of a path
#: grant ("trust this tool on this file"). KAS's ids; kiro-cli's ``fs_write``
#: shares the name and shape. Its other arguments (the text written) are not part
#: of the grant: the person trusts the tool to change that one file.
#: shortcut: writes only, because KAS's ``read_file`` resolves a path that does
#: not exist to a near spelling of it, so a read grant could reach another file;
#: add reads when Crew can see the path KAS resolved.
PATH_TRUST_TOOLS = frozenset({"fs_write", "fs_append", "str_replace", "delete_file"})

ENV_ASSIGNMENT_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*=")

# The longest a timed command-scoped grant may last. "For the rest of today"
# is the widest timed choice the approval card offers, so a day bounds every
# honest request; a longer one is refused rather than clamped.
MAX_TIMED_GRANT_SECONDS = 24 * 60 * 60

#: Every browser host trust key starts with this (:mod:`kiro_crew.browser_host_trust`).
#: Host keys and every other key are two namespaces: neither matches a pattern of the other.
HOST_TRUST_KEY_PREFIX = "browser-trust:v1:"
#: Every MCP tool key and every one-file key starts with one of these two
#: (:func:`canonical_non_shell_trust_key`, :func:`path_trust_key`).
_MCP_TRUST_KEY_PREFIX = "mcp-trust:v1:"
_PATH_TRUST_KEY_PREFIX = "path-trust:v1:"
#: The prefix of every key built for a call that is not a shell command. A shell
#: command that spells one gets no key (:func:`approval_command`).
_RESERVED_KEY_PREFIXES = (HOST_TRUST_KEY_PREFIX, _MCP_TRUST_KEY_PREFIX, _PATH_TRUST_KEY_PREFIX)

_REDIRECT_PLACEHOLDER = "\x00REDIR\x00"
_REDIRECT_RE = re.compile(r"[0-9]*>&[0-9]*|&>>?")
# The blanks around a separator are bash's own: space and tab. `\s` would also
# eat U+00A0, `\r`, `\v` and `\f`, which bash keeps as part of the next or
# previous word, so a segment would read differently from what bash runs.
_COMMAND_SPLIT_RE = re.compile(r"[ \t]*(?:\|\||&&|;|&|\n|\|)[ \t]*")
_GRANT_SPLIT_RE = re.compile(r"\s*(?:\|\||&&|;|\|)\s*")
_COMMAND_SUBSTITUTION_RE = re.compile(r"\$\(|`|<\(|>\(")
#: U+2018 to U+201E: PowerShell reads these as quotes, the splitter as text.
_POWERSHELL_TYPOGRAPHIC_QUOTES = frozenset("\u2018\u2019\u201a\u201b\u201c\u201d\u201e")


def extract_bash_command(tool_input: str) -> str:
    """Extract the command string from shell ``tool_input`` (JSON or raw)."""
    try:
        data = json.loads(tool_input)
        if isinstance(data, dict):
            command = data.get("command", "")
            return command if isinstance(command, str) else ""
    except (json.JSONDecodeError, TypeError):
        pass
    return tool_input if isinstance(tool_input, str) else ""


def canonical_non_shell_tool(mcp_server_name: str, tool_name: str) -> str:
    """Return the ACP-compatible MCP display identity, or ``""`` on a miss.

    Both values originate in the preceding ``tool_call`` frame's
    ``_meta.kiro`` object and are recovered by ``toolCallId`` for the later
    permission frame.  A display title is deliberately not accepted here: it
    may be model-authored and two different tools may reuse the same prose.

    This wire-shaped value is intentionally DISPLAY ONLY.  ``__`` can occur in
    either component, so concatenating the pair this way is not injective and
    must never be stored or matched as durable trust authority.
    """
    if not mcp_server_name or not tool_name:
        return ""
    return f"mcp__{mcp_server_name}__{tool_name}"


def _trust_identity_component(value: str) -> str:
    """Encode one identity component for case-insensitive durable matching.

    ``matches_trusted_pattern`` compares with ``str.lower()``.
    Normalize with that exact operation before encoding (not ``casefold()``,
    which would silently widen the established equivalence classes), then use
    UTF-8 ``surrogatepass`` + lowercase hex.  Hex contains no delimiter, shell
    separator, or fnmatch metacharacter and remains stable under another
    ``lower()`` in the matcher.
    """
    return value.lower().encode("utf-8", "surrogatepass").hex()


def canonical_non_shell_trust_key(mcp_server_name: str, tool_name: str) -> str:
    """Return an unambiguous internal durable-trust key for one MCP tool.

    The versioned, component-encoded form is injective after the existing
    case-insensitive normalization.  In particular, ``("github",
    "repo__delete")`` cannot collide with ``("github__repo", "delete")`` as
    both did in the display/wire form ``mcp__github__repo__delete``.
    """
    if not mcp_server_name or not tool_name:
        return ""
    server = _trust_identity_component(mcp_server_name)
    tool = _trust_identity_component(tool_name)
    return f"{_MCP_TRUST_KEY_PREFIX}{server}:{tool}"


def path_trust_target(tool_name: str, mcp_server_name: str, raw_tool_params: object) -> str:
    """The one file a path grant for this call may name, or ``""`` when none may.

    Only a built-in on :data:`PATH_TRUST_TOOLS` (no MCP server) whose arguments
    name exactly ONE path, absolute and already in normal form, so the grant names
    the same string the card shows and the tool opens. Anything else -- a relative
    path, ``..`` or a doubled separator, two paths, a scan that hit its cap -- gets
    no path grant, and the call keeps asking.
    """
    if mcp_server_name or tool_name not in PATH_TRUST_TOOLS:
        logger.debug("path grant withheld: reason=not_builtin")
        return ""
    if not isinstance(raw_tool_params, dict):
        logger.debug("path grant withheld: reason=no_dict")
        return ""
    # Imported here: kiro_crew.platform's package import reaches
    # kiro_crew.security, which imports this module, so a top-level import
    # breaks a first import of this module.
    from kiro_crew.platform.tool_paths import target_paths

    paths = target_paths(raw_tool_params)
    if paths.truncated or len(paths) != 1:
        logger.debug("path grant withheld: reason=not_one_path")
        return ""
    path = paths[0]
    # Each decline records its reason and booleans only, never the path: path
    # text can carry project and customer names.
    if not os.path.isabs(path):
        logger.debug("path grant withheld: reason=not_absolute")
        return ""
    normal = os.path.normpath(path)
    if normal != path:
        logger.debug(
            "path grant withheld: reason=not_normal_form differs_only_by_separator=%s",
            normal.replace("\\", "/") == path.replace("\\", "/"),
        )
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        logger.debug("path grant withheld: reason=control_char")
        return ""
    return path


def path_trust_key(tool_name: str, path: str) -> str:
    """The internal durable-trust key for one tool on one file.

    Hex-encoded like :func:`canonical_non_shell_trust_key`, so no separator or
    fnmatch character in a path reaches the matcher. The path is NOT lowered:
    the matcher lowers both sides, and hex digits are already lower case, so
    ``/w/A`` and ``/w/a`` stay two grants on a case-sensitive file system.
    """
    tool = _trust_identity_component(tool_name)
    target = path.encode("utf-8", "surrogatepass").hex()
    return f"{_PATH_TRUST_KEY_PREFIX}{tool}:{target}"


def _win_path_name(api: str, path: str) -> str | None:
    """``GetLongPathNameW`` or ``GetShortPathNameW`` (*api*) of an existing *path*.

    Each only swaps 8.3 short and long names of the components; no link is followed.
    Windows only; ``None`` on any failure.
    """
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        call = getattr(kernel32, api)
        call.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        call.restype = wintypes.DWORD
        needed = call(path, None, 0)
        if not needed:
            return None
        buf = ctypes.create_unicode_buffer(needed)
        written = call(path, buf, needed)
        if not 0 < written < needed:
            return None
        return str(buf.value)
    except Exception:  # noqa: BLE001 - an unexpandable spelling stays unexplained
        logger.debug("path grant: %s failed", api, exc_info=True)
        return None


def _long_path_name(path: str) -> str | None:
    """*path* with each 8.3 short name expanded to its on-disk long name."""
    return _win_path_name("GetLongPathNameW", path)


def _short_path_name(path: str) -> str | None:
    """*path* with each component spelled by its 8.3 short name, where it has one."""
    return _win_path_name("GetShortPathNameW", path)


def _only_short_names(path: str, long_form: str) -> bool:
    """Whether *path* differs from *long_form* only by 8.3 short names of its folders and file.

    Each component that differs (letter case aside) must be exactly the short name
    the file system gives that entry, so no other spelling the Win32 layer would
    also normalise to it (a trailing dot or space, say) passes.
    """
    parts, long_parts = path.split("\\"), long_form.split("\\")
    if len(parts) != len(long_parts):
        return False
    for i, (part, long_part) in enumerate(zip(parts, long_parts)):
        if os.path.normcase(part) == os.path.normcase(long_part):
            continue
        short = _short_path_name("\\".join(long_parts[: i + 1]))
        if short is None or os.path.normcase(short.split("\\")[-1]) != os.path.normcase(part):
            return False
    return True


def _long_spelling(path: str) -> str | None:
    """*path* with the 8.3 short names of its existing part expanded, or ``None``.

    A file about to be written need not exist yet, so the deepest existing ancestor
    is expanded and the rest of *path* appended as spelled.
    """
    head, tail = path, ""
    while not os.path.lexists(head):
        parent = os.path.dirname(head)
        if parent == head:
            return None
        name = os.path.basename(head)
        tail = os.path.join(name, tail) if tail else name
        head = parent
    long_head = _long_path_name(head)
    if long_head is None:
        return None
    return os.path.join(long_head, tail) if tail else long_head


def path_trust_unresolved(path: str) -> bool:
    """Whether *path* names a link, or sits under one, on this host.

    Blocking (it reads the file system): call it off the event loop. A path grant
    is offered and honoured only when this is False, so a link swapped in under a
    granted path makes the call ask again rather than write where the link points.
    """
    from kiro_crew import platform_compat

    try:
        real = os.path.realpath(path)
        if real == path:
            return False
        # normcase folds letter case on Windows only (identity elsewhere), and
        # realpath answers the case stored on disk, so a different spelling of
        # a regular file is not a link. Case folding alone would also pass a
        # link to a sibling whose name differs only in case (a case-sensitive
        # NTFS directory), so the path and its ancestors are checked for a link.
        if os.path.normcase(real) != os.path.normcase(path):
            # Windows gives a file an 8.3 short spelling too (a short %TEMP%), and
            # realpath answers the long one. Only that difference is explained here:
            # with its short names expanded (no link followed), the path must then
            # spell the same file as realpath does, and the link checks below still run.
            long_form = _long_spelling(path) if platform_compat.IS_WINDOWS else None
            if (
                long_form is None
                or os.path.normcase(real) != os.path.normcase(long_form)
                or not _only_short_names(path, long_form)
            ):
                return True
        return (
            platform_compat.is_link_or_junction(path)
            or platform_compat.first_linked_ancestor(path) is not None
        )
    except (OSError, ValueError):
        return True


def approval_command(
    tool_input: str,
    *,
    is_shell: bool,
    tool_name: str = "",
    mcp_server_name: str = "",
    raw_tool_params: dict | None = None,
    path_scope_trusted: bool = False,
    browser_page_url: str | None = None,
) -> str:
    """Return the server-authoritative INTERNAL key a trust click may bind.

    Shell scope comes only from the provider's structured ``tool_input``.  A
    non-shell event is grantable only when it has no structured input and both
    halves of its ACP-cached server/tool identity are present, or when it is a
    file-write built-in naming one file (:func:`path_trust_target`), whose key
    binds that tool to that file and nothing wider.  The path form needs
    ``path_scope_trusted``: the tool name and arguments came from the harness's
    own frames (the tool_call caches), never a permission payload's inline copy.
    Both the rendered
    ``tool_input`` and the structured params are checked; the structured params
    persist across a same-call re-prompt even if a provider omits rendered input.
    Display text is intentionally absent from this API so it cannot become
    authority later.

    ``browser_page_url`` is set only by a caller that proved the call is the
    chat's own ``browser`` call (:func:`kiro_crew.browser_host_trust.page_url_for`),
    and names the chat's current page: the key is then the host trust key of the
    call's host and op class, or ``""`` when it has none.
    """
    if browser_page_url is not None:
        # Imported here: kiro_crew.security imports this module at package load.
        from kiro_crew import browser_host_trust

        host, cls = browser_host_trust.call_scope(raw_tool_params, browser_page_url)
        return browser_host_trust.trust_key(host, cls) if host else ""
    if is_shell:
        command = extract_bash_command(tool_input) if tool_input else ""
        # A command that IS a reserved key (a site, an MCP tool or a file), whole or
        # as one segment, would reach that key's grant, so it gets none. The base
        # names are read too: a base grant stores them, and its split can cut a
        # line this one leaves whole. One that only mentions a prefix in an
        # argument (a search for it) keeps its key.
        split = split_command_segments(command)
        parts = [command, *(split[1] if split else ()), *extract_base_command(command).split(",")]
        return "" if any(_spells_reserved_key(part) for part in parts) else command
    if not tool_input and not isinstance(raw_tool_params, dict):
        return canonical_non_shell_trust_key(mcp_server_name, tool_name)
    path = (
        path_trust_target(tool_name, mcp_server_name, raw_tool_params) if path_scope_trusted else ""
    )
    if path:
        return path_trust_key(tool_name, path)
    return ""


def approval_display_command(
    tool_input: str,
    *,
    is_shell: bool,
    tool_name: str = "",
    mcp_server_name: str = "",
    raw_tool_params: dict | None = None,
    path_scope_trusted: bool = False,
    browser_page_url: str | None = None,
) -> str:
    """Return the user-visible consent label for :func:`approval_command`.

    Grantability is deliberately identical, but non-shell display retains the
    ACP-compatible ``mcp__server__tool`` spelling.  The pending-card handler
    stores the separately derived internal key, so UI compatibility never
    becomes authorization authority. A host trust key displays as its host.
    """
    trust_key = approval_command(
        tool_input,
        is_shell=is_shell,
        tool_name=tool_name,
        mcp_server_name=mcp_server_name,
        raw_tool_params=raw_tool_params,
        path_scope_trusted=path_scope_trusted,
        browser_page_url=browser_page_url,
    )
    if not trust_key:
        return ""
    if browser_page_url is not None:
        from kiro_crew import browser_host_trust

        return browser_host_trust.call_scope(raw_tool_params, browser_page_url)[0]
    if is_shell:
        return trust_key
    path = (
        path_trust_target(tool_name, mcp_server_name, raw_tool_params) if path_scope_trusted else ""
    )
    if path:
        # The card's label IS the grant's scope: the tool and the whole path.
        return f"{tool_name} {path}"
    return canonical_non_shell_tool(mcp_server_name, tool_name)


def _in_host_namespace(text: str) -> bool:
    """Whether *text* is in the browser host-key namespace, as the matcher folds case."""
    return text.lower().startswith(HOST_TRUST_KEY_PREFIX)


def _spells_reserved_key(text: str) -> bool:
    """Whether *text*, blanks around it aside, starts as a reserved key does.

    Case is folded as the matcher folds it, so no spelling the matcher would
    read as a key gets past.
    """
    return text.strip().lower().startswith(_RESERVED_KEY_PREFIXES)


def _tool_matches(pattern: str, tool_name: str) -> bool:
    """Match the existing case-insensitive fnmatch trust language.

    ``fnmatchcase`` on lowered strings, not ``fnmatch``: on Windows ``fnmatch``
    runs ``ntpath.normcase``, which also folds ``/`` into ``\\``, so a grant for
    ``del /q foo`` would approve ``del \\q foo``. A host key matches only a host
    pattern and anything else only a pattern that is not one, so neither ``*`` nor a
    command grant covers a browser site.
    """
    if _in_host_namespace(pattern) != _in_host_namespace(tool_name):
        return False
    if pattern == "*":
        return True
    return fnmatch.fnmatchcase(tool_name.lower(), pattern.lower())


def _mask_quoted_separators(
    text: str,
    *,
    mask_escaped: bool = False,
    backslash_escapes: bool = True,
    mask_paren: bool = False,
) -> tuple[str, dict[str, str]]:
    """Mask separators inside quotes before command segmentation.

    An escaped ``>`` is masked too: it is text for the splitter as well, so the
    redirect mask never reads it as the start of ``>&``, and the ``&`` after it
    separates commands. ``backslash_escapes=False`` reads a backslash as
    PowerShell does: as plain text. ``mask_paren=True`` masks a ``(`` inside
    quotes as well, so one left in the text is outside quotes.
    """
    out: list[str] = []
    restore: dict[str, str] = {}
    quote: str | None = None
    escaped = False
    n = 0
    for ch in text:
        if escaped:
            escaped = False
            if (
                (mask_escaped and ch in "|&;\n")
                or ch == ">"
                or (mask_paren and quote and ch == "(")
            ):
                placeholder = f"\x00SEP{n}\x00"
                n += 1
                restore[placeholder] = ch
                out.append(placeholder)
            else:
                out.append(ch)
            continue
        if backslash_escapes and ch == "\\" and quote != "'":
            escaped = True
            out.append(ch)
            continue
        if quote:
            if ch == quote:
                quote = None
            elif ch in "|&;\n" or (mask_paren and ch == "("):
                placeholder = f"\x00SEP{n}\x00"
                n += 1
                restore[placeholder] = ch
                out.append(placeholder)
                continue
        elif ch in ("'", '"'):
            quote = ch
        out.append(ch)
    return "".join(out), restore


def split_command_segments(
    command: str,
    split_re: re.Pattern[str] | None = None,
    mask_escaped: bool = False,
) -> tuple[str, list[str]] | None:
    """Split a command into unquoted shell segments, failing closed."""
    # ``command`` is the canonical value from structured ``tool_input``.  A
    # shell can legitimately invoke an executable named ``Reading`` or
    # ``Running:``, so presentation-prefix removal here would alias two distinct
    # commands at the authorization boundary.
    normalized = command
    if _COMMAND_SUBSTITUTION_RE.search(normalized) or "\x00" in normalized:
        return None
    quote_masked, separator_restore = _mask_quoted_separators(normalized, mask_escaped=mask_escaped)
    from kiro_crew import platform_compat

    # On Windows the harness picks the shell: PowerShell (kiro-cli), where a
    # backslash is plain text, or bash (Claude Code's Bash tool). Segment only a
    # command both read the same way. A carriage return outside a CRLF ends a
    # PowerShell statement but is part of a bash word.
    if platform_compat.IS_WINDOWS and (
        quote_masked != _mask_quoted_separators(normalized, backslash_escapes=False)[0]
        or "\r" in normalized.replace("\r\n", "")
    ):
        return None
    redirects: list[str] = []

    def _mask_redirect(match: re.Match[str]) -> str:
        redirects.append(match.group())
        return _REDIRECT_PLACEHOLDER

    masked = _REDIRECT_RE.sub(_mask_redirect, quote_masked)
    parts = (split_re or _COMMAND_SPLIT_RE).split(masked)
    redirect_iter = iter(redirects)
    segments: list[str] = []
    for part in parts:
        if not part.strip():
            continue
        restored = part
        while _REDIRECT_PLACEHOLDER in restored:
            restored = restored.replace(_REDIRECT_PLACEHOLDER, next(redirect_iter), 1)
        for placeholder, separator in separator_restore.items():
            if placeholder in restored:
                restored = restored.replace(placeholder, separator)
        segments.append(restored)
    return normalized, segments


def _paren_outside_quotes(command: str) -> bool:
    """Whether ``command`` has a ``(`` outside quotes in either backslash reading.

    The readings are those :func:`split_command_segments` compares: a backslash
    escapes a quote (bash) or is text (PowerShell). PowerShell runs the command
    inside such a ``(`` before the program it is given to, so a grant naming
    that program does not cover the line.
    """
    return any(
        "(" in _mask_quoted_separators(command, backslash_escapes=b, mask_paren=True)[0]
        for b in (True, False)
    )


def matches_trusted_pattern(command: str, patterns: set[str]) -> str | None:
    """Return the trusted fnmatch pattern covering ``command``, if any.

    The input is the canonical command from ``tool_input``.  Presentation
    prefixes are never stripped here: they are ordinary executable text at this
    boundary, not UI decoration. On Windows no grant covers a command with a
    ``(`` outside quotes (:func:`_paren_outside_quotes`).
    """
    from kiro_crew import platform_compat

    split = split_command_segments(command)
    # A typographic quote can end a PowerShell string the splitter reads as open,
    # so on Windows no grant covers it. Checked here: the confirm patterns keep the split.
    if split is None or (
        platform_compat.IS_WINDOWS
        and (
            not _POWERSHELL_TYPOGRAPHIC_QUOTES.isdisjoint(command) or _paren_outside_quotes(command)
        )
    ):
        return None
    normalized, segments = split
    if len(segments) > 1:
        matched_patterns: list[str] = []
        for segment in segments:
            match = next((p for p in patterns if _tool_matches(p, segment)), None)
            if match is None:
                return None
            matched_patterns.append(match)
        return ",".join(matched_patterns)
    return next((p for p in patterns if _tool_matches(p, normalized)), None)


def redirect_outside_grant(command: str, patterns: set[str]) -> bool:
    """Whether ``command`` writes through a redirect no matching grant spelled.

    A base grant such as ``gh *`` vouches for a program and whatever arguments
    it is given. An output redirect is not one of those arguments: the shell
    opens the target before the program starts, so honouring ``gh *`` for
    ``gh pr view 42 > /tmp/x`` would let a grant for ``gh`` write any file.

    A segment that writes through a redirect is covered only by a pattern that
    matches it AND spells a write redirect itself (the exact-command grant for
    that line, or a pattern written with one), or by the broad ``*`` grant.
    Discard redirects (``2>/dev/null``, ``2>&1``) are not writes and need no
    such pattern, and neither is a ``>`` bash reads as text, inside quotes or
    after a backslash (:func:`_literal_gt_offsets`).

    ``False`` when the command cannot be segmented: such a command matches no
    pattern in the first place.
    """
    split = split_command_segments(command)
    if split is None:
        return False
    for segment, writes in _segment_writes(*split):
        if not writes:
            continue
        if not any(_covers_write_redirect(pattern, segment) for pattern in patterns):
            return True
    return False


# Constructs whose quoting :func:`_literal_gt_offsets` does not follow. A heredoc
# body (``<<``) and a comment (``#``) take quotes as plain characters, and the
# body can sit in a later segment than its ``<<``; ``$'...'`` lets a backslash
# escape a single quote; ``${...}`` opens a quoting context of its own inside
# double quotes. In a command carrying any of them every ``>`` stays a write.
_UNMODELLED_QUOTING = ("<<", "#", "$'", "${")


def _literal_gt_offsets(command: str) -> frozenset[int]:
    """Return where ``command`` holds a ``>`` that bash reads as literal text.

    A ``>`` inside single or double quotes, or right after a backslash outside
    single quotes, is part of a word, not a redirect operator; the splitter
    reads an escaped ``>`` the same way (:func:`_mask_quoted_separators`). The
    set is empty, so every ``>`` counts, when a quote is left open, when a
    construct of :data:`_UNMODELLED_QUOTING` appears, and on Windows, where
    PowerShell (kiro-cli's shell) reads a backslash as plain text.
    """
    from kiro_crew import platform_compat

    if platform_compat.IS_WINDOWS or any(c in command for c in _UNMODELLED_QUOTING):
        return frozenset()
    literal: set[int] = set()
    quote: str | None = None
    escaped = False
    for at, ch in enumerate(command):
        if escaped:
            escaped = False
            if ch == ">":
                literal.add(at)
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = None
            elif ch == ">":
                literal.add(at)
        elif ch in ("'", '"'):
            quote = ch
    return frozenset() if quote else frozenset(literal)


def _segment_writes(normalized: str, segments: list[str]) -> list[tuple[str, bool]]:
    """Pair each segment the grant checks read with whether it writes through a redirect.

    ``normalized`` and ``segments`` are what :func:`split_command_segments`
    returned. Quotes are read once, over all of ``normalized``: the splitter
    also cuts at a separator escaped inside double quotes, so a segment can
    start inside a quote that an earlier one opened. Each segment is cut
    verbatim and in order from ``normalized``; should one not be, it and every
    later one are read with every ``>`` counted.
    """
    literal = _literal_gt_offsets(normalized)
    pairs: list[tuple[str, bool]] = []
    at = 0
    for segment in segments if len(segments) > 1 else [normalized]:
        start = normalized.find(segment, at)
        if start < 0:
            literal, start = frozenset(), at
        at = start + len(segment)
        pairs.append((segment, _writes_through_redirect(segment, literal, start)))
    return pairs


def _writes_through_redirect(text: str, literal: frozenset[int], start: int = 0) -> bool:
    """Whether ``text`` writes through a redirect once its literal ``>`` are left out.

    ``literal`` holds :func:`_literal_gt_offsets` offsets into a command in
    which ``text`` starts at offset ``start``. What counts as a write is
    otherwise the read-only classifier's rule,
    :func:`kiro_crew.security.readonly_bash.writes_through_redirect`.
    """
    # Imported here: ``kiro_crew.security`` imports this module at package load.
    from kiro_crew.security.readonly_bash import writes_through_redirect

    kept = "".join(ch for at, ch in enumerate(text, start) if at not in literal)
    return writes_through_redirect(kept)


def _covers_write_redirect(pattern: str, segment: str) -> bool:
    """Whether ``pattern`` covers ``segment`` together with the write redirect in it.

    The rule :func:`redirect_outside_grant` applies: the broad ``*`` grant, or a
    pattern that matches the segment and spells a write redirect itself.
    """
    return pattern == "*" or (
        _writes_through_redirect(pattern, _literal_gt_offsets(pattern))
        and _tool_matches(pattern, segment)
    )


def extract_base_command(command: str) -> str:
    """Return comma-joined base binaries for a grant, or ``""`` if unsafe.

    Environment-assignment prefixes are refused instead of being turned into a
    broad ``NAME=value *`` grant.  Substitution and forged placeholders already
    fail closed in :func:`split_command_segments`.
    """
    split = split_command_segments(command, split_re=_GRANT_SPLIT_RE, mask_escaped=True)
    if split is None:
        return ""
    normalized, segments = split
    bases: list[str] = []
    for segment in segments:
        stripped = segment.strip()
        parts = stripped.split(None, 1)
        if not parts or ENV_ASSIGNMENT_RE.match(parts[0]):
            return ""
        base = parts[0]
        # The comma is our multi-command delimiter.  Quotes or escapes mean the
        # first whitespace-delimited token is not necessarily the executable;
        # shell expansion characters can likewise select a different binary at
        # execution time.  A lossy base grant would then authorize a command the
        # user never saw, so these shapes remain allow-once only.
        if any(ch in base for ch in "'\"\\,$`*?[]{}()<>!") or base.startswith(("~", "#")):
            return ""
        bases.append(base)
    return ",".join(dict.fromkeys(bases)) if bases else normalized


def extract_full_command(command: str) -> str:
    """Return the canonical command/tool identity unchanged."""
    return command


def base_consent_pattern(base_command: str) -> str:
    """Return the client-visible consent string for a base grant."""
    return ",".join(f"{base.strip()} *" for base in base_command.split(",") if base.strip())


_GLOB_MAGIC_RE = re.compile(r"([*?[])")


def _escape_glob(text: str) -> str:
    """Escape every fnmatch metacharacter in ``text``.

    Not ``glob.escape``: on Windows it leaves the ``ntpath.splitdrive`` part
    unescaped, so the ``?`` of ``\\\\?\\C:`` or the ``*`` of ``\\\\srv*\\share``
    would keep wildcard power.
    """
    return _GLOB_MAGIC_RE.sub(r"[\1]", text)


def exact_trust_pattern(command: str) -> str:
    """Encode an exact command as an fnmatch pattern with no wildcard power."""
    return _escape_glob(command)


def base_trust_patterns(base_command: str) -> set[str]:
    """Encode base binaries as literal bare/argument-bearing fnmatch patterns."""
    patterns: set[str] = set()
    for base in (part.strip() for part in base_command.split(",")):
        if not base or ENV_ASSIGNMENT_RE.match(base):
            continue
        literal = _escape_glob(base)
        patterns.update((literal, f"{literal} *"))
    return patterns


def parse_grant_ttl(value: object) -> int | None:
    """Return a timed grant's lifetime in whole seconds, or ``None`` if invalid.

    Only a plain integer from 1 to :data:`MAX_TIMED_GRANT_SECONDS` is a
    lifetime. A bool, a float, a numeric string or an out-of-range number is
    invalid, and the caller refuses the grant on ``None``: an unreadable
    lifetime never becomes a grant that lasts for the whole chat.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not 1 <= value <= MAX_TIMED_GRANT_SECONDS:
        return None
    return value


class GrantDeadline(NamedTuple):
    """When a timed grant stops applying, on two clocks at once.

    ``wall`` is ``time.time()`` and keeps counting while the host is
    suspended, which is the clock the user's "until 1:45 AM" refers to.
    ``mono`` is ``time.monotonic()`` and cannot be moved back by a clock
    change. The grant ends when EITHER deadline passes, so neither a sleeping
    laptop nor a clock set backwards stretches it.
    """

    wall: float
    mono: float

    def ended(self, *, wall: float, mono: float) -> bool:
        """Return whether the deadline has passed at (``wall``, ``mono``)."""
        return wall >= self.wall or mono >= self.mono


# A deadline every reading of either clock has already passed.
_ENDED = GrantDeadline(wall=float("-inf"), mono=float("-inf"))


class GrantEnded(Exception):
    """The timed grant an approval rested on ended before the approval was sent.

    A transport raises it from ``approve_tool`` INSTEAD of answering: nothing
    was sent and the request is still pending, so the caller asks the person.
    """


def grant_deadline_guard(deadline: GrantDeadline, request_id: str | int) -> Callable[[], None]:
    """Return a check that raises :class:`GrantEnded` once ``deadline`` has passed.

    A transport runs it under its write lock, right before it writes the
    answer, so both clocks are read at the last moment before the answer leaves.
    """

    def _check() -> None:
        if deadline.ended(wall=time.time(), mono=time.monotonic()):
            raise GrantEnded(request_id)

    return _check


def grant_deadline(ttl: int, *, wall: float, mono: float) -> GrantDeadline:
    """Return the deadline of a grant made at (``wall``, ``mono``) for ``ttl`` seconds."""
    return GrantDeadline(wall=wall + ttl, mono=mono + ttl)


def record_trust_grant(
    patterns: set[str],
    timed: dict[str, GrantDeadline],
    granted: Iterable[str],
    deadline: GrantDeadline | None,
) -> None:
    """Record a chat's grant of ``granted``, for the chat or until ``deadline``.

    A chat-long grant goes into ``patterns``, the store every per-chat writer
    shares, and clears any timed entry it now outlasts. A timed grant goes into
    ``timed`` ONLY: it never adds to or removes from ``patterns``, so a pattern
    another writer holds there (a chat-long or site grant) keeps its own
    lifetime whatever the timed entry does. The newest timed grant of a
    pattern sets its deadline. An app worker lease's patterns are timed entries
    too; its release touches only the ones still holding its deadline, and
    there puts back a shorter timed grant of the chat's own that it replaced.
    """
    for pattern in granted:
        if deadline is None:
            patterns.add(pattern)
            timed.pop(pattern, None)
        else:
            timed[pattern] = deadline


def live_trusted_patterns(
    patterns: set[str], timed: dict[str, GrantDeadline], *, wall: float, mono: float
) -> set[str]:
    """Return the patterns that may approve a call now, dropping expired timed ones.

    Called at decision time, right before a call is matched, so an expired
    grant never approves anything: the call prompts again exactly as if the
    grant had never been made. Only ``timed`` is pruned; ``patterns`` is
    returned unchanged, and is returned itself when no timed grant is live.
    """
    for pattern, deadline in list(timed.items()):
        if deadline.ended(wall=wall, mono=mono):
            del timed[pattern]
    if not timed:
        return patterns
    return patterns | timed.keys()


def timed_grant_deadline(
    command: str, patterns: set[str], timed: dict[str, GrantDeadline]
) -> GrantDeadline | None:
    """Return when the timed grants an approval of ``command`` rests on end.

    ``None`` means the chat-long ``patterns`` cover every part of ``command``
    on their own: the approval rests on no timed grant and carries no deadline.
    Otherwise each part they leave uncovered takes the timed grant covering it
    that ends last, and the result is the earliest of those on each clock, so
    the approval stands only while every timed grant it needs is live. A part
    nothing covers returns a deadline that has already passed: the caller
    prompts rather than send an approval no grant backs.

    A part that writes through a redirect is covered only as
    :func:`redirect_outside_grant` covers it, so a timed grant that spells the
    redirect lends its deadline even when a chat-long base grant matches the
    rest of the part.
    """
    split = split_command_segments(command)
    if split is None:
        return _ENDED
    needed: list[GrantDeadline] = []
    for part, writes in _segment_writes(*split):
        covers = _covers_write_redirect if writes else _tool_matches
        if any(covers(p, part) for p in patterns):
            continue
        covering = [d for p, d in timed.items() if covers(p, part)]
        if not covering:
            return _ENDED
        needed.append(max(covering))
    if not needed:
        return None
    return GrantDeadline(wall=min(d.wall for d in needed), mono=min(d.mono for d in needed))
