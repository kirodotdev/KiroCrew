"""Composition root for the Design Tweak backend.

The boundary modules own durable state, preview serving, dev-server plumbing,
and HTTP dispatch.  This module owns process creation, security-policy calls,
mutable runtime state, compatibility names, and process lifecycle.
"""

from __future__ import annotations

import atexit
import html as _html
import http.client
import json
import os
import re
import selectors
import shutil
import socket
import socketserver
import subprocess
import sys as _sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlparse

from kiro_crew.apps.builtins.design_tweak.backend import (
    dev_preview,
    http_api,
    preview_files,
    request_state,
)
from kiro_crew.apps.proxy_auth import verify_proxy_request
from kiro_crew.env import nvm_version_bin_dirs
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.platform.context import redact_via_context
from kiro_crew.platform_compat import (
    CREATE_NEW_PROCESS_GROUP,
    IS_MACOS,
    IS_POSIX,
    SIGKILL,
    SIGTERM,
    address_covers_loopback,
    find_port_listeners,
    get_ppid,
    is_link_or_junction,
    kill_process_tree,
    trusted_system_bin,
)
from kiro_crew.security import (
    DENIED_ROOT_PARTS,
    is_sensitive_path,
    path_contains_sensitive,
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.sel import sel
from kiro_crew.subprocess_utf8 import UTF8_TEXT

# These names are intentionally present on the runtime module.  Boundary
# implementations resolve them late through the server-owned network,
# filesystem, clock, and platform seams.
_RUNTIME_COMPAT_IMPORTS = (
    BaseHTTPRequestHandler,
    FileTooLargeError,
    SIGKILL,
    SIGTERM,
    _html,
    address_covers_loopback,
    cast,
    get_ppid,
    http.client,
    is_link_or_junction,
    is_sensitive_path,
    kill_process_tree,
    parse_qs,
    path_contains_sensitive,
    safe_read_file_bytes_nolink,
    selectors,
    sel,
    shutil,
    socket,
    tempfile,
    unquote,
    urllib.error,
    urllib.request,
    urlparse,
    uuid,
    verify_proxy_request,
)


class _RuntimeFacade:
    """Globals-backed runtime for detached module execution."""

    def __getattr__(self, name: str) -> Any:
        # A module object answers a missing name with AttributeError, and the
        # facade has to match: a bare ``globals()[name]`` raises KeyError, which
        # `getattr(runtime, name, default)` does not catch, so a probe with a
        # default would propagate instead of taking the default.
        try:
            return globals()[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        globals()[name] = value


# Normal imports use the real module object, so replacing ``server.<name>`` is
# immediately visible across every boundary.  Detached execution without a
# sys.modules entry uses the facade for the same live get/set semantics.
runtime: Any
if __name__ in _sys.modules:
    runtime = _sys.modules[__name__]
else:  # pragma: no cover - detached execution is exercised separately
    runtime = _RuntimeFacade()


def _manifest_version() -> str:
    """Read the backend version from its app manifest."""

    try:
        path = Path(__file__).resolve().parent.parent / "app.json"
        return str(json.loads(path.read_text("utf-8")).get("version", "")) or "0.0.0"
    except (OSError, ValueError):
        return "0.0.0"


VERSION = _manifest_version()
PORT = int(os.environ.get("PORT", 9110))
APP_NAME = os.environ.get("KIROCREW_APP_NAME") or "design-tweak"

PROXY_PUBLIC_BASE = f"/apps/{APP_NAME}/api/proxy/"
INJECT_PUBLIC = f"/apps/{APP_NAME}/api/proxy-inject.js"
INJECT_FILE = Path(__file__).resolve().parent.parent / "inject" / "select-to-edit.js"

# Exactly one legacy source is active: a local folder or an allow-listed
# loopback dev URL.  Registered projects carry their own live preview state.
_ROOT = ""
_TARGET = ""

_DATA_ENV = os.environ.get("KIROCREW_APP_DATA_DIR") or os.environ.get("KIROCREW_APP_DATA", "")
if _DATA_ENV:
    DATA_DIR = Path(_DATA_ENV).expanduser().resolve()
else:
    _home = os.environ.get("KIROCREW_HOME")
    _base = Path(_home).expanduser() if _home else Path(os.path.expanduser("~")) / ".kiro" / "crew"
    DATA_DIR = (_base / "apps" / APP_NAME / "data").resolve()

QUEUE_DIR = DATA_DIR / "queue"
HANDLED_DIR = DATA_DIR / "handled"
# The project registry lives at ``DATA_DIR / "config.json"`` and is resolved on
# every access (``request_state.config_file``), never frozen into a constant: a
# caller that repoints ``DATA_DIR`` to an isolated directory -- the way this
# module is sandboxed -- must have registry writes follow it, not land under the
# ``DATA_DIR`` captured at import.
# Directory creation stays in main(); imports are side-effect-free and never
# touch the operator's real data home.

# Directory trees this preview server must NEVER serve out of, whatever the user
# registered as a project root.
#
# WHY A TREE AND NOT MORE FILENAMES. `is_sensitive_path()` gates only the
# ENUMERATED LEAVES under the crew home (`security._CREW_SECRET_LEAVES`), so
# `is_sensitive_path("~/.kiro/crew")` is False and every unlisted file under it is
# servable. Registering `~` as a project is a natural pick when a site lives at
# `~/index.html`, and that alone put `~/.kiro/crew/apps/<app>/.app_secret` — the
# proxy-auth HMAC credential shared by every app backend — and
# `~/.kiro/crew/history/*.jsonl` (chat transcripts) one same-origin `fetch()` away
# from any script on the previewed page.
#
# Adding those two names to a denylist would close the two we happened to think
# of. Refusing the whole tree closes the class, including files a later release
# adds. `~/.kiro` is included because it is kiro-cli's own directory (it holds the
# auth store) and the crew home is nested inside it.
_HOME_REAL = os.path.realpath(os.path.expanduser("~"))
# The crew data home, resolved the same way `DATA_DIR` resolves it. Needed
# SEPARATELY from `DATA_DIR`: that is only this app's own subtree, so a relocated
# `KIROCREW_HOME` left the rest of the home — `history/*.jsonl` transcripts,
# `sessions.db`, the governance policy files — outside every entry below, and one
# `fetch()` from a previewed page away. The default path is already covered by the
# `~/.kiro` entry; this is what closes the custom-home case.
_CREW_HOME_ENV = os.environ.get("KIROCREW_HOME")
_CREW_HOME = (
    Path(_CREW_HOME_ENV).expanduser() if _CREW_HOME_ENV else Path(_HOME_REAL) / ".kiro" / "crew"
)
_KIROCREW_INTERNAL_DIRS: tuple[str, ...] = tuple(
    os.path.realpath(path)
    for path in (
        os.path.join(_HOME_REAL, ".kiro"),  # kiro-cli's dir; crew home nests inside
        os.path.join(_HOME_REAL, ".kirocrew"),  # pre-move legacy data home
        str(_CREW_HOME),  # a relocated crew home (KIROCREW_HOME)
        str(DATA_DIR),  # a relocated app data home (KIROCREW_APP_DATA_DIR)
    )
)

MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MB cap on a single payload
MAX_STATIC_BYTES = preview_files.MAX_STATIC_BYTES
# Ceiling on comments in ONE draft request. Generous for the intended use (a
# batch of visual edits is a handful, not hundreds) and low enough that a
# previewed page looping on `submitComment` cannot grow the queue file without
# bound. The draft is reviewable and Send is a separate step, so this bounds
# storage rather than gating the feature.
MAX_DRAFT_COMMENTS = 200
# Ceiling on entries in ONE thread, request-level or per comment. `/thread` is
# the agent's progress channel, so it is written far more often than a human
# comments — and every append rewrites the WHOLE record, so an unbounded thread
# costs quadratic rewrite work on top of unbounded disk. A stuck agent looping
# on progress posts is the realistic path there, not an attacker.
MAX_THREAD_ENTRIES = 500
# On-disk ceiling for ONE queue record. The SAME number gates the write and the
# read deliberately: a record the writer accepts but the reader refuses is a
# draft the user cannot see, and silently losing queued work is worse than
# refusing the append that would have caused it. Kept distinct from
# `MAX_BODY_BYTES` (which bounds ONE inbound payload) because a record
# accumulates many payloads over its life — they are equal today, and conflating
# them would let a change to the inbound cap move this ceiling by accident.
MAX_RECORD_BYTES = 2 * 1024 * 1024

_RecordTooLarge = request_state.RecordTooLarge
_PathEscape = request_state.PathEscape
_IncompleteBody = http_api.IncompleteBody
_ID_RE = request_state.REQUEST_ID_RE
_COMMENT_STATUSES = request_state.COMMENT_STATUSES

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})
# Credential dirs a previewed "project" folder may never be, shared with
# design_critique's local-target guard via kiro_crew.security. The shared
# `is_sensitive_path()` floor covers the crew home and the governance trust
# root; these are the plain dot-dirs it does not need to know about.
_DENIED_ROOT_PARTS = DENIED_ROOT_PARTS

# One native picker may own the foreground dialog.  Queue and registry
# read-modify-write transactions share one reentrant lock; process/network work
# remains outside it.
_PICK_LOCK = threading.Lock()
_QUEUE_LOCK = threading.RLock()

_CTYPE_OVERRIDES = preview_files.CTYPE_OVERRIDES
_CTYPE_DEFAULT = preview_files.CTYPE_DEFAULT
_PROXY_CTYPES = preview_files.PROXY_CTYPES
_ENTRY_CANDIDATES = preview_files.ENTRY_CANDIDATES
_SCAN_SKIP_DIRS = preview_files.SCAN_SKIP_DIRS
_SCRIPT_TAG_RE = preview_files.SCRIPT_TAG_RE
_ATTR_TYPE_MODULE_RE = preview_files.ATTR_TYPE_MODULE_RE
_ATTR_SRC_RE = preview_files.ATTR_SRC_RE
_UNBUNDLED_EXTS = preview_files.UNBUNDLED_EXTS
_PROJECT_SECRET_NAMES = preview_files.PROJECT_SECRET_NAMES
_PROJECT_SECRET_DIRS = preview_files.PROJECT_SECRET_DIRS
_PROJECT_SECRET_SUFFIXES = preview_files.PROJECT_SECRET_SUFFIXES
_PEM_PRIVATE_KEY_RE = preview_files.PEM_PRIVATE_KEY_RE
_PEM_MARKER_RE = preview_files.PEM_MARKER_RE
_PEM_BODY_RE = preview_files.PEM_BODY_RE
# Each loaded server-module instance owns its listener handles; detached or
# reloaded instances never share them.
_STATIC_SRV: dict[str, dict[str, Any]] = {}

_NODE_BIN_DIRS = dev_preview.NODE_BIN_DIRS
_nvm_version_bin_dirs = nvm_version_bin_dirs
_CHILD_ENV_STRIP = dev_preview.CHILD_ENV_STRIP
_CHILD_ENV_STRIP_PREFIXES = dev_preview.CHILD_ENV_STRIP_PREFIXES
_LOCKFILES = dev_preview.LOCKFILES
_DEV_SCRIPTS = dev_preview.DEV_SCRIPTS
_PROC_TREE_MAX_DEPTH = dev_preview.PROC_TREE_MAX_DEPTH
_LOG_TAIL_BYTES = dev_preview.LOG_TAIL_BYTES
_LOG_PORT_LIMIT = dev_preview.LOG_PORT_LIMIT
_ANSI_RE = dev_preview.ANSI_RE
_LOG_URL_RE = dev_preview.LOG_URL_RE

# An upstream header name never reaches here with a newline (http.client stops
# parsing at a malformed line); ``\Z`` and the escaped ``\$`` keep the package free
# of ``$`` for the regex-anchor contract without changing a match.
_HEADER_NAME_RE = re.compile(r"^[!#\$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_LSOF_TIMEOUT = 4
_PROBE_TIMEOUT = 1.5
_START_TIMEOUT = 45
_DEV_LOG_TAIL_CHARS = 800
# Read at most this many bytes from the END of the log into one buffer, then
# redact that whole buffer in a single pass. The window bounds memory yet is far
# wider than the retained tail, so a credential whose opening anchor (e.g. a PEM
# ``-----BEGIN ... PRIVATE KEY-----`` header) sits above the tail is still in the
# buffer the redactor sees. A single-pass redaction has no chunk seam a secret
# could straddle to escape scrubbing.
_DEV_LOG_READ_WINDOW = 64 * 1024
# PEM private-key END marker: any "-----END ... PRIVATE KEY-----", the same
# spelling the redaction floor's PEM branch matches through from its BEGIN
# anchor. `_drop_truncated_window_head` masks a mid-file window through the
# first one it finds, since the region before it may be the body of a key whose
# BEGIN header sat above the window start, which the floor's BEGIN-anchored PEM
# branch cannot match.
_PEM_END_RE = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")
# A line that is nothing but PEM/base64 key-body material: the base64 charset
# ([A-Za-z0-9+/=]) with no spaces. Matches the anchorless body of a key whose
# BEGIN header sat above a mid-file window start, when no END marker falls
# inside the window for the END-masking to catch.
_PEM_BODY_LINE_RE = re.compile(r"[A-Za-z0-9+/=]+")
_STOP_GRACE = 3
_RELAY_TIMEOUT = 30
_WS_IDLE = 3600
_CLIENT_READ_TIMEOUT = preview_files.CLIENT_READ_TIMEOUT
_OVERLAY_PATH = preview_files.OVERLAY_PATH
_is_loopback_request = preview_files.is_loopback_request

_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
_CREDENTIAL_REQUEST_HEADERS = {"cookie", "authorization"}
_CREDENTIAL_RESPONSE_HEADERS = {"set-cookie", "set-cookie2"}

# Owned processes and adopted-server proxies share this table.  ``proc is None``
# means the listener belongs to the user and only our proxy may be stopped.
_DEV_PROCS: dict[str, dict[str, Any]] = {}


# ---------------------------------------------------------------------------
# Durable state compatibility surface
# ---------------------------------------------------------------------------


def _is_kirocrew_internal(target: Path) -> bool:
    return request_state.is_kirocrew_internal(runtime, target)


def _contained(base: Path | str, candidate: str = "") -> Path:
    return request_state.contain_path(base, candidate)


def _request_file(base: Path, rid: str) -> Path:
    return request_state.request_file(runtime, base, rid)


def _atomic_write_json(
    path: Path,
    payload: dict,
    *,
    max_bytes: int | None = None,
) -> None:
    return request_state.atomic_write_json(runtime, path, payload, max_bytes=max_bytes)


def _load_cfg() -> dict:
    return request_state.load_config(runtime)


def _save_cfg(cfg: dict) -> None:
    return request_state.save_config(runtime, cfg)


_CFG = _load_cfg()


def _active_project() -> dict | None:
    return request_state.active_project(runtime)


def _next_number(project_id: str = "") -> int:
    return request_state.next_request_number(runtime, project_id)


def _new_id() -> str:
    return request_state.new_request_id()


def _now_iso() -> str:
    return request_state.utc_now_iso()


def _pending_files() -> list[Path]:
    return request_state.pending_files(runtime)


def _el_name(el: dict) -> str:
    return request_state.element_name(el)


def _request_status(req: dict) -> str:
    return request_state.request_status(req)


def _is_draft(req: dict) -> bool:
    return request_state.is_draft(runtime, req)


def _redact_text(value: object) -> str:
    """Apply the redaction floor to one string, URLs before credentials.

    The order is load-bearing: `redact_exfiltration_urls` keys off the URL's
    host, so a credential-first pass would rewrite a token inside a URL to
    `[REDACTED: credential]` and leave the exfiltration host itself standing.
    That is why both edges route through this one function rather than inlining
    the pair — a second copy of the order is how the two edges drift.
    """

    text, _ = redact_exfiltration_urls(str(value or ""))
    text, _ = redact_credentials(text)
    return text


def _redact_incoming_thread_text(value: object) -> str:
    """Redact agent-authored thread text before it reaches durable storage.

    Named separately from `_redact_text` because it guards the opposite edge:
    the panel renders this text later, so a leaked credential must not exist on
    disk in the first place. It is applied per-field, not to the whole payload —
    `role` and `status` are allow-listed to fixed vocabularies and `ts` is
    generated server-side, so none of them can persist an arbitrary string.
    """

    return _redact_text(value)


def _redact_thread(thread: object) -> list[dict]:
    return request_state.redact_thread(runtime, thread)


def _summarize_comment(comment: dict) -> dict:
    return request_state.summarize_comment(runtime, comment)


def _summarize(request: dict) -> dict:
    return request_state.summarize_request(runtime, request)


def _proj_for_preview(preview_url: str) -> tuple[dict | None, str]:
    return request_state.project_for_preview(runtime, preview_url)


def _project_by_id(project_id: str) -> dict | None:
    return request_state.project_by_id(runtime, project_id)


def _resolve_project(payload: dict) -> tuple[str, str, str]:
    return request_state.resolve_project(runtime, payload)


def _contained_source(root: str, rel: str) -> str:
    return request_state.contained_source(runtime, root, rel)


def _sanitize_selection_sources(sel_obj: Any, root: str) -> None:
    return request_state.sanitize_selection_sources(runtime, sel_obj, root)


def _read_request(fp: Path) -> dict | None:
    return request_state.read_request(runtime, fp)


def _write_request(fp: Path, req: dict) -> None:
    return request_state.write_request(runtime, fp, req)


def _find_request(rid: str) -> Path | None:
    return request_state.find_request(runtime, rid)


def _open_draft_file(project_id: str) -> Path | None:
    return request_state.open_draft_file(runtime, project_id)


def _valid_target(url: str) -> bool:
    return request_state.valid_target(runtime, url)


def _valid_root(path: str) -> Path | None:
    return request_state.valid_root(runtime, path)


# Resume the active, still-readable project without creating any directory.
_boot_active = _active_project()
if _boot_active:
    _boot_root = _valid_root(_boot_active.get("path", ""))
    if _boot_root is not None:
        _ROOT = str(_boot_root)


# ---------------------------------------------------------------------------
# File preview compatibility surface
# ---------------------------------------------------------------------------


def _guess_ctype(p: Path) -> str:
    return preview_files.guess_ctype(runtime, p)


def _safe_upstream_ctype(raw: str | None, path: str) -> str:
    return preview_files.safe_upstream_ctype(runtime, raw, path)


def _header_value(value: str) -> str:
    """Strip controls and bound a value before a response-header sink."""

    cleaned = "".join(ch for ch in value if ch.isprintable() and ch not in "\r\n")
    return cleaned[:256]


def _unbundled_entry(html: bytes) -> str:
    return preview_files.unbundled_entry(runtime, html)


def _find_entry(folder: Path, root: Path | None = None) -> Path | None:
    return preview_files.find_entry(runtime, folder, root)


def _scan_html(root: Path, limit: int = 40, max_depth: int = 3) -> list[str]:
    return preview_files.scan_html(runtime, root, limit, max_depth)


def _rewrite_html(
    body: bytes,
    base: str | None = PROXY_PUBLIC_BASE,
    script: str = INJECT_PUBLIC,
) -> bytes:
    return preview_files.rewrite_html(runtime, body, base, script)


def _needs_dev_server_body(root: Path, page: Path, entry: str) -> bytes:
    return preview_files.needs_dev_server_body(runtime, root, page, entry)


def _no_entry_response(
    root: Path,
    folder: Path,
    base: str,
    missing: str = "",
) -> tuple[int, str, bytes]:
    return preview_files.no_entry_response(runtime, root, folder, base, missing)


def _contains_credential(data: bytes) -> bool:
    return preview_files.contains_credential(runtime, data)


def _is_project_secret(root: Path, target: Path) -> bool:
    return preview_files.is_project_secret(runtime, root, target)


def _static_response(
    root_str: str,
    rel: str,
    base: str,
    script: str = INJECT_PUBLIC,
) -> tuple[int, str, bytes]:
    return preview_files.static_response(runtime, root_str, rel, base, script)


def _static_preview_base(project_id: str) -> str:
    return preview_files.static_preview_base(runtime, project_id)


def _stop_static_preview(project_id: str) -> None:
    return preview_files.stop_static_preview(runtime, project_id)


def _static_preview_url(project_id: str) -> str:
    return preview_files.static_preview_url(runtime, project_id)


class _StaticInjectHandler(preview_files.StaticInjectHandlerBase):
    runtime = runtime
    timeout = _CLIENT_READ_TIMEOUT


# ---------------------------------------------------------------------------
# Dev-server discovery, lifecycle, and proxy compatibility surface
# ---------------------------------------------------------------------------


def _lsof_fields(args: list[str]) -> list[dict]:
    """Run the trusted system lsof binary and parse its field records."""

    lsof = trusted_system_bin("lsof")
    if not lsof:
        return []
    try:
        result = subprocess.run(
            [lsof, *args],
            capture_output=True,
            timeout=_LSOF_TIMEOUT,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    out: list[dict] = []
    pid = ""
    for line in result.stdout.splitlines():
        if not line:
            continue
        tag, value = line[0], line[1:]
        if tag == "p":
            pid = value
        elif tag == "n":
            out.append({"pid": pid, "name": value})
    return out


def _tcp_listeners(port: int) -> list[Any]:
    """Enumerate LISTEN sockets on one TCP port through the shared primitive.

    Kept in the composition root because it is an audited process sink like
    ``_lsof_fields``: ``platform_compat.find_port_listeners`` shells out to the
    platform's own tool (``lsof`` on POSIX, in-box ``netstat`` on Windows) and
    already owns the hard parts — the OEM console codepage, locale-independent
    LISTEN detection, and telling a v4 wildcard bind from a v6-only one.  This
    app must not grow a second copy of that parse.
    """

    return find_port_listeners(port)


def _loopback_listeners() -> dict[int, int]:
    return dev_preview.loopback_listeners(runtime)


def _cwd_for_pids(pids: list[int]) -> dict[int, str]:
    return dev_preview.cwd_for_pids(runtime, pids)


def _dev_log_ports(log_path: str) -> list[int]:
    return dev_preview.dev_log_ports(runtime, log_path)


def _owned_listener(log_path: str, root_pid: int, pgid: int | None) -> dict | None:
    return dev_preview.owned_listener(runtime, log_path, root_pid, pgid)


def _serves_html(port: int) -> bool:
    return dev_preview.serves_html(runtime, port)


def _detect_dev_servers(root: Path, probe: bool = True) -> list[dict]:
    return dev_preview.detect_dev_servers(runtime, root, probe)


def _auto_dev_server(root: Path) -> str:
    return dev_preview.auto_dev_server(runtime, root)


def _node_bin_dirs() -> list[Path]:
    return dev_preview.node_bin_dirs(runtime)


def _resolve_bin(name: str) -> Path | None:
    return dev_preview.resolve_bin(runtime, name)


def _child_env(bin_dir: Path) -> dict:
    return dev_preview.child_env(runtime, bin_dir)


def _pkg_scripts(root: Path) -> dict:
    return dev_preview.pkg_scripts(runtime, root)


def _dev_command(root: Path) -> list[str]:
    return dev_preview.dev_command(runtime, root)


def _classify_project(root: Path) -> dict:
    return dev_preview.classify_project(runtime, root)


def _stop_inject_proxy(rec: dict) -> None:
    return dev_preview.stop_inject_proxy(runtime, rec)


def _start_inject_proxy(dev_url: str) -> tuple[object | None, str]:
    return dev_preview.start_inject_proxy(runtime, dev_url)


def _front_with_proxy(project_id: str, dev_url: str) -> str:
    return dev_preview.front_with_proxy(runtime, project_id, dev_url)


def _stop_dev_proc(project_id: str) -> bool:
    return dev_preview.stop_dev_proc(runtime, project_id)


def _stop_all_dev_procs() -> None:
    return dev_preview.stop_all_dev_procs(runtime)


def _dev_proc_alive(project_id: str) -> bool:
    return dev_preview.dev_proc_alive(runtime, project_id)


def _in_proc_tree(pid: int, root_pid: int, pgid: int | None) -> bool:
    return dev_preview.in_proc_tree(runtime, pid, root_pid, pgid)


class _DevProxyHandler(dev_preview.DevProxyHandlerBase):
    runtime = runtime
    timeout = _CLIENT_READ_TIMEOUT


def _read_dev_log_tail(log: Path) -> str:
    """Return the bounded, redacted diagnostic tail of a failed dev-server launch.

    Read at most ``_DEV_LOG_READ_WINDOW`` bytes from the END of the log into one
    buffer, redact that whole buffer in a single ``redact_via_context`` pass so a
    loaded companion's credential policy applies, then keep the last
    ``_DEV_LOG_TAIL_CHARS`` characters. The window bounds memory while
    staying far wider than the retained tail.

    When the log is larger than the window the read starts mid-file, so the
    window's own start is UNTRUSTED: it can slice through a credential, orphaning
    a secret's body from the opening anchor the redactor keys on. A ``-----BEGIN
    ... PRIVATE KEY-----`` header that sat before the window leaves an anchorless
    key body at the window start that the header-anchored redactor would miss.
    So on a truncated read ``_drop_truncated_window_head`` drops through the
    first newline (the partial first line) and any leading run of two or more
    base64-only lines, then masks everything up to and including the first
    ``-----END ... PRIVATE KEY-----`` marker left in the window, whether or not
    a ``BEGIN`` precedes it, all before redaction. Redacting in one pass over
    what remains leaves no boundary a secret could straddle to escape scrubbing.
    """

    try:
        with log.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            start = max(0, size - _DEV_LOG_READ_WINDOW)
            handle.seek(start)
            # Cap the read LENGTH, not just its start: a descendant that
            # inherited the log fd can keep appending after the parent exits, so
            # an unsized read() would follow the file to its live EOF and defeat
            # the bound. Reading at most _DEV_LOG_READ_WINDOW bytes keeps memory
            # bounded regardless.
            window = handle.read(_DEV_LOG_READ_WINDOW).decode("utf-8", errors="replace")
    except OSError:
        return ""
    if start > 0:
        window = _drop_truncated_window_head(window)
    return redact_via_context(window)[-_DEV_LOG_TAIL_CHARS:]


def _drop_truncated_window_head(window: str) -> str:
    """Discard the untrusted head of a window that began mid-file.

    The first line is partial (the read cut into it). Beyond it, a key whose
    ``BEGIN`` header sat above the window start leaves an anchorless body the
    header-anchored redactor cannot scrub. Two guards remove it: drop through
    the first newline and a leading run of two or more PEM/base64 body lines,
    then mask through the first ``-----END ... PRIVATE KEY-----`` marker. The
    leading-body drop is the only guard when NO END marker falls inside the
    window (so the END-mask never fires); the END-mask additionally covers a
    later full PEM. Between them they remove a bisected key body that ends at an
    END marker inside the window, or that opens the window, after the partial
    first line, as one unbroken run of two or more base64-only lines.
    """

    # Drop the whole first line unconditionally. On a mid-file read the first
    # line is normally a fragment the seek bisected, so it is discarded. When the
    # seek happens to land exactly on a line boundary this drops one intact line
    # too — that is deliberate and cheap: at worst one non-secret diagnostic line
    # is lost from a bounded tail, and paying it always keeps this guard simple
    # rather than reconstructing whether the preceding byte was a newline.
    newline = window.find("\n")
    if newline != -1:
        window = window[newline + 1 :]
    # Then drop the LEADING run of PEM/base64 key-body lines — only the base64
    # charset ([A-Za-z0-9+/=]), no spaces — but ONLY when that run is TWO OR MORE
    # consecutive such lines. A wrapped PEM key body is always multi-line (PEM
    # wraps base64 at 64 chars), so a run of ≥2 base64-only lines at the head of a
    # mid-file window is the anchorless body of a key whose ``BEGIN`` header sat
    # above the window start — and when NO ``-----END ... PRIVATE KEY-----`` marker
    # falls inside the window the END-masking below never fires, so those body
    # lines would otherwise reach the redactor and a later labeled secret shrinking
    # under redaction could leave them in the retained tail. Requiring ≥2 lines is
    # what keeps a single legitimate base64-charset diagnostic line (a hash, an id,
    # a long token) from being discarded. Dropping the run covers the no-END case
    # when the body opens the window as one unbroken run, regardless of any END;
    # it costs at most a run of non-secret base64-shaped diagnostic lines from a
    # bounded tail.
    lines = window.split("\n")
    run = 0
    for line in lines:
        stripped = line.strip()
        if stripped and _PEM_BODY_LINE_RE.fullmatch(stripped):
            run += 1
            continue
        break
    if run >= 2:
        window = "\n".join(lines[run:])
    # Mask through the first END marker in the window. On a mid-file read the
    # region before that END is untrusted: it may hold the anchorless body of a
    # key whose BEGIN header sat above the window start. Discarding it costs at
    # most the diagnostic text before that END, including any on the END's own
    # line (a self-contained PEM in it the redactor would scrub anyway), while
    # keeping it can leak an orphaned key body. Masking through the FIRST END
    # unconditionally is why a later ``BEGIN`` cannot re-expose the bisected
    # body: a preceding-BEGIN test would skip the mask exactly when an orphan
    # body with no END of its own in the window is followed by a fresh full PEM.
    end = _PEM_END_RE.search(window)
    if end is not None:
        window = window[end.end() :]
    return window


def _start_dev_proc(project_id: str, root: Path) -> dict:
    """Start an owned project dev server and discover the port it selected."""

    if _dev_proc_alive(project_id):
        rec = _DEV_PROCS[project_id]
        return {
            "ok": True,
            "url": rec.get("proxyUrl") or rec["url"],
            "devUrl": rec["url"],
            "already": True,
        }
    _stop_dev_proc(project_id)

    cmd = _dev_command(root)
    if not cmd:
        return {
            "ok": False,
            "error": "No dev script found in package.json (looked for: "
            + ", ".join(_DEV_SCRIPTS)
            + ").",
        }

    # Resolve the executable before spawn; the backend deliberately does not
    # trust an agent-writable PATH for this process boundary.
    binary = _resolve_bin(cmd[0])
    if binary is None:
        looked = ", ".join(str(directory) for directory in _node_bin_dirs()[:4])
        return {
            "ok": False,
            "error": f"Could not find `{cmd[0]}`. Design Tweak's backend does not inherit "
            f"your shell's PATH, and {cmd[0]} is not in the usual places "
            f"({looked}…). Start the dev server yourself, then press "
            f"Dev server to connect to it.",
        }

    if not (root / "node_modules").is_dir():
        return {
            "ok": False,
            "error": f"node_modules is missing — run `{cmd[0]} install` in {root.name} first.",
        }

    try:
        log = _contained(DATA_DIR, f"devserver-{project_id}.log")
    except _PathEscape:
        return {"ok": False, "error": f"invalid project id: {project_id!r}"}
    try:
        handle = log.open("wb")
        proc = subprocess.Popen(  # noqa: S603 (user's own project)
            [str(binary), *cmd[1:]],
            cwd=str(root),
            stdout=handle,
            stderr=subprocess.STDOUT,
            env=_child_env(binary.parent),
            # npm-style launchers fork the listener, so each owned process gets a
            # platform-appropriate group/tree that cleanup can terminate.
            start_new_session=IS_POSIX,
            creationflags=CREATE_NEW_PROCESS_GROUP,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"could not start `{' '.join(cmd)}`: {exc}"}

    pgid = None
    if IS_POSIX:
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            pgid = None
    _DEV_PROCS[project_id] = {
        "proc": proc,
        "pgid": pgid,
        "url": "",
        "log": str(log),
        "proxy": None,
        "proxyUrl": "",
        "proxyFor": "",
    }

    deadline = time.time() + _START_TIMEOUT
    while time.time() < deadline:
        if proc.poll() is not None:
            tail = _read_dev_log_tail(log)
            _DEV_PROCS.pop(project_id, None)
            return {
                "ok": False,
                "error": f"`{' '.join(cmd)}` exited ({proc.returncode}).",
                "log": tail,
            }
        # Two discovery channels, historical one first. `_detect_dev_servers`
        # matches on port -> pid -> working directory and stays authoritative
        # wherever it can answer. `_owned_listener` covers the hosts where it
        # structurally cannot — Windows has no pid -> cwd source in this repo, and
        # neither does a POSIX box without `lsof`. There the old single-channel
        # loop ran the full timeout, then `_stop_dev_proc` KILLED a perfectly
        # healthy dev server and reported it as never having started.
        candidate = next(
            (
                found
                for found in _detect_dev_servers(root, probe=False)
                if found["pid"] == proc.pid or _in_proc_tree(found["pid"], proc.pid, pgid)
            ),
            None,
        )
        if candidate is None:
            candidate = _owned_listener(str(log), proc.pid, pgid)
        if candidate is not None:
            _DEV_PROCS[project_id]["url"] = candidate["url"]
            framed = _front_with_proxy(project_id, candidate["url"])
            return {
                "ok": True,
                "url": framed,
                "devUrl": candidate["url"],
                "port": candidate["port"],
                "injected": bool(framed) and framed != candidate["url"],
            }
        time.sleep(0.4)

    _stop_dev_proc(project_id)
    result: dict[str, Any] = {
        "ok": False,
        "error": f"`{' '.join(cmd)}` did not start listening within {_START_TIMEOUT}s.",
    }
    return result


class Handler(http_api.Handler):
    runtime = runtime

    def _h_pick_folder(self) -> None:
        """Open the trusted macOS native folder picker."""

        if not IS_MACOS:
            # Honest degradation rather than a dead end: the panel's manual path
            # field registers a project identically, so this refuses on every
            # non-macOS host rather than only where the native chooser is absent.
            # This is the path Linux has always taken; Windows now joins it rather
            # than being excluded over it.
            return self._json(501, {"error": "native picker is macOS-only"})
        if not _PICK_LOCK.acquire(blocking=False):
            return self._json(409, {"error": "a folder picker is already open"})
        try:
            script = (
                'tell application "System Events" to activate\n'
                'POSIX path of (choose folder with prompt "Select a web app folder for Design Tweak")'
            )
            osascript = trusted_system_bin("osascript")
            if not osascript:
                return self._json(
                    501,
                    {
                        "error": "native picker is unavailable",
                        "code": "picker_unavailable",
                    },
                )
            result = subprocess.run(
                [osascript, "-e", script],
                capture_output=True,
                timeout=180,
                **UTF8_TEXT,
            )
        except subprocess.TimeoutExpired:
            return self._json(408, {"error": "picker timed out"})
        except OSError as exc:
            return self._json(500, {"error": str(exc)})
        finally:
            _PICK_LOCK.release()
        if result.returncode != 0:
            error = (result.stderr or "").strip()
            if "-128" in error or "canceled" in error.lower():
                return self._json(200, {"ok": False, "canceled": True})
            return self._json(500, {"error": error[-200:] or "picker failed"})
        path = result.stdout.strip().rstrip("/")
        if not path:
            return self._json(200, {"ok": False, "canceled": True})
        return self._json(200, {"ok": True, "path": path})


atexit.register(_stop_all_dev_procs)


class _Server(ThreadingHTTPServer):
    """The listener, with the address-reuse flag bound to the platform.

    ``http.server.HTTPServer`` hardcodes ``allow_reuse_address = 1``, and that flag
    does not mean the same thing on both families. On POSIX it only waives
    TIME_WAIT so a restart can rebind. On Windows ``SO_REUSEADDR`` additionally
    lets a socket bind an address that already has a LIVE listener, so a second
    Design Tweak backend on ``PORT`` would bind successfully and the two would
    split incoming requests instead of one failing.

    The gateway detects a port collision by checking that the spawned child died on
    its initial bind (``kiro_crew/apps/backend.py``), which only works while the
    bind is actually allowed to fail. So the flag is off on Windows and EADDRINUSE
    is permitted to surface. This mirrors the workflows backend's ``_Server``.
    """

    allow_reuse_address = IS_POSIX

    def server_bind(self) -> None:
        # ``http.server.HTTPServer.server_bind`` resolves ``socket.getfqdn(host)``
        # between ``bind()`` and ``listen()``. That system-resolver lookup can
        # stall on some macOS hosts while the socket sits bound but refuses every
        # connect, which reads to a waiting parent as a server that never came up.
        # This loopback listener is reached by address, never by name, so the
        # lookup buys nothing -- skip it by binding through ``TCPServer`` and
        # recording the address directly (mirrors plumb_cpu.LoopbackServer).
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def main() -> int:
    """Create data directories and run the loopback HTTP server."""

    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    HANDLED_DIR.mkdir(parents=True, exist_ok=True)
    server = _Server(("127.0.0.1", PORT), Handler)
    print(f"[{APP_NAME}] listening on http://127.0.0.1:{PORT}  data={DATA_DIR}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
