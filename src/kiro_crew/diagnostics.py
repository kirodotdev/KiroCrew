"""Shared diagnostics / support-bundle collector.

Single code path behind both surfaces:

  * CLI  — ``kirocrew doctor --bundle``
  * UI   — Settings › About › "Report a Problem" (POST /api/diagnostics/collect)

The collector gathers the logs and crash reports needed to debug a user-reported
failure (the classic "process exited (rc=None)" ACP crash and friends), scrubs
every text member of secrets, zips them, and returns a :class:`BundleResult`
that carries a pre-filled GitHub issue URL the caller can open.

SECURITY: every text member is passed through the shared redaction pipeline
(``redact_exfiltration_urls`` then ``redact_credentials`` — same order used
everywhere else in the codebase) plus a small set of extra rules for the
patterns those two miss (``Bearer`` / ``Authorization`` headers, ``mc_token``
auth cookies, OAuth ``*_token`` JSON fields), and a bundle member also through
the bundle-only rules for a value under a credential-bearing name those passes do
not list (:mod:`diagnostics_bundle_names`). Nothing is written to the zip before it has
been scrubbed. Sources that do not exist are skipped, never fatal.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import stat as stat_module
import subprocess
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

from kiro_crew import (
    __version__,
    agent_scratch,
    bounded_read,
    diagnostics_bundle_names,
    diagnostics_host_name,
    diagnostics_issue_note,
    diagnostics_kiro_home_logs,
    diagnostics_login,
    platform_compat,
    release_channel,
)
from kiro_crew.cli_log_files import boot_log_paths
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import crash_dump_store
from kiro_crew.kiro_cli import PATH_ONLY_INSTALL_NOTE, pin_kiro_cli
from kiro_crew.platform import PlatformCompositionError, current_context, safe_context_call
from kiro_crew.security import (
    CREDENTIAL_REDACTION_TAGS,
    is_sensitive_path,
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.validation import strip_hidden_unicode

logger = logging.getLogger(__name__)

# ── GitHub issue target ──────────────────────────────────────────────────────
_ISSUE_REPO = "kirodotdev/KiroCrew"
_ISSUE_NEW_URL = f"https://github.com/{_ISSUE_REPO}/issues/new"

# Cap how many rolling files we pull so a huge crash-dump backlog can't bloat
# the bundle (or, worse, the redaction pass).
_MAX_CRASH_DUMPS = 5
# Critical-memory snapshots kept in the bundle, newest first.
_MAX_MEMORY_SNAPSHOTS = 3
_MAX_IPS_REPORTS = 5
# Same bound for the per-process kiro-cli chat logs read from agent scratch:
# one per spawned process, so a host running many agents has many.
_MAX_SCRATCH_CHAT_LOGS = 5
# Keep only the newest N bundles in the output dir so a repeatedly-clicked
# "Report a Problem" can't grow the diagnostics dir unbounded.
_MAX_KEPT_BUNDLES = 10
# Per-member byte cap for text sources — tail the last N bytes of a giant log
# rather than shipping (and scrubbing) hundreds of MB.
_MAX_MEMBER_BYTES = 4 * 1024 * 1024
# What a cut member is read with in front of those bytes: scrubbed with them, then left out
# (`_without_lead_in`), so a secret that begins before the kept text is still found. Bytes
# when read, characters when left out, so a log in Chinese, say, loses more ordinary text.
_LEAD_IN_BYTES = 1024 * 1024


# ── Extra redaction rules ────────────────────────────────────────────────────
# ``redact_credentials`` / ``redact_exfiltration_urls`` do NOT cover live bearer
# tokens, Authorization headers, or the dashboard's ``mc_token`` auth cookie —
# all three appear verbatim in gateway.log / kiro-chat.log. Cover them here.
_EXTRA_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Sensitive HEADERS: redact the ENTIRE value to end-of-line. A header's
    # whole value is sensitive, so this deliberately over-redacts (safe) rather
    # than parsing it — that kills every delimiter/scheme edge case (comma-
    # delimited creds, `Basic <base64>`, multiple cookies on one Set-Cookie
    # line, etc.).
    # Deliberately NOT anchored to start-of-line: log lines and user notes
    # routinely embed a header mid-line ("request used Authorization: Basic
    # dXNlcjpwYXNz"), and an `^`-anchored rule passed those through verbatim.
    # `.` never matches a newline, so the match still stops at end-of-line.
    # The optional quotes matter for SERIALIZED headers: a JSON/dict dump writes
    # `"authorization": "Basic <b64>"`, where the `"` between the name and the
    # `:` defeated an unquoted `name[ \t]*[:=]` pattern and let the credential
    # through. Same `["']?` idiom as the OAuth-token rule below.
    (
        re.compile(
            r"(?i)([\"']?(?:set-cookie|cookie|authorization|proxy-authorization|"
            r"www-authenticate|x-api-key|x-amz-security-token)[\"']?[ \t]*[:=]"
            r"[ \t]*).+"
        ),
        r"\1[REDACTED]",
    ),
    # Bare `Bearer <tok>` OUTSIDE a header line (mid-prose, JSON); the bundle keeps group 1.
    (re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=\-]{8,}"), "Bearer [REDACTED]"),
    # Dashboard session/refresh cookies appearing outside a Cookie header line
    # (e.g. in a URL or JSON body): mc_token / mc_refresh (+ _<port>).
    (
        re.compile(r"(mc_(?:token|refresh)(?:_\d+)?\s*=\s*)[^\s;,\"']+"),
        r"\1[REDACTED]",
    ),
    # OAuth token fields in JSON / kv form: access_token / refresh_token / id_token
    (
        re.compile(
            r"(?i)([\"']?(?:access|refresh|id|session|api)[_-]?token[\"']?\s*[:=]\s*[\"']?)"
            r"[A-Za-z0-9._~+/=\-]{6,}"
        ),
        r"\1[REDACTED]",
    ),
)


@dataclass
class BundleResult:
    """Outcome of a :func:`collect_bundle` run."""

    zip_path: Path
    filename: str
    included: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    #: member name -> number of secret redactions applied (0 = clean)
    redaction_summary: dict[str, int] = field(default_factory=dict)
    #: Count of home/data-home path prefixes collapsed to ``~``, plus host-name
    #: and login replacements, across all text members. Tracked apart from
    #: :attr:`redaction_summary` because each hides a login or a machine name,
    #: not a secret -- folding it into the secret tally would overstate
    #: "N secret(s) auto-redacted" in the issue body.
    path_collapses: int = 0
    #: member name -> occurrences of the OS login the scrub left in it, for the
    #: warning the issue body and ``kirocrew doctor --bundle`` print (only members
    #: that hold one).
    login_residuals: dict[str, int] = field(default_factory=dict)
    github_issue_url: str = ""
    #: The ONE release-provenance resolution this bundle was written from.
    #: :func:`collect_bundle` takes it before the first member and hands it to
    #: ``versions.txt``, ``manifest.json`` and the issue link, and keeps it here
    #: so the terminal link ``kirocrew doctor`` prints afterwards describes the
    #: same bundle instead of re-reading a ``channel`` record that may have
    #: changed since (``set_release_channel`` runs on the loop while the
    #: collector runs in a worker thread). ``None`` only on a result built
    #: without the collector. Not in :meth:`as_dict`: the raw stamp and the
    #: record are private bundle evidence, and the response carries the link
    #: built from them.
    provenance: release_channel.Provenance | None = None

    @property
    def total_redactions(self) -> int:
        return sum(self.redaction_summary.values())

    def as_dict(self) -> dict:
        return {
            "zip_path": str(self.zip_path),
            "filename": self.filename,
            "included": self.included,
            "skipped": self.skipped,
            "redaction_summary": self.redaction_summary,
            "total_redactions": self.total_redactions,
            "github_issue_url": self.github_issue_url,
        }


def _scrub(text: str, bundle: bool = False) -> tuple[str, int]:
    """Run the full redaction pipeline over ``text``; return (clean, count).

    Hidden characters go FIRST, and the order is the whole point.
    ``redact_credentials`` matches on the literal shape of a secret, so an
    invisible planted inside one defeats it: ``AKIA<ZWSP>IOSFODNN7EXAMPLE``
    matches no pattern. Stripping afterwards is worse than not stripping at all,
    because the strip REJOINS the secret into a usable credential that redaction
    has already been asked about and declined. ``strip_hidden_unicode`` documents
    this as its own contract -- it is written to run before
    ``redact_credentials`` -- and every consumer of this text sanitizes later:
    ``validation.build_tool_response`` puts an MCP tool response through
    ``sanitize_response``, and a bundle member is normalized by whatever reads the
    zip. So the strip has to happen here, ahead of the patterns, for the
    redaction verdict to mean anything. With *bundle*, the name rules of
    :mod:`diagnostics_bundle_names` replace the ``_EXTRA_REDACTIONS`` loop: they read
    those rules with their own on the same text.
    """
    text = strip_hidden_unicode(text)
    count = 0
    text, warnings = redact_exfiltration_urls(text)
    count += len(warnings)
    text, warnings = redact_credentials(text)
    count += len(warnings)
    if bundle:
        text, named = diagnostics_bundle_names.redact_names(text, _EXTRA_REDACTIONS)
        return text, count + named
    for pattern, repl in _EXTRA_REDACTIONS:
        # A match spanning a credential tag re-redacts a secret the passes above
        # already counted (the header rule over `Authorization: Bearer <tag>`), so
        # it is replaced but not counted again.
        # shortcut: such a line is counted once even if it held a second secret
        # only this rule caught; split the value per secret if exact counts matter.
        count += sum(
            1
            for m in pattern.finditer(text)
            if not any(tag in m.group(0) for tag in CREDENTIAL_REDACTION_TAGS)
        )
        text = pattern.sub(repl, text)
    return text, count


def _is_root_or_single_segment(path: str) -> bool:
    """True when *path* is a filesystem root or a single top-level segment.

    Collapsing such a prefix is both useless and dangerous: ``/`` or ``C:/``
    carries no OS login to hide, and matching it would rewrite the leading
    separator of every absolute path in the bundle. ``/home`` (one segment) is
    likewise a shared parent, not a login. Only a prefix with a login segment
    under a parent -- ``/home/alice``, ``C:/Users/alice`` -- is worth collapsing.
    """
    norm = path.replace("\\", "/").rstrip("/")
    if not norm:
        return True  # bare "/" or "\\"
    body = norm[2:] if re.match(r"^[A-Za-z]:", norm) else norm
    segments = [s for s in body.split("/") if s]
    return len(segments) <= 1


def _prefix_spellings(base: str) -> list[str]:
    """Every on-disk/in-log spelling of a single home-ish *base* path.

    A Windows path written with backslashes by the shell is normalised to the
    forward-slash form by tools that rewrite separators (Git Bash, pathlib,
    Node), and appears with doubled backslashes once a line is embedded in a
    JSON string (kiro-chat.log, crash.log are JSON). All three spellings carry
    the same login and must collapse, so each is matched.
    """
    out = [base]
    if "\\" in base:
        out.append(base.replace("\\", "/"))  # forward-slash spelling
        out.append(base.replace("\\", "\\\\"))  # JSON-escaped backslashes
    return out


def _home_prefixes() -> list[str]:
    """Home-directory prefixes to collapse to ``~`` in bundle text members.

    Only the paths that embed the OS login: the user's home directory and the
    data-home directory. Each is emitted in every spelling it can appear in (see
    :func:`_prefix_spellings`): the native form, the forward-slash form, and the
    JSON-escaped backslash form on Windows. A symlinked home is also collapsed
    in its resolved spelling, which ``os.getcwd()`` and ``Path.resolve()``
    write into logs, and a Windows home in its 8.3 short one (:func:`_login_homes`).

    The data-home prefix is emitted on its own ONLY when it is not nested under
    home. When it IS under home (the usual case -- ``<home>/.kiro/crew``),
    collapsing the HOME prefix alone already rewrites ``<home>/.kiro/crew/x`` to
    ``~/.kiro/crew/x``, keeping the relative tail the maintainer needs; adding
    the data-home prefix as well would swallow that tail down to a bare ``~``.
    Roots and single-segment candidates (``/``, ``/home``, ``C:/``) are dropped
    -- they carry no login. Empty candidates (a monkeypatched ``home()``
    returning ``""``) are dropped so they never match everywhere.
    """
    home = str(Path.home())
    data_home = str(config_dir())
    bases: list[str] = []
    if home and not _is_root_or_single_segment(home):
        bases.extend(_login_homes(home))
        resolved = os.path.realpath(home)
        if not _is_root_or_single_segment(resolved):
            bases.append(resolved)
    if data_home and not _is_root_or_single_segment(data_home):
        # Nested under home? Then the home collapse already covers it while
        # preserving the ``.kiro/crew/...`` tail, so do not register it apart.
        nested = bool(home) and (
            data_home == home or data_home.startswith(home.rstrip("/\\") + os.sep)
        )
        if not nested:
            bases.append(data_home)
    raw: list[str] = []
    for base in bases:
        raw.extend(_prefix_spellings(base))
    seen: set[str] = set()
    prefixes: list[str] = []
    for p in sorted(raw, key=len, reverse=True):
        if p and p not in seen:
            seen.add(p)
            prefixes.append(p)
    return prefixes


def _login_homes(home: str) -> list[str]:
    """*home* in the spellings whose last segment is the OS login.

    As given, and its Windows 8.3 short spelling (``JONATH~1``), which a
    ``%TEMP%`` path can carry; none for a root or single-segment home.
    """
    if _is_root_or_single_segment(home):
        return []
    short = platform_compat.short_path_name(home)
    return [home] if _is_root_or_single_segment(short) else [home, short]


# A home prefix only collapses when the login segment ENDS at the boundary --
# i.e. the next character does not continue the segment. The guard is a
# negative lookahead on segment-continuing characters (a letter or digit of
# any script, underscore, hyphen, or a dot followed by a letter, digit or
# underscore), so only a LONGER login -- ``john.doe`` beside ``john``, or an
# accented login beside its unaccented prefix -- is protected from a shorter
# one it is a strict prefix of. Every other following character ends the
# segment and allows the collapse: a separator, a quote, whitespace, OR a
# delimiter such as a PATH-list colon, a trailing comma, a closing paren or a
# sentence-final dot.
_PREFIX_BOUNDARY = r"(?![\w-]|\.\w)"


def _collapse_home_prefixes(text: str) -> tuple[str, int]:
    """Collapse home/data-home prefixes in *text* to ``~``, keeping the tail.

    Narrow by design: it replaces only the leading home or data-home directory
    with ``~`` and leaves the rest of each path intact, so a traceback frame
    stays readable -- ``~/.kiro/crew/gateway.log`` -- and system (``/usr``,
    ``/opt``) and repo-relative (``src/kiro_crew/...``) frames are untouched.

    The match is segment-aware and case-insensitive: a prefix collapses when
    the login segment ends -- i.e. the next character is not one that continues
    the segment (a letter or digit of any script, an underscore, a hyphen, or a
    dot followed by a letter, digit or underscore) -- so a login that is a
    strict prefix of a longer one is not rewritten, while a delimiter such as a
    separator, quote, whitespace, ``:``, ``,``, ``)`` or a trailing ``.`` all
    allow the collapse. Case-insensitivity covers the Windows drive/user
    spellings that differ only by case across tools.
    """
    count = 0
    for prefix in _home_prefixes():
        # Between segments any run of separators matches, so every escaping depth
        # collapses. A leading root stays one separator: a run there would swallow
        # ``file://`` and rescan every position of a long run.
        first, *rest = re.split(r"[\\/]+", prefix.rstrip("\\/"))
        body = r"[\\/]+".join(re.escape(s) for s in rest)
        lead = (re.escape(first) + r"[\\/]+" if rest else re.escape(first)) if first else r"[\\/]"
        pattern = re.compile(lead + body + _PREFIX_BOUNDARY, re.IGNORECASE)
        text, n = pattern.subn("~", text)
        count += n
    return text, count


def _scrub_bundle(text: str) -> tuple[str, int, int]:
    """``_scrub``, the bundle-only credential rules, the home, host-name and login passes.

    The bundle's stated destination is a public issue, so a text member must not
    carry a credential under any name (:mod:`diagnostics_bundle_names`), nor the OS
    login: on Windows the login is embedded in nearly every path-bearing line, and
    ``versions.txt`` embeds the data-home path. Only here does :func:`_scrub` take the
    name rules, which read ``_EXTRA_REDACTIONS`` on the same text; the protocol-log
    reader, whose output goes to a model context, not a public issue, calls it without them.

    The home collapse runs after every credential rule, so a credential
    header sitting directly after a ``file:line:`` prefix is redacted by the
    credential rules first and never swallowed. The collapse replaces only the
    home and data-home PREFIX with ``~`` and keeps the rest of each path, so a
    maintainer still sees the file location that makes a bundle useful; system
    and repo-relative frames are left intact.

    Returns ``(clean, secrets, path_collapses)``: the secret count and the
    path-collapse count (host-name and login replacements included) are kept
    apart so the issue body does not report either as a "secret".
    """
    # The host pass runs only AFTER the credential scrub and the home collapse:
    # replaced first, a host name that is also a word a credential rule keys on
    # would hide that credential from the rule. The scrub strips hidden
    # characters, which can join a short name onto the word in front of it, so
    # those joins are read from the text before the scrub.
    names = diagnostics_host_name.host_names()
    joined = diagnostics_host_name.find_joined_host_words(text, names)
    text, secrets = _scrub(text, bundle=True)
    text, collapses = _collapse_home_prefixes(text)
    text, replaced = diagnostics_host_name.replace_host_names(text, names, joined)
    text, logins = diagnostics_login.replace_logins(text, _login_homes(str(Path.home())))
    return text, secrets, collapses + replaced + logins


def _tally_login_residuals(result: BundleResult, member: str, clean: str) -> None:
    """Record how many OS logins :func:`_scrub_bundle` left in *member*'s text."""
    left = diagnostics_login.count_logins(clean, _login_homes(str(Path.home())))
    if left:
        result.login_residuals[member] = left


def _kiro_log_dirs() -> list[Path]:
    """Candidate ``kiro-log`` parents, most explicit first.

    kiro-cli does not put this log in the same place on every platform: on Linux
    it follows ``XDG_RUNTIME_DIR`` when the session has one, while on macOS it
    lands under ``TMPDIR``. Probing only ``TMPDIR`` silently omitted the primary
    chat log on Linux — the single most useful member of the bundle for the
    `process exited (rc=None)` class this collector exists for. Rather than
    guessing which one is authoritative per platform, try every candidate and
    take the first that actually exists; ``KIRO_CHAT_LOG_FILE`` overrides all of
    them for anyone running a non-default layout. Windows sets ``TEMP``/``TMP``
    and usually leaves ``TMPDIR`` unset, so those follow ``TMPDIR``. The fixed
    ``/tmp`` candidate is POSIX-only: on Windows it names ``\\tmp`` at the root
    of the current drive, which kiro-cli does not use and any local account can
    create.
    """
    out: list[Path] = []
    for env in ("XDG_RUNTIME_DIR", "TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(env)
        if value:
            out.append(Path(value) / "kiro-log")
    if not platform_compat.IS_WINDOWS:
        out.append(Path("/tmp") / "kiro-log")
    # Preserve order while dropping duplicates (TMPDIR is often /tmp), and drop
    # symlinked candidates: a symlinked `kiro-log` would resolve to off-tree
    # files that are not themselves symlinks, so the per-file guard would pass
    # them through (same class as the crash-dump directory).
    unique: list[Path] = []
    for candidate in out:
        if candidate not in unique and _usable_dir(candidate):
            unique.append(candidate)
    return unique


def _usable_log(p: Path) -> bool:
    # Link check first: `is_file()` follows a link (see `_usable_dir`).
    return not p.is_symlink() and p.is_file()


def _usable_dir(p: Path) -> bool:
    """A directory safe to ENUMERATE.

    Rejecting only symlinked *files* is not enough: ``Path.is_dir()`` follows
    links, so a symlinked ``crash-dumps`` (or DiagnosticReports) directory is
    walked through to its target, and the real files found there are not
    themselves symlinks — they sail past the per-file guard and get packaged.
    The guard therefore has to sit one level up, at every directory this module
    globs.

    ``is_link_or_junction``, not ``Path.is_symlink()``: a Windows junction is a
    reparse point ``is_symlink`` does not report, and it is the only directory
    link an unprivileged Windows user can create (a symlink needs
    ``SeCreateSymbolicLinkPrivilege``). A symlink-only guard is therefore open
    on exactly the platform where planting one is easiest, and what leaks
    through it is a bundle the user then attaches to a public issue.

    The link check runs BEFORE ``is_dir()``, because ``is_dir()`` follows the
    link to answer: on Windows, following a link whose target is a UNC share
    opens an SMB connection that authenticates as this process, even when the
    answer is then thrown away.
    """
    return not platform_compat.is_link_or_junction(p) and p.is_dir()


#: kiro-cli on Windows writes its logs one level deeper, under
#: ``kiro-log\logs\``, while Linux and macOS write them in ``kiro-log/`` itself.
_KIRO_LOG_NESTED_SUBDIR = "logs"


def _kiro_log_levels(base: Path) -> list[Path]:
    """The directories inside one ``kiro-log`` dir that may hold its logs.

    The flat level comes first; the nested ``logs`` level is listed only when it
    passes :func:`_usable_dir`, so a linked ``logs`` is never walked.
    """
    nested = base / _KIRO_LOG_NESTED_SUBDIR
    return [base, nested] if _usable_dir(nested) else [base]


def refused_chat_log_override() -> Path | None:
    """``KIRO_CHAT_LOG_FILE`` when a bundle refuses it as a sensitive path, else ``None``.

    The override names an arbitrary path, so it is the one input here that could
    aim the collector at a credential store — `KIRO_CHAT_LOG_FILE=~/.netrc` would
    copy plaintext logins into a bundle destined for a public issue. Redaction is
    not a backstop for that: .netrc/.pem bodies do not match the credential
    patterns. So the path is refused outright, and ``kirocrew doctor --bundle``
    names it as left out.
    """
    override = os.environ.get("KIRO_CHAT_LOG_FILE")
    if not override:
        return None
    p = Path(override)
    return p if is_sensitive_path(str(p)) else None


def _kiro_cli_chat_log() -> Path | None:
    """Locate the kiro-cli chat log (``<runtime-or-tmp>/kiro-log/kiro-chat.log``)."""
    override = os.environ.get("KIRO_CHAT_LOG_FILE")
    if override:
        refused = refused_chat_log_override()
        if refused is not None:
            logger.warning("ignoring KIRO_CHAT_LOG_FILE: %s resolves to a sensitive path", refused)
            return None
        p = Path(override)
        return p if _usable_log(p) else None
    for base in _kiro_log_dirs():
        for level in _kiro_log_levels(base):
            p = level / "kiro-chat.log"
            if _usable_log(p):
                return p
    return None


def _kiro_cli_extra_logs(*, every_kept: bool = False) -> list[Path]:
    # kiro-cli 3.x's per-process logs go after the kiro-log ones; readers name them by folder.
    home_logs = diagnostics_kiro_home_logs.protocol_logs(every_kept=every_kept)
    out: list[Path] = []
    for base in _kiro_log_dirs():
        for level in _kiro_log_levels(base):
            for name in ("mcp.log", "lsp.log"):
                p = level / name
                if _usable_log(p) and p.stat().st_size > 0:
                    out.append(p)
            if out:
                # One log dir wins; do not mix members from two of them, or the
                # zip would carry two different `mcp.log` entries under one name.
                return out + home_logs
    return out + home_logs


def _scratch_kiro_chat_logs() -> list[Path]:
    """Per-process kiro-cli chat logs under agent scratch, newest first.

    On Linux and macOS ``agent_scratch.scratch_env`` pins the log of every
    kiro-cli Kiro Crew spawns to ``<scratch root>/<dir>/kiro-log/kiro-chat.log``,
    which none of :func:`_kiro_log_dirs`' shared candidates reach. On Windows the
    log is not pinned, and kiro-cli writes it to ``<dir>/kiro-log/logs/`` instead
    (see :func:`_kiro_log_levels`); the flat path wins when both exist. Each
    directory level must pass :func:`_usable_dir` and the log :func:`_usable_log`, so a
    linked scratch dir or ``kiro-log`` is skipped rather than walked out of the
    tree. Sorted by the log's mtime and capped at :data:`_MAX_SCRATCH_CHAT_LOGS`.
    A dead process's directory is swept once it has been idle about an hour
    (``agent_scratch.sweep_dead_scratch``), so its log is collectable until then.
    """
    root = agent_scratch.scratch_root()
    if not _usable_dir(root):
        return []
    try:
        children = list(root.iterdir())
    except OSError:
        return []
    found: list[tuple[float, Path]] = []
    for child in children:
        log_dir = child / agent_scratch.KIRO_CLI_LOG_SUBDIR
        try:
            if not (_usable_dir(child) and _usable_dir(log_dir)):
                continue
            for level in _kiro_log_levels(log_dir):
                log = level / agent_scratch.KIRO_CLI_CHAT_LOG_NAME
                if _usable_log(log):
                    found.append((log.lstat().st_mtime, log))
                    break
        except OSError:
            continue
    found.sort(key=lambda entry: entry[0], reverse=True)
    return [log for _, log in found[:_MAX_SCRATCH_CHAT_LOGS]]


def _scratch_log_dir_name(log: Path) -> str:
    """The scratch dir name for a log :func:`_scratch_kiro_chat_logs` returned.

    The log sits at ``<dir>/kiro-log/kiro-chat.log`` or, on Windows,
    ``<dir>/kiro-log/logs/kiro-chat.log``; both name the member for ``<dir>``.
    """
    log_dir = log.parent
    if (
        log_dir.name == _KIRO_LOG_NESTED_SUBDIR
        and log_dir.parent.name == agent_scratch.KIRO_CLI_LOG_SUBDIR
    ):
        log_dir = log_dir.parent
    return log_dir.parent.name


# ── Live log reader (kiro_cli_logs MCP tool) ─────────────────────────────────
# A dedicated read-only view of kiro-cli's OWN protocol logs, so the agent
# driving kiro-cli has first-hand diagnostics when the backend rejects a turn.
# The sources sit OUTSIDE the eight fenced identity stores
# (``identity_stores.IDENTITY_STORE_ROOTS`` -> ``kiro-log/{mcp,lsp}.log`` under
# XDG_RUNTIME_DIR|TMPDIR, and ``mcp.log`` under ``<kiro home>/logs/<stamp>-<pid>/``).
#
# SCOPE IS THE SECURITY PROPERTY, not just the redaction. Two sources kiro-cli
# writes are deliberately NOT read, for the same reason:
#
# * ``sessions/cli/<sid>.jsonl`` transcripts, and
# * ``kiro-chat.log`` — never a per-session file. The shared one is one FIXED
#   host path (see :func:`_kiro_cli_chat_log`), so on a host running one gateway
#   with many concurrent sessions (web, CLI, messaging, subagents, cron) it
#   interleaves every session's request/response traffic. The per-process one
#   in each spawned kiro-cli's scratch dir (see :func:`_scratch_kiro_chat_logs`)
#   is per RUNTIME, and one runtime can
#   serve several sessions, so even the calling runtime's own log can carry
#   sessions other than the caller.
#
# Both carry CONVERSATION PROSE across the session boundary, and ``_scrub`` is a
# CREDENTIAL pass: it strips tokens/headers/cookies, not prose. There is no
# per-session kiro-cli chat log to scope to and no reliable per-session
# delimiter in either one, so an agent-callable read of either would hand session
# A's private conversation to session B with nothing to narrow it — and a
# disclosure into a model context cannot be recalled. The bundle collector still
# includes the chat logs because that path is USER->USER (the user triggers the
# collection and downloads it for their own machine); this tool is CROSS-SESSION
# and therefore stays on the mcp/lsp protocol logs, which explain a rejected
# turn without carrying the conversation.
#
# This does NOT open a path carve-out on the fence: the output still flows
# through the exact ``_scrub`` stack the bundle uses
# (``redact_exfiltration_urls`` then ``redact_credentials`` then
# ``_EXTRA_REDACTIONS``), so redaction closes the credential gap while the
# narrow source list closes the conversation-content one. Two controls, because
# redaction alone cannot reach the second: it is a per-pattern pass, and
# conversation prose matches no pattern. The source list is therefore the
# primary control here and the redaction is the secondary one.
#
# THE PROPERTY THIS SCOPE DEPENDS ON, and how it is held. mcp.log / lsp.log are
# safe to read here only while they record protocol TRAFFIC (method names, ids,
# timings, errors) and not full frame BODIES. They have the shared ``kiro-chat.log``'s
# single-fixed-path, all-sessions-interleaved shape, so payload content is the
# ONLY thing separating them, and an MCP ``tools/call`` frame carries
# conversation-derived arguments (search queries, message bodies, file contents).
#
# Measured on kiro-cli 2.21.1: mcp.log is empty (0 bytes) across a session making
# continuous MCP tool calls, and every lsp.log record is a single-line
# ``<timestamp> ERROR <module>: <message>`` with no JSON-RPC envelope and a
# longest line of 313 bytes. Sentinel strings passed as tool-call ARGUMENTS in
# that same session appear in neither file, so this binary logs no frame payloads.
# On kiro-cli 3.5.0 the per-process ``<kiro home>/logs`` mcp.log holds one JSON event per
# line, and a tool call is an ``mcp.callTool.ok`` record of ids only: no arguments, no result.
#
# That is a measurement of one version, not a guarantee about a component this
# repo neither builds nor pins, so a later kiro-cli could start logging bodies.
# :func:`_looks_like_protocol_frames` is the tripwire for exactly that: a source
# whose text carries serialized frames is REFUSED whole and visibly, so the drift
# surfaces as a refusal rather than as a silent widening. Refusing the whole
# source is deliberate -- it decides only whether a file is the KIND the tool
# assumes, and never claims to separate one session's frames from another's.

#: Hard ceiling on the returned text PER SOURCE, independent of ``tail``. A log
#: tail is precisely the shape that deadlocks a pipe, so the bound is by BYTES;
#: ``tail`` (lines) narrows within it but can never raise it.
_MAX_LOG_READ_BYTES = 64 * 1024
#: Ceiling on the WHOLE assembled response, and the reason the per-source cap
#: above is divided among the sources rather than applied to each in full.
#:
#: The MCP transport has its own ceiling: every tool response leaves through
#: ``validation.build_tool_response``, which calls ``sanitize_response`` -- and
#: that truncation drops the TAIL (``text[:max_len]``). For a LOG TAIL that is
#: the worst possible end to lose: the newest lines are the entire reason the
#: tool was called, and its ``[response truncated]`` marker reads like the tool
#: cut the OLDEST content, which is the normal convention for a tail. So the
#: agent would be misled about which end it lost, not merely short-changed.
#:
#: This reader therefore does its own trimming, from the FRONT, so the newest
#: output always survives and the drop is labelled for what it is. Kept a round
#: number well under the transport's limit rather than imported from
#: ``validation``: ``diagnostics`` does not otherwise depend on that module, and
#: ``test_response_budget_stays_under_the_transport_ceiling`` imports both and
#: pins the relationship, so the invariant is enforced without the coupling.
#: (``mcp_tools/skills.py`` bounds its own fields against the same ceiling for
#: the same reason, so this is an existing contract, not a new one.)
_MAX_LOG_RESPONSE_CHARS = 80_000
#: Prepended when the response budget forced older output out. Deliberately
#: says which end went, since the transport's own marker does not.
_RESPONSE_TRIM_NOTE = (
    "...[older output dropped to fit the tool-response limit; "
    "the NEWEST lines are kept -- narrow with `tail` or `since` to see more]...\n"
)
#: Default line count when the caller does not pass ``tail``.
_DEFAULT_LOG_TAIL = 200


def _read_log_tail(path: Path, max_bytes: int, keep_cut_line: bool = False) -> str | None:
    """Tail a log file through one descriptor, refusing a symlinked final component.

    Closes the check-then-open TOCTOU window that a plain ``path.open()`` leaves:
    the source directories include the world-writable ``/tmp/kiro-log``, so a
    local principal could swap a validated regular file for a symlink to
    ``~/.ssh/config`` between the ``is_sensitive_path`` check and the read, and a
    following ``open`` would return the sensitive target's bytes (redaction is no
    backstop — a ``.ssh``/``.pem`` body matches no credential pattern).

    Where the platform offers ``O_NOFOLLOW`` (POSIX) the open uses it, so the
    kernel refuses at open time if the final component is a symlink (``ELOOP``);
    the descriptor is then ``fstat``-confirmed to be a regular file and THAT
    descriptor is tailed, so the bytes returned are provably from the path that
    was validated, not one swapped in afterward. ``O_NOFOLLOW`` guards only the
    FINAL component; the intermediate dirs are the source pickers' own fixed,
    non-symlinked anchors (``_usable_dir`` already rejects a linked ``kiro-log``).

    Where the platform lacks ``O_NOFOLLOW`` (Windows) the flag is omitted, and an
    ``is_symlink`` check plus the regular-file ``fstat`` is not enough on its own:
    a Windows JUNCTION is a reparse point ``is_symlink`` does not report, and it
    is the only link an unprivileged Windows user can create -- so the platform
    where planting one is easiest is the platform with no kernel no-follow. A
    reparse point swapped in after the check and pointing at a regular sensitive
    file satisfies ``S_ISREG``, and its bytes would reach the caller.

    An IDENTITY MATCH closes that, and it closes it on every platform rather than
    only the one missing a flag. ``os.lstat`` describes the path WITHOUT following
    its final component, ``os.fstat`` describes what the descriptor actually
    opened, and this function refuses unless the two name the same file
    (``st_dev``/``st_ino``; on Windows those come from the file's volume and
    index). Two things fail that comparison: a final component that is a link of
    any kind, because ``lstat`` sees the link while the descriptor sees its
    target, and a swap landing between the ``lstat`` and the open, because the
    descriptor then holds a different file. So the bytes returned are provably
    from the path that was checked. ``O_NOFOLLOW`` remains a POSIX
    STRENGTHENING -- it refuses at open time rather than after -- not a
    precondition for reading.

    This is the module's ONLY tail reader: both the agent-facing
    :func:`read_kiro_cli_logs` and :func:`collect_bundle` read through it, so the
    check-then-open hardening cannot be present in one path and missing in the
    other (a second reader with mirrored comments would drift).

    Returns ``None`` (skip this source) on any refusal or non-regular file rather
    than raising. The byte cut lands on a LINE boundary, same as the bundle
    collector's own tail: a cut inside ``Authorization: Basic <b64>`` would keep
    the credential and drop the header token that redacts it, so the partial
    first line is discarded; with *keep_cut_line* it stays after the marker, with the
    byte before the window, for the caller to judge and drop. When the window holds
    NO newline at all -- the file's final line is itself longer than ``max_bytes``
    -- there is no boundary to cut on and the whole chunk is a partial line, so
    only the truncation marker is returned. That case loses one oversized entry,
    which is the correct trade against emitting a fragment whose redaction anchor
    was cut away.

    ``O_NONBLOCK`` is set for the same check-then-open window: ``O_NOFOLLOW``
    refuses a swapped-in SYMLINK, but the same local writer to the world-writable
    ``/tmp/kiro-log`` can swap the validated regular file for a FIFO, and an
    ``O_RDONLY`` open of a FIFO with no writer BLOCKS INDEFINITELY — the
    ``S_ISREG`` guard below cannot run, because it only sees a descriptor the
    open already returned, so the agent's tool call would hang rather than be
    refused. With ``O_NONBLOCK`` the FIFO open returns immediately and the
    ``S_ISREG`` check then rejects it. It is a no-op for the regular-file case
    (``O_NONBLOCK`` has no effect on regular-file reads).
    """
    fd = _open_log_checked(path)
    if fd is None:
        return None
    try:
        raw = _tail_fd(fd, max_bytes, keep_cut_line)
    finally:
        os.close(fd)
    return None if raw is None else raw.decode("utf-8", errors="replace")


def _open_log_checked(path: Path) -> int | None:
    """The descriptor :func:`_read_log_tail` tails, checked as it describes; None on refusal."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        # lstat BEFORE the open, and do not follow the final component: this is
        # the identity the descriptor below must match.
        pre = os.lstat(path)
    except OSError:
        return None
    try:
        if platform_compat.IS_WINDOWS:  # shares delete, so holding it never blocks a delete
            fd = platform_compat.open_file_for_shared_read(path)
        else:
            fd = os.open(str(path), flags)
    except OSError:
        # ELOOP (final component is a symlink, where O_NOFOLLOW is honored) lands
        # here too — refuse, do not fall back to a following open.
        return None
    ok = False
    try:
        # Windows: text mode, as a CRT open is (CRLF reads as LF); no O_TEXT off Windows.
        if platform_compat.IS_WINDOWS and (o_text := getattr(os, "O_TEXT", None)) is not None:
            import msvcrt

            msvcrt.setmode(fd, o_text)  # type: ignore[attr-defined,unused-ignore]
        st = os.fstat(fd)
        if not stat_module.S_ISREG(st.st_mode):
            return None
        if (st.st_dev, st.st_ino) != (pre.st_dev, pre.st_ino):
            # The descriptor is not the file that was checked: either the final
            # component is a link the open followed (lstat saw the link, fstat
            # sees its target) or it was swapped between the two calls. This is
            # the whole Windows defense, where there is no O_NOFOLLOW to refuse
            # a junction at open time, and it costs one stat on every platform.
            return None
        ok = True
        return fd
    except OSError:
        return None
    finally:
        if not ok:
            os.close(fd)


def _tail_fd(fd: int, max_bytes: int, keep_cut_line: bool = False) -> bytes | None:
    """The newest at most *max_bytes* of *fd*, cut as :func:`_read_log_tail` cuts; None on error."""
    try:
        size = os.fstat(fd).st_size
        # From a byte before the window, so one opening right after a newline keeps its first line.
        os.lseek(fd, max(0, size - max_bytes - 1), os.SEEK_SET)
        if size > max_bytes:
            marker = _cut_note(max_bytes).encode()
            raw = bounded_read.bounded_read_fd(fd, max_bytes + 1)
            # Drop the partial line the offset landed inside (line-boundary cut), or keep it.
            nl = raw.find(b"\n")
            if nl == -1:
                # No newline anywhere in the window: the file's final line is
                # itself longer than max_bytes, so the WHOLE chunk is one
                # partial line and there is no boundary to cut on. Return only
                # the marker. Emitting the fragment would be a credential
                # disclosure, not a cosmetic truncation: `_EXTRA_REDACTIONS`
                # anchors on the header NAME and redacts to end-of-line, so a
                # cut landing after `Authorization:` but before its value
                # strips the token that redacts it and hands the raw secret to
                # the caller -- and the caller here is an agent's model
                # context. A serialized JSON-RPC frame is exactly the shape
                # that gets this long. Dropping one oversized entry loses
                # evidence; keeping half of it leaks.
                raw = marker
            else:
                raw = marker + (raw if keep_cut_line else raw[nl + 1 :])
        else:
            # `size` is a snapshot, so the read is bounded by `max_bytes` and not
            # by EOF: a file being appended to faster than this loop drains it
            # never reaches EOF, and an unbounded loop would grow `chunks` until
            # the MCP process is OOM-killed. The world-writable log directory is
            # exactly where a local writer can do that, and it is the same
            # adversary O_NOFOLLOW and O_NONBLOCK are here for. `max_bytes` is a
            # hard ceiling on every branch, plus the one byte before the truncating window.
            chunks: list[bytes] = []
            remaining = max_bytes
            while remaining > 0:
                block = os.read(fd, min(1 << 16, remaining))
                if not block:
                    break
                chunks.append(block)
                remaining -= len(block)
            raw = b"".join(chunks)
    except OSError:
        return None
    return raw


def _tail_lines(text: str, tail: int) -> str:
    """Keep the last ``tail`` lines of ``text`` (whole file when tail <= 0)."""
    if tail <= 0:
        return text
    lines = text.splitlines(keepends=True)
    if len(lines) <= tail:
        return text
    return "".join(lines[-tail:])


def _filter_since(text: str, since: str) -> str:
    """Keep only events at/after ``since``, each with its own continuation lines.

    A record's timestamp (a text line's leading token, a 3.x JSON event's
    ``timestamp`` field) is ISO-ish, so a lexical compare against ``since`` is a
    monotone filter without parsing every timestamp shape. Any leading slice of the
    timestamp works: a bare calendar day, or a day plus hour to narrow within it.

    A line with no recognizable leading timestamp is a CONTINUATION of the event
    above it (a JSON body, a stack trace), so it inherits that event's verdict:
    kept when the event was kept, dropped when the event was filtered out. Both
    halves matter. Keeping continuations unconditionally leaves orphaned bodies
    from events ``since`` rejected -- so the filter would not actually narrow the
    window, and the bulk of an old event (its payload) would ride along without
    the header line that identified it. Dropping them unconditionally would
    silently cut a kept event's own multi-line frame in half.

    Continuation lines appearing BEFORE any timestamped line are kept: that is
    the truncation marker :func:`_read_log_tail` prepends, plus any fragment
    ahead of the first full event, and there is no earlier verdict to inherit.
    """
    since = since.strip()
    if not since:
        return text
    out: list[str] = []
    # No event seen yet -> keep, so the truncation marker survives.
    event_kept = True
    for line in text.splitlines(keepends=True):
        # A record START carries the timestamp and sets the verdict the following
        # continuation lines inherit. Same predicate the boundary trim uses, so a
        # line the two classify differently cannot exist.
        if (stamp := _record_timestamp(line)) is not None:
            event_kept = stamp[: len(since)] >= since
        if not event_kept:
            continue
        out.append(line)
    return "".join(out)


#: A serialized JSON-RPC ENVELOPE KEY. Its presence means a source is recording
#: protocol FRAMES rather than log records, which is the one condition under which
#: reading it would cross the session boundary this tool's source list exists to
#: hold: a ``tools/call`` frame carries conversation-derived arguments.
#:
#: Keyed on the quoted JSON key rather than on line LENGTH. Length is the obvious
#: signal and the wrong one: a legitimate record can be long (a deep path, a
#: wrapped error, a stack frame), so a length rule both misses a short frame and
#: refuses honest output. The quoted-key form also does not fire on prose that
#: merely mentions the protocol, e.g. ``failed to parse jsonrpc reply``.
_FRAME_BODY_MARKER = re.compile(r'"jsonrpc"\s*:|"params"\s*:\s*[{\[]|"result"\s*:\s*[{\[]')


#: Leading text of the note :func:`_read_log_tail` prepends to a cut window. Both
#: that function and :func:`_begin_at_event_boundary` key on it, so it lives here
#: rather than being spelled twice.
_TRUNCATION_NOTE_PREFIX = "...[truncated"

#: The shape that STARTS a log record, at column 0 of a text line or as a 3.x JSON
#: event's ``timestamp`` value: an ISO calendar date, then ``T`` or a space before
#: the time. Any other line is a continuation of the record above it.
#:
#: A bare "leading digit" test is not enough, and the difference is a disclosure
#: rather than a tidiness point: a serialized frame can hold a JSON array of bare
#: numbers, so ``      1000000,`` begins with a digit and would pass as a record
#: boundary -- which lets :func:`_begin_at_event_boundary` stop trimming inside a
#: frame and return the argument text after it. A JSON number cannot match this
#: pattern, because ``1234-56-78`` is not a number and a quoted string starts with
#: ``"``.
_RECORD_START = re.compile(r"\d{4}-\d{2}-\d{2}[T ]")


def _record_timestamp(line: str) -> str | None:
    """Text led by the timestamp of the record ``line`` STARTS; None if it continues one.

    One predicate for both :func:`_begin_at_event_boundary` and
    :func:`_filter_since`, which each need the same event/continuation split. Two
    copies would drift, and here they would drift on a security boundary. The line is
    judged as written: a record starts at column 0, and an indented line continues one.
    """
    if _RECORD_START.match(line):
        return line
    return diagnostics_kiro_home_logs.json_event_timestamp(line)


def _begin_at_event_boundary(text: str, bundle: bool = False) -> str:
    """Drop leading lines of a CUT window until a timestamped event starts one.

    Closes a bypass in :func:`_looks_like_protocol_frames`. That check keys on the
    envelope tokens of a serialized frame, and in a pretty-printed frame those sit
    at the TOP. :func:`_read_log_tail` cuts from the front, so an oversized
    multiline frame can have its envelope fall outside the window while its
    trailing ARGUMENT lines remain -- the marker then finds nothing and those
    lines, which carry another session's conversation content, are returned.

    A cut window whose first line is not an event is therefore sitting inside a
    record whose beginning is gone, and nothing here can know what that record
    was. Those orphaned lines are discarded, so the window starts where a record
    does. A frame that STARTS inside the window still carries its envelope and is
    caught by the marker, so the two together cover both positions of the cut. A
    window with no event line at all yields the note alone.

    Only a CUT window is trimmed. When nothing was truncated the first line is
    genuinely the file's own first line, so there is no orphan to drop, and
    trimming would discard real output for no safety gain. A window counts as cut
    when its first line starts with the cut note, so a file that itself starts with
    that note is trimmed too: that can drop lines, never keep one.

    :func:`collect_bundle` trims a cut member too, with *bundle*, which reads a record
    start with :func:`diagnostics_bundle_names.starts_record`, the line test its name
    rules end a value at. A cut can land inside a record whose credential NAME is gone
    while the value's next lines remain, and no rule finds a value without its
    name, so those lines are dropped as well. The line after the note is the cut
    line :func:`_read_log_tail` keeps, always dropped; it and each non-blank line
    dropped after it pass the next record start over too when
    :func:`diagnostics_bundle_names.opens_value` says a value may start there. The
    window then starts only where a value read from its name would have ended
    anyway. The bundle splits lines at ``\\n`` alone, as its name rules read lines, and
    judges each line as :func:`_scrub` will read it, hidden characters stripped; the
    agent-facing reader's split is unchanged. The cost is the cut record's
    remaining lines, or the whole window for a member whose lines never start a record.
    """
    lines = re.split(r"(?<=\n)", text) if bundle else text.splitlines(keepends=True)
    if not lines or not lines[0].startswith(_TRUNCATION_NOTE_PREFIX):
        return text
    note, rest = lines[0], lines[1:]
    # The bundle drops the cut line, and a record after a dropped line that may open a value.
    opens = False
    if bundle and rest:
        opens = diagnostics_bundle_names.opens_value(strip_hidden_unicode(rest.pop(0)), cut=True)
    for i, line in enumerate(rest):
        seen = strip_hidden_unicode(line) if bundle else line
        # A record START, not merely a leading digit: a frame's JSON array of bare
        # numbers would pass that looser test and let the trim stop inside the frame.
        if (bundle and not opens and diagnostics_bundle_names.starts_record(seen)) or (
            not bundle and _record_timestamp(line) is not None
        ):
            return note + "".join(rest[i:])
        if bundle and seen.strip():
            opens = diagnostics_bundle_names.opens_value(seen)
    return note


def _cut_note(max_bytes: int) -> str:
    """The line :func:`_read_log_tail` puts before the last *max_bytes* of a longer log."""
    return f"{_TRUNCATION_NOTE_PREFIX}: showing last {max_bytes} bytes]...\n"


def _without_lead_in(clean: str) -> str:
    """A cut member's scrubbed text without its first :data:`_LEAD_IN_BYTES` characters.

    A rule finds a credential by what comes before it: a value by its name, a private key
    by its BEGIN line. So the cut a reader sees is made after the scrub, at a line break,
    and only what is left of a secret longer than the lead-in can follow it. The lead-in is
    counted from the START of the scrubbed text, as the scrub changes lengths: a count from
    the end would reach back to the raw cut when the scrub shortens the text. A lead-in that
    shrinks costs ordinary lines after it instead.
    """
    rest = clean.partition("\n")[2]
    # The first line that starts at or after the lead-in's end, or nothing.
    start = ("\n" + rest).find("\n", _LEAD_IN_BYTES)
    return _cut_note(_MAX_MEMBER_BYTES) + (rest[start:] if start >= 0 else "")


def _scrub_member(text: str) -> tuple[str, int, int]:
    """:func:`_scrub_bundle` for a log as :func:`_read_log_tail` read it for the bundle.

    A cut one is scrubbed from a record start, so no value is kept without its name, and
    cut again after the scrub. A copy that was cut when it was kept, whose first line is
    that cut's note, was read whole here: it has no lead-in and keeps its own note.
    """
    clean, secrets, collapses = _scrub_bundle(_begin_at_event_boundary(text, bundle=True))
    if text.startswith(_cut_note(_MAX_MEMBER_BYTES + _LEAD_IN_BYTES)):
        clean = _without_lead_in(clean)
    return clean, secrets, collapses


def _looks_like_protocol_frames(text: str) -> bool:
    """True when ``text`` reads as serialized JSON-RPC frames rather than records.

    The tripwire behind this tool's scope argument. That argument holds only while
    mcp.log / lsp.log record protocol TRAFFIC and not frame BODIES -- a property
    of kiro-cli, which this repo neither builds nor pins. Rather than leave the
    assumption asserted and undetectable, a source that trips this is REFUSED
    whole, so a kiro-cli that starts logging payloads produces a visible refusal
    instead of a silent widening.

    Refusing the whole source is the point, and it is what separates this from the
    filter this module deliberately does not implement: a per-line filter over
    interleaved sessions would look scoped without being scoped, which is worse
    than nothing. This makes no claim to separate one session's frames from
    another's -- it decides only whether the file is the KIND of file the tool
    assumes, and stops if it is not.
    """
    return _FRAME_BODY_MARKER.search(text) is not None


def read_kiro_cli_logs(
    *,
    tail: int | None = None,
    since: str | None = None,
) -> str:
    """Redacted tail of kiro-cli's own PROTOCOL logs, for diagnosing a rejected turn.

    Reads ONLY kiro-cli's mcp/lsp logs in ``kiro-log`` and the per-process ``mcp.log``
    of :mod:`diagnostics_kiro_home_logs` — never the fenced identity stores, and
    deliberately NOT the two conversation-bearing sources kiro-cli also writes:

    * ``sessions/cli/<sid>.jsonl`` transcripts, and
    * ``kiro-chat.log``, which is never a per-session file: the shared one is ONE
      fixed host path, so a host running one gateway with many concurrent
      sessions interleaves every session's traffic into it, and the per-process
      one in agent scratch (:func:`_scratch_kiro_chat_logs`) holds every session
      its runtime serves, the calling session's own runtime included.

    Both are conversation content shared across gateway sessions (including
    incognito/temporary ones), and ``_scrub`` is a CREDENTIAL pass that does not
    narrow prose — so returning either would disclose another session's private
    conversation to the calling session, with no per-session delimiter available
    to filter on. This tool therefore stays on the mcp/lsp protocol logs, which
    are what explain a rejected turn. :func:`collect_bundle` still includes the
    chat logs because that path is user-to-user (the user triggers the collection
    and downloads it themselves); this one is cross-session.

    Every source is byte-capped, line-tailed to ``tail`` (default
    :data:`_DEFAULT_LOG_TAIL`), optionally filtered to lines at/after ``since``,
    and then passed through the shared redaction stack via :func:`_scrub`.
    Returns a human-readable report with one ``===`` section per source, or a
    note when no logs exist.

    Output is bounded at BOTH levels, and the second one exists because of which
    END the transport drops. :data:`_MAX_LOG_READ_BYTES` caps each source (a log
    tail is the shape that deadlocks a pipe, so that bound is by BYTES; ``tail``
    narrows lines within it but can never raise it), and
    :data:`_MAX_LOG_RESPONSE_CHARS` caps the whole assembled response. Every MCP
    response leaves through ``validation.build_tool_response``, whose
    ``sanitize_response`` truncates the TAIL -- so left alone it would drop the
    NEWEST log lines, the entire reason a tail was requested, behind a marker
    that reads like the oldest were cut. This function therefore trims its own
    output from the FRONT and labels the drop, so the newest lines always
    survive.

    The read goes through :func:`_read_log_tail`, which opens each source and
    (where the platform offers ``O_NOFOLLOW``) refuses a symlinked final
    component at open time, tailing that same descriptor — so a symlink swapped in
    after the ``is_sensitive_path`` check (the source dirs include the shared
    ``/tmp/kiro-log``) is refused at open time rather than followed to a
    sensitive target. Redaction runs AFTER truncation on purpose: the byte cut
    lands on a line boundary, so no credential is separated from the header token
    that redacts it.
    """
    tail = _DEFAULT_LOG_TAIL if tail is None else tail
    sections: list[str] = []
    total_redactions = 0

    # mcp/lsp only; no `kiro-chat.log`, shared or per-process — see the docstring.
    sources: list[tuple[str, Path]] = []
    for p in _kiro_cli_extra_logs():
        folder = diagnostics_kiro_home_logs.folder_of(p)
        sources.append((f"{folder}/{p.name}" if folder else p.name, p))

    # Read the caps from the module at CALL time so a test can monkeypatch them.
    # Divide the response budget among the sources instead of giving each the
    # full per-source cap: `_read_log_tail` keeps the NEWEST bytes of whatever
    # window it is given, so dividing up front means every source contributes its
    # own newest lines and the assembled total already fits. Applying the full
    # cap to each and trimming afterwards would throw away one source entirely.
    max_bytes = min(_MAX_LOG_READ_BYTES, _MAX_LOG_RESPONSE_CHARS // max(len(sources), 1))

    for label, path in sources:
        try:
            # First-pass filters over the source pickers (defense in depth): a
            # symlink or a path resolving into a fenced/sensitive store is
            # skipped before we even open. On POSIX the authoritative guard
            # against a check-then-open swap is _read_log_tail's O_NOFOLLOW open;
            # on Windows (no O_NOFOLLOW) this pre-open is_symlink check plus
            # _read_log_tail's fstat regular-file check are the symlink defense.
            if path.is_symlink() or not path.is_file():
                continue
            if is_sensitive_path(str(path)):
                continue
        except OSError:
            continue
        text = _read_log_tail(path, max_bytes)
        if text is None:
            continue
        # A cut window can start inside a record whose beginning is gone. Discard
        # those orphaned lines FIRST, so the frame check below cannot be bypassed
        # by a multiline frame whose envelope fell outside the window.
        text = _begin_at_event_boundary(text)
        if _looks_like_protocol_frames(text):
            # Fail closed: this source is recording protocol FRAMES, not log
            # records, so it can carry another session's conversation-derived
            # arguments, and the scope argument for reading it does not cover
            # that. Refuse the whole source and SAY SO -- a silent skip reads as
            # "no logs", which is the same output as a healthy empty log.
            sections.append(
                f"=== {label} (REFUSED) ===\n"
                "This source contains serialized JSON-RPC frames rather than log\n"
                "records. Frame arguments carry conversation content from every\n"
                "session sharing this host file, so it is not readable here. Use\n"
                "the diagnostics bundle, which is a user-to-user path.\n"
            )
            continue
        if since:
            text = _filter_since(text, since)
        text = _tail_lines(text, tail)
        clean, n = _scrub(text)
        total_redactions += n
        sections.append(f"=== {label} ({n} secret(s) redacted) ===\n{clean.rstrip(chr(10))}\n")

    if not sections:
        return (
            "No kiro-cli protocol logs found. kiro-cli writes mcp.log / lsp.log "
            "under $XDG_RUNTIME_DIR|$TMPDIR|%TEMP%/kiro-log/ (kiro-log/logs/ on "
            "Windows), and kiro-cli 3.x mcp.log under ~/.kiro/logs/<stamp>-<pid>/ "
            "($KIRO_HOME/logs/ when set); none exist or are readable "
            "here. (kiro-chat.log can carry other sessions' conversations, so it "
            "is deliberately not a source for this tool.)"
        )
    header = (
        f"kiro-cli logs (tail={tail}"
        + (f", since={since}" if since else "")
        + f", {total_redactions} secret(s) redacted, capped at {max_bytes // 1024} KiB/source)\n"
    )
    out = header + "\n".join(sections)
    if len(out) <= _MAX_LOG_RESPONSE_CHARS:
        return out
    # Belt and braces over the pre-read division above, which bounds BYTES while
    # the transport's ceiling counts CHARACTERS: `_scrub` can grow the text (a
    # short token replaced by `[REDACTED]`), and the section framing adds to it.
    # Keep the header and the NEWEST characters; the header must survive because
    # it is what states the tail/since/redaction count the rest is read against.
    budget = _MAX_LOG_RESPONSE_CHARS - len(header) - len(_RESPONSE_TRIM_NOTE)
    if budget <= 0:
        # Degenerate only if the ceiling is set below the framing itself.
        return (header + _RESPONSE_TRIM_NOTE)[:_MAX_LOG_RESPONSE_CHARS]
    kept = out[-budget:]
    # Start on a line boundary, purely so the first surviving line is readable:
    # unlike the cut in `_read_log_tail`, this one cannot expose a credential,
    # because `_scrub` has already run over every section above.
    nl = kept.find("\n")
    if nl != -1:
        kept = kept[nl + 1 :]
    return header + _RESPONSE_TRIM_NOTE + kept


def _macos_crash_reports() -> list[Path]:
    """Newest kiro-cli / kiro .ips crash reports (macOS only)."""
    if sys.platform != "darwin":
        return []
    reports: list[Path] = []
    for base in (
        Path.home() / "Library" / "Logs" / "DiagnosticReports",
        Path("/Library/Logs/DiagnosticReports"),
    ):
        if not _usable_dir(base):
            continue
        try:
            reports.extend(p for p in base.glob("kiro*.ips") if p.is_file() and not p.is_symlink())
        except OSError:
            continue
    reports.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return reports[:_MAX_IPS_REPORTS]


def _kiro_cli_version() -> str:
    """The installed kiro-cli's ``--version`` line for ``versions.txt``.

    Reached from the dashboard's ``POST /api/diagnostics/collect``, so it fires
    on a click, not only from a TTY. The binary is pinned through
    :func:`kiro_crew.kiro_cli.pin_kiro_cli` — an absolute path from the known
    install directories with the inherited ``PATH`` excluded — because a bare
    argv0 would be re-resolved inside ``exec`` against a ``PATH`` that can lead
    with an agent-writable directory. No pin means no spawn.

    Distinct answers, because a maintainer reads this line first: the version, a
    plain ``unavailable`` when no backend is installed or the probe failed, and
    a distinct line when kiro-cli exists only through ``PATH`` — that one names
    the operator's fix rather than misreporting a working install as absent.
    Where nothing runs kiro-cli (``crewmate_harness.kiro_cli_outside_installation``)
    an installed copy is named and not run: ``kas_engine:`` holds the version.
    Everything is contained: diagnostics must work precisely when the rest of
    the system is broken, so a raising lookup degrades like a failed spawn.
    """
    # Deferred: the bundle module brings the agent-SDK pin with it, which this
    # module -- imported on the dashboard's boot path -- does not need until a
    # bundle is collected.
    from kiro_crew import crewmate_harness
    from kiro_crew.agent_sdk import kas_bundle

    try:
        binary, unpinned_exists = pin_kiro_cli()
        if binary is None:
            if unpinned_exists:
                return f"not pinned ({PATH_ONLY_INSTALL_NOTE})"
            if (
                kas_bundle.kas_selected_for_a_role()
                and crewmate_harness.kiro_cli_outside_installation()
            ):
                # Absent AND not part of this installation: the selected harness
                # runs Crew's own engine (``kas_engine:`` beside this line). A bare
                # ``unavailable`` would read as the gap it is on the relay route.
                return "unavailable (not used: KAS runs Kiro Crew's own engine bundle)"
            return "unavailable"
        if crewmate_harness.kiro_cli_outside_installation():
            return "installed, not run (nothing here runs kiro-cli; see kas_engine)"
        out = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            **UTF8_TEXT,
            timeout=5,
            check=False,
        )
        return (out.stdout or out.stderr).strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _kas_engine_version() -> str:
    """The engine line for ``versions.txt``: what the KAS bundle route runs, if selected.

    ``not selected`` when the installation is on the relay route (or another
    harness), so the kiro-cli line above it is the one that matters; on the bundle
    route the installed engine with the release pin beside it, or ``not installed``
    with the command, because a maintainer reading a bundle from such a host wants
    the engine version where they would otherwise look for kiro-cli's. Contained
    like the kiro-cli probe: a raising config read degrades to ``unknown``.
    """
    from kiro_crew.agent_sdk import kas_bundle

    try:
        if not kas_bundle.kas_selected_for_a_role():
            return "not selected"
        engine = kas_bundle.installed_engine_label()
        pin = kas_bundle.host_pin_version()
        if engine is None:
            return f"not installed (release pins KAS {pin}; kirocrew kas install)"
        return f"{engine} (release pins KAS {pin})"
    except Exception:  # noqa: BLE001 - diagnostics must survive a broken setup
        return "unknown"


#: PEP 440 prerelease segment — see
#: :data:`kiro_crew.release_channel._PEP440_PRERELEASE`, which owns the rule.
#: Kept here only so the pattern is greppable from this module's tests.
_PEP440_PRERELEASE = release_channel._PEP440_PRERELEASE


def _provenance() -> release_channel.Provenance:
    """What this build can prove about its release identity.

    Thin alias for :func:`kiro_crew.release_channel.provenance`, which owns the
    rule (and documents why a classifier over the raw version stamp is not
    enough) — the status payload keeps its own three-valued read of
    :func:`kiro_crew.release_channel.channel` without importing this collector.

    Passes this module's ``__version__`` EXPLICITLY rather than letting the
    other module read its own: every version-dependent field in the pre-filled
    issue URL and the bundle comes from ``diagnostics.__version__``, so a single
    patch point keeps them internally consistent instead of letting the channel
    and the version field disagree.

    Called ONCE per bundle, by :func:`collect_bundle`, which keeps the answer on
    ``BundleResult.provenance`` for every member and link built from it; a
    second call mid-collection would read host state that may have changed.
    """
    return release_channel.provenance(__version__)


#: Release channel -> repository label. Owned by :mod:`release_channel` so the
#: dashboard, this flow, and the triage workflow share one vocabulary.
_CHANNEL_LABELS = release_channel.CHANNEL_LABELS

#: ``beacon.distribution()`` value -> the exact option text of bug_report.yml's
#: "How is it installed?" dropdown. Prefilling a dropdown requires the option
#: string VERBATIM; an unmatched value leaves the field empty rather than
#: erroring, so a drift here degrades to "user picks it themselves".
_INSTALL_OPTIONS = {
    "dmg": "Desktop app",
    "appimage": "Desktop app",
    "deb": "Desktop app (deb)",
    "rpm": "Desktop app (rpm)",
    "nsis": "Desktop app",
    "wheel": "pip / pipx",
    "docker": "Docker",
    "source": "From source",
}

#: Release channel -> the exact option text of bug_report.yml's "Release
#: channel" dropdown. Same verbatim-match requirement as ``_INSTALL_OPTIONS``;
#: ``test_diagnostics.py`` asserts both maps against the template's real option
#: lists so a rename there cannot silently stop prefilling.
_CHANNEL_OPTIONS = release_channel.CHANNEL_FORM_OPTIONS


#: ``versions.txt``'s ``version_alignment:`` in a bundle the gateway collects, but for an
#: update it staged itself: its files are not the selected package of a side-by-side
#: install (an update promoted from the CLI, a desktop update), so they would read aligned.
_ALIGNMENT_NOT_CHECKED = (
    "not checked (collected inside the gateway, which cannot read a side-by-side"
    " install's selected package; `kirocrew doctor --bundle` compares them)"
)


def _machine_line() -> str:
    """``versions.txt``'s ``machine:`` value: the process architecture, and on Windows
    the host's beside it when they differ (``AMD64 (emulated on ARM64)``), the same
    label the System page shows."""
    machine = platform.machine()
    if sys.platform != "win32":
        return machine
    # Lazy: this module loads in every chat helper server, whose module set is
    # budgeted (test_mcp_helper_after_first_calls_budget), and only Windows needs it.
    from kiro_crew.dashboard import system_windows_probes

    return system_windows_probes.windows_machine_label(machine)


def _versions_text(
    note: str, identity: release_channel.Provenance, version_alignment: str | None = None
) -> str:
    # Private, so it keeps everything the public report may not: the raw stamp
    # (a repackager's build id), the distribution metadata it was weighed
    # against, and the channel record -- the evidence behind `channel:`.
    # ``identity`` is the caller's one resolution for the whole bundle (see
    # ``BundleResult.provenance``); this function must not take a second one.
    lines = [
        f"kirocrew_version: {identity.version}",
        f"release: {identity.release}",
        f"distribution_version: {identity.distribution or 'unavailable'}",
        f"channel: {identity.channel or 'unknown'}",
        f"channel_record: {identity.recorded or 'absent'}",
        f"version_alignment: {version_alignment or _ALIGNMENT_NOT_CHECKED}",
        f"kiro_cli_version: {_kiro_cli_version()}",
        f"kas_engine: {_kas_engine_version()}",
        f"python: {platform.python_version()}",
        f"platform: {platform.platform()}",
        f"machine: {_machine_line()}",
        f"collected_at: {datetime.now(timezone.utc).isoformat()}",
        f"data_home: {config_dir()}",
    ]
    if note.strip():
        lines.append("")
        lines.append("user_note:")
        lines.append(note.strip())
    return "\n".join(lines) + "\n"


def _issue_url(result: BundleResult, note: str, *, prefill: bool = True) -> str:
    """Build the pre-filled new-issue URL the modal's primary button opens.

    Routes through the ``bug_report.yml`` ISSUE FORM rather than posting a
    free-form ``body=``, for two reasons that both serve triage:

    * **The channel label is attached at filing time.** ``labels=`` carries
      ``channel: <lane>`` derived from the running build, so a nightly or
      insider report is filterable the instant it lands — no maintainer has to
      read a version string out of the body to know which lane it came from,
      and ``issue-triage.yml``'s model never gets a chance to guess it. Only
      when the lane is PROVEN, though: a create-time label outlives whatever
      the reporter picks in the dropdown, so a build that cannot prove its lane
      (a repackager's stamp with no corroborating metadata or record, or
      sources that contradict each other) files with the form's own
      ``Not sure`` and no ``channel:`` label, for a human to set. Guessing
      Stable there is how a packaged insider build's reports arrive labelled
      as a supported build's.
    * **The form's own fields arrive filled.** A free-form body skipped the
      form entirely, so reports from this flow lacked the version / install
      answers that triage reads. Field ids double as query params, so they can
      be prefilled from what the gateway already knows. The version is the
      PUBLIC release version: a repackager's four-part build stamp is folded
      onto the release it is a build of, because the stamp is that
      distribution's internal identifier and the public tracker has nothing to
      match it against. (The stamp itself stays in the bundle's private
      ``versions.txt``.)

    Deliberately NOT prefilled: ``platform``. The form's own help text warns
    that a guess there becomes a wrong ``platform:`` label, and the host OS is
    exactly a guess — it says where the bug was SEEN, not that it is specific
    to that OS. The ``search`` checkbox is also left untouched: it is an
    attestation, and prefilling an attestation makes it worthless.
    """
    # Imported lazily: ``beacon`` is a heavier module than diagnostics needs at
    # import time, and this is the only place that wants it.
    from kiro_crew import beacon

    # The bundle's own resolution, so the link explains the members it points
    # at; a result built without the collector has none and resolves once here.
    identity = result.provenance if result.provenance is not None else _provenance()
    labels = ["bug"]
    if identity.channel is not None:
        labels.append(_CHANNEL_LABELS[identity.channel])
    params = {
        "template": "bug_report.yml",
        "labels": ",".join(labels),
        "title": "[bug] ",
        "version": identity.release,
        "channel": (
            _CHANNEL_OPTIONS[identity.channel]
            if identity.channel is not None
            else release_channel.UNKNOWN_CHANNEL_FORM_OPTION
        ),
        "what-happened": note.strip() or "",
        "context": "\n".join(
            [
                f"Diagnostics bundle: `{result.filename}`",
                "",
                # No absolute path here: ``result.zip_path`` sits under the
                # data-home directory, so printing it would leak the OS login
                # into a public issue -- the very thing this collector scrubs
                # out of the bundle members. The filename above is enough to
                # match the attached .zip; the local path stays in the private
                # terminal output of ``kirocrew doctor``.
                f"{result.total_redactions} secret(s) auto-redacted"
                + (
                    f" and {result.path_collapses} path(s) collapsed to `~`"
                    " or host name(s) or login(s) replaced"
                    if result.path_collapses
                    else ""
                )
                + " before packaging.",
                *(
                    [diagnostics_login.residual_warning(result.login_residuals)]
                    if result.login_residuals
                    else []
                ),
                "",
                f"kiro-cli: `{_kiro_cli_version()}`",
                f"Host: `{platform.platform()}`",
                "",
                "<!-- Drag the .zip into this issue before submitting. -->",
            ]
        ),
    }
    install = _INSTALL_OPTIONS.get(beacon.distribution())
    if install:
        params["install"] = install
    if not prefill:
        # Terminal emission: drop the two free-form fields. `context` alone is
        # ~430 chars and `what-happened` carries the user's note, so with them
        # the query is over the exfil query-length threshold (200) even with
        # the note fitted to the dashboard link's 4,000-byte budget. What
        # remains comes from fixed option maps and the version stamp, so the
        # query is bounded by construction (~140 chars) and the printed link
        # survives `redact_exfiltration_urls` on any surface that scans it.
        # Nothing is lost: `kirocrew doctor` already prints the bundle path and
        # redaction count, and reports the kiro-cli/host versions in its own
        # output, which is everything `context` restates.
        params.pop("context", None)
        params.pop("what-happened", None)
    else:
        params["what-happened"] = diagnostics_issue_note.fit_note(
            params["what-happened"], len(_encode_issue_url({**params, "what-happened": ""}))
        )
    return _encode_issue_url(params)


def _encode_issue_url(params: dict[str, str]) -> str:
    """The new-issue link for the form fields *params*."""
    # quote (not quote_plus): a literal `+` in a version stamp or path would
    # decode back as a space under form-encoding, and `%20` is unambiguous
    # everywhere GitHub parses this.
    return f"{_ISSUE_NEW_URL}?" + urlencode(params, quote_via=quote)


def _tracker_issue_url(result: BundleResult, note: str, *, prefill: bool) -> str:
    """The new-issue link for *result*: the edition's tracker, else the public one.

    Reads the ``feedback`` CPP seam (``FeedbackTrackerProvider.report_issue_url``).
    ``None`` -- the public Default -- keeps :func:`_issue_url`'s pre-filled GitHub
    link byte-for-byte. A supplied URL REPLACES it rather than decorating it: the
    public query string is GitHub's bug-report form and means nothing appended to
    another tracker.

    Fail-closed per the CPP contract: a ``PlatformCompositionError`` (a
    non-standalone host whose companion does not compose) logs a warning and
    returns an empty link, keeping the diagnostic bundle usable without a
    standalone fallback. Any other adapter error, a non-string or an empty
    string degrades to the public link through the normal fallback path.
    """
    try:
        url = safe_context_call(
            lambda: current_context().feedback.report_issue_url(result, note, prefill=prefill),
            fallback=None,
            log_message="edition feedback tracker unavailable; using the public tracker",
        )
    except PlatformCompositionError:
        logger.warning("platform companion does not compose; skipping issue link")
        return ""
    if url is None:
        return _issue_url(result, note, prefill=prefill)
    if not isinstance(url, str) or not url.strip():
        logger.warning(
            "FeedbackTrackerProvider.report_issue_url() returned %s, expected a URL; "
            "using the public tracker",
            type(url).__name__,
        )
        return _issue_url(result, note, prefill=prefill)
    return url


def terminal_issue_url(result: BundleResult, note: str = "") -> str:
    """Issue link shaped for printing to a terminal rather than for a browser.

    The dashboard renders `BundleResult.github_issue_url` out of a JSON response
    that no redactor scans, so it keeps the pre-filled body, with a long note
    shortened to GitHub's link budget (``diagnostics_issue_note``). A link PRINTED
    to stdout has no such guarantee — it gets selected into chat, captured from a
    shell tool, or relayed by an agent, and on those paths a long pre-filled query
    reads as data carried out (``security.exfil.scan_exfiltration_urls``). This
    variant trades the pre-filled body for a link that arrives intact. An edition
    tracker gets the same ``prefill=False`` signal and owns keeping its query short.
    """
    return _tracker_issue_url(result, note, prefill=False)


def _prune_old_bundles(out_dir: Path, keep: int) -> None:
    """Keep only the newest ``keep`` diagnostics zips in ``out_dir``."""
    try:
        bundles = sorted(
            out_dir.glob("kirocrew-diagnostics-*.zip"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for stale in bundles[keep:]:
        try:
            stale.unlink()
        except OSError:
            pass


def collect_bundle(
    *,
    note: str = "",
    include_logs: bool = True,
    output_dir: Path | None = None,
    version_alignment: str | None = None,
    outside_gateway: bool = False,
) -> BundleResult:
    """Collect, redact, and zip a diagnostics bundle.

    Args:
        note: optional free-text description from the user (kept whole in the
            bundle and pre-filled into the GitHub issue body, shortened there
            when it would make the link too long).
        include_logs: when False, only versions + crash reports are bundled
            (no full gateway / chat logs) for a lighter, lower-sensitivity zip.
        output_dir: where to write the zip. Defaults to ``<data_home>/diagnostics``.
        version_alignment: the running gateway's version against the selected
            package's, as ``kirocrew doctor --bundle`` (or the dashboard, for an
            update the gateway staged) reads it. None records it as not checked.
        outside_gateway: True when the caller is not the gateway (``kirocrew
            doctor --bundle``), so ``memory.txt`` finds the running gateway from
            its lock instead of treating this process as the gateway.

    Returns:
        :class:`BundleResult` with the zip path and a pre-filled issue URL.
    """
    home = config_dir()
    out_dir = output_dir or (home / "diagnostics")
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        # The rule's suggested 0o644 is WRONG for a directory: it drops the owner
        # execute bit (making the dir untraversable) and adds world-read. 0o700 is
        # strictly MORE restrictive than the suggestion — owner-only, which is what
        # a dir holding local diagnostic logs wants. Suppression must sit on the
        # finding line (or the one directly above) for semgrep to honor it.
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        os.chmod(out_dir, 0o700)
    except OSError:
        pass

    # Scrub the user-supplied note up front for manifest.json AND the pre-filled
    # GitHub issue URL — a user may paste a secret (bearer token, key) into
    # "what happened?", so it needs the same redaction the log members get
    # below. versions.txt is built from the raw note and scrubbed as a whole, so
    # the note's redactions land in that member's tally like every other member's.
    raw_note = note or ""
    note, _, _ = _scrub_bundle(raw_note)

    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    filename = f"kirocrew-diagnostics-{stamp}-{uuid.uuid4().hex[:8]}.zip"
    zip_path = out_dir / filename

    result = BundleResult(zip_path=zip_path, filename=filename)

    # Resolve the release provenance ONCE, before the first member is written.
    # It reads two pieces of host state -- the `$KIROCREW_HOME/channel` record
    # and the installed dist-info -- and `set_release_channel` can rewrite the
    # record while this collector runs in a worker thread, so a per-member read
    # could put a `channel` in versions.txt that manifest.json contradicts,
    # beside a link that explains neither. One snapshot feeds all of them.
    identity = _provenance()
    result.provenance = identity

    # (member_name, source_path, gated_by_include_logs)
    text_sources: list[tuple[str, Path, bool]] = []
    if include_logs:
        text_sources.append(("gateway.log", home / "gateway.log", True))
        # gateway.log.prev, then the older boots kept in logs/gateway-boots. Only
        # boots that exist are listed; the loop below still refuses a symlink or
        # non-file.
        prev_log, *older_boot_logs = boot_log_paths(home / "gateway.log")
        text_sources.append((prev_log.name, prev_log, True))
        for boot_log in older_boot_logs:
            text_sources.append((f"gateway-boots/{boot_log.name}", boot_log, True))
        chat = _kiro_cli_chat_log()
        if chat is not None:
            text_sources.append(("kiro-chat.log", chat, True))
        for log in _scratch_kiro_chat_logs():
            # Named for its scratch dir: every per-process log is `kiro-chat.log`.
            text_sources.append((f"kiro-chat/{_scratch_log_dir_name(log)}.log", log, True))
        for extra in _kiro_cli_extra_logs(every_kept=True):
            # Named for its folder, like the scratch chat logs above, when it has one.
            folder = diagnostics_kiro_home_logs.folder_of(extra)
            member = f"kiro-cli-{extra.stem}/{folder}.log" if folder else f"kiro-cli-{extra.name}"
            text_sources.append((member, extra, True))

    # Crash artifacts are always useful and low-volume — include regardless.
    text_sources.append(("crash.log", home / "logs" / "crash.log", False))
    dumps_dir = home / "logs" / "crash-dumps"
    if _usable_dir(dumps_dir):
        # The sweep keeps an unexplained exit's header on purpose, and a clean-exit
        # marker is empty: neither may push a stall's stacks out of the bundle, so
        # markers stay out and those headers only fill the slots left over.
        try:
            unexplained = set(crash_dump_store.unexplained_exits(dumps_dir))
        except OSError:
            unexplained = set()  # an ordering hint only; the bundle goes on without it
        dumps = sorted(
            (
                p
                for p in dumps_dir.glob("*")
                if p.is_file()
                and not p.is_symlink()
                and not p.name.endswith(crash_dump_store.CLEAN_EXIT_SUFFIX)
            ),
            key=lambda p: (p not in unexplained, p.stat().st_mtime),
            reverse=True,
        )[:_MAX_CRASH_DUMPS]
        for d in dumps:
            text_sources.append((f"crash-dumps/{d.name}", d, False))
    for ips in _macos_crash_reports():
        text_sources.append((f"crash-reports/{ips.name}", ips, False))
    # What the host's memory looked like when it last turned critical. Imported
    # here: this module is on the dashboard's boot path, and ``kiro_crew.diag``
    # stays off it (test_mcp_debug pins that).
    from kiro_crew.diag import memory_snapshot

    for snap in memory_snapshot.latest_critical(
        home / memory_snapshot.DIAG_DIR_NAME, _MAX_MEMORY_SNAPSHOTS
    ):
        text_sources.append((f"memory-critical/{snap.name}", snap, False))

    # Create the archive 0o600 from the start (not chmod-after, which leaves a
    # world-readable window) — the bundle holds local diagnostic logs.
    #
    # os.O_BINARY is REQUIRED on Windows: os.open() there defaults to TEXT mode,
    # and os.fdopen(fd, "wb") cannot change the translation mode of an fd it was
    # handed. Every 0x0A in the DEFLATE stream would be written as 0x0D 0x0A,
    # desynchronising the central-directory offsets and producing an archive that
    # will not open. getattr keeps this a no-op on POSIX, which has no text mode.
    # Same reason as dashboard/handlers/files.py and dashboard/token_secret.py.
    _fd = os.open(
        zip_path,
        os.O_CREAT | os.O_WRONLY | os.O_TRUNC | getattr(os, "O_BINARY", 0),
        0o600,
    )
    with os.fdopen(_fd, "wb") as _raw, zipfile.ZipFile(_raw, "w", zipfile.ZIP_DEFLATED) as zf:
        # Generated members first.
        versions = _versions_text(raw_note, identity, version_alignment)
        # ``versions.txt`` carries the absolute ``data_home`` path
        # unconditionally, which embeds the OS login. Run it through the bundle
        # scrub stack so the archive does not ship a local path in a file whose
        # stated destination is a public issue.
        versions, versions_secrets, versions_collapses = _scrub_bundle(versions)
        zf.writestr("versions.txt", versions)
        result.included.append("versions.txt")
        result.redaction_summary["versions.txt"] = versions_secrets
        result.path_collapses += versions_collapses
        _tally_login_residuals(result, "versions.txt", versions)

        # Who holds the memory right now: host total and the biggest processes,
        # names and RSS only (memory_snapshot never writes a command line).
        memory, memory_secrets, memory_collapses = _scrub_bundle(
            memory_snapshot.render(
                find_gateway=memory_snapshot.running_gateway_pid if outside_gateway else None
            )
        )
        zf.writestr("memory.txt", memory)
        result.included.append("memory.txt")
        result.redaction_summary["memory.txt"] = memory_secrets
        result.path_collapses += memory_collapses
        _tally_login_residuals(result, "memory.txt", memory)

        for member, src, _gated in text_sources:
            try:
                # Never follow a symlink — a symlinked source could pull an
                # arbitrary off-tree target (e.g. ~/.ssh/id_rsa) into the bundle.
                if src.is_symlink() or not src.is_file():
                    result.skipped.append(member)
                    continue
            except OSError:
                result.skipped.append(member)
                continue
            # Same hardened reader the agent-facing tool uses: the check above is
            # check-then-open, and these sources include the world-writable
            # /tmp/kiro-log, so the O_NOFOLLOW|O_NONBLOCK open plus the fstat
            # regular-file check are what make the bytes provably come from the
            # path that was validated. Returns None (skip) instead of raising.
            text = _read_log_tail(src, _MAX_MEMBER_BYTES + _LEAD_IN_BYTES, keep_cut_line=True)
            if text is None:
                result.skipped.append(member)
                continue
            clean, secrets, collapses = _scrub_member(text)
            zf.writestr(member, clean)
            result.included.append(member)
            result.redaction_summary[member] = secrets
            result.path_collapses += collapses
            _tally_login_residuals(result, member, clean)

        # Manifest last so it reflects the final included/skipped/redaction state.
        # Its provenance keys are the machine-readable twin of ``versions.txt``,
        # written from the SAME snapshot: the raw stamp, the distribution
        # version and the channel record are the evidence the resolver weighed,
        # kept here because the bundle is private. A source that was silent is
        # JSON ``null``, not the text file's sentinel words -- a program reads
        # this one.
        manifest = {
            "tool": "kirocrew-diagnostics",
            "kirocrew_version": identity.version,
            "release": identity.release,
            "distribution_version": identity.distribution,
            "channel": identity.channel or "unknown",
            "channel_record": identity.recorded,
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "include_logs": include_logs,
            "note": note.strip(),
            "included": result.included,
            "skipped": result.skipped,
            "redaction_summary": result.redaction_summary,
            "total_redactions": result.total_redactions,
        }
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        result.included.append("manifest.json")

    result.github_issue_url = _tracker_issue_url(result, note, prefill=True)
    _prune_old_bundles(out_dir, _MAX_KEPT_BUNDLES)
    return result
