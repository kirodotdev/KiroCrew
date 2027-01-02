"""The chat rows ``GET /v1/crew/chats`` serves: one allowlist, one builder.

A row is metadata about one of the user's live dashboard chats, built from the row
the sidebar already gets (``ChatSlot.to_dict`` through the slot list pass) and never
from a transcript. :data:`FIELDS` is every field a row may carry; a field not named
there never leaves, so a field added to the sidebar's row is not served here until
it is added on purpose. ``test_crew_api_chat_rows.py`` holds :data:`FIELDS` equal to
the OpenAPI ``ChatSummary`` schema.

Never on a row: message text, the last message or prompt preview, option labels, a
pending tool's label or input, source links, paths, channel ids, folders, people,
memory mode. The title is the one text field: it is redacted again here and then
clamped, whatever the source row held.

A chat is listed only when :func:`listed` says so, and a row it cannot judge is left
out. It leaves out:

* an incognito or temporary chat, or one switching to either;
* a chat another app owns;
* a chat a messaging channel started, whose title comes from other people's words;
* the short-lived chat a ``POST /v1/responses`` or ``/v1/chat/completions`` turn
  runs in, which carries a positive stamp (``_dashboard_card_exempt``);
* on a Kiro Crew where Shared Crew runs, every chat whose own recorded creator is not
  the machine owner, a legacy or unattributed one included; elsewhere, a chat whose
  recorded creator is another person. A grant is approved by the machine owner
  alone, so the owner is always the person who approved it. A Shared Crew teammate's
  own read (``crew_api_teammate``) skips this one rule, as the dashboard shows them
  every person's chats.

A chat's ``id`` is ``chat_`` and a keyed hash, under this gateway's own secret, of the
chat's history key, which stays the same across restarts where a slot key does not.
Every caller and every grant sees the same id for one chat, so a renewed grant keeps
its ids. The id does not reverse to a key. Only the chat list, the chat events of
the instance stream, one chat's items (``crew_api_chat_items``) and
``GET /v1/crew/events?chat=`` accept it.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime
from typing import Any, Final

from kiro_crew.dashboard.crew_api_app_turn import gone_grant_claim
from kiro_crew.dashboard.crew_api_chat_names import ID_PREFIX, OBJECT
from kiro_crew.dashboard.nest_parent import is_nest_edge
from kiro_crew.dashboard.state import NEW_SESSION_TITLE
from kiro_crew.imessage.plaintext import _grapheme_boundary
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

#: Every field a row carries, in the schema's order.
FIELDS: Final = (
    "id",
    "object",
    "instance",
    "title",
    "model",
    "parent_id",
    "conductor",
    "created_at",
    "last_turn_at",
    "last_activity_at",
    "status",
    "last_speaker",
)

#: ``status`` values in the order that picks one when several hold, then the two
#: that always hold one way or the other. An open set: a client reads a value it does
#: not know as ``idle``.
STATUSES: Final = ("needs_approval", "needs_input", "needs_choice", "running", "idle")
#: The source row's flag behind each ``status`` value but ``idle``.
_STATUS_FLAGS: Final = (
    ("needs_approval", "pending_approval"),
    ("needs_input", "needs_input"),
    ("needs_choice", "has_options"),
    ("running", "running"),
)
#: ``last_speaker`` for each speaking role the row's ``last_conv_role`` names.
_SPEAKERS: Final = {"user": "user", "assistant": "agent"}

#: The longest title served: the length a generated title has at most
#: (``chat_title_prompt.TITLE_MAX_CHARS``). A typed title past it is cut.
TITLE_MAX_CHARS: Final = 80
_TIME_MAX_CHARS: Final = 64
_ID_HEX: Final = 32
_ID_KEY_LABEL: Final = b"crew-api-chat-id"


def id_key(signing_secret: bytes) -> bytes:
    """The key this gateway makes chat ids under."""
    return hmac.new(signing_secret, _ID_KEY_LABEL, hashlib.sha256).digest()


def chat_id(key: bytes, history_key: str) -> str:
    """The chat id of the chat whose history key is *history_key*."""
    digest = hmac.new(key, history_key.encode("utf-8", "surrogatepass"), hashlib.sha256)
    return ID_PREFIX + digest.hexdigest()[:_ID_HEX]


def redacted_title(value: object) -> str | None:
    """*value* redacted, then clamped to :data:`TITLE_MAX_CHARS`; ``None`` when empty or
    the sidebar's placeholder for a chat with no title yet."""
    if not isinstance(value, str) or not value.strip() or value == NEW_SESSION_TITLE:
        return None
    value, _ = redact_exfiltration_urls(value)
    value, _ = redact_credentials(value)
    return value[: _grapheme_boundary(value, TITLE_MAX_CHARS)] or None


def maybe_cut(title: object) -> bool:
    """Whether *title* may have been cut before it was saved, which can leave half a
    credential, which redaction cannot recognise.

    A title is cut at 60 characters with an ellipsis (``chat_title``), at 80 or at 200. One
    that got shorter after its cut did so by a redaction, which leaves its placeholder."""
    return isinstance(title, str) and (
        "…" in title or len(title) >= TITLE_MAX_CHARS or "[redacted" in title.lower()
    )


def unix_seconds(value: object) -> int | None:
    """The Unix second an ISO 8601 *value* names, a naive one read as local time; else ``None``."""
    if not isinstance(value, str) or not value or len(value) > _TIME_MAX_CHARS:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return int(moment.timestamp())


def _status(row: Mapping[str, Any]) -> str:
    for value, flag in _STATUS_FLAGS:
        if row.get(flag) is True:
            return value
    return "idle"


def _is_channel_key(key: object) -> bool:
    from kiro_crew.messaging.link import is_channel_session_key, is_legacy_slack_key

    return isinstance(key, str) and (is_channel_session_key(key) or is_legacy_slack_key(key))


def is_result_tab(key: str, slot: Any) -> bool:
    """Whether *slot*, named *key*, is a workflow's result tab on another chat's transcript."""
    from kiro_crew.dashboard.chat_utils_slots import session_key_for

    linked = getattr(slot, "linked_session_key", "")
    return key.startswith("workflow-") and bool(linked) and linked != session_key_for(key)


def listed(
    row: Mapping[str, Any],
    slot: Any,
    is_owner: Callable[[Any], bool],
    *,
    shared: bool,
    any_creator: bool = False,
) -> bool:
    """Whether the chat of *row* (its live *slot*) may be listed to an app at all.

    *is_owner* says whether a recorded creator principal is the machine owner;
    *shared* says whether Shared Crew runs on this gateway. *any_creator* lists a chat
    whoever started it, for a Shared Crew teammate; every other rule holds.
    """
    if slot is None or not isinstance(row.get("key"), str) or not row["key"]:
        return False
    if not isinstance(row.get("history_key"), str) or not row["history_key"]:
        return False
    pending = getattr(slot, "_pending_memory_mode", None)
    if row.get("memory_mode") != "persistent" or pending not in (None, "persistent"):
        return False
    if row.get("app") or getattr(slot, "_dashboard_card_exempt", False) is True:
        return False
    if gone_grant_claim(row["key"]):
        # The session of a local grant's turn stays that grant's when the owner
        # reopens it from History: its key says so where the reopened slot does not.
        return False
    if (
        getattr(slot, "channel_origin", False) is True
        or _is_channel_key(row["key"])
        or _is_channel_key(getattr(slot, "linked_session_key", ""))
        or row.get("slack_origin_channel")
        or row.get("slack_origin_thread_ts")
    ):
        return False
    if is_result_tab(row["key"], slot):
        # A result tab is not its own chat: listing it gives two rows one transcript id.
        return False
    if any_creator:
        return True
    from kiro_crew.shared_crew.attribution import is_person, slot_attribution
    from kiro_crew.shared_crew.contracts import AttributionAvailability

    value = slot_attribution(slot)
    if shared:
        return (
            value is not None
            and value.availability is AttributionAvailability.RECORDED
            and is_owner(value.creator)
        )
    return not (value is not None and is_person(value.creator) and not is_owner(value.creator))


def minimal_row(state: Any, slot: Any) -> dict[str, Any]:
    """The fields of *slot*'s sidebar row that :func:`listed` and
    ``crew_api_app_chats.own_chat`` judge, built without serializing the slot.

    ``key``, ``history_key``, ``memory_mode`` and ``app`` are read the way the
    sidebar projection reads them (``slot_projection``: ``slot_history_key`` is
    the one rule for the transcript key). The Slack origin fields are the one
    part only the link projection knows, and it reports an origin only for a
    Slack-born session (``state_parts.slots_frame._slot_link_projection``), so
    only a slot whose session key is in the Slack namespace pays for that
    projection; every other slot's origin is empty, as its sidebar row's is.
    A slot this cannot judge gets a row :func:`listed` refuses, never one it
    might wrongly list.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key, slot_history_key
    from kiro_crew.messaging.link import SLACK_NAMESPACE, channel_namespace_of

    try:
        history_key = str(slot_history_key(slot) or "")
    except (AttributeError, TypeError):
        history_key = ""
    row: dict[str, Any] = {
        "key": getattr(slot, "key", ""),
        "history_key": history_key,
        "memory_mode": getattr(slot, "memory_mode", None),
        "app": getattr(slot, "_app", ""),
    }
    try:
        session_key = effective_session_key(slot)
    except (AttributeError, TypeError):
        row["slack_origin_channel"] = "unknown"
        return row
    if channel_namespace_of(session_key) == SLACK_NAMESPACE:
        from kiro_crew.dashboard.state_parts.slots_frame import _slot_link_projection

        origin_channel, origin_thread_ts = _slot_link_projection(state, slot)[4]
        if origin_channel or origin_thread_ts:
            row["slack_origin_channel"] = origin_channel
            row["slack_origin_thread_ts"] = origin_thread_ts
    return row


def live_minimal_rows(state: Any) -> Iterable[tuple[dict[str, Any], Any]]:
    """Each live slot of *state* with its :func:`minimal_row`, in slot order.

    The slots a slot-list pass leaves out are left out here too: one still
    under construction, a ready worker not taken yet, and one no longer
    registered under its key. Building a row serializes nothing, so finding
    one chat costs the live slots' identities, not every chat's sidebar row.
    """
    from kiro_crew.dashboard.ready_worker import unlisted as unlisted_ready_workers

    slots = getattr(state, "_slots", None) or {}
    under_construction = getattr(state, "_slots_under_construction", None) or ()
    ready = unlisted_ready_workers(state)
    for slot in list(slots.values()):
        key = getattr(slot, "key", "")
        if key in under_construction or key in ready or slots.get(key) is not slot:
            continue
        yield minimal_row(state, slot), slot


def build(
    rows: Iterable[Mapping[str, Any]],
    slots: Mapping[str, Any],
    *,
    id_key_bytes: bytes,
    instance: str,
    titles: bool,
    models: Collection[str],
    is_owner: Callable[[Any], bool],
    shared: bool,
    any_creator: bool = False,
    own: Callable[[Mapping[str, Any], Any], bool] | None = None,
    others: bool = True,
) -> list[dict[str, Any]]:
    """The chat rows of *rows* (sidebar rows of the live *slots*), oldest first by
    ``created_at``, then by ``id``. A chat :func:`listed` refuses is left out, and every
    chat when *others* is false, except one *own* names: an app's own chat
    (``crew_api_app_chats``), which always carries its title.

    *models* is every id ``GET /v1/models`` lists to the owner; a chat whose agent is
    not one of them has a null ``model``. With *any_creator*, a title that
    :func:`maybe_cut` names is null.
    """
    mine: set[str] = set()
    kept = []
    for row in rows:
        slot = slots.get(str(row.get("key") or ""))
        if own is not None and own(row, slot):
            mine.add(row["key"])
        elif not (others and listed(row, slot, is_owner, shared=shared, any_creator=any_creator)):
            continue
        kept.append(row)
    ids = {row["key"]: chat_id(id_key_bytes, row["history_key"]) for row in kept}
    out: list[dict[str, Any]] = []
    for row in kept:
        parent = row.get("parent")
        # Sidebar nesting can skip a closed creator, or follow the owner's display-only
        # ``via: "nest"`` edge; the API names only the creator.
        parent_key = (
            parent.get("key")
            if isinstance(parent, Mapping)
            and parent.get("ancestor") is not True
            and not is_nest_edge(parent)
            else None
        )
        agent = row.get("agent")
        saved = getattr(slots[row["key"]], "title", None)
        whole = not (any_creator and (maybe_cut(saved) or maybe_cut(row.get("title"))))
        built = {
            "id": ids[row["key"]],
            "object": OBJECT,
            "instance": instance,
            "title": (
                redacted_title(row.get("title"))
                if (titles and whole) or row["key"] in mine
                else None
            ),
            "model": agent if isinstance(agent, str) and agent in models else None,
            # Only a parent that is itself listed: an id never points at a chat the
            # caller may not see.
            "parent_id": ids.get(parent_key) if isinstance(parent_key, str) else None,
            "conductor": row.get("crew_mode_root") is True,
            "created_at": unix_seconds(transcript_created(row, slots.get(row["key"]))),
            "last_turn_at": unix_seconds(row.get("last_turn_ts")),
            "last_activity_at": unix_seconds(row.get("last_activity_ts")),
            "status": _status(row),
            "last_speaker": _SPEAKERS.get(row.get("last_conv_role") or ""),
        }
        out.append({name: built[name] for name in FIELDS})
    out.sort(key=sort_key)
    return out


def transcript_created(row: Mapping[str, Any], slot: Any) -> object:
    """When the chat's transcript was created: the time the slot read from or wrote to
    its file, else the slot's own time, which its first save writes. For a line saved
    before creation times were stored, that is its transcript's first row's time
    (``metadata_values.first_row_created_at``), so it holds across reopens and restarts."""
    on_disk = getattr(slot, "_disk_meta_created_at", "")
    return on_disk if isinstance(on_disk, str) and on_disk else row.get("created")


def sort_key(row: Mapping[str, Any]) -> tuple[int, str]:
    """A row's place in the list: ``created_at`` (a row without one first), then ``id``."""
    created = row["created_at"]
    return (created if isinstance(created, int) else -1, row["id"])
