"""The sign-in a person asks for by naming an MCP server in their message.

Which words name a server, the turn's held ask and the tracked servers it marks as wanted,
and the offer of a wanted sign-in to the runtime, made again when the last re-attempt that
held it off ends. ``session_handle_mcp`` tracks which servers need a sign-in.

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_mcp_sign_in_ask``, ``_mcp_sign_in_asked``, ``_mcp_sign_in_wanted``,
``_oauth_emitted_servers``.

Instance fields read: ``_mcp_network_urls``, ``_mcp_sign_in_kept_apart``, ``_mcp_sign_in_needed``,
``_runtime``, ``_session_id``.

The lists cover the ``self``-first functions only; ``_take_asked_sign_ins`` takes the
handle as ``handle`` and writes fields through it too, and ``_offer_from_outside`` reads
``_queue`` through it.
"""

from __future__ import annotations

import logging
import re
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from kiro_crew.acp.mcp_session_report import BUCKET_CAP, NAME_CAP, sanitize_sink_text
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.session_handle")


#: Separators an MCP server name may use between words.
_NAME_SEPARATORS = re.compile(r"[\s_.:/@-]+")
#: Trailing words that say "this is an MCP server" rather than naming it.
_GENERIC_NAME_SUFFIXES = ("mcp", "server", "mcp server")
#: An alias shorter than this is too likely to occur in unrelated prose.
_MIN_ALIAS_CHARS = 3


def mcp_server_aliases(name: str) -> tuple[str, ...]:
    """The lowercase word sequences a user may write to name server *name*.

    The configured name itself, its words split at separators
    (``power-figma-figma`` -> ``power figma figma``), the part after a
    ``namespace:`` prefix (one word only when it repeats the namespace), the
    name with a Kiro Power's ``power-`` prefix removed (``figma``; never a
    multi-word name's last word alone), and each of those without a trailing ``mcp``
    or ``server`` word. Words repeated back to back collapse (``figma
    figma`` -> ``figma``). The configured name itself (its words joined by
    single spaces) is always an alias, however short or generic, so a server
    named ``gh`` or ``mcp`` can still be named. A derived alias under
    ``_MIN_ALIAS_CHARS`` characters, or one that is only a generic word, is
    dropped. Pure.
    """
    words = [w for w in _NAME_SEPARATORS.split(name.lower()) if w]
    if not words:
        return ()
    # The full configured name, kept unfiltered.
    aliases: list[str] = [" ".join(words)]
    # Each form with the one word it may be reduced to, if any: a namespace
    # tail is a one-word alias only when that word is the namespace itself
    # (``beehive:beehive-mcp`` gives ``beehive``, while ``acme:api`` and
    # ``acme:api-server`` never give ``api``, which is everyday prose).
    forms: list[tuple[list[str], str | None]] = [(words, None)]
    if ":" in name:
        head, _, rest = name.lower().partition(":")
        tail = [w for w in _NAME_SEPARATORS.split(rest) if w]
        forms.append((tail, " ".join(w for w in _NAME_SEPARATORS.split(head) if w)))
    if words[0] == "power" and len(words) >= 3:
        # ``power-<power>-<server>`` without its prefix. Its repeated words
        # collapse below, so ``power-figma-figma`` gives ``figma``, while
        # ``power-aws-docs-search`` keeps ``aws docs search``, never ``search``.
        forms.append((words[1:], None))
    for form, one_word in forms:
        collapsed = [w for i, w in enumerate(form) if i == 0 or w != form[i - 1]]
        phrase = " ".join(collapsed)
        candidates = [phrase]
        for suffix in _GENERIC_NAME_SUFFIXES:
            if phrase.endswith(" " + suffix):
                candidates.append(phrase[: -len(suffix) - 1])
        for alias in candidates:
            if one_word is not None and " " not in alias and alias != one_word:
                continue
            if len(alias) >= _MIN_ALIAS_CHARS and alias not in _GENERIC_NAME_SUFFIXES:
                aliases.append(alias)
    return tuple(dict.fromkeys(aliases))


def text_names_mcp_server(text: str, name: str) -> bool:
    """Whether *text* names server *name* as a whole word, case-insensitive.

    Each alias from :func:`mcp_server_aliases` matches with any run of
    separators between its words, or none, and only between word boundaries, so
    ``notion`` matches "sign in to Notion" and not "notional", and ``acme-docs``
    matches "AcmeDocs". A configured name that splits a compound word
    (``work-flow``) is therefore also named by the glued word, which is accepted
    because only a server already waiting for a sign-in and named in the
    person's own message is offered. A registry
    provider whose slug is *name* adds its ``sign_in_words`` (``atlassian``:
    "jira", "confluence"), matched the same way. Pure.
    """
    from kiro_crew.connections.registry import sign_in_words

    if not text or not name:
        return False
    for alias in (*mcp_server_aliases(name), *sign_in_words(name)):
        pattern = r"[\s_.:/@-]*".join(re.escape(word) for word in alias.split(" "))
        if re.search(rf"(?<![A-Za-z0-9]){pattern}(?![A-Za-z0-9])", text, re.IGNORECASE):
            return True
    return False


def want_mcp_sign_in_named(self: AcpSessionHandle, text: str) -> None:
    """Ask for a sign-in to each unsigned server the user's message names.

    The one automatic trigger. A server that needs authorization exposes
    no tools on KAS (exposure needs a connected catalog), so the model can
    never call it, and being needed alone never offers it. The user naming
    it in their own message is the ask. *text* is the user's message as
    typed, never a composed prompt: injected context could name every
    server.

    A server whose sign-in this session already holds in the runtime is
    not asked for again, so a message naming it while its card is live
    starts no second one. Once that attempt ends (signed in, timed out, or
    left by the user), only a later message naming it offers it again.
    The offer is made at the next offer point (turn start); its link reaches
    the chat through the turn, or through the provider's consent hook when it
    lands after the turn ended. At most ``BUCKET_CAP`` names are held.

    Called from ``_run_turn`` after the pre-turn drain with that turn's ask.
    The text is held for that turn (``_mcp_sign_in_ask``) and matched again
    by ``_match_mcp_sign_in_ask`` because a named server's
    ``failedAuthorization`` status may arrive mid-turn. ``_run_turn`` clears
    it when that turn ends.
    """
    self._mcp_sign_in_ask = text or ""
    self._mcp_sign_in_asked = set()
    self._match_mcp_sign_in_ask()


def _match_mcp_sign_in_ask(self: AcpSessionHandle) -> None:
    """Mark each tracked server the held ask names as wanted, once per ask.

    A server this ask already marked is not marked again, so a sign-in that
    ends during the turn is not restarted by a later status snapshot.
    """
    text = self._mcp_sign_in_ask
    if not text or not self._session_id:
        return
    _take_asked_sign_ins(self, text)
    if not self._mcp_sign_in_needed:
        return
    holds = getattr(self._runtime, "mcp_sign_in_holds", None)
    for name in sorted(self._mcp_sign_in_needed):
        if (
            name in self._mcp_sign_in_wanted
            or name in self._mcp_sign_in_asked
            or not text_names_mcp_server(text, name)
        ):
            continue
        if holds is not None and holds(self._session_id, name):
            # Its live card is this ask's answer: a later snapshot in the
            # same turn does not start a second one once that card ends.
            if len(self._mcp_sign_in_asked) < BUCKET_CAP:
                self._mcp_sign_in_asked.add(name)
            continue
        if len(self._mcp_sign_in_wanted) >= BUCKET_CAP:
            logger.info(
                "MCP sign-in for %s not asked for on %s: %d sign-ins already wait",
                sanitize_sink_text(name, NAME_CAP),
                self._session_id,
                BUCKET_CAP,
            )
            continue
        self._mcp_sign_in_wanted.add(name)
        self._mcp_sign_in_asked.add(name)


def _take_asked_sign_ins(handle: AcpSessionHandle, text: str) -> None:
    """Track for a sign-in each waiting server *text* names whose probe asked for one.

    Taken only when a re-attempt sent since the server last connected also timed
    out (``_mcp_reattempt_phase`` ``"failed"``), its probe (``_probe_mcp_sign_in``)
    answered ``needs_auth``, and *text* names it: a server those tokens may still
    reconnect is left to its re-attempts. A taken server leaves them and is
    tracked like a ``failedAuthorization`` entry from here on, except that its
    sign-in keeps the saved tokens apart from the vault (``_offer_mcp_sign_in``):
    a mention that is no ask, or a sign-in left unfinished, does not remove them.
    A pre-registered client (``_mcp_pre_registered``) is never taken: its tokens
    may be keyed by a client secret, out of reach of that hold.
    """
    taken = False
    waiting = handle._mcp_reattempt_waiting - handle._mcp_sign_in_needed
    for name in sorted(waiting - handle._mcp_pre_registered):
        if handle._mcp_reattempt_phase.get(name) != "failed":
            continue
        probe = handle._mcp_sign_in_probes.get(name)
        if probe is None or not probe.done() or probe.cancelled():
            continue
        if probe.exception() is not None or probe.result() is not True:
            continue
        if not text_names_mcp_server(text, name):
            continue
        handle._mcp_reattempt_waiting.discard(name)
        handle._mcp_sign_in_probed.add(name)
        handle._mcp_sign_in_needed.add(name)
        handle._mcp_sign_in_kept_apart.add(name)
        taken = True
    if taken:
        handle._mcp_report.set_unauthorized(handle._mcp_sign_in_probed)
        handle._sync_mcp_reattempting()


def offer_held_ask(handle: AcpSessionHandle) -> None:
    """Match the turn's held ask again and, while a turn is reading, offer its sign-in."""
    handle._match_mcp_sign_in_ask()
    _offer_from_outside(handle)


def _offer_from_outside(handle: AcpSessionHandle) -> None:
    """Offer a wanted sign-in from a callback, not from the turn's own frame loop.

    Only while a turn is reading, and not while an MCP status of this session waits
    unread on its queue: that status may say the server connected, was disabled or is
    gone, and a reset then would drop a sign-in that works. The turn's loop reads it
    and offers from what it says (``_note_mcp_sign_in_status``).

    shortcut: a status a concurrent command call holds aside until its answer
    (``_wait_for_response``) is not seen here; count those too if one is ever met.
    """
    if not handle.is_turn_active:
        return
    for frame in handle._queue._queue:  # type: ignore[attr-defined]
        if (
            frame is not None
            and frame.is_method(METHOD_KAS_MCP_STATUS)
            and handle._owns_mcp_frame(frame)
        ):
            return
    handle._offer_mcp_sign_in()


def _offer_when_answered(handle: AcpSessionHandle) -> None:
    """Have the runtime offer *handle*'s refused sign-in again when its last re-attempt ends.

    ``begin_mcp_sign_in`` refuses while a re-attempt of any session on the runtime is
    unanswered, and no status of this session need follow the last answer. Does nothing
    when no re-attempt is what refused it. Of several sessions waiting, the first takes
    the one sign-in slot; the others' servers stay wanted for their next offer point.
    """
    runtime: Any = handle._runtime
    if getattr(runtime, "_mcp_reattempts", ()):
        runtime._mcp_sign_in_offers[handle._session_id] = partial(_offer_from_outside, handle)


def _offer_mcp_sign_in(self: AcpSessionHandle) -> None:
    """Ask the runtime to start one wanted sign-in, if it can take one.

    Only servers a user message asked for (``want_mcp_sign_in_named``) and
    that still need authorization are candidates. An accepted start removes
    the server from the wanted set and marks it asked for this turn, including
    a request carried over from a busy slot, so a later status snapshot cannot
    restart it for the same ask. A start the runtime refuses (its one slot is
    busy) leaves the server wanted, and the next offer point tries again. One
    refused for an unanswered re-attempt is offered again when the last of those
    ends (``_offer_when_answered``).

    Called at turn start after the pre-turn drain, and from the dispatch
    loop on a status snapshot: a turn reads the link the engine sends back
    while it runs, and a dashboard chat's consent hook
    (``AcpRuntime.set_mcp_consent_hook``) draws one that lands after it ended.
    Never called during a session-start drain.

    The server's banner dedupe is cleared first: its earlier link is dead
    once a new sign-in starts, and the new link must not be dropped as a
    duplicate.

    A server ``_take_asked_sign_ins`` took may still have a working saved
    sign-in that every KAS chat reads, so its sign-in keeps that sign-in's
    vault entries apart (``SecretStorageServer.keep_apart``): the reset deletes
    none of them, and only the completed sign-in replaces them. So does any
    sign-in for a server whose names an earlier attempt on this engine still
    holds apart: it takes that hold over, so the earlier attempt's release
    never drops what this one stores.
    """
    begin = getattr(self._runtime, "begin_mcp_sign_in", None)
    if begin is None or not self._session_id:
        return
    for name in sorted(self._mcp_sign_in_wanted & self._mcp_sign_in_needed):
        if begin(self._session_id, name):
            secrets = getattr(self._runtime, "_mcp_secret_server", None)
            url = self._mcp_network_urls.get(name)
            if secrets is not None and url:
                from kiro_crew import mcp_grant_kas

                names = mcp_grant_kas.kas_saved_sign_in_names(url)
                if runtime_fabric_on():
                    # It may only have taken its place in line, and then holds nothing yet.
                    from kiro_crew.acp import kas_mcp_sign_in_line_fabric as line  # noqa: PLC0415

                    kept = name in self._mcp_sign_in_kept_apart
                    offer = line.Offer(frozenset(names), kept)
                    line.note_offer(cast(Any, self._runtime), self._session_id, name, offer)
                elif name in self._mcp_sign_in_kept_apart or secrets.holds_apart(names):
                    # The reset is sent by a task begin() created, which runs only
                    # once this call returns, so the names are apart before it, and
                    # that task takes the hold to end it (``_run_mcp_sign_in``).
                    runtime: Any = self._runtime
                    runtime._mcp_sign_in_apart = secrets.keep_apart(names)
            self._mcp_sign_in_wanted.discard(name)
            if len(self._mcp_sign_in_asked) < BUCKET_CAP:
                self._mcp_sign_in_asked.add(name)
            self._oauth_emitted_servers.discard(name)
            return
        _offer_when_answered(self)
