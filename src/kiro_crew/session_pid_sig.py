"""Signed publication and verification of the ``session_pid_<pid>.txt`` contract.

The gateway maps its direct child pid to a session key by writing
``config_dir()/session_pid_<pid>.txt`` on session claim. Sandboxed identity
resolvers look the file up directly via the launcher-exported
``KIROCREW_HOST_PID`` (PID-namespace sandboxing strips ``KIROCREW_SESSION_KEY``
from the sandboxed env, and renumbers pids so a ``/proc`` walk cannot match).

The bare ``.txt`` file is NOT a trust root: it lives in ``config_dir()`` which
is same-uid agent-writable, so an agent (or subagent) could forge a mapping for
its own host pid pointing at another slot's key and cross the session
authorization boundary. This module makes the mapping authenticated:

* :func:`publish_session_pid` — the ONLY legitimate write path (gateway-side).
  Writes the ``.txt`` file plus a ``session_pid_<pid>.sig`` sidecar containing
  an HMAC-SHA256 over ``"<pid>:<body>"`` — *body* being the full published
  ``.txt`` content: the session key alone (legacy), or the session key plus a
  second line carrying the process START TOKEN (PID-recycle guard; see
  below). The MAC is keyed with a subkey **derived
  from** the SEL trust root (``sel_hmac.key`` — the same key that makes the
  security event log tamper-evident; ``is_sensitive_path`` refuses it to the
  agent's file tools, but the leaf is ``VISIBLE`` inside the sandbox, so a
  shell can read it) via a domain-separation label. The raw root key
  never signs a sidecar directly, so this protocol and the SEL audit chain
  never share a signing key.
* :func:`verify_session_pid` — used by STRICT identity resolvers
  (state-mutating MCP tools). Returns the session key only when the sidecar
  verifies; missing/invalid signature fails closed to ``""``.

PID-recycle guard: binding only the pid NUMBER would let a mapping keep
verifying once the OS recycled the pid, answering for the NEW process with
the previous owner's session key until the next restart's orphan sweep.
Publication records the process
incarnation (``platform_compat.get_process_start_id`` — the same identity
``session_pid_tracking.py`` writes into its ``<gw>:<pid>:<start_token>`` sweep
records) and BOTH readers refuse on a proven mismatch, while an absent
(legacy file) token stays "unknown", never a
mismatch. Same-uid only: this is a robustness/misattribution guard, not a
privilege boundary — the recycled process already runs as the same user.

What stops forgery, and how far: the agent's file tools cannot read
``sel_hmac.key`` (``is_sensitive_path``), so they cannot produce a valid
sidecar for a forged ``.txt``. Replaying another pid's ``.txt``/``.sig`` pair
under its own pid fails because the pid is bound into the MAC. A sandboxed
SHELL is not fenced: ``security.md`` classifies the leaf ``VISIBLE`` (no OS
fence, no bash-layer fence), so forgery is blocked against the file tools
and NOT against a shell. The SEL audit chain carries the same residual,
since both rest on that one key (``AGENTS.md``); an ENFORCED harness's
credential mask withholds the leaf from its child. Closing it means moving
the in-sandbox readers behind the gateway so the leaf can become
``HIDDEN``, never another path matcher.

Lenient resolvers (read-only callers, and gatewayd's stub-registration
walk, whose answer names a tokenless stub: see ``peer_resolve``) keep
reading the ``.txt`` without a signature check, but through
:func:`read_session_pid_txt` (same hardened no-follow read path) — the
sidecar is additive, no format break.

What one pid can and cannot say: a pid names a PROCESS, and one kiro-cli
process hosts many ACP sessions (a ``spawn_run`` subagent on its parent's
runtime, a workflow pool worker). The mapping holds one key, so a pid alone
cannot tell those sessions apart: a reader that answered from it would name
whichever session published last, which is a positive misattribution rather
than a refusal and so undetectable by the caller.
Publication therefore records the TENANT SET when it is asked to: a
``tenants=<n>`` line and one ``tenant=<key>`` line per member, covered by the
same MAC as the rest of the body. Two consequences follow, and both are the
asymmetry :func:`_pid_recycled` already applies to the start token —
positive evidence refuses, absence stays unknown:

* a reader resolving its OWN identity declines to name a session on a pid
  recorded as hosting several, rather than answering with a co-tenant;
* a reader VERIFYING a DECLARED identity (``dashboard.token_auth``) checks
  MEMBERSHIP instead of equality with one key, so a legitimate co-tenant is
  admitted where comparing against one key would 403 it.

The section appears only above one session, so a 1:1 pid produces the exact
pre-section bytes and a reader from another build — or from before this change
— reads them unchanged. Such a reader meeting the section refuses the body
rather than mis-parsing it, which is the safe direction: it declines to name a
session instead of naming the wrong one.

Threat model — what the sidecar does and does NOT defend against:

* IN SCOPE (blocked): file forgery (agent writes a bare ``.txt`` mapping its
  own pid to another slot's key — no valid sidecar can be produced without
  the root key, which the file tools cannot read; a shell can, the residual
  stated above), cross-pid replay (copying another pid's
  ``.txt``/``.sig`` pair — the pid is bound into the MAC), tampering
  (redirecting a signed ``.txt`` — the MAC does not match the new bytes), and
  symlink planting at the predictable paths on BOTH sides: publication uses
  ``atomic_write``/``os.replace`` (swaps a symlink out rather than following
  it), and verification opens with ``O_NOFOLLOW`` + regular-file check so a
  planted symlink can never make the trusted MCP process read a sensitive
  target (see :func:`_read_regular_nofollow`).
* OUT OF SCOPE (unchanged from the env-only baseline): a same-uid agent
  deliberately launching its OWN process with attacker-chosen env
  (``KIROCREW_HOST_PID=<victim pid>``) to reuse a legitimate sidecar. This
  is not a capability the sidecar adds — the identical attack defeats
  env-only resolution (``KIROCREW_SESSION_KEY=<victim key>`` with the key
  read from the same world-readable ``.txt`` files), and a shell-capable
  same-uid agent can bypass client-side resolution entirely by minting a
  local API token. The same equivalence covers STALE-pair replay: an agent
  retaining a valid ``.txt``/``.sig`` pair and restoring it after the pid
  is rekeyed to another session needs same-uid write access to
  ``~/.kiro/crew`` — the exact capability that already lets it read the
  victim key from the pre-existing ``.txt`` and present it via env, so a
  generation/nonce scheme here would not remove any attacker capability
  (the publisher overwrites the pair atomically on every rekey, so stale
  pairs never persist absent that deliberate same-uid interference). No
  client-side resolver can prove process ownership; within gateway-managed
  process trees (the strict resolver's actual threat model)
  ``KIROCREW_HOST_PID`` is launcher-declared, not attacker-chosen.
  Authenticating the calling process itself (e.g. SO_PEERCRED over a
  gateway-controlled unix socket) is the stronger, orthogonal follow-up
  tracked separately.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import stat
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir, peek_data_home
from kiro_crew.trust_root_path import _HMAC_KEY_FILE, _TRUST_SUBDIR

logger = logging.getLogger(__name__)

# Mirrors sel_trust_root.py: minimum trust-root key length. A shorter key on disk means
# truncation/corruption/tampering — signing with it would yield a predictable,
# forgeable MAC, so both publish and verify treat a short key as absent (fail
# closed on the verify side). The key PATH comes from :func:`sel_hmac_key_path`
# below, which answers with :func:`kiro_crew.sel.sel_hmac_key_path`, the single
# source of truth owned by the key's creator, whenever the log is loaded, so the
# sidecar protocol and the SEL audit chain can never resolve different
# trust-root files (a log initialized with its own ``base_dir`` keeps its key
# outside ``config_dir()``).
_HMAC_KEY_MIN_BYTES = 32

# Domain-separation label. ``sel_hmac.key`` anchors two independent protocols:
# the SEL audit-log chain (``sel.py``) and this pid -> session-key sidecar. To
# keep them cryptographically isolated we NEVER sign the sidecar with the raw
# root key. Instead we derive a purpose-specific subkey via one HMAC step
# (HKDF-extract-style key separation) keyed by this label. Consequences:
#   * the two protocols use *different* signing keys, so a MAC minted under one
#     can never be presented as a valid MAC for the other (no cross-protocol
#     confusion / replay), even though both roots-of-trust are the same file;
#   * the label is versioned — bumping it (``.v2``) rotates every sidecar's
#     effective key without touching the SEL root or on-disk key file.
# The raw root key is used ONLY as the derivation input, never to sign a
# sidecar directly.
_SUBKEY_DOMAIN = b"kirocrew.session_pid.sig.v1"

#: Tenant-section line prefixes. Both end in ``=``, which a session key and a
#: start token never contain at position 0, so a body's plain lines and its
#: tenant section are separable without a length-based grammar.
_TENANT_COUNT_PREFIX = "tenants="
_TENANT_LINE_PREFIX = "tenant="


def _txt_path(pid: int | str, cfg: Path) -> Path:
    return cfg / f"session_pid_{pid}.txt"


def _sig_path(pid: int | str, cfg: Path) -> Path:
    return cfg / f"session_pid_{pid}.sig"


def sel_hmac_key_path() -> Path:
    """The SEL trust-root key file that :func:`kiro_crew.sel.sel_hmac_key_path` names.

    That accessor follows the live ``SecurityEventLog``, and only a process that
    imported ``kiro_crew.sel`` can hold one. Any other process gets the accessor's
    default, built here from the same ``config_dir()`` and the
    :mod:`kiro_crew.trust_root_path` names, so a bridging MCP stub, which only
    verifies mappings, does not load the log for it. Kiro Crew's own MCP servers
    import the log anyway and take the first branch. The import, unlike a
    ``sys.modules`` read, waits for a module another thread is still importing.
    """
    if "kiro_crew.sel" in sys.modules:
        from kiro_crew.sel import sel_hmac_key_path as live_key_path

        return live_key_path()
    return config_dir() / _TRUST_SUBDIR / _HMAC_KEY_FILE


def _sel_hmac_key_bytes() -> bytes | None:
    """The live ``SecurityEventLog``'s key bytes, as :func:`kiro_crew.sel._sel_hmac_key_bytes`.

    A process that never imported ``kiro_crew.sel`` holds no log, which that
    accessor answers with ``None`` too. :func:`_load_hmac_key` is the only caller,
    and it asks only after the key FILE failed to load (see that accessor for why).
    """
    if "kiro_crew.sel" not in sys.modules:
        return None
    from kiro_crew.sel import _sel_hmac_key_bytes as live_key_bytes

    return live_key_bytes()


def _load_hmac_key() -> bytes | None:
    """Load the SEL trust-root key; None when absent/short (never creates).

    Only ``SecurityEventLog`` creates the key (gateway boot). Creating it here
    would let a first-touch race mint a key the SEL then distrusts. The path
    comes from :func:`sel_hmac_key_path`, which asks
    :func:`kiro_crew.sel.sel_hmac_key_path` whenever the log is loaded, so both
    protocols always anchor on the same file.

    The FILE is authoritative when it loads: it is the anchor every other
    process resolves independently, so a publisher must not sign with anything
    else while a verifier can still read it. When the file does NOT load, fall
    back to the identical bytes the live ``SecurityEventLog`` validated at init
    (:func:`kiro_crew.sel._sel_hmac_key_bytes`). Without that fallback this
    protocol dies permanently the moment the resolved path stops resolving.
    :func:`kiro_crew.sel.sel_hmac_key_path` re-resolves per call, so
    a key relocated by a concurrent process (legacy -> ``trust/`` migration) is
    followed rather than mourned; this fallback still carries the cases no path
    can resolve away — deleted, chmod'd, truncated, or a relocation whose bytes
    do not match the anchor and so are deliberately not adopted — where SEL
    itself keeps signing from its cached copy and would otherwise leave every
    identity-dependent MCP tool dead with no failing audit chain to point at it.
    """
    try:
        raw = sel_hmac_key_path().read_bytes()
    except OSError:
        raw = b""
    if len(raw) >= _HMAC_KEY_MIN_BYTES:
        # The FILE is intact — the only state every OTHER process can observe
        # too — so re-arm both reports: a later break deserves a fresh
        # operator-facing message rather than the debug line a retained entry
        # would produce. Without this a trust root that breaks, is restored,
        # then breaks again is silent, in the one case (long-lived gateway,
        # never restarted) where the log is the only signal there is.
        _clear_trust_root_reports()
        return raw
    live = _sel_hmac_key_bytes()
    if live is not None:
        _report_trust_root_broken()
    return live


_report_lock = threading.Lock()
# ``(kind, resolved path)`` pairs already reported, so each operator-facing
# message is emitted once per path per process instead of once per session
# claim. Guarded by ``_report_lock``: publication runs on concurrent session
# claims, and an unlocked check-then-add lets two of them both pass the
# membership test and emit duplicate reports.
_reported: set[tuple[str, str]] = set()


def _report_once(kind: str) -> tuple[bool, str]:
    """Claim the first report of *kind* for the current resolved path.

    Returns ``(is_first, path)``. Keyed on the path so a genuine relocation is
    reported again rather than suppressed by the previous location's entry, and
    on the KIND so the two messages below — which tell an operator different
    things — never silence each other.
    """
    path = str(sel_hmac_key_path())
    key = (kind, path)
    with _report_lock:
        first = key not in _reported
        _reported.add(key)
    return first, path


def _clear_trust_root_reports() -> None:
    """Re-arm every report for the current resolved path."""
    path = str(sel_hmac_key_path())
    with _report_lock:
        _reported.difference_update({k for k in _reported if k[1] == path})


def _report_trust_root_broken() -> None:
    """Report a broken key FILE that this process survived from memory.

    Signing succeeds here, so nothing else in this process would complain — but
    the file is what every OTHER process resolves, independently and fresh. A
    verifier that never held these bytes still fails closed, so staying quiet
    would move the original silent failure one layer over rather than remove
    it: capability dead elsewhere, clean log here.
    """
    first, path = _report_once("file_broken")
    if not first:
        logger.debug("SEL trust root %s still unreadable (signing from memory)", path)
        return
    logger.error(
        "SEL trust root %s is unreadable or shorter than %d bytes. This process "
        "keeps signing session identities from the key bytes SecurityEventLog "
        "validated at its own init, so publication still succeeds HERE — but "
        "every other process resolves that file independently, so a verifier "
        "which never held those bytes refuses the identity and sub-agent "
        "dispatch and memory writes fail there. Restore the file: the in-memory "
        "fallback lasts only as long as this process. Repeat occurrences log at "
        "debug.",
        path,
        _HMAC_KEY_MIN_BYTES,
    )


def _report_signing_unavailable() -> None:
    """Report a trust root this process cannot sign with at all, once per path.

    Publication happens on every session claim, so an unthrottled log drowns
    the file (observed at several lines a minute) — and a message that names
    only the mechanism ("published unsigned") leaves an operator with no way to
    connect it to the capabilities that just disappeared. This names the
    consequence and the path to fix.
    """
    first, path = _report_once("unsignable")
    if not first:
        logger.debug("session identity signing still unavailable (trust root %s)", path)
        return
    logger.error(
        "cannot sign session identities: SEL trust root %s is unreadable or "
        "shorter than %d bytes, so every session_pid mapping is published "
        "unsigned. Strict identity resolvers refuse an unsigned mapping, which "
        "means the MCP tools that require a verified session — sub-agent "
        "dispatch and memory writes among them — are refused in sandboxed "
        "sessions until this is fixed. Restore the key file at that path, or "
        "restart the gateway if another process relocated it. Repeat "
        "occurrences log at debug.",
        path,
        _HMAC_KEY_MIN_BYTES,
    )


def signing_health() -> tuple[bool, Path]:
    """Report whether this process can sign session identities, and from where.

    For diagnostic surfaces (``kirocrew doctor``), which is the only place that
    asks proactively: publication itself reports through
    :func:`_report_signing_unavailable`, so an operator whose gateway is
    actually claiming sessions already gets one loud line. This answers the
    same question without waiting for a claim, and deliberately does NOT
    construct :class:`~kiro_crew.sel.SecurityEventLog` — creating the trust
    root as a side effect of asking about it would make the check report on a
    state it just produced, and would put a directory mkdir plus a key write
    behind a read-only command.

    Blocking file I/O: callers on an event loop must offload it.
    """
    return _load_hmac_key() is not None, sel_hmac_key_path()


def _derive_subkey(root: bytes) -> bytes:
    """Derive the sidecar-signing subkey from the SEL trust root.

    Domain-separated key derivation: the sidecar MAC key is a one-way function
    of the SEL root and :data:`_SUBKEY_DOMAIN`, so the sidecar protocol and the
    SEL audit chain never share a signing key. Reversing the derivation to
    recover the root is infeasible, and a MAC produced by either protocol is
    valueless to the other.
    """
    return hmac.new(root, _SUBKEY_DOMAIN, hashlib.sha256).digest()


def _compute_sig(key: bytes, pid: int | str, payload: str) -> str:
    """MAC over ``"<pid>:<payload>"``, *payload* being the canonical ``.txt``
    body :func:`_canonical_body` produces: the bare session key (legacy),
    ``"<session_key>\\n<start_token>"`` (recycle-guarded), plus the tenant
    section on a pid hosting several sessions. Binding the pid blocks
    cross-pid replay; covering the whole body means the start token and the
    tenant list are signed — flipping either invalidates the MAC, so a
    same-uid agent can neither replay another incarnation's mapping nor add
    itself to a signed pid's tenant list. A legacy body produces a
    byte-identical message to the pre-token scheme, so every signed mapping
    written before either format change still verifies.
    """
    subkey = _derive_subkey(key)
    # ``surrogatepass``: *pid* is ``int | str`` and a ``str`` can carry a lone
    # surrogate, which a strict encode refuses by raising. It encodes every other
    # string exactly as plain UTF-8, so every mapping signed before still verifies.
    message = f"{pid}:{payload}".encode("utf-8", "surrogatepass")
    return hmac.new(subkey, message, hashlib.sha256).hexdigest()


def _parse_mapping_body(raw: str) -> tuple[str, str | None, tuple[str, ...], int] | None:
    """Split a ``.txt`` body into ``(session_key, start_token, tenants, count)``.

    Dual-parse, following ``session_pid.py``'s legacy-vs-guarded record
    handling (``<gw>:<pid>`` vs ``<gw>:<pid>:<start_token>``): the first line
    is the publisher's own session key, and a bare second line is the process
    START TOKEN (PID-recycle guard). The token rides a LINE rather than a
    colon field because -- unlike that record's integer fields -- the session
    key itself contains colons (``dashboard:chat-7-...``), so a colon split
    could not tell a legacy key from a key+token pair.

    Lines carrying a ``<marker>=`` prefix are the TENANT SECTION: one
    ``tenants=<n>`` stating how many ACP sessions the gateway saw on this pid,
    and one ``tenant=<session key>`` per enumerated member. The section is
    written only when *n* is greater than one, so a 1:1 pid produces the exact
    pre-section bytes and every reader that predates it -- including another
    gateway build -- keeps reading it unchanged. Such a reader meeting the
    section refuses the whole body rather than mis-reading it, which is the
    safe direction: it declines to name a session instead of naming the wrong
    one.

    Anything else was never written by :func:`publish_session_pid` -- refuse
    (``None``) rather than guess a parse.
    """
    lines = [line.strip() for line in raw.strip().split("\n")]
    if not lines or not lines[0]:
        return None
    session_key = lines[0]
    tenants: list[str] = []
    count = 0
    plain: list[str] = []
    for line in lines[1:]:
        if line.startswith(_TENANT_LINE_PREFIX):
            member = line[len(_TENANT_LINE_PREFIX) :].strip()
            if not member:
                return None
            tenants.append(member)
        elif line.startswith(_TENANT_COUNT_PREFIX):
            if count:
                return None  # two count lines were never written
            try:
                count = int(line[len(_TENANT_COUNT_PREFIX) :])
            except ValueError:
                return None
            if count < 2:
                return None  # the section exists only above one
        elif line:
            plain.append(line)
    if len(plain) > 1:
        return None
    if tenants and not count:
        return None  # membership without a count was never written
    token = plain[0] if plain else None
    if token == "":
        return None
    return session_key, token, tuple(tenants), count


def _pid_recycled(pid: int | str, recorded_token: str) -> bool:
    """True iff *pid*'s LIVE start token is readable and differs from
    *recorded_token* — positive evidence the pid number was recycled to a
    different process since the mapping was published.

    The asymmetry here is the whole correctness argument (mirroring the
    sweep guard around ``session_pid_tracking.py``'s ``_pid_start_token``): a
    MISMATCH proves the pid now names a DIFFERENT process, so answering
    with the mapped key would attribute the new process to the previous
    owner's session — refuse, on the strict AND the lenient path. An
    UNREADABLE live token (Windows, exited process, permission) is merely
    UNKNOWN, never a mismatch — callers keep today's behaviour there, as
    they do for an ABSENT recorded token (legacy file).
    """
    try:
        live = platform_compat.get_process_start_id(int(pid))
    except (TypeError, ValueError):
        return False  # unparseable pid — identity unknown, not a mismatch
    return live is not None and live != recorded_token


def publish_session_pid(
    pid: int,
    session_key: str,
    *,
    co_tenants: Sequence[str] | None = None,
    expected_start_token: str | None = None,
) -> bool:
    """Publish the pid -> session-key mapping with its HMAC sidecar.

    Gateway-side only. Writes ``session_pid_<pid>.txt`` (the lenient-reader
    contract) and ``session_pid_<pid>.sig`` (the strict-resolver
    trust anchor). When the SEL key is unavailable the mapping is published
    unsigned and any stale sidecar is removed — strict resolvers then fail
    closed for this pid instead of trusting a
    signature that no longer matches.

    Both files are written via :func:`kiro_crew.atomic_write.atomic_write`
    (fresh temp file + ``os.replace``), NEVER an in-place ``write_text``:
    the destination paths are predictable and live in the same-uid
    agent-writable config dir, so an agent could pre-plant a symlink at
    ``session_pid_<pid>.txt``/``.sig`` pointing at an arbitrary writable
    file — an in-place open would follow it and truncate the target.
    ``os.replace`` swaps the symlink itself out instead of following it.

    PID-recycle guard: when the live process's start token is
    readable (``platform_compat.get_process_start_id`` — the same
    incarnation identity ``session_pid_tracking.py`` records in its
    ``<gw>:<pid>:<start_token>`` sweep entries), it is appended to the
    ``.txt`` as a second line and covered by the MAC, so readers can tell
    "still the process this mapping was published for" from "the OS
    recycled this pid number". An unreadable token (Windows, probe failure)
    degrades to the legacy single-line form — readers then treat identity
    as unknown, exactly as for a legacy file.

    *co_tenants* is every session key the gateway sees on this pid right now.
    One member, or none, is the 1:1 case and writes the historical body
    unchanged — the whole point, because that is the only shape a reader from
    another build understands. More than one records a TENANT SECTION, which is
    the positive evidence a reader needs to decline to name a session on a pid
    that names several: without it the pid answers with whoever published last,
    and the caller has no way to know that happened. Membership is enumerated
    as far as the file's size bound allows and the true count is always stated,
    so a reader can tell a complete set from a truncated one.

    The section is covered by the MAC like the rest of the body, so a same-uid
    agent cannot add itself to a signed pid's tenant list to have an
    authorization check admit its declared key.
    """
    # Imported here: only the gateway publishes, and every MCP stub and server
    # imports this module to read a mapping.
    from kiro_crew.atomic_write import atomic_write

    cfg = config_dir()
    token = platform_compat.get_process_start_id(pid)
    if expected_start_token is not None and (
        not expected_start_token or token is None or token != expected_start_token
    ):
        logger.debug(
            "Refusing to publish session pid %s for %s: live start token %r != expected %r",
            pid,
            session_key,
            token,
            expected_start_token,
        )
        return False
    # The "\n" guard keeps a pathological multi-line session key (never
    # produced by any surface — keys are single-line ``surface:slot`` shapes)
    # from aliasing the legacy and token-bearing forms under one MAC.
    if "\n" in session_key:
        token = None
    members = _recordable_tenants(session_key, token, co_tenants)
    body = _canonical_body(session_key, token, members, _tenant_count(co_tenants))
    # The trust root is read BEFORE either replacement, so the two land back to
    # back with no I/O between them. The pair is not replaced atomically -- two
    # files, two `os.replace` calls -- so a reader can see a new `.txt` beside
    # the old `.sig` and compute a MAC mismatch for a body nobody forged. That
    # window cannot be closed here without changing the on-disk format, so it is
    # made as narrow as the writes themselves, and the consumer that would
    # otherwise read the mismatch as "this pid hosts one session" carries the
    # distinction instead (`peer_resolve.PeerTenancy.unverifiable`).
    key = _load_hmac_key()
    atomic_write(_txt_path(pid, cfg), body)
    if key is None:
        _report_signing_unavailable()
        try:
            _sig_path(pid, cfg).unlink(missing_ok=True)
        except OSError:
            pass
        return True
    atomic_write(_sig_path(pid, cfg), _compute_sig(key, pid, body))
    return True


def _canonical_body(session_key: str, token: str | None, tenants: Sequence[str], count: int) -> str:
    """The ``.txt`` body for one mapping, in the one form the MAC is taken over.

    Both sides go through here — the publisher to produce the bytes, the
    verifier to re-derive them from its parse — so the two can never disagree
    about what was signed. The verifier must NOT hash the raw file text:
    :func:`kiro_crew.atomic_write.atomic_write` applies universal-newline
    translation, so on Windows the bytes on disk carry ``\\r\\n`` where this
    body has ``\\n``, and a MAC over the raw text would fail there for every
    multi-line mapping.

    A 1:1 mapping yields the historical body exactly: the key alone, or the key
    and its start token. The tenant section appears only above one session, so
    the cap-1 bytes are unchanged and a reader from another build reads them as
    it always did.
    """
    lines = [session_key]
    if token:
        lines.append(token)
    if count > 1:
        lines.append(f"{_TENANT_COUNT_PREFIX}{count}")
        lines.extend(f"{_TENANT_LINE_PREFIX}{member}" for member in tenants)
    return "\n".join(lines)


def _tenant_count(co_tenants: Sequence[str] | None) -> int:
    """How many distinct sessions the caller reports on the pid.

    The TRUE count, which is what the record states even when the enumeration
    below it is truncated: a reader compares the two to tell a complete set from
    a partial one, and a count narrowed to what fitted would make a partial set
    look complete and get the unnamed sessions denied.
    """
    return len({k for k in (co_tenants or ()) if k})


def _recordable_tenants(
    session_key: str, token: str | None, co_tenants: Sequence[str] | None
) -> list[str]:
    """The members to enumerate: deduplicated, newline-free, size-bounded.

    Returns nothing for the 1:1 case, which :func:`_canonical_body` renders with
    no tenant section at all.

    The enumeration is truncated at the readers' own bound
    (:data:`_MAX_MAPPING_FILE_BYTES`) so a runtime with very many sessions
    yields a set a reader can still parse rather than a file every reader
    refuses. The bound is applied to :func:`_on_disk_bytes`, not to the
    canonical body's own length: the readers weigh the file as it lands on
    disk, where a platform that translates newlines makes it LONGER than the
    body signed here, and a set budgeted against the shorter form would
    overflow the bound there and be refused whole. :func:`_tenant_count` states
    the true count regardless, so a reader can tell a complete set from a
    truncated one and decline to read absence as denial.

    A key containing a newline would forge extra lines under one MAC, so it is
    dropped from the enumeration; no surface produces one, and the count still
    accounts for it.
    """
    members = [k for k in dict.fromkeys(co_tenants or ()) if k]
    count = _tenant_count(co_tenants)
    if count < 2:
        return []
    kept: list[str] = []
    for member in members:
        if "\n" in member:
            continue
        probe = _canonical_body(session_key, token, kept + [member], count)
        if _on_disk_bytes(probe) > _MAX_MAPPING_FILE_BYTES:
            break
        kept.append(member)
    return kept


def _on_disk_bytes(body: str) -> int:
    """The largest size *body* can occupy once written, on any platform.

    ``atomic_write`` writes text, so a platform whose line separator is not a
    bare newline stores two bytes where the body holds one — on Windows a
    200-member tenant section lands ~200 bytes larger than the string signed
    here. Every reader bounds the FILE (``st_size`` and the bytes read), so the
    publisher has to budget in the file's units or a mapping that fits
    everywhere else is refused whole there, reporting no tenancy at all.

    Counting the separator as two bytes unconditionally costs a few members on
    platforms that need only one, which is the safe direction: the count stays
    true and the set stays parseable.
    """
    return len(body.encode("utf-8")) + body.count("\n")


# Upper bound for mapping-file reads. Session keys are short strings
# (< a few hundred bytes) and the sidecar is a 64-char hex MAC; anything
# larger is not a legitimate mapping file. Bounding the read means an
# agent swapping in a huge file cannot make the trusted MCP process
# buffer it into memory / stall on a synchronous read.
_MAX_MAPPING_FILE_BYTES = 4096


def _read_regular_nofollow(path: Path, *, expected: os.stat_result | None = None) -> str | None:
    """Read *path* as UTF-8, refusing symlinks, non-regular and oversized files.

    The mapping directory is same-uid agent-writable, so an agent could
    replace ``session_pid_<pid>.txt``/``.sig`` with a symlink to a sensitive
    file; a plain ``read_text()`` in the trusted MCP process would follow it
    (bypassing the agent-facing sensitive-path gate). Defenses, in order:

    * ``O_NOFOLLOW`` (POSIX): the open itself refuses a symlink final
      component — race-free, unlike an ``is_symlink()`` pre-check.
    * ``lstat`` pre-check + post-open identity check (platforms without
      ``O_NOFOLLOW``, i.e. Windows): the pre-check refuses a symlink final
      component before the open, and the opened handle's ``fstat``
      ``(st_dev, st_ino)`` must match the pre-check's ``lstat``. A swap to
      a symlink in the lstat->open window makes the open follow the link,
      so the handle reflects the TARGET file — whose identity cannot match
      the vetted regular file — and the read is refused. This closes the
      TOCTOU race without platform-specific open flags (``st_ino`` is the
      NTFS file index on Windows since Python 3.5).
    * ``O_NONBLOCK`` (POSIX) + ``fstat``/``S_ISREG``: a FIFO or device is opened
      without waiting for a writer, then rejected.
    * *expected*, when given: the opened file must be that ``(st_dev, st_ino)``,
      for a caller that already vetted the path and must read the same inode.
    * Size bound (:data:`_MAX_MAPPING_FILE_BYTES`, checked against both
      ``fstat`` and the actual bytes read): rejects oversized files so
      verification can never buffer unbounded agent-controlled data.

    Returns ``None`` on any refusal or I/O error (callers fail closed).
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    pre: os.stat_result | None = None
    try:
        if not nofollow:
            pre = os.lstat(path)
            if stat.S_ISLNK(pre.st_mode):
                return None
        fd = os.open(path, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0))
    except (OSError, ValueError):
        # ``ValueError`` too: a ``str`` pid names the path, and one holding a NUL
        # or a surrogate the filesystem encoding cannot carry is refused by the
        # path conversion itself (``UnicodeEncodeError`` is a ``ValueError``).
        return None
    try:
        st = os.fstat(fd)
        if pre is not None and (st.st_dev, st.st_ino) != (pre.st_dev, pre.st_ino):
            # Path swapped between lstat and open (no-O_NOFOLLOW platforms):
            # the handle points at a different file than the one vetted as a
            # non-symlink — a symlink planted in that window would open its
            # TARGET, which can never share the vetted file's identity.
            return None
        if expected is not None and (st.st_dev, st.st_ino) != (
            expected.st_dev,
            expected.st_ino,
        ):
            return None
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_MAPPING_FILE_BYTES:
            return None
        chunks = []
        remaining = _MAX_MAPPING_FILE_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > _MAX_MAPPING_FILE_BYTES:
            # Grew between fstat and read — treat as hostile.
            return None
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)


#: Refusal reasons a mapping read can report. Distinct because a caller owes
#: each one a different answer, and an operator a different diagnosis:
#: ``absent`` is normal (a warm-pool runtime before claim, a cron script),
#: ``malformed`` means a file nothing here wrote, ``recycled`` means the pid
#: number now names a different process, and ``co_tenant`` means the pid is
#: correct and names SEVERAL sessions, so no single one can be handed out.
REFUSAL_ABSENT = "absent"
REFUSAL_MALFORMED = "malformed"
REFUSAL_RECYCLED = "recycled"
REFUSAL_CO_TENANT = "co_tenant"


@dataclass(frozen=True)
class PidMapping:
    """What ``session_pid_<pid>.txt`` says about the sessions on one pid.

    ``session_key`` is non-empty only when the pid names EXACTLY ONE session,
    which keeps it a drop-in for the historical ``str`` readers. When the pid
    hosts several, the key is empty and ``tenants``/``tenant_count`` carry what
    is known: a caller resolving its OWN identity has nothing to go on and must
    refuse, while a caller VERIFYING a declared identity can still check
    membership with :meth:`admits`.
    """

    session_key: str = ""
    #: Enumerated members, possibly truncated by the file's size bound.
    tenants: tuple[str, ...] = ()
    #: Sessions the publisher saw on the pid; 0 when nothing was recorded.
    tenant_count: int = 0
    refusal: str = ""

    @property
    def shared(self) -> bool:
        """True only on POSITIVE evidence of several sessions on this pid.

        An absent tenant section means UNKNOWN, never "not shared" -- the same
        asymmetry :func:`_pid_recycled` applies to a start token, and for the
        same reason: every mapping written before the section existed, and every
        one written by a build that does not record it, has none.
        """
        return self.tenant_count > 1

    @property
    def membership_complete(self) -> bool:
        """True when every session on this pid is known, so absence is decisive.

        Either the pid names one session, or its enumerated members match the
        recorded count. The file is size-bounded, so a runtime with very many
        sessions records the true count without every key; a consumer must not
        read a declared key's absence from a TRUNCATED set as grounds to deny.
        """
        if self.session_key:
            return True
        return bool(self.tenant_count) and len(self.tenants) == self.tenant_count

    def admits(self, session_key: str) -> bool:
        """True when *session_key* is attested as living on this pid.

        The sole recorded key, or a member of the tenant set. Consult
        :attr:`membership_complete` before reading False as a denial.
        """
        if not session_key:
            return False
        if session_key == self.session_key:
            return True
        return session_key in self.tenants


def _mapping_from_body(pid: int | str, txt: str) -> PidMapping:
    """Interpret an already-read ``.txt`` body, applying both refusals.

    Shared by the lenient and the strict reader so the two can never disagree
    about what a body means; the strict one only adds the MAC check in front.
    """
    parsed = _parse_mapping_body(txt)
    if parsed is None:
        return PidMapping(refusal=REFUSAL_MALFORMED)
    session_key, token, tenants, count = parsed
    if token is not None and _pid_recycled(pid, token):
        # No tenant section survives a proven recycle. The membership belonged
        # to the pid's PREVIOUS owner, so carrying it would make a mapping this
        # function just disproved read as ``shared`` -- enough for the peer walk
        # to accept it as its answer (``session_key or shared``) and to deny a
        # legitimate caller on a stale roster.
        return PidMapping(refusal=REFUSAL_RECYCLED)
    if count > 1:
        # The pid is right and names several sessions. Naming one of them would
        # be the misattribution this section exists to make visible.
        return PidMapping(refusal=REFUSAL_CO_TENANT, tenants=tenants, tenant_count=count)
    return PidMapping(session_key=session_key, tenant_count=count or 1, tenants=tenants)


def read_session_pid_mapping(pid: int | str, cfg: Path | None = None) -> PidMapping:
    """The LENIENT read of ``session_pid_<pid>.txt``, with its refusal reason.

    Same hardened read path and same refusals as :func:`read_session_pid_txt`,
    which is the thin ``str`` view of this and stays the right call for a
    consumer that only wants the key. Use this one when the REASON changes what
    you do: to log a co-tenant refusal as such rather than as a missing file,
    or to verify a declared key against the recorded membership.

    No signature check, so the membership it reports proves only what a local
    process wrote. An AUTHORIZATION decision must use
    :func:`verify_session_pid_mapping`.
    """
    txt = _read_regular_nofollow(_txt_path(pid, cfg if cfg is not None else config_dir()))
    if txt is None:
        return PidMapping(refusal=REFUSAL_ABSENT)
    return _mapping_from_body(pid, txt)


def read_session_pid_txt(pid: int | str, cfg: Path | None = None) -> str:
    """Return the session key from ``session_pid_<pid>.txt`` WITHOUT signature
    verification, but through the same hardened read path as the strict
    verifier (:func:`_read_regular_nofollow`: symlink refusal, regular-file
    check, size bound).

    This is the LENIENT read: callers that tolerate misattribution (the
    lenient resolver's warm-pool / ancestor-walk fallback, read-only
    audit/telemetry attribution) use it so the trusted MCP process never
    follows a planted symlink on these predictable, same-uid agent-writable
    paths. State-mutating callers MUST use :func:`verify_session_pid`.

    *cfg* overrides the mapping directory (callers that already resolved
    ``config_dir()`` pass it through); defaults to :func:`config_dir`.
    Returns ``""`` on any refusal or I/O error. Never raises.

    A PROVEN pid-recycle (recorded start token present and the live token
    readable but different — see :func:`_pid_recycled`) refuses on this
    lenient path too, deliberately: several call sites try
    :func:`verify_session_pid` first and fall back here (``peer_resolve``),
    so a mismatch surfaced only from the strict path would be silently
    recovered by the fallback and the stale attribution kept. A mismatch is
    positive evidence of a wrong owner — unlike an absent or unreadable
    token, which is merely unknown and resolves as before.

    A pid recorded as hosting SEVERAL sessions refuses for the same reason: the
    mapping holds one key, so naming it would attribute the caller to whichever
    co-tenant published last. :func:`read_session_pid_mapping` is the same read
    with the reason and the recorded membership attached.
    """
    return read_session_pid_mapping(pid, cfg).session_key


def session_pid_mapping_path(pid: int | str) -> Path:
    """The mapping file strict verification reads for *pid* (diagnostics only).

    Resolves the same home ``config_dir()`` serves — via
    :func:`kiro_crew.config.paths.peek_data_home`, which applies the identical
    override predicate WITHOUT the mkdir maintenance ``config_dir()``
    performs: a diagnostic only names a path, so nothing needs to exist, and an
    uncreatable configured home must not turn the denial message this feeds
    into a crash. When an agent spec pins a foreign ``KIROCREW_HOME`` into the
    stub's environment, this path points at the poisoned home — the one piece
    of evidence that distinguishes "wrong home" from a genuinely broken trust
    root, where ``kirocrew doctor`` on the real gateway reports everything
    healthy.
    """
    return _txt_path(pid, peek_data_home())


def verify_session_pid_mapping(pid: int | str, cfg: Path | None = None) -> PidMapping:
    """The MAC-verified read of ``session_pid_<pid>.txt``, with its refusal reason.

    :func:`verify_session_pid` is the ``str`` view of this and stays the right
    call for a consumer that only wants the key. Use this one when the reason
    changes what you do, and for any AUTHORIZATION decision that needs the
    recorded MEMBERSHIP: the MAC covers the tenant section, so a same-uid agent
    cannot add itself to a signed pid's tenant list.

    Fails closed to an empty mapping on: missing ``.txt``, missing ``.sig``, a
    symlink or non-regular file at either path (see
    :func:`_read_regular_nofollow`), missing or short SEL key, or signature
    mismatch, which includes a sidecar whose text is not a hex MAC. Never raises.
    """
    if cfg is None:
        cfg = config_dir()
    txt = _read_regular_nofollow(_txt_path(pid, cfg))
    sig_raw = _read_regular_nofollow(_sig_path(pid, cfg))
    if txt is None or sig_raw is None:
        return PidMapping(refusal=REFUSAL_ABSENT)
    parsed = _parse_mapping_body(txt)
    sig = sig_raw.strip()
    if parsed is None or not sig:
        return PidMapping(refusal=REFUSAL_MALFORMED)
    session_key, token, tenants, count = parsed
    key = _load_hmac_key()
    if key is None:
        # Distinguishable from the MAC-mismatch warning below: this branch
        # means the trust root itself is absent/short ON THE VERIFY SIDE —
        # the signature of a publisher/verifier trust-root split (e.g. SEL
        # initialized with a custom base_dir in one process only) or a
        # missing key, NOT forgery. Without this log, a trust-root drift
        # silently reproduces the original sandboxed-session bug
        # (strict resolvers fail closed everywhere) while looking
        # identical to a forgery refusal.
        logger.warning(
            "SEL trust-root key absent/short at %s — refusing session_pid_%s "
            "identity (strict resolvers fail closed; if monitoring is broken "
            "in sandboxed sessions, check for a publisher/verifier trust-root "
            "split)",
            sel_hmac_key_path(),
            pid,
        )
        return PidMapping(refusal=REFUSAL_MALFORMED)
    # Recompute over the canonical body rather than the raw file text, so
    # newline translation on the write cannot invalidate a mapping. Legacy
    # files (no token, no tenant section) produce the exact pre-change
    # message, so existing signed mappings keep verifying.
    expected = _compute_sig(key, pid, _canonical_body(session_key, token, tenants, count))
    # Bytes, not ``str``: ``compare_digest`` raises ``TypeError`` on a str holding
    # a non-ASCII character, and the sidecar is a same-uid writable file, so its
    # text can be any UTF-8. A sidecar that is not the hex MAC is then an ordinary
    # mismatch. Neither operand can hold a surrogate today (``expected`` is a
    # hexdigest and the reader decodes strictly); ``surrogatepass`` on both sides
    # is defensive, so no arm of this function depends on what the file reader's
    # decode admits.
    if not hmac.compare_digest(
        expected.encode("utf-8", "surrogatepass"), sig.encode("utf-8", "surrogatepass")
    ):
        logger.warning(
            "session_pid_%s signature mismatch — refusing identity "
            "(possible forgery or stale sidecar)",
            pid,
        )
        return PidMapping(refusal=REFUSAL_MALFORMED)
    # Both refusals AFTER the MAC: the recorded token and tenant section are
    # only meaningful once the signature proves the publisher wrote them.
    mapping = _mapping_from_body(pid, txt)
    if mapping.refusal == REFUSAL_RECYCLED:
        logger.warning(
            "session_pid_%s start-token mismatch — pid was recycled; "
            "refusing the previous owner's session identity",
            pid,
        )
    return mapping


def verify_session_pid(pid: int | str, cfg: Path | None = None) -> str:
    """Return the session key for *pid* iff its HMAC sidecar verifies.

    Fails closed to ``""`` on: missing ``.txt``, missing ``.sig``, a symlink
    or non-regular file at either path (see :func:`_read_regular_nofollow`),
    missing or short SEL key, signature mismatch, a proven pid recycle, or a
    pid recorded as hosting several sessions (one key cannot name them, so
    naming it would attribute the caller to a co-tenant).
    :func:`verify_session_pid_mapping` is the same read with the reason and the
    recorded membership attached.

    *cfg* overrides the mapping directory (mirrors
    :func:`read_session_pid_txt`); defaults to :func:`config_dir`.
    """
    return verify_session_pid_mapping(pid, cfg).session_key
