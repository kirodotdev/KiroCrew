"""Slot-detail messages as JSON text, reusing each row's rendered form.

A slot-detail response renders every row it carries: the display pass walks every
string in the row, and the result is serialized. A reader re-opens and re-fetches
the same session many times (switching tabs, reconnecting, the refetch after every
turn), and nearly every row is unchanged between those reads, so almost all of that
work repeats.

:func:`prepare_message_rows` keeps the serialized output of each row it renders,
keyed by a digest of the exact row it was rendered from plus everything else the
render reads (:func:`_context_digest`). A row that comes back unchanged costs one
``json.dumps`` of the row and one hash. The text is byte-for-byte what
``json.dumps(_prepare_messages(...))`` returns for the same input.

A read keeps what it renders on its way, so no page is ever rendered a second time just
to be kept. What a read keeps is what a later read asks for: the newest page, which every
switch, refresh and turn end reads again, and whose rows need their digest in any case
(``slot_detail_delta`` compares pages by it). A reader asks for an older page or for the
whole history once. Those rows are kept where the redactors scan them, since the scan is
what they cost, and only rendered where the credential pass stands down
(:func:`keeps_single_reads`): there a row costs less to render than to digest and keep.

Why a kept fragment is right
----------------------------
A fragment depends on its source row and on what :func:`_context_digest` names, and
both are in its key.

* The row. Its writers are the turn that appends to the live window, every edit of a
  window row in place (an answered approval, a patched card, a switched variant) and
  whoever writes the transcript file: this process, another Kiro Crew process, a
  person's editor. None of them has to announce a write, because the row a read is
  about to send is serialized and digested on that read: any changed value, nesting or
  key order is another key.
* The redaction: the published setting, whether the rows' CHAT seam stands the
  credential pass down for this reader, whether the caller's own scope does (a nudge's
  label is scanned outside the seam), whether the render runs on an event loop, the
  token-parameter prefixes and the rules, which are fixed for the life of the process.
* The links: the platform's exempt hosts, the hosts the workspace allows, the workspace
  and its revoke epoch.

Nothing else is read: no clock, no language, no run state. The context is read before
the first row and again after the last, with the count of changes of the setting. If
either moved, the whole page is rendered again and nothing of it is kept. A streaming
chunk and an OAuth row are never kept: a chunk changes with every delta, and an OAuth
row is rendered from live child identity and revocable endpoint approvals.

What is held
------------
* The rendered output, which is what the response sends. For a reader the redaction
  applies to, that is redacted output. For the owner with redaction off it is the row as
  written, under a key that says so, so only a read whose own answer is as written finds
  it. The first read that sees the setting changed drops every fragment.
* No source row: the key is a keyed BLAKE2b digest under a random per-process key, so a
  retained key cannot be checked offline against a guessed plaintext.
* On a miss the row is rendered from the decoded copy of the bytes that were hashed, not
  from the live dict, so a row the event loop changes mid-read can never file one row's
  output under another row's key. A row that is not plain JSON (a value ``json.dumps``
  refuses, or a dict the event loop resizes while it is read) is rendered without the
  memo.
* At most :data:`RENDER_MEMO_MAX_BYTES` of output and :data:`RENDER_MEMO_MAX_ENTRIES`
  rows. The least recently used rows leave first, and one read keeps at most a share of
  the memo (:data:`_READ_SHARE`), its newest rows.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections import OrderedDict
from collections.abc import Callable
from threading import Lock

from kiro_crew import redaction_seams
from kiro_crew.atomic_write import on_event_loop
from kiro_crew.dashboard import chat_utils as _cu
from kiro_crew.security.blocked_links import allowed_host_audit_epoch, blocked_link_context
from kiro_crew.security.redaction_allow import normalize_workspace
from kiro_crew.security.redaction_switch import bypassed_in, credential_pass_bypassed

# Bounded by the bytes of the retained output: the newest pages of well over a
# hundred sessions, or a few long sessions read whole. Each entry is charged
# its output's length plus a fixed overhead for the key and the dict slot, and
# the least recently used entries leave first.
RENDER_MEMO_MAX_BYTES = 16 * 1024 * 1024
RENDER_MEMO_MAX_ENTRIES = 60_000
# Charged per entry on top of the output's length: the 16-byte digest, the key
# tuple, the str header and the OrderedDict slot. Set so the charged total
# matches what tracemalloc attributes to the memo when it is full.
_ENTRY_OVERHEAD = 384
# One row larger than this is rendered every time rather than evicting a
# large share of the memo for itself.
_MAX_ENTRY_BYTES = RENDER_MEMO_MAX_BYTES // 16
# One read keeps at most one part in this many of the memo, so a long page cannot
# push out the pages of every other session.
_READ_SHARE = 4
# A whole-history read of more rows than this is rendered without the memo: most of
# it could not stay, and the digest of every row would be spent for nothing.
WHOLE_READ_MEMO_ROWS = 2_000

_KEY: bytes = secrets.token_bytes(32)
#: ``(row digest, context digest)``.
_RowKey = tuple[bytes, bytes]
# key -> (fragment, charged bytes)
_memo: OrderedDict[_RowKey, tuple[str, int]] = OrderedDict()
_memo_bytes = 0
# The count of changes of the redaction setting (``redaction_seams.generation``) the
# kept rows were rendered under.
_memo_generation = 0
_memo_lock = Lock()


def _make_dumps() -> Callable[[object], str]:
    """``json.dumps`` with its default arguments, without building an encoder per call.

    ``json.dumps`` constructs a C encoder on every call, which is a large share
    of the cost for one small row. This builds it once with the same arguments
    the default encoder uses, so the output is the same bytes. It is built
    without the circular-reference check: a cycle then raises ``RecursionError``
    instead of ``ValueError``, and callers treat both alike. Falls back to
    ``json.dumps`` where the C accelerator is unavailable.
    """
    make = getattr(json.encoder, "c_make_encoder", None)
    if make is None:
        return json.dumps
    defaults = json.JSONEncoder()
    encode = make(
        None,
        defaults.default,
        json.encoder.encode_basestring_ascii,
        None,
        ": ",
        ", ",
        False,
        False,
        True,
    )

    def dumps(o: object) -> str:
        return "".join(encode(o, 0))

    return dumps


_dumps = _make_dumps()


def _context_digest() -> bytes:
    """Digest of everything outside the row that the display pass reads.

    Read once before and once after the rows of a render, inside the workspace's
    allowed-host scope.
    """
    as_written = bypassed_in(redaction_seams.CHAT)
    # Reuse the string cache's complete dependency key instead of maintaining
    # a second list of redaction inputs. The empty text is constant, so only
    # the redaction context contributes to this part of the row key. The store of
    # verdicts has no part where the rows' seam stands the credential pass down
    # (``display_verdicts.mac_base``): a page read before the store opens and the same
    # page read after it then vouch for each other.
    (redaction_context, _), _ = (
        _cu._display_redaction_cache_key("", None)
        if as_written
        else _cu._display_redaction_cache_key("")
    )
    # Who reads the page, and where. The first as the rows' own CHAT seam answers it, not
    # as the caller's context does: the render opens the seam itself. The second as the
    # caller's context does, for the passes the render runs outside that seam. The third
    # because a very long text is read as written on an event loop
    # (``redaction.reads_as_written_here``).
    reader = b"%d%d%d" % (as_written, credential_pass_bypassed(), on_event_loop())
    # The blocked-link records read the platform's exempt hosts and the workspace's
    # allowed ones. The workspace and the revoke epoch key the use audit those
    # records write: a memo hit skips it, so a re-allowed host or another
    # workspace's allowance must miss once to be audited.
    link_hosts = _dumps(blocked_link_context()).encode("ascii")
    return hashlib.blake2b(
        redaction_context + reader + link_hosts, key=_KEY, digest_size=16
    ).digest()


def _keep_only(generation: int) -> None:
    """Drop every kept row if the redaction setting changed since they were kept."""
    global _memo_bytes, _memo_generation
    with _memo_lock:
        if _memo_generation != generation:
            _memo.clear()
            _memo_bytes = 0
            _memo_generation = generation


def _recall(key: _RowKey) -> str | None:
    with _memo_lock:
        held = _memo.get(key)
        if held is None:
            return None
        _memo.move_to_end(key)
        return held[0]


def _remember(fresh: list[tuple[_RowKey, str]], generation: int) -> None:
    """Keep the rows one read rendered, the newest first within the read's share.

    Kept only while the memo still holds *generation*'s rows: a read the setting
    changed under leaves nothing.
    """
    global _memo_bytes
    share = RENDER_MEMO_MAX_BYTES // _READ_SHARE
    kept: list[tuple[_RowKey, str, int]] = []
    for key, fragment in reversed(fresh):
        cost = len(fragment) + _ENTRY_OVERHEAD
        if cost > _MAX_ENTRY_BYTES:
            continue
        share -= cost
        if share < 0:
            break
        kept.append((key, fragment, cost))
    with _memo_lock:
        if _memo_generation != generation:
            return
        for key, fragment, cost in reversed(kept):
            if key in _memo:
                continue
            _memo[key] = (fragment, cost)
            _memo_bytes += cost
            while len(_memo) > RENDER_MEMO_MAX_ENTRIES or _memo_bytes > RENDER_MEMO_MAX_BYTES:
                _, (_, evicted) = _memo.popitem(last=False)
                _memo_bytes -= evicted


def keeps_single_reads() -> bool:
    """Whether rows a reader asks for once (an older page, a whole history) are kept.

    They are where the redactors scan them. Where the credential pass stands down a row
    costs less to render than to digest and keep.
    """
    return not bypassed_in(redaction_seams.CHAT)


def _render_row(m: dict, running: bool, live_child: str) -> str | None:
    """One collapsed row rendered and serialized, or None when it renders as nothing."""
    rows = _cu._prepare_messages_scoped([m], running, live_child=live_child)
    return _dumps(rows[0]) if rows else None


def prepare_messages_json(
    messages: list[dict],
    running: bool,
    *,
    live_child: str,
    workspace: str | None = None,
) -> str:
    """``json.dumps(_prepare_messages(messages, ...))`` for a whole history, reusing
    unchanged rows.

    Same arguments and the same contract as ``chat_utils._prepare_messages``;
    the result is the JSON array text instead of the list. A history of more than
    :data:`WHOLE_READ_MEMO_ROWS` rows is rendered without the memo, and so is every one
    where :func:`keeps_single_reads` says no.
    """
    if len(messages) > WHOLE_READ_MEMO_ROWS or not keeps_single_reads():
        return json.dumps(
            _cu._prepare_messages(messages, running, live_child=live_child, workspace=workspace)
        )
    parts, _ = prepare_message_rows(messages, running, live_child=live_child, workspace=workspace)
    return "[" + ", ".join(f for f in parts if f is not None) + "]"


def prepare_message_rows(
    messages: list[dict],
    running: bool,
    *,
    live_child: str,
    workspace: str | None = None,
    use_memo: bool = True,
) -> tuple[list[str | None], list[bytes | None]]:
    """``(fragments, identities)``: each collapsed row's render and what it was rendered from.

    One entry per row of ``_collapse_wire_rows(messages)``, so a position in the
    lists is a position in the page. ``fragments[i]`` is row *i*'s serialized
    render, ``None`` where it renders as nothing; the joined non-``None`` entries
    are the text :func:`prepare_messages_json` returns. ``use_memo=False`` renders
    every row afresh, keeps none and gives no identity.

    ``identities[i]`` is a keyed digest of the exact source row the fragment was
    rendered from, plus the context, so two rows with equal identities render the
    same. Both come from ONE serialization of the row: the render reads the decoded
    copy, so an edit the event loop makes to the live row mid-render can never pair
    one row's fragment with another row's identity. ``None`` where no identity can
    vouch for the render: a streaming chunk, an OAuth row (its render reads live
    endpoint approvals), a row that is not plain JSON, and every row of a page whose
    context moved while it was rendered.
    """
    epoch = allowed_host_audit_epoch()
    hosts = _cu.allowed_hosts_for(workspace)
    with _cu.allowed_link_hosts(hosts, normalize_workspace(workspace), epoch):
        rows = _cu._collapse_wire_rows(messages)
        if not use_memo:
            return [_render_row(m, running, live_child) for m in rows], [None] * len(rows)
        generation = redaction_seams.generation()
        context = _context_digest()
        _keep_only(generation)
        parts: list[str | None] = []
        identities: list[bytes | None] = []
        fresh: list[tuple[_RowKey, str]] = []
        for m in rows:
            snap = _snapshot(m)
            if snap is None:
                parts.append(_render_row(m, running, live_child))
                identities.append(None)
                continue
            source, digest = snap
            key = (digest, context)
            fragment = _recall(key)
            if fragment is None:
                fragment = _render_row(json.loads(source), running, live_child)
                # Only a chunk row renders as nothing, and a chunk has no snapshot.
                if fragment is not None:
                    fresh.append((key, fragment))
            parts.append(fragment)
            identities.append(digest + context)
        if _context_digest() != context or redaction_seams.generation() != generation:
            # The setting was published, or the prefix set or the link hosts changed,
            # while the rows were rendered (the count also sees a setting that went
            # there and back): no row says which context it was rendered under.
            _keep_only(redaction_seams.generation())
            return [_render_row(m, running, live_child) for m in rows], [None] * len(rows)
    _remember(fresh, generation)
    return parts, identities


def _snapshot(m: dict) -> tuple[str, bytes] | None:
    """The row serialized once and its keyed digest, or None where no digest can vouch for it."""
    # Streaming changes every delta. OAuth URLs depend on revocable endpoint
    # approvals, so neither role is safe or useful to memoize.
    # Compare with ==: a hand-edited row may carry an unhashable role.
    role = m.get("role", "")
    if role == "chunk" or role == "mcp_oauth":
        return None
    try:
        source = _dumps(m)
    except (TypeError, ValueError, RuntimeError, RecursionError):
        return None
    return source, hashlib.blake2b(source.encode("ascii"), key=_KEY, digest_size=16).digest()


def clear_render_memo() -> None:
    """Drop every retained row (tests, and any change that must re-render)."""
    global _memo_bytes
    with _memo_lock:
        _memo.clear()
        _memo_bytes = 0


def render_memo_info() -> tuple[int, int]:
    """``(entries, accounted_bytes)``."""
    with _memo_lock:
        return len(_memo), _memo_bytes
