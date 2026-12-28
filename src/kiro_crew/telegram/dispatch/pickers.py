"""The ``/model`` and ``/agent`` inline-keyboard pickers.

Telegram caps ``callback_data`` at 64 bytes and model and agent ids routinely exceed
it, so a button carries an index into a retained picker table
(``TelegramDispatcher._model_pickers`` / ``_agent_pickers``), bounded by a TTL and a
retention cap. A press is consumed before it is applied, so a double press cannot
apply twice. The keyboards offer only what this session's backend advertised
(models) and what this machine can load (agents, minus Kiro Crew's own and
app-installed ones). ``dispatch/callbacks.py`` routes the press here.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kiro_crew.agent_files import member_label
from kiro_crew.agent_switch_command import switch_channel_agent
from kiro_crew.llm_helpers import provider_fallback_active, provider_model_pin_refused

if TYPE_CHECKING:
    from kiro_crew.agent_discovery import AgentInfo
    from kiro_crew.telegram.client import TelegramCallback
    from kiro_crew.telegram.transport_dispatch import TelegramDispatcher

#: The dispatcher's one logger, named for the facade module operators filter on.
logger = logging.getLogger("kiro_crew.telegram.transport_dispatch")

# How long a /model picker stays pressable, and how many pickers are retained.
# Both are bounds on unbounded growth (one entry per press-less /model), not UX
# knobs: an expired or evicted picker answers "reopen /model" rather than acting
# on a stale list.
_MODEL_PICKER_TTL_SECS = 300.0


_MODEL_PICKER_MAX = 50


#: Buttons a picker shows. Telegram renders a one-per-row keyboard fine at this
#: size, and both lists (this account's models, this machine's agent specs) are
#: short, not catalogues, so one bound fits both pickers.
_PICKER_LIMIT = 24


#: Agents hidden from the channel ``/agent`` picker BY DEFAULT, by field, never
#: by display name:
#:
#: * ``kirocrew_owned`` — Kiro Crew's generated internal agents. The flag, not
#:   the ``kirocrew`` prefix, so a user's own ``kirocrew-custom.json`` still shows.
#: * app-installed agents, linked as ``<app>--<agent>.json`` (see
#:   ``apps.bridges``/``apps.execution``): the double dash is a filename Kiro Crew
#:   writes, so the FILENAME identifies them, not the declared name.
_APP_AGENT_LINK_SEP = "--"


def _agent_is_internal(info: AgentInfo) -> bool:
    """Whether *info* is a system/internal agent hidden from the channel picker.

    See :data:`_APP_AGENT_LINK_SEP`. Purely a function of the roster row, so the
    picker and any test agree on one definition.
    """
    if info.kirocrew_owned or info.source == "kirocrew":
        return True
    return _APP_AGENT_LINK_SEP in info.filename


@dataclass
class _Picker:
    """A posted keyboard, resolving a button index back to the value it names.

    One record type for ``/model`` and ``/agent``: both cap ``callback_data`` at
    64 bytes, both routinely carry ids longer than that, and both therefore send
    an INDEX into a retained table instead of the id itself.
    """

    route: tuple[str, str]
    created_at: float
    #: ``(value, label)`` in button order. A ``""`` value is the row that means
    #: "no explicit pick" — Auto for a model, the configured default for an agent.
    choices: tuple[tuple[str, str], ...]
    # Exact session the picker may mutate; revalidated on press.
    session_key: str = ""
    # Native Telegram model choices persist across /new; resumed-session choices
    # switch only the selected dashboard session.
    store_route_preference: bool = False
    # A ``/bots`` keyboard: a press picks a Bot, not a template.
    bots: bool = False


def _model_choices(self: TelegramDispatcher, session_key: str) -> tuple[tuple[str, str], ...]:
    """``(model_id, label)`` rows to offer for this session.

    The ONLY source is what this session's backend advertised at
    ``session/new`` — the set THIS account may actually use, carrying the
    backend's own ids. That is deliberate on both counts: a static catalogue
    would offer models the account cannot reach (a refusal mid-conversation),
    and its display keys would need per-backend translation before the wire,
    whereas an advertised id is what ``set_model`` accepts verbatim.

    Returns just the Auto row when nothing is advertised (no live session
    yet), which the caller reads as "there is nothing to pick".
    """
    rows: list[tuple[str, str]] = [("", "Auto (let the backend choose)")]
    provider = self.sessions.get_provider(session_key)
    advertised = getattr(provider, "available_models", None)
    if not callable(advertised):
        return tuple(rows)
    try:
        entries = [m for m in advertised() if isinstance(m, dict)]
    except Exception:  # pragma: no cover - defensive
        logger.warning("telegram /model: available_models failed", exc_info=True)
        return tuple(rows)
    for entry in entries:
        model_id = str(entry.get("modelId") or "").strip()
        # "auto" is already offered as the first row; listing it twice would
        # give the same choice two buttons.
        if not model_id or model_id == "auto":
            continue
        rows.append((model_id, str(entry.get("name") or model_id)))
    return tuple(rows[:_PICKER_LIMIT])


def _prune_pickers(table: dict[str, _Picker], now: float) -> None:
    """Drop expired pickers, then the oldest ones past the retention cap.

    Both bounds exist because every press-less picker leaves an entry behind;
    an expired or evicted one answers "reopen the command" rather than acting
    on a stale list.
    """
    for token, picker in list(table.items()):
        if now - picker.created_at > _MODEL_PICKER_TTL_SECS:
            table.pop(token, None)
    while len(table) > _MODEL_PICKER_MAX:
        table.pop(min(table, key=lambda t: table[t].created_at), None)


async def _consume_picker(
    self: TelegramDispatcher,
    cb: "TelegramCallback",
    data: str,
    table: dict[str, _Picker],
    *,
    noun: str,
    command: str,
) -> tuple[_Picker, str, str] | None:
    """Resolve a picker press to ``(picker, value, label)``, or None on a miss.

    Consumes the picker BEFORE the caller applies it: the apply takes a
    round-trip, and a second press in that window would otherwise apply twice.
    A miss covers expired, evicted and already-consumed alike — deliberately
    one wording, because "expired" would be wrong for the picker a double-press
    merely used, which is the case a user actually hits.
    """
    assert self.client is not None
    token = f"{cb.chat_id}:{cb.message_id}"
    picker = table.get(token)
    expired = picker is not None and (time.time() - picker.created_at > _MODEL_PICKER_TTL_SECS)
    try:
        index = int(data.partition(":")[2])
    except ValueError:
        index = -1
    if picker is None or expired or not (0 <= index < len(picker.choices)):
        table.pop(token, None)
        await self.client.edit_message(
            cb.chat_id,
            cb.message_id,
            f"⌛ This {noun} list is no longer active — send {command} again.",
            reply_markup={"inline_keyboard": []},
        )
        return None
    table.pop(token, None)
    value, label = picker.choices[index]
    return picker, value, label


async def _handle_model(
    self: TelegramDispatcher,
    route: tuple[str, str],
    chat_id: int,
    arg: str,
    *,
    session_key: str | None = None,
) -> None:
    """Post the model keyboard (or report the current pick for a bare arg).

    Deliberately button-only: a free-text model id means guessing at names
    the user has no way to enumerate, and a typo lands as a rejected
    ``set_model`` mid-conversation. Any argument is treated as "show me the
    list" rather than parsed.
    """
    assert self.client is not None
    target_key = session_key or self._session_key(route)
    thread = self._route_thread(route)
    choices = self._model_choices(target_key)
    if len(choices) <= 1:
        await self._reply(
            chat_id,
            "No model list available yet — send a message first, then /model.",
            thread=thread,
        )
        return

    current = self._model_pref.get(route, "")
    if (
        current
        and session_key is None
        and self.sessions.has_session(target_key)
        and not self.sessions.is_retiring(target_key)
    ):
        # A pick the live switch did not reach (a reply was running, the adapter
        # refused or raised) is stored for the next conversation while this one
        # keeps its model, so the header and the mark name the advertised model
        # the session reports serving. A fallback's model is left to the pick's
        # own follow (``follow_engine_promotion`` in the turn engine), and a
        # retiring session's next message starts a fresh one on the pick.
        from kiro_crew.agent_sdk.drivers.acp_vocab import engine_served_model

        provider = self.sessions.get_provider(target_key)
        served = str(getattr(provider, "served_model", "") or "")
        if (
            served
            and served != current
            and any(mid == served for mid, _label in choices)
            and not provider_fallback_active(provider)
            and not engine_served_model(provider)
        ):
            current = served
    current_label = next(
        (label for mid, label in choices if mid == current),
        current or "Auto",
    )
    header = f"Current model: {current_label}\nPick one:"
    if arg.strip():
        # An argument is not an id to apply — say so once, then show the
        # list anyway so the message is still a step forward.
        header = f"/model takes no argument — pick from the list.\n\n{header}"
    keyboard = [
        [{"text": f"{'• ' if mid == current else ''}{label}", "callback_data": f"m:{index}"}]
        for index, (mid, label) in enumerate(choices)
    ]
    message_id = await self._reply(
        chat_id,
        header,
        thread=thread,
        reply_markup={"inline_keyboard": keyboard},
    )
    if message_id is None:
        return
    now = time.time()
    self._prune_pickers(self._model_pickers, now)
    self._model_pickers[f"{chat_id}:{message_id}"] = _Picker(
        route=route,
        created_at=now,
        choices=choices,
        session_key=target_key,
        store_route_preference=session_key is None,
    )


async def _apply_model(
    self: TelegramDispatcher,
    route: tuple[str, str],
    model_id: str,
    session_key: str | None = None,
    *,
    store_route_preference: bool | None = None,
) -> str:
    """Record *model_id* for *route* and push it to the live session.

    *model_id* comes verbatim from the session's advertised list, so no
    per-backend canonical translation can mangle it.

    The preference is stored so the NEXT session gets it even with nothing live
    (common right after ``/new``). A resumed conversation stores none, because
    its next start passes no model, so a pick that cannot switch it live is
    answered as not applied. A live session switches in place via
    ``session/set_model``, under the semaphore so the JSON-RPC cannot interleave
    with a turn on the same stdio channel.

    Returns the user-facing outcome line.
    """
    label = model_id or "Auto"
    if store_route_preference is None:
        store_route_preference = session_key is None
    if store_route_preference:
        self._model_pref[route] = model_id
    target_key = session_key or self._session_key(route)
    live = self.sessions.has_session(target_key)
    # Two different promises, because the preference reaches a session only
    # at creation: ``get_or_create`` returns a reused session from its fast
    # path before it consults ``model=``. With nothing live the next message
    # starts the session, so it genuinely lands then; with a session already
    # up, only a fresh conversation picks it up.
    deferred = f"✅ Model set to {label} — it applies to your next message."
    next_new = (
        f"✅ Model set to {label} — this conversation keeps its current "
        f"model; the switch applies to your next one (/new)."
    )
    not_changed = (
        f"⚠️ Couldn't switch this conversation to {label} — the resumed "
        f"session was not changed."
    )
    # Auto has no ACP id meaning "let the backend choose", so it can only be
    # recorded; the next session start resolves it from config. Claiming a
    # live switch here would be a lie.
    if not model_id:
        if not store_route_preference:
            return (
                "⚠️ Auto can only be selected when starting a new Telegram "
                "conversation; the resumed session was not changed."
            )
        return next_new if live else deferred
    if not live:
        return deferred if store_route_preference else not_changed
    if not await self.sessions.try_acquire(target_key):
        # The acquire's Kiro account check retires a session that holds another
        # account, and then nothing is live: the next message starts a fresh one,
        # which takes the stored route preference. A session the check only
        # flagged (an idle parent it spared for its running sub-agents) stays
        # registered but is refused the same way, and the next message's claim
        # retires it. A resumed session stores none and restarts on its own
        # model, so for it the pick changes nothing.
        if not self.sessions.has_session(target_key) or self.sessions.is_retiring(target_key):
            return deferred if store_route_preference else not_changed
        if not store_route_preference:
            return (
                f"⚠️ Couldn't switch this conversation to {label} while a reply is "
                f"still running — the resumed session was not changed."
            )
        return (
            f"✅ Model set to {label}, but a reply is still running — this "
            f"conversation keeps its current model; the switch applies to "
            f"your next one (/new)."
        )
    # A native-route preference still stands after a failed switch; a resumed
    # session has no deferred Telegram preference to apply later.
    suffix = (
        "it applies to your next conversation (/new)."
        if store_route_preference
        else "the resumed session was not changed."
    )
    try:
        provider = self.sessions.get_provider(target_key)
        set_model = getattr(getattr(provider, "client", None), "set_model", None)
        if provider is None or set_model is None:
            return next_new if store_route_preference else not_changed
        await set_model(model_id)
        # The shared-runtime handle records an adapter's refusal instead of
        # raising and keeps serving its old model; the dashboard's live switch
        # reads the same record back.
        if provider_model_pin_refused(provider):
            logger.warning("telegram /model: live set_model refused for %s", target_key)
            return f"⚠️ Couldn't switch this conversation to {label} — {suffix}"
    except Exception as exc:
        logger.warning(
            "telegram /model: live set_model failed for %s: %s",
            target_key,
            type(exc).__name__,
            exc_info=True,
        )
        return (
            f"⚠️ Couldn't switch this conversation to {label} " f"({type(exc).__name__}) — {suffix}"
        )
    finally:
        self.sessions.release(target_key)
    return f"✅ Now using {label}."


def _installed_agent_names() -> list[str]:
    """Selectable agent names for the picker, user-level scope, sorted.

    System and internal agents are excluded (:func:`_agent_is_internal`):
    the picker offers the agents a person chooses between, so Kiro Crew's own
    machinery and app-installed agents do not occupy its slots and crowd out
    the user's own agents. The classification is on the roster row's fields,
    not the display name, so a user's own ``kirocrew``-prefixed agent stays.

    ``list_agents`` caches on a directory signature but still reads and
    parses each JSON on a miss, so callers run it off the loop.
    """
    from kiro_crew.telegram import transport_dispatch as facade

    return sorted(
        {info.name for info in facade.list_agents() if info.name and not _agent_is_internal(info)}
    )


#: Longest crew label a button shows. Telegram sets no documented cap on button
#: text, but a long label is cut by the client mid-word; a display name is
#: free text a user typed, so it is bounded here instead.
_AGENT_LABEL_MAX = 48


def _agent_labels() -> dict[str, str]:
    """Readable button labels for crew-private agent specs, keyed by spec name.

    A crew's private copy of a template is published as ``crew-<random hex>``
    (``agent_capabilities``), a name that tells the user nothing. When the
    crew named by the copy's ``private_to`` is still BOUND to it in
    ``config.json`` (the same corroboration ``fork_refresh`` requires), the
    label is the one the dashboard shows that crew by (``agent_files.member_label``:
    its display name, else "Bot" for the first crewmate, else its name). Any other
    spec keeps its own name: a shared template can serve many crews, and an
    orphaned copy is no crew's, whatever crew it records. Labels only; the
    button still resolves to the exact spec name.
    """
    from kiro_crew.telegram import transport_dispatch as facade

    try:
        from kiro_crew.config.loader import KiroCrewConfig  # circular import

        crews = KiroCrewConfig.load().agents
    except Exception:
        logger.warning("telegram /agent: config unreadable, showing agent ids", exc_info=True)
        return {}
    bound = {crew.kiro_agent for crew in crews.values()}
    labels: dict[str, str] = {}
    for info in facade.list_agents():
        crew = crews.get(info.private_to) if info.private_to else None
        if crew is not None and crew.kiro_agent == info.name:
            label = member_label(info.private_to, crew)
        elif _is_crewless_copy(info.name, info.private_to, bound):
            label = f"No crew ({_short_id(info.name)})"
        else:
            continue
        if len(label) > _AGENT_LABEL_MAX:
            label = label[: _AGENT_LABEL_MAX - 1] + "…"
        labels[info.name] = label
    return labels


def _bot_rows() -> dict[str, str]:
    """The Bots ``/bots`` offers, ``config.agents`` key -> button label.

    A Bot picked there runs the route's conversation AS that Bot (its mode,
    workspace and memory), the collapse Slack's ``!bot`` uses
    (``slack/channel_crew.py``), so each forum Topic can talk to its own Bot.
    The label is the Bot's display name, else its key, marked so a Bot reads
    apart from a template of the same name. Blocking: call it off the loop.
    """
    from kiro_crew.slack.channel_crew import crew_bots

    rows: dict[str, str] = {}
    for key, display in crew_bots().items():
        if not key:
            continue
        # The built-in ``default`` Bot is a row of its own: the Default row resets
        # to the default TEMPLATE, which has none of the Bot's workspace or memory.
        label = f"🤖 {(display or '').strip() or key}"
        if len(label) > _AGENT_LABEL_MAX:
            label = label[: _AGENT_LABEL_MAX - 1] + "…"
        rows[key] = label
    return rows


#: The name ``agent_capabilities`` gives a crew's private copy of a template.
_PRIVATE_COPY_NAME = re.compile(r"crew-[0-9a-f]{24}")


def _is_crewless_copy(name: str, private_to: str, bound: set[str]) -> bool:
    """Whether *name* is a crew's private copy that no crew is bound to.

    A copy records its crew in ``private_to``; one whose sidecar entry is gone
    is still recognisable by the ``crew-<24 hex>`` name it was published
    under. Either way it counts only when no crew's ``kiro_agent`` names it.
    That is all this checks: a chat pick or a cron may still name the copy,
    so the label says "no crew", never "unused".
    """
    if name in bound:
        return False
    return bool(private_to) or _PRIVATE_COPY_NAME.fullmatch(name) is not None


def _short_id(name: str) -> str:
    """``crew-3cc49292…`` -> ``crew-3cc4…``: enough of the id to tell copies apart."""
    return name if len(name) <= 9 else name[:9] + "…"


def _agent_choices(
    self: TelegramDispatcher, names: list[str], labels: dict[str, str] | None = None
) -> tuple[tuple[str, str], ...]:
    """``(agent_id, label)`` rows to offer, "" first for the configured default.

    Sourced from the installed agent specs, so the list is what this machine
    can actually load — a static catalogue would offer an agent whose spec is
    absent and fail at the next session start, which is exactly the failure
    mode the ``/model`` picker avoids by listing only advertised ids.

    Only SELECTABLE rows are returned, and this is the exact set stored in
    the picker's resolution table: cut to :data:`_PICKER_LIMIT` so the count
    fits Telegram's keyboard. The count hidden by that cut is surfaced by the
    caller as a separate, non-selectable keyboard row — it must not live here,
    or a press would resolve its index back to an agent.
    """
    configured = self._configured_agent()
    rows: list[tuple[str, str]] = [("", f"Default ({configured})")]
    known = labels or {}
    rows.extend((name, known.get(name) or name) for name in names[:_PICKER_LIMIT])
    return tuple(rows)


BOT_BOUND_REFUSAL = (
    "🔒 This conversation is bound to a bot's memory, and it is not running as "
    "that bot. The owner can send /new to start a fresh conversation, or pick the "
    "bot with /bots."
)

#: The refusal for a turn whose ``/bots`` pick names a Bot that does not
#: resolve (deleted, or renamed in config). Running it as a template of that
#: name would skip the owner check a Bot turn passes.
BOT_GONE = (
    "⚠️ The bot this chat was set to run as no longer exists. Pick a bot again "
    "with /bots, or an agent with /agent."
)

#: The refusal for every Bot operation from anyone but the channel owner. A Bot
#: pick binds the conversation to that Bot's memory and workspace, so in a shared
#: forum Topic every allow-listed member would otherwise read and write it. The
#: owner is the one ``TelegramDispatcher._is_owner`` names, the same one the
#: approvals and ``/yolo`` honour.
BOT_OWNER_ONLY = (
    "🔒 Running a chat as a bot is owner-only: it opens that bot's memory and "
    "workspace. The owner is `telegram.owner_user_id`, or, when that is unset, "
    "the one person in `telegram.allowed_user_ids`."
)


def _audit_bot_refusal(user_id: int, operation: str, bot: str) -> None:
    from kiro_crew.telegram import transport_dispatch as facade

    facade.sel().log_api_access(
        caller=str(user_id) or "unknown",
        operation=operation,
        outcome="denied",
        source="telegram",
        resources=f"bot={bot}",
        error="not_owner",
    )


async def _handle_agent(
    self: TelegramDispatcher, route: tuple[str, str], chat_id: int, arg: str
) -> None:
    """``/agent``: the template picker."""
    await _post_agent_picker(self, route, chat_id, arg, bots=False)


async def _handle_bot(
    self: TelegramDispatcher, route: tuple[str, str], chat_id: int, arg: str, *, user_id: int
) -> None:
    """``/bots``: the Bot picker.

    The same keyboard, pick and switch as ``/agent``, listing the owner's Bots
    instead of the templates: a Bot is a ``config.agents`` key, which the turn
    runs AS the Bot (``turn_engine``), so each forum Topic can have its own.
    Owner-only (``_is_owner``); the press and the turn check again.
    """
    if not self._is_owner(user_id):
        _audit_bot_refusal(user_id, "telegram.bots_command", "")
        await self._reply(chat_id, BOT_OWNER_ONLY, thread=self._route_thread(route))
        return
    await _post_agent_picker(self, route, chat_id, arg, bots=True)


async def _post_agent_picker(
    self: TelegramDispatcher, route: tuple[str, str], chat_id: int, arg: str, *, bots: bool
) -> None:
    """Post the agent (or Bot) keyboard, or report the current pick when there is none.

    Button-only, for the same reason ``/model`` is: a free-text agent name is
    a guess at something the user cannot enumerate, and a typo lands as a
    cold-start failure on the next message rather than an error here.
    """
    assert self.client is not None
    thread = self._route_thread(route)
    command, noun = ("/bots", "bot") if bots else ("/agent", "agent")
    names: list[str]
    labels: dict[str, str]
    if bots:
        try:
            labels = await asyncio.to_thread(_bot_rows)
        except Exception:
            logger.warning("telegram /bots: bot lookup failed", exc_info=True)
            labels = {}
        names = list(labels)
        empty = "No bots yet. Create one on the Bots page of the dashboard."
    else:
        try:
            names = await asyncio.to_thread(self._installed_agent_names)
        except Exception:
            logger.warning("telegram /agent: agent discovery failed", exc_info=True)
            names = []
        try:
            labels = await asyncio.to_thread(self._agent_labels) if names else {}
        except Exception:
            # A label lookup failure costs readability only, never the picker.
            logger.warning("telegram /agent: agent label lookup failed", exc_info=True)
            labels = {}
        empty = "No agent list available on this machine."
    choices = self._agent_choices(names, labels)
    if len(choices) <= 1:
        await self._reply(chat_id, empty, thread=thread)
        return
    current = self._agent_picks.get(route)
    running = self._configured_agent(route)
    marked: str | None
    # A row is the current pick only when its kind matches: a Bot row after a
    # ``/bots`` pick, a template row after an ``/agent`` pick of the same name.
    # A pick of the other kind marks no row, Default included, and the header
    # names what the route runs, labelled by its kind.
    if current and bool(self._bot_picks.get(route)) != bots:
        marked = None
        current_label = f"{current} (agent)" if bots else f"🤖 {current} (Bot)"
    else:
        # With no pick the conversation runs the default it pinned, and the Default
        # row names the live default; while the two differ no row is marked.
        marked = current if current or running == self._configured_agent() else None
        current_label = next(
            (label for aid, label in choices if aid == marked), current or f"Default ({running})"
        )
    header = f"Current {noun}: {current_label}\nPick one:"
    if arg.strip():
        header = f"{command} takes no argument — pick from the list.\n\n{header}"
    keyboard = [
        [{"text": f"{'• ' if aid == marked else ''}{label}", "callback_data": f"g:{index}"}]
        for index, (aid, label) in enumerate(choices)
    ]
    # Make truncation VISIBLE instead of silent (the reported harm). More
    # selectable agents than fit are cut in ``_agent_choices``; this trailing
    # row names how many were dropped. Its ``callback_data`` matches no picker
    # prefix, so a press is inert — the callback is already acked, and it is
    # deliberately NOT a ``g:`` index that would resolve back to an agent.
    hidden = len(names) - _PICKER_LIMIT
    if hidden > 0:
        keyboard.append([{"text": f"… and {hidden} more not shown", "callback_data": "noop"}])
    message_id = await self._reply(
        chat_id, header, thread=thread, reply_markup={"inline_keyboard": keyboard}
    )
    if message_id is None:
        return
    now = time.time()
    self._prune_pickers(self._agent_pickers, now)
    self._agent_pickers[f"{chat_id}:{message_id}"] = _Picker(
        route=route, created_at=now, choices=choices, bots=bots
    )


def _destination_key(
    self: TelegramDispatcher, route: tuple[str, str], agent: str, *, bot: bool
) -> str:
    """The key *route* lands on once it runs *agent* as *bot*, without moving it there.

    What ``switch_channel_agent``'s reseed resolves (``_seed_gen``, then the key
    ``_session_key`` builds), read for *agent* before the pick is set, so the
    kind check below can finish before the new pick is visible to a message.
    """
    from kiro_crew.messaging.link import build_dm_session_key, seed_generation

    slot, comp = route
    dm_scope = self._key_dm_scope(bot=bot)
    gen = seed_generation(
        self.sessions,
        channel="telegram",
        agent=agent,
        user_id=comp,
        dm_scope=dm_scope,
        chat_type=slot,
    )
    return build_dm_session_key(
        "telegram", agent, comp, gen=max(0, gen), dm_scope=dm_scope, chat_type=slot
    )


async def _landed_on_other_kind(self: TelegramDispatcher, key: str, *, bot: bool) -> bool:
    """Whether session *key* is the other kind's conversation.

    A Bot's conversation is one whose execution record names the Bot
    (``_bot_bound_store``: a member selection, written on its first turn whatever
    its memory store); a template's names none. A message of the other kind that
    froze *key* and has not finished its turn (``_pending_turn_keys``: it may still
    wait in fair admission, with no record yet) holds it too. A key with none of
    these and no live session is a fresh conversation, which either kind may start.
    Blocking reads run off the loop.
    """
    from kiro_crew.telegram.dispatch.turn_engine import _bot_bound_store

    if self._pending_turn_keys.get((key, not bot)):
        return True
    if await asyncio.to_thread(_bot_bound_store, key):
        return not bot
    if not bot:
        return False
    # A Bot pick on an unbound key: other-kind only if that key already holds a
    # (template) conversation, live or saved; a fresh key is the Bot's to start.
    if self.sessions.get_provider(key) is not None:
        return True
    from kiro_crew.telegram.dispatch.turn_engine import _has_execution_record

    def _saved() -> bool:
        if _has_execution_record(key):
            return True
        try:
            return bool(self.conv_log and self.conv_log.get_metadata(key))
        except Exception:
            # Unreadable: treat it as held, so the Bot starts fresh rather than
            # on a conversation it cannot tell is its own.
            logger.debug("telegram /bots: %s metadata unreadable", key, exc_info=True)
            return True

    return await asyncio.to_thread(_saved)


def _held_since_lookup(
    self: TelegramDispatcher, route: tuple[str, str], target: str, key: str, *, bot: bool
) -> bool:
    """Whether *key* stopped being a fresh destination while its records were read.

    The synchronous half of :func:`_landed_on_other_kind`, run after its awaits:
    the destination moved off *key* (its generation was reseeded meanwhile), or a
    message of the other kind froze *key* and waits for its turn (it registers
    that hold before it allocates a session, so a turn that went live meanwhile
    is caught here too). Either keeps the pick off *key*.
    """
    if _destination_key(self, route, target, bot=bot) != key:
        return True
    return bool(self._pending_turn_keys.get((key, not bot)))


async def _apply_agent(
    self: TelegramDispatcher, route: tuple[str, str], agent_id: str, label: str = ""
) -> str:
    """Switch *route* to the template *agent_id*: :func:`_apply_pick` for ``/agent``."""
    return await self._apply_pick(route, agent_id, label, bot=False)


async def _apply_pick(
    self: TelegramDispatcher,
    route: tuple[str, str],
    agent_id: str,
    label: str = "",
    *,
    bot: bool,
) -> str:
    """Switch *route* to *agent_id*, a Bot when *bot*, and report what it changed.

    The switch is the shared :func:`switch_channel_agent`: it refuses while a
    reply streams (the running turn's renderer, receipt and ``/stop`` are keyed on
    the session key), sets the pick, and reseeds the generation so a later
    ``/new`` never lands on a saved conversation. Only the wording lives here.

    The agent is part of the session key, so a pick LEAVES the running
    conversation (switching back returns to it); it lands on the new agent's
    latest saved conversation or a fresh one, so the reply promises neither.
    """
    # A reset goes to the live default; the comparison is with what the route's
    # current conversation runs, its pinned default included.
    configured = self._configured_agent()
    running = self._configured_agent(route)
    # *label* is the pressed button's text, so the reply names what the user
    # chose rather than a ``crew-<hex>`` spec id.
    label = label or agent_id or f"Default ({configured})"
    command = "/bots" if bot else "/agent"
    bot = bot and bool(agent_id)
    # The same name picked as the other kind (a template and a Bot can share
    # one): the session key carries only the name, so a fresh generation keeps
    # the Bot's memory binding off the template's conversation and back.
    # Compared with what the route RUNS, its default included: a Bot named like
    # the default template is a switch, not "Already using".
    # The Default row (``agent_id == ""``) counts too: with a Bot named like the
    # default running, Default is a switch to the template, not a reset that keeps
    # the Bot's key.
    target = agent_id or configured
    if target == (self._agent_picks.get(route) or running) and (
        bool(self._bot_picks.get(route)) != bot
    ):
        if self.sessions.is_busy(self._session_key(route)):
            return (
                f"⏳ Still working on your last message — send {command} again once "
                f"it finishes to switch to {label}."
            )
        self._agent_picks.set(route, agent_id)
        self._bot_picks.set(route, agent_id if bot else "")
        self._conv.bump_gen(route)
        return f"✅ {'Bot' if bot else 'Agent'} set to {label}."
    # Compared as the agent each side RUNS, like the text channels: pressing the
    # row already marked "•" (or the Default row with no pick) is not a switch,
    # and must not reseed — the in-memory generation can be ahead of disk after
    # a rotation or a /new whose save failed, and a reseed would hand the next
    # message back to the conversation the user already left.
    if (agent_id or configured) == (self._agent_picks.get(route) or running):
        # A reset still drops the pick, with no reseed, so a pick equal to the
        # default never stays pinned.
        if not agent_id:
            self._agent_picks.set(route, "")
            self._bot_picks.set(route, "")
            self._conv.repin(route, configured)
        elif agent_id != configured:
            # Picked explicitly while only the pinned default runs it: kept past the
            # next rotation, with the key unchanged.
            self._agent_picks.set(route, agent_id)
        return f"ℹ️ Already using {label}."
    # The reseed lands on the name's latest saved conversation, and the key
    # carries only the name, so with a Bot and a template sharing it that can be
    # the OTHER kind's conversation (and its live provider, on its mode and
    # workspace). What that key records decides, and it is read BEFORE the pick
    # moves. The record lookup awaits, so the in-memory holds are read again
    # after it: from that recheck to the fresh generation nothing awaits, so no
    # message can route to the other kind's key in between.
    dest = _destination_key(self, route, target, bot=bot)
    other_kind = await _landed_on_other_kind(self, dest, bot=bot)
    other_kind = other_kind or _held_since_lookup(self, route, target, dest, bot=bot)
    outcome = switch_channel_agent(
        self._agent_picks,
        route,
        agent_id,
        conv=self._conv,
        sessions=self.sessions,
        session_key=lambda: self._session_key(route),
    )
    if outcome == "busy":
        return (
            f"⏳ Still working on your last message — send {command} again once "
            f"it finishes to switch to {label}."
        )
    self._bot_picks.set(route, agent_id if bot else "")
    if other_kind:
        # A fresh generation, as the same-name switch above starts.
        self._conv.bump_gen(route)
    noun = "Bot" if bot else "Agent"
    if outcome == "fresh":
        return f"✅ {noun} set to {label}."
    return (
        f"✅ {noun} set to {label} — this leaves the current conversation. "
        f"Switch back to return to it."
    )
